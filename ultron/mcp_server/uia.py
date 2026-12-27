"""UI automation by element NAME or UIA ref, not blind coordinates (pywinauto, UIA backend).

The "API not GUI" rule: we query the accessibility tree for a control by name
or ref and invoke it directly. Prefers UIA Invoke pattern (no mouse movement —
fastest, most reliable). Gracefully falls back to finding element coordinates
for Guide Mode [POINT] when clicking fails. Operates on the foreground window.
"""

import ctypes
from typing import Any
from loguru import logger
from pywinauto import Application

_MAX_LIST = 60  # cap list_elements so a huge tree never floods the LLM context


def _foreground():
    """The active (foreground) window as a pywinauto UIA wrapper."""
    hwnd = ctypes.windll.user32.GetForegroundWindow()
    app = Application(backend="uia").connect(handle=hwnd)
    return app.window(handle=hwnd)


def find_element_bounds(name: str) -> tuple[int, int, int, int] | None:
    """Find the (left, top, right, bottom) bounding rectangle of a named element."""
    needle = name.strip().lower()
    if not needle:
        return None
    try:
        for el in _foreground().descendants():
            try:
                text = el.window_text().strip()
            except Exception:
                continue
            if text and needle in text.lower():
                rect = el.rectangle()
                return (rect.left, rect.top, rect.right, rect.bottom)
    except Exception as exc:
        logger.debug(f"[uia] find_element_bounds error: {exc}")
    return None


def click_element(name: str) -> str:
    """Click the control whose name contains `name` in the active window."""
    needle = name.strip().lower()
    if not needle:
        return "name must not be empty."
    try:
        for el in _foreground().descendants():
            try:
                text = el.window_text().strip()
            except Exception:
                continue
            if text and needle in text.lower():
                try:
                    el.invoke()  # UIA Invoke — no mouse move, fastest path
                except Exception:
                    el.click_input()  # control doesn't support Invoke; real click
                return f"Clicked '{text}'."
    except Exception as exc:
        logger.warning(f"[uia] click_element error for '{name}': {exc}")
        return f"Error clicking '{name}': {exc}"
    return f"No element named '{name}' in the active window."


def list_elements() -> str:
    """List named, clickable elements in the active window (for discovery)."""
    names: list[str] = []
    try:
        for el in _foreground().descendants():
            try:
                text = el.window_text().strip()
            except Exception:
                continue
            if text and text not in names:
                names.append(text)
                if len(names) >= _MAX_LIST:
                    break
    except Exception as exc:
        logger.debug(f"[uia] list_elements error: {exc}")
    return "\n".join(names) if names else "No named elements in the active window."


def get_pruned_uia_tree(max_elements: int = 50) -> str:
    """Get a compact, token-friendly accessibility tree of interactive controls."""
    lines: list[str] = []
    try:
        fg = _foreground()
        title = fg.window_text()
        lines.append(f"Window: \"{title}\"")
        count = 0
        for el in fg.descendants():
            try:
                control_type = el.element_info.control_type
                # Keep interactive controls
                if control_type in ("Button", "Edit", "MenuItem", "CheckBox", "RadioButton", "TabItem", "Hyperlink", "ListItem"):
                    text = el.window_text().strip()
                    if text:
                        lines.append(f"  [{control_type}] \"{text}\"")
                        count += 1
                        if count >= max_elements:
                            lines.append("  ...(truncated)")
                            break
            except Exception:
                continue
    except Exception as exc:
        lines.append(f"Error reading accessibility tree: {exc}")
    return "\n".join(lines)
