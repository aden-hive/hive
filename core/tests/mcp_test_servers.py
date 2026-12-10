"""A real MCP server over streamable HTTP for tests, optionally behind OAuth.

:func:`serve` runs a FastMCP server (one ``echo`` tool) under uvicorn in a
thread. With ``oauth=FakeOAuth(...)`` the ``/mcp`` endpoint answers 401 until
it gets a bearer token that server issued, and the server also plays the
authorization server: protected-resource and authorization-server metadata,
dynamic client registration (unless ``dcr=False``), ``/authorize`` (which
"approves" at once and redirects back with a code) and ``/token`` (auth-code
with PKCE, and refresh). Counters let tests check what a client did.
"""

from __future__ import annotations

import base64
import contextlib
import hashlib
import secrets
import socket
import threading
import time
from collections.abc import Iterator
from dataclasses import dataclass, field
from urllib.parse import urlencode

import uvicorn
from mcp.server.fastmcp import FastMCP
from starlette.requests import Request
from starlette.responses import JSONResponse, RedirectResponse, Response


@dataclass
class FakeOAuth:
    dcr: bool = True
    token_lifetime: int = 3600
    # A static client the provider "knows" (for dcr=False servers).
    static_client_id: str | None = None
    static_client_secret: str | None = None
    base: str = ""
    clients: dict[str, dict] = field(default_factory=dict)
    codes: dict[str, dict] = field(default_factory=dict)
    access_tokens: dict[str, float] = field(default_factory=dict)  # token -> expires at
    refresh_tokens: set[str] = field(default_factory=set)
    registrations: int = 0
    authorizations: int = 0
    refreshes: int = 0
    token_requests: list[dict] = field(default_factory=list)

    def expire_all_access_tokens(self) -> None:
        for token in self.access_tokens:
            self.access_tokens[token] = 0.0

    def revoke_refresh_tokens(self) -> None:
        self.refresh_tokens.clear()

    def _issue(self) -> dict:
        access, refresh = secrets.token_urlsafe(16), secrets.token_urlsafe(16)
        self.access_tokens[access] = time.time() + self.token_lifetime
        self.refresh_tokens.add(refresh)
        return {"access_token": access, "token_type": "Bearer", "expires_in": self.token_lifetime, "refresh_token": refresh}

    def authorized(self, request: Request) -> bool:
        header = request.headers.get("authorization", "")
        token = header.removeprefix("Bearer ").strip()
        return bool(token) and self.access_tokens.get(token, 0.0) > time.time()

    async def handle(self, request: Request) -> Response | None:
        path = request.url.path
        if path.startswith("/.well-known/oauth-protected-resource"):
            return JSONResponse({"resource": f"{self.base}/mcp", "authorization_servers": [self.base], "scopes_supported": ["echo"]})
        if path == "/.well-known/oauth-authorization-server":
            metadata = {
                "issuer": self.base,
                "authorization_endpoint": f"{self.base}/authorize",
                "token_endpoint": f"{self.base}/oauth/token",  # not "<base>/token": a refresh must find it
                "response_types_supported": ["code"],
                "grant_types_supported": ["authorization_code", "refresh_token"],
                "code_challenge_methods_supported": ["S256"],
                "token_endpoint_auth_methods_supported": ["none", "client_secret_post"],
            }
            if self.dcr:
                metadata["registration_endpoint"] = f"{self.base}/register"
            return JSONResponse(metadata)
        if path == "/register":
            if not self.dcr:
                return Response(status_code=404)
            self.registrations += 1
            body = await request.json()
            client_id = secrets.token_urlsafe(8)
            self.clients[client_id] = {"redirect_uris": body["redirect_uris"], "secret": None}
            return JSONResponse({**body, "client_id": client_id, "token_endpoint_auth_method": "none"}, status_code=201)
        if path == "/authorize":
            params = request.query_params
            client = self._client(params.get("client_id"))
            if client is None or params.get("redirect_uri") not in client["redirect_uris"]:
                return Response("unknown client or redirect_uri", status_code=400)
            self.authorizations += 1
            code = secrets.token_urlsafe(12)
            self.codes[code] = {"challenge": params["code_challenge"], "client_id": params["client_id"], "redirect_uri": params["redirect_uri"]}
            return RedirectResponse(f"{params['redirect_uri']}?{urlencode({'code': code, 'state': params['state']})}", status_code=302)
        if path == "/oauth/token":
            form = dict(await request.form())
            self.token_requests.append(form)
            client = self._client(form.get("client_id"))
            if client is None or (client["secret"] and form.get("client_secret") != client["secret"]):
                return JSONResponse({"error": "invalid_client"}, status_code=401)
            if form.get("grant_type") == "authorization_code":
                grant = self.codes.pop(form.get("code", ""), None)
                digest = base64.urlsafe_b64encode(hashlib.sha256(form.get("code_verifier", "").encode()).digest()).decode().rstrip("=")
                if grant is None or grant["challenge"] != digest or grant["redirect_uri"] != form.get("redirect_uri"):
                    return JSONResponse({"error": "invalid_grant"}, status_code=400)
                return JSONResponse(self._issue())
            if form.get("grant_type") == "refresh_token":
                if form.get("refresh_token") not in self.refresh_tokens:
                    return JSONResponse({"error": "invalid_grant"}, status_code=400)
                self.refreshes += 1
                self.refresh_tokens.discard(form["refresh_token"])  # rotate
                return JSONResponse(self._issue())
            return JSONResponse({"error": "unsupported_grant_type"}, status_code=400)
        if path.startswith("/mcp") and not self.authorized(request):
            return Response(
                status_code=401,
                headers={"WWW-Authenticate": f'Bearer resource_metadata="{self.base}/.well-known/oauth-protected-resource"'},
            )
        return None

    def _client(self, client_id: str | None) -> dict | None:
        if client_id and client_id == self.static_client_id:
            return {"redirect_uris": None, "secret": self.static_client_secret, "any_redirect": True}
        return self.clients.get(client_id or "")


def _static_aware(oauth: FakeOAuth):
    # A static client accepts whatever redirect URI the test registered "at
    # the provider": model that by accepting any.
    original = oauth._client

    def lookup(client_id):
        client = original(client_id)
        if client and client.get("any_redirect"):
            return {**client, "redirect_uris": _AnyList()}
        return client

    oauth._client = lookup  # type: ignore[method-assign]


class _AnyList(list):
    def __contains__(self, _item) -> bool:
        return True


@dataclass
class RunningServer:
    url: str  # the MCP endpoint
    base: str
    oauth: FakeOAuth | None


def _free_port() -> int:
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        return s.getsockname()[1]


@contextlib.contextmanager
def serve(oauth: FakeOAuth | None = None, port: int | None = None) -> Iterator[RunningServer]:
    """Run the server until the ``with`` block ends."""
    mcp = FastMCP("demo")

    @mcp.tool()
    def echo(text: str) -> str:
        """Say it back."""
        return f"echo: {text}"

    inner = mcp.streamable_http_app()
    port = port or _free_port()
    base = f"http://127.0.0.1:{port}"
    if oauth is not None:
        oauth.base = base
        _static_aware(oauth)

    async def app(scope, receive, send):
        if scope["type"] == "http" and oauth is not None:
            response = await oauth.handle(Request(scope, receive))
            if response is not None:
                await response(scope, receive, send)
                return
        await inner(scope, receive, send)

    # A client's open SSE stream would otherwise hold the shutdown for good.
    config = uvicorn.Config(app, host="127.0.0.1", port=port, log_level="critical", lifespan="on", timeout_graceful_shutdown=1)
    server = uvicorn.Server(config)
    thread = threading.Thread(target=server.run, daemon=True)
    thread.start()
    deadline = time.monotonic() + 10
    while not server.started:
        if time.monotonic() > deadline or not thread.is_alive():
            raise RuntimeError("test MCP server did not start")
        time.sleep(0.02)
    try:
        yield RunningServer(url=f"{base}/mcp", base=base, oauth=oauth)
    finally:
        server.should_exit = True
        thread.join(timeout=10)
