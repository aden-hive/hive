"""Signing in to OAuth MCP servers, against a real server playing OAuth too."""

from __future__ import annotations

import asyncio
import os
import stat
import time
from urllib.parse import parse_qs, urlparse

import httpx
import pytest
from aiohttp.test_utils import TestClient, TestServer
from mcp.shared.auth import OAuthToken

from framework.loader import mcp_cli
from framework.loader.mcp_cli import mcp2cli_invocation
from framework.loader.mcp_client import MCPClient, MCPServerConfig
from framework.loader.mcp_errors import MCPOAuthClientRequiredError, MCPSignInRequiredError
from framework.loader.mcp_oauth import OAuthStore, auth_for, uses_oauth
from framework.loader.mcp_oauth_login import finish_login, start_login

from .mcp_test_servers import FakeOAuth, serve

# The test plays the browser, so nothing ever fetches this.
REDIRECT = "http://127.0.0.1:9/api/mcp/oauth/callback"


def _config(url: str, **kwargs) -> MCPServerConfig:
    return MCPServerConfig(name="demo", transport="http", url=url, **kwargs)


async def _approve_in_browser(authorization_url: str) -> tuple[str, str]:
    """What the user's browser does: open the URL; the provider redirects back."""
    async with httpx.AsyncClient() as browser:
        response = await browser.get(authorization_url)
    assert response.status_code == 302, response.text
    query = parse_qs(urlparse(response.headers["location"]).query)
    return query["state"][0], query["code"][0]


async def _sign_in(config: MCPServerConfig, **kwargs):
    url = await start_login(config, REDIRECT, **kwargs)
    login = finish_login(*await _approve_in_browser(url), None)
    await asyncio.wait_for(login.task, 10)
    return login


def _echo(config: MCPServerConfig) -> str:
    client = MCPClient(config)
    try:
        client.connect()
        return client.call_tool("echo", {"text": "hi"})
    finally:
        client.disconnect()


def _assert_owner_only(path) -> None:
    # Windows has no POSIX mode bits (it reports 0o666); there the file is
    # guarded by the ACLs of the user's own profile, where HIVE_HOME lives.
    if os.name != "nt":
        assert stat.S_IMODE(os.stat(path).st_mode) == 0o600


def _expire_stored_token(config: MCPServerConfig) -> None:
    OAuthStore(config.name, config.url)._update(expires_at=time.time() - 1)  # noqa: SLF001


def test_the_store_is_owner_only_and_bound_to_the_servers_url(tmp_path):
    path = tmp_path / "demo.json"
    asyncio.run(OAuthStore("demo", "https://a.example/mcp", path=path).set_tokens(OAuthToken(access_token="t", expires_in=3600)))

    _assert_owner_only(path)
    assert OAuthStore("demo", "https://a.example/mcp", path=path).load_tokens().access_token == "t"
    # Same name, another server: its tokens must not travel there.
    assert OAuthStore("demo", "https://b.example/mcp", path=path).load_tokens() is None


def test_a_static_authorization_header_means_no_oauth():
    assert uses_oauth(_config("https://a.example/mcp"))
    assert not uses_oauth(_config("https://a.example/mcp", headers={"Authorization": "Bearer key"}))
    assert auth_for(_config("https://a.example/mcp", headers={"authorization": "Bearer key"})) is None


def test_connecting_without_a_token_asks_to_sign_in_and_registers_nothing():
    with serve(FakeOAuth()) as server:
        started = time.monotonic()
        with pytest.raises(MCPSignInRequiredError):
            MCPClient(_config(server.url)).connect()
        assert time.monotonic() - started < 5
        # A background connect must not register clients nobody will use.
        assert (server.oauth.registrations, server.oauth.authorizations) == (0, 0)


@pytest.mark.asyncio
async def test_signing_in_stores_tokens_that_later_connects_use():
    with serve(FakeOAuth()) as server:
        config = _config(server.url)
        login = await _sign_in(config)

        assert (login.status, login.tool_count) == ("signed_in", 1)
        assert (server.oauth.registrations, server.oauth.authorizations) == (1, 1)
        store = OAuthStore(config.name, config.url)
        _assert_owner_only(store.path)
        assert await asyncio.to_thread(_echo, config) == "echo: hi"


@pytest.mark.asyncio
async def test_an_expired_token_is_refreshed_at_the_discovered_token_endpoint():
    with serve(FakeOAuth()) as server:
        config = _config(server.url)
        await _sign_in(config)
        server.oauth.expire_all_access_tokens()
        _expire_stored_token(config)

        # A new client, as after a restart: the token endpoint (/oauth/token,
        # not <server>/token) and the expiry must come back from the store.
        assert await asyncio.to_thread(_echo, config) == "echo: hi"
        assert server.oauth.refreshes == 1
        assert server.oauth.authorizations == 1


@pytest.mark.asyncio
async def test_a_token_the_server_refuses_early_gets_one_refresh():
    with serve(FakeOAuth()) as server:
        config = _config(server.url)
        await _sign_in(config)
        server.oauth.expire_all_access_tokens()  # the store still thinks it's good

        assert await asyncio.to_thread(_echo, config) == "echo: hi"
        assert server.oauth.refreshes == 1


@pytest.mark.asyncio
async def test_a_revoked_refresh_token_means_signing_in_again():
    with serve(FakeOAuth()) as server:
        config = _config(server.url)
        await _sign_in(config)
        server.oauth.revoke_refresh_tokens()
        server.oauth.expire_all_access_tokens()
        _expire_stored_token(config)

        with pytest.raises(MCPSignInRequiredError):
            await asyncio.to_thread(_echo, config)


@pytest.mark.asyncio
async def test_a_server_that_cant_register_hive_needs_the_users_own_app():
    oauth = FakeOAuth(dcr=False, static_client_id="hive-app", static_client_secret="s3cret")
    with serve(oauth) as server:
        config = _config(server.url)
        with pytest.raises(MCPOAuthClientRequiredError) as refused:
            await start_login(config, REDIRECT)
        assert refused.value.redirect_uri == REDIRECT

        login = await _sign_in(config, client_id="hive-app", client_secret="s3cret")
        assert login.status == "signed_in"
        assert oauth.token_requests[-1]["client_secret"] == "s3cret"
        assert await asyncio.to_thread(_echo, config) == "echo: hi"


def test_mcp2cli_gets_the_token_without_it_changing_the_cache_key():
    config = _config("https://a.example/mcp")
    argv, env, _ = mcp2cli_invocation(config, bearer_token="abc")
    other_argv, _, _ = mcp2cli_invocation(config, bearer_token="xyz")

    assert "Authorization:env:HIVE_MCP_OAUTH_TOKEN" in argv
    assert env["HIVE_MCP_OAUTH_TOKEN"] == "Bearer abc"
    assert "abc" not in " ".join(argv)  # secrets travel in the environment only
    key = argv[argv.index("--cache-key") + 1]
    assert other_argv[other_argv.index("--cache-key") + 1] == key


def test_hive_mcp_run_reaches_a_server_signed_in_from_the_ui(capfd):
    with serve(FakeOAuth()) as server:
        config = _config(server.url)
        asyncio.run(_sign_in(config))
        _expire_stored_token(config)
        server.oauth.expire_all_access_tokens()

        assert mcp_cli.run(config, ["echo", "--text", "from the terminal"]) == 0
        assert "echo: from the terminal" in capfd.readouterr().out
        assert server.oauth.refreshes == 1


@pytest.mark.asyncio
async def test_the_routes_sign_in_through_the_browser(monkeypatch):
    from framework.server import app as app_module
    from framework.server.app import create_app

    # As in the desktop app: every route but the callback wants its token.
    monkeypatch.setattr(app_module, "_EXPECTED_DESKTOP_TOKEN", "desk")
    token = {"X-Hive-Token": "desk"}
    with serve(FakeOAuth()) as server:
        async with TestClient(TestServer(create_app())) as client:
            body = {"name": "demo", "transport": "http", "url": server.url}
            assert (await client.post("/api/mcp/servers", json=body, headers=token)).status == 201
            health = await (await client.post("/api/mcp/servers/demo/health", headers=token)).json()
            assert health["error_code"] == "MCP_SIGN_IN_REQUIRED"
            assert await _oauth_state(client, token) == "sign_in_required"

            started = await (await client.post("/api/mcp/servers/demo/oauth/start", json={}, headers=token)).json()
            assert started["redirect_uri"] == str(client.make_url("/api/mcp/oauth/callback"))
            state, code = await _approve_in_browser(started["authorization_url"])
            # The browser lands on the callback without the desktop token.
            page = await client.get("/api/mcp/oauth/callback", params={"state": state, "code": code})
            assert page.status == 200, await page.text()
            assert "Signed in to demo" in await page.text()

            status = await (await client.get("/api/mcp/servers/demo/oauth", headers=token)).json()
            assert status["status"] == "signed_in"
            listed = await (await client.get("/api/mcp/servers", headers=token)).json()
            row = next(s for s in listed["servers"] if s["name"] == "demo")
            assert (row["oauth"], row["last_health_status"], row["tool_count"]) == ("signed_in", "healthy", 1)

            replayed = await client.get("/api/mcp/oauth/callback", params={"state": state, "code": code})
            assert replayed.status == 400  # a used link doesn't sign in again

            assert (await client.delete("/api/mcp/servers/demo/oauth", headers=token)).status == 200
            status = await (await client.get("/api/mcp/servers/demo/oauth", headers=token)).json()
            assert status["status"] == "signed_out"


async def _oauth_state(client: TestClient, headers: dict) -> str | None:
    listed = await (await client.get("/api/mcp/servers", headers=headers)).json()
    return next(s for s in listed["servers"] if s["name"] == "demo")["oauth"]
