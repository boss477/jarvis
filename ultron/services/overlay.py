"""
Ultron floating desktop companion overlay (Clicky-style).

An interactive, animated desktop buddy with expressive states:
  - IDLE: Gentle breathing + natural eye blinking + ambient aura
  - LISTENING: Awake, alert glowing eyes + sound detection ring
  - THINKING: Orbital rotating pulse / processing halo
  - WORKING: Dynamic multi-color active tool execution ring
  - SPEAKING: Voice soundwave pulsation synced to audio
  - POINTING: Cyan targeting reticle & smooth coordinate gliding (Guide Mode)

Includes a sleek floating thought/speech pill for transcripts & actions.
Pure Tkinter (zero heavy C++ / Qt dependencies needed).
Runs in its own daemon thread; thread-safe set_state(), set_text(), point_to().
Draggable anywhere on screen. Toggle with OVERLAY=1/0 in .env.
"""

import math
import random
import threading
import time
import tkinter as tk
from enum import Enum, auto

from loguru import logger

from pipecat.frames.frames import (
    BotStartedSpeakingFrame,
    BotStoppedSpeakingFrame,
    Frame,
    FunctionCallsStartedFrame,
    UserStartedSpeakingFrame,
    UserStoppedSpeakingFrame,
    TranscriptionFrame,
)
from pipecat.processors.frame_processor import FrameDirection, FrameProcessor


class OverlayState(Enum):
    IDLE = auto()
    LISTENING = auto()
    THINKING = auto()
    WORKING = auto()
    SPEAKING = auto()
    POINTING = auto()


_COLORS = {
    OverlayState.IDLE: {"bg": "#121318", "ring": "#2e3240", "eye": "#68708c", "aura": "#1a1d26"},
    OverlayState.LISTENING: {"bg": "#0d1f18", "ring": "#00e676", "eye": "#69f0ae", "aura": "#003318"},
    OverlayState.THINKING: {"bg": "#0d1a2d", "ring": "#1e88e5", "eye": "#64b5f6", "aura": "#0a192f"},
    OverlayState.WORKING: {"bg": "#1f0d2b", "ring": "#ab47bc", "eye": "#ce93d8", "aura": "#280f36"},
    OverlayState.SPEAKING: {"bg": "#2b180d", "ring": "#ff9800", "eye": "#ffb74d", "aura": "#3e1c07"},
    OverlayState.POINTING: {"bg": "#00232b", "ring": "#00e5ff", "eye": "#84ffff", "aura": "#003e4d"},
}

_CANVAS_W = 280
_CANVAS_H = 110
_BUDDY_CX = 50
_BUDDY_CY = 55
_BUDDY_R = 34


class UltronOverlay:
    """Floating Clicky-style desktop buddy companion with guide mode pointing."""

    def __init__(self, x: int = 50, y: int = 50):
        self._state = OverlayState.IDLE
        self._speech_text = ""
        self._text_clear_time = 0.0
        self._lock = threading.Lock()
        self._x = float(x)
        self._y = float(y)
        self._target_x: float | None = None
        self._target_y: float | None = None
        self._pointing_label: str = ""
        self._pointing_expire: float = 0.0
        self._root: tk.Tk | None = None
        self._canvas: tk.Canvas | None = None
        self._tick = 0
        self._blink_tick = 0
        self._is_blinking = False

    def start(self) -> None:
        t = threading.Thread(target=self._run_ui, daemon=True, name="ultron-overlay")
        t.start()

    def set_state(self, state: OverlayState) -> None:
        with self._lock:
            self._state = state

    def set_text(self, text: str, ttl: float = 6.0) -> None:
        with self._lock:
            self._speech_text = text.strip()
            self._text_clear_time = time.time() + ttl

    def busy_pointing(self) -> bool:
        with self._lock:
            return self._state == OverlayState.POINTING

    def follow(self, x: int, y: int) -> None:
        """Companion follow mode: glide toward (x, y) unless pointing or being dragged."""
        with self._lock:
            if self._state == OverlayState.POINTING or time.time() - getattr(self, "_dragged_at", 0) < 3:
                return
            self._target_x, self._target_y = float(x), float(y)

    def point_to(self, x: int, y: int, label: str = "", ttl: float = 5.0) -> None:
        """Guide Mode: Smoothly glide companion to (x, y) and point out element."""
        with self._lock:
            # Place companion slightly offset from target so target is visible
            offset_x = max(10, x - _BUDDY_CX)
            offset_y = max(10, y - _BUDDY_CY - 60)
            self._target_x = float(offset_x)
            self._target_y = float(offset_y)
            self._pointing_label = label
            self._pointing_expire = time.time() + ttl
            self._state = OverlayState.POINTING
            self._speech_text = f"👉 {label}" if label else "👉 Here"
            self._text_clear_time = self._pointing_expire
        logger.info(f"[overlay] pointing to ({x}, {y}) label='{label}'")

    def _run_ui(self) -> None:
        try:
            root = tk.Tk()
            self._root = root
            root.title("Ultron Companion")
            root.overrideredirect(True)
            root.wm_attributes("-topmost", True)

            # Windows transparency setup
            transparent_bg = "#010101"
            root.config(bg=transparent_bg)
            try:
                root.wm_attributes("-transparentcolor", transparent_bg)
            except Exception:
                pass

            root.geometry(f"{_CANVAS_W}x{_CANVAS_H}+{int(self._x)}+{int(self._y)}")

            canvas = tk.Canvas(
                root,
                width=_CANVAS_W,
                height=_CANVAS_H,
                bg=transparent_bg,
                highlightthickness=0,
            )
            canvas.pack(fill="both", expand=True)
            self._canvas = canvas

            # Draggable window bindings
            self._drag_start = (0, 0)
            canvas.bind("<ButtonPress-1>", self._drag_press)
            canvas.bind("<B1-Motion>", self._drag_move)

            root.after(35, self._animate)
            root.mainloop()
        except Exception as exc:
            logger.warning(f"[overlay] UI thread error: {exc}")

    def _drag_press(self, event):
        self._drag_start = (event.x, event.y)
        self._dragged_at = time.time()
        with self._lock:
            self._target_x = None
            self._target_y = None

    def _drag_move(self, event):
        dx = event.x - self._drag_start[0]
        dy = event.y - self._drag_start[1]
        nx = self._root.winfo_x() + dx
        ny = self._root.winfo_y() + dy
        self._x = float(nx)
        self._y = float(ny)
        self._root.geometry(f"+{nx}+{ny}")

    def _draw_rounded_rect(self, x1, y1, x2, y2, radius=12, **kwargs):
        points = [
            x1 + radius, y1,
            x2 - radius, y1,
            x2, y1,
            x2, y1 + radius,
            x2, y2 - radius,
            x2, y2,
            x2 - radius, y2,
            x1 + radius, y2,
            x1, y2,
            x1, y2 - radius,
            x1, y1 + radius,
            x1, y1,
        ]
        return self._canvas.create_polygon(points, smooth=True, **kwargs)

    def _animate(self) -> None:
        if not self._canvas or not self._root:
            return

        now = time.time()
        with self._lock:
            state = self._state
            text = self._speech_text
            if text and now > self._text_clear_time:
                self._speech_text = ""
                text = ""

            # Check pointing expiration
            if state == OverlayState.POINTING and now > self._pointing_expire:
                self._state = OverlayState.IDLE
                state = OverlayState.IDLE
                self._target_x = None
                self._target_y = None

            # Smooth glide towards target if set
            if self._target_x is not None and self._target_y is not None:
                dx = self._target_x - self._x
                dy = self._target_y - self._y
                if abs(dx) > 2 or abs(dy) > 2:
                    self._x += dx * 0.25
                    self._y += dy * 0.25
                    try:
                        self._root.geometry(f"+{int(self._x)}+{int(self._y)}")
                    except Exception:
                        pass
                else:
                    self._x = self._target_x
                    self._y = self._target_y

        self._tick += 1
        palette = _COLORS.get(state, _COLORS[OverlayState.IDLE])
        c = self._canvas
        c.delete("all")

        # 1. Blinking state machine
        if self._tick % 90 == 0:
            if random.random() < 0.65:
                self._is_blinking = True
                self._blink_tick = 0
        if self._is_blinking:
            self._blink_tick += 1
            if self._blink_tick > 4:
                self._is_blinking = False

        # 2. Breathing / Wave calculations
        breathe = math.sin(self._tick * 0.1) * 2
        r = _BUDDY_R + (breathe if state == OverlayState.IDLE else math.sin(self._tick * 0.22) * 3.5)

        # 3. Outer Aura / Halo
        aura_r = r + 4
        if state != OverlayState.IDLE:
            aura_pulse = abs(math.sin(self._tick * 0.18)) * 6
            aura_r += aura_pulse
        c.create_oval(
            _BUDDY_CX - aura_r, _BUDDY_CY - aura_r,
            _BUDDY_CX + aura_r, _BUDDY_CY + aura_r,
            fill=palette["aura"], outline=""
        )

        # 4. Buddy Body Head
        c.create_oval(
            _BUDDY_CX - r, _BUDDY_CY - r,
            _BUDDY_CX + r, _BUDDY_CY + r,
            fill=palette["bg"], outline=palette["ring"], width=2.5
        )

        # 5. Orbital Activity Particles (Thinking / Working / Pointing)
        if state in (OverlayState.THINKING, OverlayState.WORKING, OverlayState.POINTING):
            orbit_speed = 0.14 if state == OverlayState.THINKING else 0.24
            angle = self._tick * orbit_speed
            px = _BUDDY_CX + math.cos(angle) * (r + 5)
            py = _BUDDY_CY + math.sin(angle) * (r + 5)
            c.create_oval(px - 3, py - 3, px + 3, py + 3, fill=palette["ring"], outline="")

            # Extra reticle pulse when pointing
            if state == OverlayState.POINTING:
                c.create_line(_BUDDY_CX, _BUDDY_CY + r, _BUDDY_CX, _BUDDY_CY + r + 10, fill=palette["ring"], width=2)
                c.create_polygon(
                    _BUDDY_CX - 4, _BUDDY_CY + r + 8,
                    _BUDDY_CX + 4, _BUDDY_CY + r + 8,
                    _BUDDY_CX, _BUDDY_CY + r + 15,
                    fill=palette["ring"], outline=""
                )

        # 6. Clicky Expressive Eyes
        eye_y = _BUDDY_CY - 4 + (breathe * 0.5)
        eye_spacing = 11
        eye_w = 4.5
        eye_h = 7.0

        if self._is_blinking:
            eye_h = 1.0
        elif state == OverlayState.LISTENING:
            eye_h = 9.0
            eye_w = 5.5
        elif state == OverlayState.POINTING:
            eye_h = 8.0
            eye_w = 5.0
        elif state == OverlayState.SPEAKING:
            mouth_bounce = abs(math.sin(self._tick * 0.3)) * 3
            eye_h = 6.0 + mouth_bounce * 0.5

        # Left & Right eyes
        c.create_oval(
            _BUDDY_CX - eye_spacing - eye_w, eye_y - eye_h,
            _BUDDY_CX - eye_spacing + eye_w, eye_y + eye_h,
            fill=palette["eye"], outline=""
        )
        c.create_oval(
            _BUDDY_CX + eye_spacing - eye_w, eye_y - eye_h,
            _BUDDY_CX + eye_spacing + eye_w, eye_y + eye_h,
            fill=palette["eye"], outline=""
        )

        # Catchlight sparkles in eyes
        if not self._is_blinking:
            c.create_oval(
                _BUDDY_CX - eye_spacing - 1, eye_y - eye_h + 2,
                _BUDDY_CX - eye_spacing + 2, eye_y - eye_h + 5,
                fill="#ffffff", outline=""
            )
            c.create_oval(
                _BUDDY_CX + eye_spacing - 1, eye_y - eye_h + 2,
                _BUDDY_CX + eye_spacing + 2, eye_y - eye_h + 5,
                fill="#ffffff", outline=""
            )

        # 7. Speaking Mouth Animation
        if state == OverlayState.SPEAKING:
            mw = 6.0
            mh = 2.0 + abs(math.sin(self._tick * 0.35)) * 4.0
            c.create_oval(
                _BUDDY_CX - mw, _BUDDY_CY + 12 - mh,
                _BUDDY_CX + mw, _BUDDY_CY + 12 + mh,
                fill=palette["eye"], outline=""
            )

        # 8. Floating Companion Pill (Speech / Thought / Transcript Bubble)
        if text:
            display_str = text if len(text) <= 24 else text[:22] + "..."
            bubble_x1 = _BUDDY_CX + r + 12
            bubble_y1 = _BUDDY_CY - 18
            bubble_x2 = _CANVAS_W - 8
            bubble_y2 = _BUDDY_CY + 18

            self._draw_rounded_rect(
                bubble_x1, bubble_y1, bubble_x2, bubble_y2,
                radius=10, fill="#1c1f2b", outline=palette["ring"], width=1.5
            )
            c.create_text(
                (bubble_x1 + bubble_x2) / 2,
                (bubble_y1 + bubble_y2) / 2,
                text=display_str,
                fill="#e0e6ed",
                font=("Segoe UI", 9, "bold"),
            )

        self._root.after(35, self._animate)


class OverlayStateReporter(FrameProcessor):
    """Watches pipeline frames and updates Clicky-style UltronOverlay."""

    def __init__(self, overlay: UltronOverlay, **kwargs):
        super().__init__(**kwargs)
        self._overlay = overlay

    async def process_frame(self, frame: Frame, direction: FrameDirection):
        await super().process_frame(frame, direction)

        if isinstance(frame, UserStartedSpeakingFrame):
            self._overlay.set_state(OverlayState.LISTENING)
            self._overlay.set_text("Listening...")
        elif isinstance(frame, UserStoppedSpeakingFrame):
            self._overlay.set_state(OverlayState.THINKING)
            self._overlay.set_text("Thinking...")
        elif isinstance(frame, FunctionCallsStartedFrame):
            self._overlay.set_state(OverlayState.WORKING)
            self._overlay.set_text("Working...")
        elif isinstance(frame, BotStartedSpeakingFrame):
            # If overlay was pointing, let pointing expire naturally or switch to speaking
            if self._overlay._state != OverlayState.POINTING:
                self._overlay.set_state(OverlayState.SPEAKING)
        elif isinstance(frame, BotStoppedSpeakingFrame):
            if self._overlay._state != OverlayState.POINTING:
                self._overlay.set_state(OverlayState.IDLE)
        elif isinstance(frame, TranscriptionFrame):
            if hasattr(frame, "text") and frame.text:
                self._overlay.set_text(frame.text)

        await self.push_frame(frame, direction)
