"""Composio hosted MCP bridge shared by voice and the persistent agent."""
from __future__ import annotations

import asyncio
import json
import os
import threading
import time
from urllib.parse import urlsplit

import httpx


class ComposioMCP:
    def __init__(self):
        self._catalog = []
        self._catalog_at = 0.0
        self._catalog_config = None
        self._lock = threading.Lock()

    @staticmethod
    def configuration():
        url = os.getenv("COMPOSIO_MCP_URL", "https://connect.composio.dev/mcp").strip()
        parsed = urlsplit(url)
        if (parsed.scheme != "https" or parsed.hostname not in {
                "connect.composio.dev", "backend.composio.dev", "app.composio.dev"}
                or parsed.username or parsed.password or parsed.port not in {None, 443}
                or parsed.fragment):
            raise ValueError("COMPOSIO_MCP_URL must be an official Composio HTTPS endpoint")
        try:
            headers = json.loads(os.getenv("COMPOSIO_MCP_HEADERS", "{}"))
        except json.JSONDecodeError as exc:
            raise ValueError("COMPOSIO_MCP_HEADERS must be a JSON object") from exc
        if not isinstance(headers, dict) or not all(
                isinstance(k, str) and isinstance(v, str) for k, v in headers.items()):
            raise ValueError("COMPOSIO_MCP_HEADERS must contain string header values")
        if not headers and os.getenv("COMPOSIO_CONSUMER_API_KEY"):
            headers = {"x-consumer-api-key": os.environ["COMPOSIO_CONSUMER_API_KEY"]}
        if not headers:
            raise ValueError("Composio is not configured; set COMPOSIO_MCP_HEADERS or COMPOSIO_CONSUMER_API_KEY")
        return url, headers

    def status(self):
        try:
            self.configuration()
        except ValueError as exc:
            return {"configured": False, "detail": str(exc)}
        return {"configured": True, "detail": "Configured; connect apps using Composio OAuth links"}

    async def _request(self, tool=None, arguments=None):
        from fastmcp import Client
        from fastmcp.client.transports import StreamableHttpTransport

        url, headers = self.configuration()
        origin = urlsplit(url)

        async def validate_origin(request):
            if (request.url.scheme, request.url.host, request.url.port or 443) != (
                    origin.scheme, origin.hostname, origin.port or 443):
                raise ValueError("Composio MCP attempted a request to another origin")

        def client_factory(**kwargs):
            kwargs["follow_redirects"] = False
            kwargs["timeout"] = httpx.Timeout(45, connect=10)
            kwargs["event_hooks"] = {"request": [validate_origin]}
            return httpx.AsyncClient(**kwargs)

        transport = StreamableHttpTransport(url, headers=headers,
                                            httpx_client_factory=client_factory)
        async with Client(transport, timeout=45) as client:
            if tool is None:
                return [{"name": item.name, "description": item.description or "",
                         "inputSchema": item.inputSchema} for item in await client.list_tools()]
            result = await client.call_tool(tool, arguments or {}, raise_on_error=False)
            if result.is_error:
                raise RuntimeError("Composio reported a tool error; inspect the connection and tool arguments")
            return [item.model_dump(mode="json") for item in result.content]

    def list_tools(self, *, refresh=False):
        url, headers = self.configuration()
        config = (url, tuple(sorted(headers.items())))
        with self._lock:
            if refresh or config != self._catalog_config or time.monotonic() - self._catalog_at > 300:
                try:
                    self._catalog = asyncio.run(self._request())
                except Exception as exc:
                    raise RuntimeError(f"Composio discovery failed ({type(exc).__name__}); check account setup") from None
                self._catalog_config = config
                self._catalog_at = time.monotonic()
            return list(self._catalog)

    def call_tool(self, name, arguments):
        if not isinstance(arguments, dict):
            raise ValueError("Composio arguments must be a JSON object")
        if name not in {item["name"] for item in self.list_tools()}:
            raise ValueError("unknown Composio tool; discover tools first")
        try:
            return json.dumps(asyncio.run(self._request(name, arguments)), ensure_ascii=False)
        except Exception as exc:
            # Transport exceptions may include credential-bearing session URLs.
            raise RuntimeError(f"Composio request failed ({type(exc).__name__}); check account setup") from None


composio = ComposioMCP()
