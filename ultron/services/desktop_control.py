"""Serialized Windows desktop actions; task policies own approval."""
from __future__ import annotations

import base64
import io
import os
import re
import threading


class DesktopControl:
    ACTIONS = {"open", "focus", "minimize", "maximize", "click", "move", "scroll",
               "type", "hotkey", "lock"}

    def __init__(self):
        self.enabled = os.getenv("AGENT_DESKTOP_ENABLED", "1") != "0"
        self._lock = threading.RLock()

    def set_enabled(self, enabled):
        with self._lock:
            self.enabled = bool(enabled)
        return self.enabled

    def _require(self):
        if not self.enabled:
            raise PermissionError("Desktop remote control is disabled")
        if os.name != "nt":
            raise RuntimeError("Desktop control requires Windows")

    def windows(self):
        with self._lock:
            self._require()
            from ultron.mcp_server import windows
            return {"windows": windows.list_windows(), "active": windows.get_active_window()}

    def foreground_process(self):
        """Read the foreground executable name locally, without sharing its title."""
        with self._lock:
            self._require()
            from ultron.mcp_server import windows
            return windows.active_window()[1]

    def capture(self):
        with self._lock:
            self._require()
            import mss
            from PIL import Image
            with mss.MSS() as capture:
                bounds = dict(capture.monitors[0])
                shot = capture.grab(bounds)
                image = Image.frombytes("RGB", shot.size, shot.bgra, "raw", "BGRX")
            image.thumbnail((1600, 1000))
            output = io.BytesIO()
            image.save(output, format="JPEG", quality=75)
            return {"image": "data:image/jpeg;base64," + base64.b64encode(output.getvalue()).decode(),
                    "bounds": bounds}

    def perform(self, action, args):
        if action not in self.ACTIONS:
            raise ValueError("Unsupported desktop action")
        with self._lock:
            self._require()
            if action == "open":
                from .app_indexer import app_indexer
                target = str(args["target"]).strip()
                if not target or re.search(r'[\r\n&|<>^%"`]', target):
                    raise ValueError("Use an application name or HTTP(S) URL")
                if not target.startswith(("http://", "https://")) and not app_indexer.resolve(target):
                    raise ValueError("Application is not in the installed-app index")
                ok, message = app_indexer.launch(target)
                if not ok:
                    raise RuntimeError(message)
                return message
            if action in {"focus", "minimize", "maximize"}:
                from ultron.mcp_server import windows
                title = str(args["title"]).strip()
                if not title or windows._find(title)[0] is None:
                    raise ValueError("No window matches the supplied title")
                return getattr(windows, action + "_window")(title)
            if action == "lock":
                import ctypes
                if not ctypes.windll.user32.LockWorkStation():
                    raise RuntimeError("Windows rejected the lock request")
                return "Workstation locked"
            if action == "type":
                from ultron.mcp_server.input import type_text
                text = str(args["text"])
                if len(text) > 10000:
                    raise ValueError("Text is limited to 10000 characters per action")
                return type_text(text)
            if action == "hotkey":
                from ultron.mcp_server.input import _do_hotkey, _KEYMAP
                parts = [key.strip().lower() for key in str(args["combo"]).split("+")]
                if not parts or not all(key in _KEYMAP or (len(key) == 1 and key.isascii()
                                                          and key.isalnum()) for key in parts):
                    raise ValueError("Invalid keyboard shortcut")
                # Already approved by the persistent task policy, so no second MCP gate.
                return _do_hotkey(parts)
            from pynput.mouse import Button, Controller
            mouse = Controller()
            if action == "scroll":
                dx, dy = int(args.get("dx", 0)), int(args.get("dy", 0))
                if abs(dx) > 100 or abs(dy) > 100:
                    raise ValueError("Scroll is limited to 100 steps per action")
                mouse.scroll(dx, dy)
                return f"Scrolled {dx}, {dy}"
            x, y = int(args["x"]), int(args["y"])
            import mss
            with mss.MSS() as capture:
                bounds = capture.monitors[0]
            if not (bounds["left"] <= x < bounds["left"] + bounds["width"] and
                    bounds["top"] <= y < bounds["top"] + bounds["height"]):
                raise ValueError("Coordinates are outside the Windows desktop")
            if action == "click":
                button = str(args.get("button", "left"))
                count = int(args.get("count", 1))
                if button not in {"left", "right", "middle"} or count not in {1, 2}:
                    raise ValueError("Use left/right/middle and one or two clicks")
                mouse.position = (x, y)
                mouse.click(getattr(Button, button), count)
                return f"Clicked {button} at {x}, {y}"
            mouse.position = (x, y)
            return f"Moved pointer to {x}, {y}"
