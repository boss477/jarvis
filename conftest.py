import sys
from pathlib import Path

ROOT = Path(__file__).parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

# These suites drive Win32 APIs (ctypes.windll, pywinauto/UIA, pynput, tkinter
# overlays) or boot the full Windows tool server, so they only run on Windows.
WINDOWS_ONLY_TESTS = [
    "friday/mcp_server/tests/test_input.py",
    "friday/mcp_server/tests/test_integration.py",
    "friday/mcp_server/tests/test_registration.py",
    "friday/mcp_server/tests/test_sysinfo.py",
    "friday/mcp_server/tests/test_system.py",
    "friday/mcp_server/tests/test_uia.py",
    "friday/mcp_server/tests/test_windows.py",
    "friday/tests/test_compose_window.py",
    "friday/tests/test_ptt_guard.py",
    "friday/tests/test_vision.py",
]
collect_ignore = [] if sys.platform == "win32" else WINDOWS_ONLY_TESTS
