"""Ultron tool server: one FastMCP instance, all tools registered flat, HTTP @ /mcp/."""

import os

from fastmcp import FastMCP

from . import antigravity, apps, browser, calendar, chat, codex_cli, files, scheduler, shell, spotify, system, sysinfo, task_tools, uia, windows
from . import input as input_tools
from . import safety
from . import composio
from . import memory_tools

mcp = FastMCP("ultron-tools")

_TOOLS = [
    apps.open_app, apps.open_url, apps.web_search, apps.close_app,
    system.set_volume, system.toggle_mute, system.set_brightness, system.media_control,
    system.lock_screen, system.sleep_pc, system.power_action,
    sysinfo.system_info, sysinfo.get_context,
    windows.get_active_window,
    files.open_path, files.search_files, files.create_folder, files.delete_path, files.move_path,
    shell.run_powershell,
    windows.list_windows, windows.focus_window, windows.minimize_window, windows.maximize_window,
    input_tools.type_text, input_tools.press_hotkey,
    uia.click_element, uia.list_elements,
    browser.browser_open, browser.browser_read, browser.browser_click,
    browser.browser_fill, browser.browser_inspect_a11y, browser.browser_batch_exec, browser.browser_close,
    chat.chatgpt_ask, chat.whatsapp_send, chat.comet_search, chat.research_topic, chat.research_hackathon,
    calendar.calendar_add,
    scheduler.schedule_task, scheduler.list_scheduled_tasks, scheduler.delete_scheduled_task,
    antigravity.antigravity_run,
    codex_cli.codex_run,
    task_tools.check_task, task_tools.pause_task, task_tools.resume_task,
    task_tools.cancel_task, task_tools.approve_task, task_tools.deny_task,
    spotify.spotify_play,
    safety.confirm_action, safety.cancel_action,
    composio.composio_tools, composio.composio_call,
    memory_tools.memory_remember, memory_tools.memory_search, memory_tools.memory_forget,
    memory_tools.screen_memory_search,
]

for _fn in _TOOLS:
    mcp.add_tool(_fn)

EXPECTED_TOOL_NAMES = [fn.__name__ for fn in _TOOLS]

if __name__ == "__main__":
    port = int(os.getenv("ULTRON_MCP_PORT", "8765"))
    mcp.run(transport="http", host="127.0.0.1", port=port, path="/mcp/")
