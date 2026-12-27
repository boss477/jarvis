import pytest
from ultron.mcp_server.__main__ import mcp, EXPECTED_TOOL_NAMES


@pytest.mark.asyncio
async def test_all_expected_tools_registered():
    tools = await mcp.list_tools()
    names = {t.name for t in tools}
    assert names == set(EXPECTED_TOOL_NAMES)
    assert len(EXPECTED_TOOL_NAMES) == 61
    assert {"memory_remember", "memory_search", "memory_forget", "screen_memory_search"} <= names
    assert {"composio_tools", "composio_call"} <= names
    assert "spotify_play" in EXPECTED_TOOL_NAMES
    assert {"chatgpt_ask", "whatsapp_send", "comet_search", "research_topic"} <= set(EXPECTED_TOOL_NAMES)
    assert "calendar_add" in EXPECTED_TOOL_NAMES
    assert {"get_active_window", "get_context"} <= set(EXPECTED_TOOL_NAMES)
    assert {"list_windows", "focus_window", "minimize_window", "maximize_window"} <= set(EXPECTED_TOOL_NAMES)
    assert "system_info" in EXPECTED_TOOL_NAMES
    assert {"click_element", "list_elements"} <= set(EXPECTED_TOOL_NAMES)
    assert {"browser_open", "browser_read", "browser_click", "browser_fill", "browser_close"} <= set(EXPECTED_TOOL_NAMES)
    assert {"schedule_task", "list_scheduled_tasks", "delete_scheduled_task"} <= set(EXPECTED_TOOL_NAMES)
    assert "antigravity_run" in EXPECTED_TOOL_NAMES
    assert "codex_run" in EXPECTED_TOOL_NAMES
    assert {"check_task", "pause_task", "resume_task", "cancel_task", "approve_task", "deny_task"} <= set(EXPECTED_TOOL_NAMES)
