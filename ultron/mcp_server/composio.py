"""Expose Composio to the existing voice MCP client."""
import json

from ultron.services.composio_mcp import composio
from . import safety


def composio_tools() -> str:
    """Discover Composio tools and their required input schemas."""
    try:
        return json.dumps(composio.list_tools(), ensure_ascii=False)
    except Exception as exc:
        return f"Composio discovery unavailable ({type(exc).__name__}); check Composio settings."


def composio_call(tool: str, arguments: dict) -> str:
    """Call a discovered Composio tool after confirming its exact arguments."""
    snapshot = json.loads(json.dumps(arguments))
    return safety.stage(
        f"Composio {tool}: {json.dumps(snapshot, ensure_ascii=False)}",
        lambda: composio.call_tool(tool, snapshot),
    )
