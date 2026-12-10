"""Signing in to an OAuth MCP server from Hive's UI.

``POST /api/mcp/servers/{name}/oauth/start`` calls :func:`start_login`. It
runs the SDK's flow against the server (401, discovery, client registration)
until there is an authorization URL, and returns it for the UI to open. The
provider sends the browser back to ``GET /api/mcp/oauth/callback``, which
hands the code to :func:`finish_login`; the flow, still running as a task,
exchanges it for tokens (kept by :class:`~framework.loader.mcp_oauth.OAuthStore`)
and proves them by listing the server's tools.

One attempt per server is kept in memory: a new one cancels the last.
"""

from __future__ import annotations

import asyncio
import logging
import secrets
from collections.abc import Awaitable, Callable
from dataclasses import dataclass, field
from typing import Any, Literal
from urllib.parse import parse_qs, urlparse

from mcp.client.auth import OAuthFlowError, OAuthRegistrationError
from mcp.shared.auth import OAuthClientInformationFull

from framework.loader.mcp_client import MCPServerConfig, open_remote_session, remote_error
from framework.loader.mcp_errors import MCPError, MCPOAuthClientRequiredError
from framework.loader.mcp_oauth import HiveOAuthProvider, OAuthStore, uses_oauth

logger = logging.getLogger(__name__)

# How long the user has to finish at the provider before the attempt lapses.
LOGIN_TIMEOUT_S = 600

LoginStatus = Literal["pending", "signed_in", "failed"]


@dataclass
class Login:
    server: str
    redirect_uri: str
    status: LoginStatus = "pending"
    error: BaseException | None = None
    tool_count: int | None = None
    state: str | None = None
    task: asyncio.Task | None = None
    code: asyncio.Future = field(default_factory=lambda: asyncio.get_running_loop().create_future())

    def summary(self) -> dict[str, Any]:
        error = self.error
        message = None if error is None else (error.what if isinstance(error, MCPError) else str(error))
        return {"status": self.status, "error": message, "tool_count": self.tool_count}


_logins: dict[str, Login] = {}


def _prepare_client(store: OAuthStore, redirect_uri: str, client_id: str | None, client_secret: str | None) -> None:
    """Use the user's OAuth app when they gave one; otherwise keep a client
    registered earlier only if it was registered for this redirect URI."""
    if client_id:
        store.save_static_client(
            OAuthClientInformationFull(
                client_id=client_id,
                client_secret=client_secret or None,
                redirect_uris=[redirect_uri],
                token_endpoint_auth_method="client_secret_post" if client_secret else "none",
                grant_types=["authorization_code", "refresh_token"],
                response_types=["code"],
            )
        )
        return
    info = store.load_client_info()
    if info is None or redirect_uri in [str(uri) for uri in info.redirect_uris or []]:
        return
    if store.static_client:
        # The user's app: try the new URI and let the provider say if it isn't registered.
        info.redirect_uris = [redirect_uri]  # type: ignore[assignment]
        store.save_static_client(info)
    else:
        store.clear_client()  # Hive is now reached at another address: register again


async def start_login(
    config: MCPServerConfig,
    redirect_uri: str,
    *,
    client_id: str | None = None,
    client_secret: str | None = None,
    scope: str | None = None,
    on_signed_in: Callable[[], Awaitable[None]] | None = None,
) -> str | None:
    """Begin signing in to ``config``'s server.

    Returns the URL to send the user to, or ``None`` when the server let Hive
    in without one. Raises what stopped the flow before it reached the
    browser — :class:`MCPOAuthClientRequiredError` when the server can't
    register Hive and no ``client_id`` was given.
    """
    if not uses_oauth(config):
        raise ValueError(f"Server '{config.name}' isn't a remote server that signs in with OAuth")
    cancel_login(config.name)

    store = OAuthStore(config.name, config.url)
    store.clear_tokens()  # "Sign in" always signs in afresh (another account, more scope)
    _prepare_client(store, redirect_uri, client_id, client_secret)

    login = Login(server=config.name, redirect_uri=redirect_uri)
    url_ready: asyncio.Future[str] = asyncio.get_running_loop().create_future()

    async def on_redirect(url: str) -> None:
        login.state = (parse_qs(urlparse(url).query).get("state") or [None])[0]
        if not url_ready.done():
            url_ready.set_result(url)

    async def wait_for_code() -> tuple[str, str | None]:
        return await login.code

    provider = HiveOAuthProvider(
        store,
        redirect_uri=redirect_uri,
        scope=scope,
        redirect_handler=on_redirect,
        callback_handler=wait_for_code,
        timeout=LOGIN_TIMEOUT_S,
    )
    login.task = asyncio.create_task(_sign_in(config, provider, login, on_signed_in))
    _logins[config.name] = login

    await asyncio.wait({url_ready, login.task}, return_when=asyncio.FIRST_COMPLETED)
    if url_ready.done():
        return url_ready.result()
    if login.status == "signed_in":
        return None
    raise login.error or RuntimeError("Sign-in stopped before it reached the provider")


async def _sign_in(
    config: MCPServerConfig,
    provider: HiveOAuthProvider,
    login: Login,
    on_signed_in: Callable[[], Awaitable[None]] | None,
) -> None:
    """The whole flow as one task: connecting answers 401 with the sign-in,
    then the retried request proves the token. Never raises."""
    try:
        async with asyncio.timeout(LOGIN_TIMEOUT_S):
            async with open_remote_session(config, provider) as session:
                tools = await session.list_tools()
    # BaseException: anyio reports the flow's failure as an ExceptionGroup,
    # and cancel_login cancels this task.
    except BaseException as exc:  # noqa: BLE001
        login.status = "failed"
        login.error = _explain(remote_error(exc), provider, login)
        logger.warning("Sign-in to MCP server '%s' failed: %s", config.name, login.error)
        return
    login.tool_count = len(tools.tools)
    logger.info("Signed in to MCP server '%s' (%d tools)", config.name, login.tool_count)
    if on_signed_in is not None:
        try:
            await on_signed_in()
        except Exception:
            logger.warning("After signing in to '%s', the follow-up failed", config.name, exc_info=True)
    # Last, so whoever polls for "signed_in" also sees what on_signed_in recorded.
    login.status = "signed_in"


def _explain(error: BaseException, provider: HiveOAuthProvider, login: Login) -> BaseException:
    if isinstance(error, asyncio.CancelledError):
        return RuntimeError("Sign-in was cancelled")
    if isinstance(error, TimeoutError):
        return RuntimeError(f"Sign-in wasn't finished within {LOGIN_TIMEOUT_S // 60} minutes")
    metadata = provider.context.oauth_metadata
    if isinstance(error, OAuthRegistrationError) and not (metadata and metadata.registration_endpoint):
        return MCPOAuthClientRequiredError(login.server, login.redirect_uri)
    return error


def finish_login(state: str | None, code: str | None, error: str | None) -> Login | None:
    """Hand the provider's answer to the attempt it belongs to; ``None`` when
    no pending attempt has that ``state`` (expired, used, or forged)."""
    if not state:
        return None
    for login in _logins.values():
        if login.status == "pending" and login.state and secrets.compare_digest(login.state, state):
            if login.code.done():
                return login
            if error or not code:
                login.code.set_exception(OAuthFlowError(f"The provider didn't grant access: {error or 'no code returned'}"))
            else:
                login.code.set_result((code, state))
            return login
    return None


def login_status(server: str) -> dict[str, Any] | None:
    login = _logins.get(server)
    return login.summary() if login else None


def cancel_login(server: str) -> None:
    login = _logins.pop(server, None)
    if login and login.task and not login.task.done():
        login.task.cancel()
