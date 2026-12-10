"""OAuth for remote MCP servers (the MCP authorization spec).

A server that answers 401 points at its authorization server; the MCP SDK's
``OAuthClientProvider`` discovers it, registers Hive as a client when the
server allows that, runs the authorization-code flow with PKCE, and refreshes
tokens. This module adds what Hive needs around it:

- :class:`OAuthStore` keeps one server's tokens, client registration and the
  authorization server's metadata in ``$HIVE_HOME/mcp_oauth/<server>.json``
  (owner-only), bound to the server's URL.
- :class:`HiveOAuthProvider` restores what the SDK forgets between processes:
  when the access token expires and where the token endpoint is. Without
  them a restarted Hive would send an expired token, or refresh it at the
  wrong URL, and fall back to a full sign-in.
- :func:`auth_for` gives background connects (agents loading tools, health
  checks) stored tokens and refreshes only. A 401 raises
  :class:`MCPSignInRequiredError` at once instead of registering a client
  and waiting on a browser nobody is looking at.

The interactive sign-in lives in :mod:`framework.loader.mcp_oauth_login`.
"""

from __future__ import annotations

import json
import logging
import os
import re
import time
from collections.abc import AsyncGenerator
from pathlib import Path
from typing import TYPE_CHECKING, Any

import httpx
from mcp.client.auth import OAuthClientProvider
from mcp.client.auth.utils import extract_field_from_www_auth
from mcp.shared.auth import (
    OAuthClientInformationFull,
    OAuthClientMetadata,
    OAuthMetadata,
    OAuthToken,
    ProtectedResourceMetadata,
)

from framework.loader.mcp_errors import MCPSignInRequiredError

if TYPE_CHECKING:
    from framework.loader.mcp_client import MCPServerConfig

logger = logging.getLogger(__name__)

# Background connects never start a sign-in, so any redirect URI will do for
# the client metadata they build; a sign-in passes the real one.
_UNUSED_REDIRECT_URI = "http://localhost/api/mcp/oauth/callback"
_EXPIRY_MARGIN_S = 60


def _oauth_dir() -> Path:
    # Read at call time: tests (and the desktop's per-user home) repoint it.
    from framework.config import HIVE_HOME

    return HIVE_HOME / "mcp_oauth"


def _safe_name(server: str) -> str:
    return re.sub(r"[^A-Za-z0-9_.-]", "_", server).replace("..", "_") or "_"


class OAuthStore:
    """One server's OAuth state on disk. Implements the SDK's ``TokenStorage``.

    The file holds the server URL it was made for; a server whose URL changed
    (same name, different server) starts signed out rather than sending its
    tokens somewhere new.
    """

    def __init__(self, server: str, server_url: str | None, *, path: Path | None = None):
        self.server = server
        self.server_url = server_url or ""
        self.path = path or _oauth_dir() / f"{_safe_name(server)}.json"

    # ── file ────────────────────────────────────────────────────────

    def _read(self) -> dict[str, Any]:
        try:
            data = json.loads(self.path.read_text(encoding="utf-8"))
        except FileNotFoundError:
            return {}
        except (OSError, ValueError):
            logger.warning("Ignoring unreadable MCP OAuth state for '%s' at %s", self.server, self.path)
            return {}
        if not isinstance(data, dict) or data.get("server_url") != self.server_url:
            return {}
        return data

    def _write(self, data: dict[str, Any]) -> None:
        self.path.parent.mkdir(parents=True, exist_ok=True)
        tmp = self.path.with_suffix(".tmp")
        # Owner-only from the first byte, then an atomic swap, so a reader
        # never sees half a file and nobody else can read the tokens.
        fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
        with os.fdopen(fd, "w", encoding="utf-8") as f:
            json.dump({**data, "server_url": self.server_url}, f, indent=2)
        os.replace(tmp, self.path)

    def _update(self, **fields: Any) -> None:
        data = self._read()
        data.update(fields)
        self._write(data)

    # ── sync helpers ────────────────────────────────────────────────

    def load_tokens(self) -> OAuthToken | None:
        raw = self._read().get("tokens")
        return OAuthToken.model_validate(raw) if raw else None

    def load_client_info(self) -> OAuthClientInformationFull | None:
        raw = self._read().get("client_info")
        return OAuthClientInformationFull.model_validate(raw) if raw else None

    @property
    def expires_at(self) -> float | None:
        return self._read().get("expires_at")

    @property
    def static_client(self) -> bool:
        """True when the client ID came from the user, not from registration."""
        return bool(self._read().get("static_client"))

    def has_tokens(self) -> bool:
        return self.load_tokens() is not None

    def save_static_client(self, client_info: OAuthClientInformationFull) -> None:
        self._update(client_info=client_info.model_dump(mode="json", exclude_none=True), static_client=True)

    def save_metadata(self, oauth: OAuthMetadata | None, resource: ProtectedResourceMetadata | None) -> None:
        self._update(
            oauth_metadata=oauth.model_dump(mode="json", exclude_none=True) if oauth else None,
            resource_metadata=resource.model_dump(mode="json", exclude_none=True) if resource else None,
        )

    def load_metadata(self) -> tuple[OAuthMetadata | None, ProtectedResourceMetadata | None]:
        data = self._read()
        oauth, resource = data.get("oauth_metadata"), data.get("resource_metadata")
        return (
            OAuthMetadata.model_validate(oauth) if oauth else None,
            ProtectedResourceMetadata.model_validate(resource) if resource else None,
        )

    def clear_tokens(self) -> None:
        """Sign out, keeping the client registration for the next sign-in."""
        if self._read():
            self._update(tokens=None, expires_at=None)

    def clear_client(self) -> None:
        self._update(client_info=None, static_client=False)

    def forget(self) -> None:
        self.path.unlink(missing_ok=True)

    # ── TokenStorage (async, as the SDK calls it) ───────────────────

    async def get_tokens(self) -> OAuthToken | None:
        return self.load_tokens()

    async def set_tokens(self, tokens: OAuthToken) -> None:
        expires_at = None
        if tokens.expires_in:
            # Count a token as expired a little early (the SDK refreshes only
            # once it has), so a request isn't sent with one about to lapse.
            lifetime = int(tokens.expires_in)
            expires_at = time.time() + max(lifetime - _EXPIRY_MARGIN_S, lifetime / 2)
        self._update(tokens=tokens.model_dump(mode="json", exclude_none=True), expires_at=expires_at)

    async def get_client_info(self) -> OAuthClientInformationFull | None:
        return self.load_client_info()

    async def set_client_info(self, client_info: OAuthClientInformationFull) -> None:
        self._update(client_info=client_info.model_dump(mode="json", exclude_none=True), static_client=False)


def client_metadata(redirect_uri: str, scope: str | None = None) -> OAuthClientMetadata:
    """What Hive registers as: a public client using the auth-code flow with PKCE."""
    return OAuthClientMetadata(
        client_name="Hive",
        redirect_uris=[redirect_uri],
        grant_types=["authorization_code", "refresh_token"],
        response_types=["code"],
        scope=scope,
    )


class HiveOAuthProvider(OAuthClientProvider):
    """The SDK provider, plus what has to survive a restart (see module doc)."""

    def __init__(self, store: OAuthStore, *, redirect_uri: str = _UNUSED_REDIRECT_URI, scope: str | None = None, **kwargs: Any):
        super().__init__(server_url=store.server_url, client_metadata=client_metadata(redirect_uri, scope), storage=store, **kwargs)
        self.store = store
        self._scope_override = scope

    async def _initialize(self) -> None:
        await super()._initialize()
        # The SDK loads tokens but not their expiry, so it would treat an
        # expired token as valid; nor the metadata, so a refresh would go to
        # "<server>/token" instead of the discovered token endpoint.
        self.context.token_expiry_time = self.store.expires_at
        oauth, resource = self.store.load_metadata()
        self.context.oauth_metadata = self.context.oauth_metadata or oauth
        self.context.protected_resource_metadata = self.context.protected_resource_metadata or resource

    async def _perform_authorization(self) -> httpx.Request:
        # The SDK picks scopes from the server's metadata just before this; a
        # scope the user asked for wins.
        if self._scope_override:
            self.context.client_metadata.scope = self._scope_override
        client = self.context.client_info
        supported = (self.context.oauth_metadata and self.context.oauth_metadata.token_endpoint_auth_methods_supported) or []
        if client and client.client_secret and self.store.static_client and supported:
            # A user-supplied secret goes where the token endpoint accepts it.
            if client.token_endpoint_auth_method not in supported:
                client.token_endpoint_auth_method = "client_secret_basic" if "client_secret_basic" in supported else "client_secret_post"
        return await super()._perform_authorization()

    async def _handle_token_response(self, response: httpx.Response) -> None:
        await super()._handle_token_response(response)
        self.store.save_metadata(self.context.oauth_metadata, self.context.protected_resource_metadata)
        self.context.token_expiry_time = self.store.expires_at  # with the store's early margin

    async def _handle_refresh_response(self, response: httpx.Response) -> bool:
        refreshed = await super()._handle_refresh_response(response)
        if refreshed:
            self.context.token_expiry_time = self.store.expires_at
        return refreshed

    async def fresh_access_token(self) -> str | None:
        """The stored access token, refreshed first if it has expired; ``None``
        when there is none or the refresh failed (sign in again)."""
        await self._initialize()
        ctx = self.context
        if not ctx.is_token_valid() and ctx.can_refresh_token():
            async with httpx.AsyncClient(timeout=30.0) as client:
                response = await client.send(await self._refresh_token())
                await self._handle_refresh_response(response)
        return ctx.current_tokens.access_token if ctx.is_token_valid() and ctx.current_tokens else None


class _NoSignInAuth(httpx.Auth):
    """Stored tokens and refresh, never a sign-in: see :func:`auth_for`."""

    def __init__(self, provider: HiveOAuthProvider, server: str):
        self._provider = provider
        self._server = server

    async def async_auth_flow(self, request: httpx.Request) -> AsyncGenerator[httpx.Request, httpx.Response]:
        provider = self._provider
        flow = provider.async_auth_flow(request)
        outgoing = await flow.__anext__()
        while True:
            response = yield outgoing
            # The provider answers a 401 (or a 403 asking for more scope) on
            # the request itself by discovering, registering and redirecting.
            # Stop there: that needs a person at a browser.
            if outgoing is request and _needs_sign_in(response):
                await flow.aclose()
                break
            try:
                outgoing = await flow.asend(response)
            except StopAsyncIteration:
                return

        # A token refused before it expired (revoked, or the clocks disagree)
        # gets one refresh before the user is asked to sign in again.
        if response.status_code == 401:
            async with provider.context.lock:
                if provider.context.can_refresh_token():
                    refresh_response = yield await provider._refresh_token()
                    if await provider._handle_refresh_response(refresh_response):
                        provider._add_auth_header(request)
                        response = yield request
                        if not _needs_sign_in(response):
                            return
        raise MCPSignInRequiredError(self._server, status=response.status_code)


def _needs_sign_in(response: httpx.Response) -> bool:
    if response.status_code == 401:
        return True
    return response.status_code == 403 and extract_field_from_www_auth(response, "error") == "insufficient_scope"


def uses_oauth(config: MCPServerConfig) -> bool:
    """Remote servers sign in with OAuth unless their headers already carry
    credentials (a static ``Authorization`` header wins)."""
    if config.transport not in ("http", "sse") or not config.url:
        return False
    return not any(name.lower() == "authorization" for name in config.headers)


def auth_for(config: MCPServerConfig) -> httpx.Auth | None:
    """The httpx auth for a background connect to ``config``'s server."""
    if not uses_oauth(config):
        return None
    store = OAuthStore(config.name, config.url)
    return _NoSignInAuth(HiveOAuthProvider(store), config.name)


async def fresh_access_token(config: MCPServerConfig) -> str | None:
    """A usable access token for ``config``'s server, refreshing if needed."""
    if not uses_oauth(config):
        return None
    store = OAuthStore(config.name, config.url)
    if not store.has_tokens():
        return None
    return await HiveOAuthProvider(store).fresh_access_token()


def signed_in(config: MCPServerConfig) -> bool:
    return uses_oauth(config) and OAuthStore(config.name, config.url).has_tokens()


def forget(server: str) -> None:
    """Drop everything stored for ``server`` (it was removed)."""
    OAuthStore(server, None).forget()
