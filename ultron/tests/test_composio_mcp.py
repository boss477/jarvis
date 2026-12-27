import pytest

from ultron.services.composio_mcp import ComposioMCP


@pytest.fixture(autouse=True)
def config(monkeypatch):
    monkeypatch.setenv("COMPOSIO_MCP_URL", "https://connect.composio.dev/mcp")
    monkeypatch.setenv("COMPOSIO_MCP_HEADERS", '{}')
    monkeypatch.setenv("COMPOSIO_CONSUMER_API_KEY", "test-consumer-key")


def test_consumer_and_session_headers_are_not_mixed(monkeypatch):
    assert ComposioMCP.configuration()[1] == {"x-consumer-api-key": "test-consumer-key"}
    monkeypatch.setenv("COMPOSIO_MCP_HEADERS", '{"x-api-key":"project-key","custom":"value"}')
    assert ComposioMCP.configuration()[1] == {"x-api-key": "project-key", "custom": "value"}


@pytest.mark.parametrize("url", ["http://connect.composio.dev/mcp", "https://evil.example/mcp",
                                     "https://connect.composio.dev.evil.example/mcp",
                                     "https://user:pass@connect.composio.dev/mcp"])
def test_credentials_cannot_be_sent_to_untrusted_endpoints(monkeypatch, url):
    monkeypatch.setenv("COMPOSIO_MCP_URL", url)
    with pytest.raises(ValueError): ComposioMCP.configuration()


def test_missing_or_invalid_headers_do_not_claim_configured(monkeypatch):
    monkeypatch.delenv("COMPOSIO_CONSUMER_API_KEY")
    assert not ComposioMCP().status()["configured"]
    for headers in ('[]', '{"key":123}', 'bad-json'):
        monkeypatch.setenv("COMPOSIO_MCP_HEADERS", headers)
        with pytest.raises(ValueError): ComposioMCP.configuration()


def test_tool_discovery_cache_and_call_validation(monkeypatch):
    calls = []
    async def request(self, tool=None, arguments=None):
        calls.append((tool, arguments))
        return [{"name": "SEARCH", "description": "Search tools", "inputSchema": {}}] if tool is None else [{"type": "text", "text": "done"}]
    monkeypatch.setattr(ComposioMCP, "_request", request)
    bridge = ComposioMCP()
    assert bridge.list_tools() == bridge.list_tools()
    assert len(calls) == 1
    with pytest.raises(ValueError): bridge.call_tool("UNKNOWN", {})
    with pytest.raises(ValueError): bridge.call_tool("SEARCH", [])
    assert "done" in bridge.call_tool("SEARCH", {"query": "Slack"})
    assert calls[-1] == ("SEARCH", {"query": "Slack"})


def test_voice_composio_execution_is_staged(monkeypatch):
    from ultron.mcp_server import composio as tools, safety
    safety._reset()
    calls = []
    monkeypatch.setattr(tools.composio, "call_tool", lambda name, args: calls.append((name, args)) or "done")
    result = tools.composio_call("SEARCH", {"query": "Slack"})
    assert "CONFIRM_REQUIRED" in result and calls == []
    assert safety.confirm_action(safety._pending.id) == "done"
    assert calls == [("SEARCH", {"query": "Slack"})]
    safety._reset()


def test_bridge_transport_passes_exact_headers_and_refuses_origin_change(monkeypatch):
    import asyncio
    from types import SimpleNamespace
    import fastmcp
    import fastmcp.client.transports
    import httpx

    captured = {}
    class Transport:
        def __init__(self, url, **kwargs): captured.update(url=url, **kwargs)
    class Client:
        def __init__(self, *_args, **_kwargs): pass
        async def __aenter__(self): return self
        async def __aexit__(self, *_args): pass
        async def list_tools(self):
            return [SimpleNamespace(name="SEARCH", description="Search", inputSchema={"type": "object"})]
        async def call_tool(self, name, arguments, raise_on_error):
            captured["call"] = (name, arguments, raise_on_error)
            return SimpleNamespace(is_error=False, content=[SimpleNamespace(
                model_dump=lambda **_kwargs: {"type": "text", "text": "ready"})])
    monkeypatch.setattr(fastmcp, "Client", Client)
    monkeypatch.setattr(fastmcp.client.transports, "StreamableHttpTransport", Transport)
    result = asyncio.run(ComposioMCP()._request())
    assert result[0]["name"] == "SEARCH"
    assert captured["headers"] == {"x-consumer-api-key": "test-consumer-key"}
    assert asyncio.run(ComposioMCP()._request("SEARCH", {"query": "Slack"})) == [
        {"type": "text", "text": "ready"}]
    assert captured["call"] == ("SEARCH", {"query": "Slack"}, False)
    async def check():
        async with captured["httpx_client_factory"](headers=captured["headers"]) as client:
            assert not client.follow_redirects
            hook = client.event_hooks["request"][0]
            await hook(httpx.Request("POST", "https://connect.composio.dev/mcp"))
            with pytest.raises(ValueError, match="another origin"):
                await hook(httpx.Request("POST", "https://evil.example/mcp"))
    asyncio.run(check())


def test_discovery_errors_do_not_expose_session_credentials(monkeypatch):
    async def request(self, *_args, **_kwargs):
        raise RuntimeError("request failed with private-session-token")
    monkeypatch.setattr(ComposioMCP, "_request", request)
    with pytest.raises(RuntimeError) as caught:
        ComposioMCP().list_tools()
    assert "private-session-token" not in str(caught.value)
