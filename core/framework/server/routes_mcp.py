"""MCP server registration routes.

Thin HTTP wrapper around ``MCPRegistry`` so the frontend can add, remove,
enable, and health-check user-registered MCP servers. The CLI path
(``hive mcp add`` / ``hive mcp remove`` / etc.) is unchanged.

- GET    /api/mcp/servers                  -- list installed servers
- POST   /api/mcp/servers                  -- register a local server
- DELETE /api/mcp/servers/{name}           -- remove a local server
- POST   /api/mcp/servers/{name}/enable    -- enable a server
- POST   /api/mcp/servers/{name}/disable   -- disable a server
- POST   /api/mcp/servers/{name}/health    -- probe server health
- POST   /api/mcp/servers/{name}/mode      -- reach it as tools or from the terminal
- POST   /api/mcp/servers/{name}/oauth/start -- begin signing in (OAuth servers)
- GET    /api/mcp/servers/{name}/oauth     -- how that sign-in is going
- DELETE /api/mcp/servers/{name}/oauth     -- sign out
- GET    /api/mcp/oauth/callback           -- where the provider sends the browser back

New servers take effect on the *next* queen session start. Existing live
queen sessions keep the tool list they booted with to avoid mid-turn
cache invalidation. The ``add`` response hints at this explicitly.
"""

from __future__ import annotations

import asyncio
import html
import logging
from typing import Any

from aiohttp import web

from framework.loader import mcp_oauth, mcp_oauth_login
from framework.loader.mcp_errors import MCPError, MCPErrorCode, MCPOAuthClientRequiredError
from framework.loader.mcp_registry import MCPRegistry
from framework.server.app import get_request_executor

OAUTH_CALLBACK_PATH = "/api/mcp/oauth/callback"

logger = logging.getLogger(__name__)


_VALID_TRANSPORTS = {"stdio", "http", "sse", "unix"}
_VALID_MODES = {"tools", "cli"}


def _registry() -> MCPRegistry:
    # MCPRegistry is a thin wrapper around ~/.hive/mcp_registry/installed.json
    # so instantiation is cheap — no need to cache on app["..."].
    reg = MCPRegistry()
    reg.initialize()
    return reg


def _package_builtin_servers() -> list[dict[str, Any]]:
    """Return Hive's built-in tool groups as non-removable server rows.

    Hive's own tools (terminal, files, charts, memory, core) run in-process
    as harness groups (``framework.tools.harness_tools``), not as MCP
    servers, so ``MCPRegistry.list_installed`` never shows them. Surface
    them here so the Tool Library reflects everything the queen loads.

    Entries carry ``source: "built-in"`` and ``transport: "harness"`` and
    are NOT removable / toggleable.
    """
    from framework.tools.harness_tools import HARNESS_GROUPS

    return [
        {
            "name": name,
            "source": "built-in",
            "transport": "harness",
            "description": description,
            "enabled": True,
            "last_health_status": None,
            "last_error": None,
            "last_health_check_at": None,
            "tool_count": None,
            "removable": False,
        }
        for name, description in HARNESS_GROUPS.items()
    ]


def _oauth_state(reg: MCPRegistry, entry: dict[str, Any]) -> str | None:
    """``"sign_in_required"``, ``"signed_in"``, or ``None`` (not an OAuth server, or not known yet)."""
    if entry.get("transport") not in ("http", "sse"):
        return None
    if entry.get("last_error_code") == MCPErrorCode.MCP_SIGN_IN_REQUIRED.value:
        return "sign_in_required"
    config = reg.server_config(entry["name"])
    return "signed_in" if config is not None and mcp_oauth.signed_in(config) else None


def _server_to_summary(entry: dict[str, Any], reg: MCPRegistry | None = None) -> dict[str, Any]:
    """Shape an installed.json entry for API responses.

    Strips the full manifest body (which can be large) but keeps the tool
    list if the manifest already embeds one (happens for registry-installed
    servers). Users with ``source: "local"`` only get a tool list after
    running a health check.
    """
    manifest = entry.get("manifest") or {}
    tools = manifest.get("tools") if isinstance(manifest, dict) else None
    if not isinstance(tools, list):
        tools = None
    return {
        "name": entry.get("name"),
        "source": entry.get("source"),
        "transport": entry.get("transport"),
        "mode": entry.get("mode", "tools"),
        "description": (manifest.get("description") if isinstance(manifest, dict) else None) or "",
        "enabled": entry.get("enabled", True),
        "last_health_status": entry.get("last_health_status"),
        "last_error": entry.get("last_error"),
        "last_health_check_at": entry.get("last_health_check_at"),
        "tool_count": (len(tools) if tools is not None else entry.get("last_tool_count")),
        "oauth": _oauth_state(reg, entry) if reg is not None else None,
    }


def _mcp_error_body(exc: MCPError) -> dict[str, Any]:
    return {"error": exc.what, "code": exc.code.value, "what": exc.what, "why": exc.why, "fix": exc.fix}


def _mcp_error_response(exc: MCPError, *, default_status: int = 400) -> web.Response:
    return web.json_response(_mcp_error_body(exc), status=default_status)


async def handle_list_servers(request: web.Request) -> web.Response:
    """GET /api/mcp/servers — list every server the queen actually uses.

    Merges two sources:

    - ``MCPRegistry.list_installed()`` — servers registered via
      ``hive mcp add`` / the ``/api/mcp/servers`` POST route, stored in
      ``~/.hive/mcp_registry/installed.json``. These carry
      ``source: "local"`` (user-added) or ``source: "registry"``
      (installed from the remote registry).
    - Hive's built-in tool groups (terminal, files, charts, memory, core).
      They run in-process as harness tools and never touch ``MCPRegistry``;
      we surface them here so the UI reflects everything the queen loads.
      They are not removable from the UI.

    If a name collides between the two sources, the registry row is shown,
    though at load time the built-in harness group of that name wins.
    """
    reg = _registry()
    registry_entries = [_server_to_summary(e, reg) for e in reg.list_installed()]
    seen_names = {e.get("name") for e in registry_entries}

    package_entries = [e for e in _package_builtin_servers() if e.get("name") not in seen_names]

    servers = [*package_entries, *registry_entries]
    return web.json_response({"servers": servers})


async def handle_add_server(request: web.Request) -> web.Response:
    """POST /api/mcp/servers — register a local MCP server.

    Body mirrors ``MCPRegistry.add_local`` args:

    ::

        {
          "name": "my-tool",
          "transport": "stdio" | "http" | "sse" | "unix",
          "command": "...", "args": [...], "env": {...}, "cwd": "...",
          "url": "...", "headers": {...},
          "socket_path": "...",
          "description": "...",
          "mode": "tools" | "cli"
        }

    ``mode`` defaults to ``"tools"``; ``"cli"`` keeps the server's tools out
    of agents' tool lists and has them run it with ``hive mcp run``.
    """
    try:
        body = await request.json()
    except Exception:
        return web.json_response({"error": "Invalid JSON body"}, status=400)
    if not isinstance(body, dict):
        return web.json_response({"error": "Body must be a JSON object"}, status=400)

    name = body.get("name")
    transport = body.get("transport")
    if not isinstance(name, str) or not name.strip():
        return web.json_response({"error": "'name' is required"}, status=400)
    if transport not in _VALID_TRANSPORTS:
        return web.json_response(
            {"error": f"'transport' must be one of {sorted(_VALID_TRANSPORTS)}"},
            status=400,
        )
    mode = body.get("mode", "tools")
    if mode not in _VALID_MODES:
        return web.json_response({"error": f"'mode' must be one of {sorted(_VALID_MODES)}"}, status=400)

    reg = _registry()
    try:
        entry = reg.add_local(
            name=name.strip(),
            transport=transport,
            command=body.get("command"),
            args=body.get("args"),
            env=body.get("env"),
            cwd=body.get("cwd"),
            url=body.get("url"),
            headers=body.get("headers"),
            socket_path=body.get("socket_path"),
            description=body.get("description", ""),
            mode=mode,
        )
    except MCPError as exc:
        status = 409 if "already exists" in exc.what else 400
        return _mcp_error_response(exc, default_status=status)
    except Exception as exc:
        logger.exception("MCP add_local failed for %r", name)
        return web.json_response({"error": str(exc)}, status=500)

    summary = _server_to_summary({"name": name, **entry})
    return web.json_response(
        {
            "server": summary,
            "hint": "Start a new queen session to use this server's tools.",
        },
        status=201,
    )


async def handle_remove_server(request: web.Request) -> web.Response:
    """DELETE /api/mcp/servers/{name} — remove a local server."""
    name = request.match_info["name"]
    reg = _registry()

    existing = reg.get_server(name)
    if existing is None:
        return web.json_response({"error": f"Server '{name}' not installed"}, status=404)
    if existing.get("source") != "local":
        return web.json_response(
            {
                "error": f"Server '{name}' is a built-in; it cannot be removed from the UI.",
            },
            status=400,
        )

    mcp_oauth_login.cancel_login(name)
    try:
        reg.remove(name)
    except MCPError as exc:
        return _mcp_error_response(exc, default_status=404)
    return web.json_response({"removed": name})


async def handle_set_enabled(request: web.Request, *, enabled: bool) -> web.Response:
    name = request.match_info["name"]
    reg = _registry()
    try:
        if enabled:
            reg.enable(name)
        else:
            reg.disable(name)
    except MCPError as exc:
        return _mcp_error_response(exc, default_status=404)
    return web.json_response({"name": name, "enabled": enabled})


async def handle_enable(request: web.Request) -> web.Response:
    """POST /api/mcp/servers/{name}/enable."""
    return await handle_set_enabled(request, enabled=True)


async def handle_disable(request: web.Request) -> web.Response:
    """POST /api/mcp/servers/{name}/disable."""
    return await handle_set_enabled(request, enabled=False)


async def handle_set_mode(request: web.Request) -> web.Response:
    """POST /api/mcp/servers/{name}/mode — ``{"mode": "tools" | "cli"}``.

    Takes effect on the next queen session, like adding a server.
    """
    name = request.match_info["name"]
    try:
        body = await request.json()
    except Exception:
        return web.json_response({"error": "Invalid JSON body"}, status=400)
    mode = body.get("mode") if isinstance(body, dict) else None
    if mode not in _VALID_MODES:
        return web.json_response({"error": f"'mode' must be one of {sorted(_VALID_MODES)}"}, status=400)
    try:
        _registry().set_mode(name, mode)
    except MCPError as exc:
        return _mcp_error_response(exc, default_status=404)
    return web.json_response({"name": name, "mode": mode, "hint": "Start a new queen session to apply it."})


async def handle_health(request: web.Request) -> web.Response:
    """POST /api/mcp/servers/{name}/health — probe one server."""
    name = request.match_info["name"]
    reg = _registry()
    try:
        # MCPRegistry.health_check blocks on subprocess IO — run it off
        # the event loop so the HTTP worker stays responsive. Use the
        # request executor so a stuck queen tool call can't stall it.
        import asyncio

        loop = asyncio.get_running_loop()
        result = await loop.run_in_executor(get_request_executor(), reg.health_check, name)
    except MCPError as exc:
        return _mcp_error_response(exc, default_status=404)
    except Exception as exc:
        logger.exception("MCP health_check failed for %r", name)
        return web.json_response({"error": str(exc)}, status=500)
    return web.json_response(result)


# ── OAuth sign-in ───────────────────────────────────────────────────


def _redirect_uri(request: web.Request) -> str:
    # Where this browser reached Hive, so the provider sends it back there.
    return f"{request.scheme}://{request.host}{OAUTH_CALLBACK_PATH}"


def _after_sign_in(name: str):
    async def refresh_health() -> None:
        # Records the tool count and clears "sign in required" on the row.
        loop = asyncio.get_running_loop()
        await loop.run_in_executor(get_request_executor(), _registry().health_check, name)

    return refresh_health


async def handle_oauth_start(request: web.Request) -> web.Response:
    """POST /api/mcp/servers/{name}/oauth/start — ``{client_id?, client_secret?, scope?}``.

    Returns ``{authorization_url, redirect_uri, status}``. The UI opens the
    URL and the provider sends the browser back to the redirect URI.
    ``authorization_url`` is null when the server let Hive in without one.
    A server that can't register Hive answers ``MCP_OAUTH_CLIENT_REQUIRED``
    with the ``redirect_uri`` to add to the user's own OAuth app.
    """
    name = request.match_info["name"]
    config = _registry().server_config(name)
    if config is None:
        return web.json_response({"error": f"Server '{name}' not installed"}, status=404)
    if not mcp_oauth.uses_oauth(config):
        return web.json_response(
            {"error": f"Server '{name}' doesn't sign in with OAuth: only http and sse servers without an Authorization header do."},
            status=400,
        )
    body: Any = {}
    if request.can_read_body:
        try:
            body = await request.json()
        except Exception:
            return web.json_response({"error": "Invalid JSON body"}, status=400)
    if not isinstance(body, dict):
        return web.json_response({"error": "Body must be a JSON object"}, status=400)

    def text_field(key: str) -> str | None:
        value = body.get(key)
        return value.strip() if isinstance(value, str) and value.strip() else None

    redirect_uri = _redirect_uri(request)
    try:
        url = await mcp_oauth_login.start_login(
            config,
            redirect_uri,
            client_id=text_field("client_id"),
            client_secret=text_field("client_secret"),
            scope=text_field("scope"),
            on_signed_in=_after_sign_in(name),
        )
    except MCPOAuthClientRequiredError as exc:
        return web.json_response({**_mcp_error_body(exc), "redirect_uri": redirect_uri}, status=400)
    except MCPError as exc:
        return _mcp_error_response(exc, default_status=400)
    except Exception as exc:
        logger.warning("Sign-in to MCP server %r could not start", name, exc_info=True)
        return web.json_response({"error": f"Sign-in could not start: {exc}", "redirect_uri": redirect_uri}, status=502)
    return web.json_response({"authorization_url": url, "redirect_uri": redirect_uri, "status": "pending" if url else "signed_in"})


async def handle_oauth_status(request: web.Request) -> web.Response:
    """GET /api/mcp/servers/{name}/oauth — ``{status, error, tool_count}``;
    status is pending, signed_in, failed or signed_out."""
    name = request.match_info["name"]
    status = mcp_oauth_login.login_status(name)
    if status is None:
        config = _registry().server_config(name)
        if config is None:
            return web.json_response({"error": f"Server '{name}' not installed"}, status=404)
        status = {"status": "signed_in" if mcp_oauth.signed_in(config) else "signed_out", "error": None, "tool_count": None}
    return web.json_response(status)


async def handle_oauth_sign_out(request: web.Request) -> web.Response:
    """DELETE /api/mcp/servers/{name}/oauth — forget the tokens (the client
    registration stays, for the next sign-in). Live sessions keep the
    connection they have until it reconnects."""
    name = request.match_info["name"]
    config = _registry().server_config(name)
    if config is None:
        return web.json_response({"error": f"Server '{name}' not installed"}, status=404)
    mcp_oauth_login.cancel_login(name)
    mcp_oauth.OAuthStore(name, config.url).clear_tokens()
    return web.json_response({"name": name, "signed_in": False})


def _page(title: str, detail: str, *, status: int = 200) -> web.Response:
    t, d = html.escape(title), html.escape(detail)
    body = (
        f'<!doctype html><html><head><meta charset="utf-8"><title>{t}</title>'
        "<style>body{font:15px system-ui,sans-serif;margin:15vh auto;max-width:30em;padding:0 1em}"
        f"h1{{font-size:1.25em}}</style></head><body><h1>{t}</h1><p>{d}</p></body></html>"
    )
    return web.Response(text=body, content_type="text/html", status=status)


async def handle_oauth_callback(request: web.Request) -> web.Response:
    """GET /api/mcp/oauth/callback — the provider's redirect, in the user's browser.

    Exempt from the desktop token check (a browser redirect can't carry
    it); only a pending sign-in's unguessable ``state`` gets anywhere.
    """
    query = request.query
    login = mcp_oauth_login.finish_login(query.get("state"), query.get("code"), query.get("error_description") or query.get("error"))
    if login is None:
        return _page(
            "This sign-in link has expired",
            "Start again from Hive: Sign in on the server under MCP Servers (Configuration → Skills → MCP Tools).",
            status=400,
        )
    try:
        # The flow trades the code for tokens and lists the tools; usually a second or two.
        await asyncio.wait_for(asyncio.shield(login.task), timeout=60)
    except TimeoutError:
        return _page(f"Still signing in to {login.server}…", "Go back to Hive; it will show when it's done.")
    if login.status == "signed_in":
        return _page(f"Signed in to {login.server}", "You can close this tab and go back to Hive.")
    return _page(f"Couldn't sign in to {login.server}", login.summary()["error"] or "Unknown error", status=400)


def register_routes(app: web.Application) -> None:
    """Register MCP server CRUD routes."""
    app.router.add_get("/api/mcp/servers", handle_list_servers)
    app.router.add_post("/api/mcp/servers", handle_add_server)
    app.router.add_delete("/api/mcp/servers/{name}", handle_remove_server)
    app.router.add_post("/api/mcp/servers/{name}/enable", handle_enable)
    app.router.add_post("/api/mcp/servers/{name}/disable", handle_disable)
    app.router.add_post("/api/mcp/servers/{name}/health", handle_health)
    app.router.add_post("/api/mcp/servers/{name}/mode", handle_set_mode)
    app.router.add_post("/api/mcp/servers/{name}/oauth/start", handle_oauth_start)
    app.router.add_get("/api/mcp/servers/{name}/oauth", handle_oauth_status)
    app.router.add_delete("/api/mcp/servers/{name}/oauth", handle_oauth_sign_out)
    app.router.add_get(OAUTH_CALLBACK_PATH, handle_oauth_callback)
