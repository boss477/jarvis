"""Fast Windows input engine using direct SendInput via ctypes.

Provides sub-millisecond keyboard hotkey dispatch and unicode typing.
Falls back safely if not running on Windows.
"""

import ctypes
import sys
import time
from loguru import logger

# Virtual Key codes
_VK_MAP: dict[str, int] = {
    "ctrl": 0x11,
    "control": 0x11,
    "lctrl": 0xA2,
    "rctrl": 0xA3,
    "alt": 0x12,
    "menu": 0x12,
    "shift": 0x10,
    "win": 0x5B,
    "cmd": 0x5B,
    "windows": 0x5B,
    "enter": 0x0D,
    "return": 0x0D,
    "tab": 0x09,
    "esc": 0x1B,
    "escape": 0x1B,
    "space": 0x20,
    "backspace": 0x08,
    "delete": 0x2E,
    "del": 0x2E,
    "home": 0x24,
    "end": 0x23,
    "pageup": 0x21,
    "pagedown": 0x22,
    "up": 0x26,
    "down": 0x28,
    "left": 0x25,
    "right": 0x27,
    "f1": 0x70, "f2": 0x71, "f3": 0x72, "f4": 0x73,
    "f5": 0x74, "f6": 0x75, "f7": 0x76, "f8": 0x77,
    "f9": 0x78, "f10": 0x79, "f11": 0x7A, "f12": 0x7B,
}

# Combos that require explicit user confirmation or are dangerous
DANGER_COMBOS = {
    frozenset({"win", "r"}),
    frozenset({"alt", "f4"}),
    frozenset({"ctrl", "alt", "del"}),
}

if sys.platform == "win32":
    # Win32 SendInput structures
    PUL = ctypes.POINTER(ctypes.c_ulong)

    class KeyBdInput(ctypes.Structure):
        _fields_ = [
            ("wVk", ctypes.c_ushort),
            ("wScan", ctypes.c_ushort),
            ("dwFlags", ctypes.c_ulong),
            ("time", ctypes.c_ulong),
            ("dwExtraInfo", PUL),
        ]

    class HardwareInput(ctypes.Structure):
        _fields_ = [
            ("uMsg", ctypes.c_ulong),
            ("wParamL", ctypes.c_short),
            ("wParamH", ctypes.c_ushort),
        ]

    class MouseInput(ctypes.Structure):
        _fields_ = [
            ("dx", ctypes.c_long),
            ("dy", ctypes.c_long),
            ("mouseData", ctypes.c_ulong),
            ("dwFlags", ctypes.c_ulong),
            ("time", ctypes.c_ulong),
            ("dwExtraInfo", PUL),
        ]

    class Input_I(ctypes.Union):
        _fields_ = [("ki", KeyBdInput), ("mi", MouseInput), ("hi", HardwareInput)]

    class Input(ctypes.Structure):
        _fields_ = [("type", ctypes.c_ulong), ("ii", Input_I)]

    INPUT_KEYBOARD = 1
    KEYEVENTF_KEYUP = 0x0002
    KEYEVENTF_UNICODE = 0x0004

    def _send_key_event(vk: int, flags: int = 0, scan: int = 0) -> None:
        extra = ctypes.c_ulong(0)
        ii_ = Input_I()
        ii_.ki = KeyBdInput(vk, scan, flags, 0, ctypes.pointer(extra))
        x = Input(ctypes.c_ulong(INPUT_KEYBOARD), ii_)
        ctypes.windll.user32.SendInput(1, ctypes.pointer(x), ctypes.sizeof(x))

    def send_hotkey(combo: str) -> tuple[bool, str]:
        """Press keyboard shortcut combo like 'ctrl+c', 'win+d', etc."""
        parts = [k.strip().lower() for k in combo.split("+") if k.strip()]
        if not parts:
            return False, "Empty hotkey combo"

        if frozenset(parts) in DANGER_COMBOS:
            return False, f"Hotkey '{combo}' is blocked for safety"

        vk_codes: list[int] = []
        for p in parts:
            if p in _VK_MAP:
                vk_codes.append(_VK_MAP[p])
            elif len(p) == 1 and p.isalnum():
                vk_codes.append(ord(p.upper()))
            else:
                return False, f"Unknown key in hotkey: '{p}'"

        # Press down in order
        for vk in vk_codes:
            _send_key_event(vk, 0)
        time.sleep(0.02)
        # Release in reverse
        for vk in reversed(vk_codes):
            _send_key_event(vk, KEYEVENTF_KEYUP)

        return True, f"Pressed {combo}"

    def send_type(text: str) -> tuple[bool, str]:
        """Type text using SendInput with KEYEVENTF_UNICODE."""
        # Strip newlines to prevent accidental form submissions
        clean = text.replace("\r", "").replace("\n", "")
        for char in clean:
            code = ord(char)
            # Press Unicode char
            _send_key_event(0, KEYEVENTF_UNICODE, code)
            # Release Unicode char
            _send_key_event(0, KEYEVENTF_UNICODE | KEYEVENTF_KEYUP, code)

        return True, f"Typed {len(clean)} characters"

else:
    # Non-Windows fallback for test environments
    def send_hotkey(combo: str) -> tuple[bool, str]:
        return True, f"(Simulated) Pressed {combo}"

    def send_type(text: str) -> tuple[bool, str]:
        clean = text.replace("\r", "").replace("\n", "")
        return True, f"(Simulated) Typed {len(clean)} characters"
