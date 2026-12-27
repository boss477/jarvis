"""Ctrl+Alt+C drag-to-select screenshot capture."""
from __future__ import annotations
import asyncio
from pynput import keyboard, mouse
from .vision_capture import capture_region_data_url


class RegionSelectProcessor:
    def __init__(self, state, loop=None, combo=(keyboard.Key.ctrl_l, keyboard.Key.alt_l, 'c')):
        self.state, self.loop, self.combo = state, loop, combo
        self._pressed = set(); self._start = None; self._mouse = None; self._keyboard = None

    def start(self, loop):
        self.loop = loop
        self._keyboard = keyboard.Listener(on_press=self._press, on_release=self._release)
        self._keyboard.start()

    def _press(self, key):
        self._pressed.add(key)
        chars = {getattr(key, 'char', None)}
        if {keyboard.Key.ctrl_l, keyboard.Key.alt_l}.issubset(self._pressed) and 'c' in chars:
            self._begin()

    def _release(self, key): self._pressed.discard(key)

    def _begin(self):
        if self._mouse: return
        self._mouse = mouse.Listener(on_move=self._move, on_click=self._click)
        self._mouse.start()

    def _move(self, x, y):
        if self._start: self._end = (x, y)

    def _click(self, x, y, button, pressed):
        if button != mouse.Button.left: return
        if pressed: self._start = (x, y); self._end = (x, y)
        elif self._start:
            start, end = self._start, self._end
            self._start = None; self._mouse.stop(); self._mouse = None
            box = (min(start[0], end[0]), min(start[1], end[1]), max(start[0], end[0]), max(start[1], end[1]))
            if box[2] > box[0] and box[3] > box[1] and self.loop:
                asyncio.run_coroutine_threadsafe(self._capture(box), self.loop)

    async def _capture(self, box):
        self.state.pending_url = await capture_region_data_url(box)

    def stop(self):
        if self._keyboard: self._keyboard.stop()
        if self._mouse: self._mouse.stop()
