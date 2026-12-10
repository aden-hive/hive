"""MCPClient over the "http" transport: MCP streamable HTTP, against a real server."""

from __future__ import annotations

import time

import pytest

from framework.loader.mcp_client import MCPClient, MCPServerConfig

from .mcp_test_servers import serve


def _client(url: str, **kwargs) -> MCPClient:
    return MCPClient(MCPServerConfig(name="demo", transport="http", url=url, **kwargs))


def test_lists_and_calls_tools_over_streamable_http():
    with serve() as server:
        client = _client(server.url)
        try:
            client.connect()
            assert [tool.name for tool in client.list_tools()] == ["echo"]
            assert client.call_tool("echo", {"text": "hi"}) == "echo: hi"
            assert client.probe_liveness() is True
        finally:
            client.disconnect()


def test_a_wrong_url_fails_fast_with_the_servers_answer():
    with serve() as server:
        client = _client(server.base + "/nope")
        started = time.monotonic()
        with pytest.raises(RuntimeError, match="404"):
            client.connect()
    # The transport's failure is reported as it happens, not as the 10s
    # "timed out waiting to initialize" it used to turn into.
    assert time.monotonic() - started < 5


def test_a_call_after_the_server_restarts_reconnects_and_succeeds():
    with serve() as server:
        port = int(server.base.rsplit(":", 1)[1])
        client = _client(server.url)
        client.connect()
    try:
        # Same address, new process: the old session id is unknown to it.
        with serve(port=port):
            assert client.call_tool("echo", {"text": "again"}) == "echo: again"
    finally:
        client.disconnect()
