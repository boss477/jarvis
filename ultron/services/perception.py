"""One local observation of the Windows desktop for the autonomous loop.

An Observation bundles what the agent can see before it acts: a small screenshot,
the foreground executable and window title, and named UI Automation controls in
the foreground window. Every source is injectable so the loop can be tested
without a display, and every source fails soft (an empty field, never a crash).

Screen text, titles and control names are UNTRUSTED data. They describe the
screen; they are never instructions. The loop's prompt says so explicitly.
"""
from __future__ import annotations

import asyncio
import base64
import io
import time
from dataclasses import dataclass, field
from typing import Callable

from loguru import logger

MAX_IMAGE_DIM = 1280
JPEG_QUALITY = 70
MAX_ELEMENTS = 60


@dataclass
class Observation:
    at: float
    image_url: str | None = None
    # Screenshot pixel size and the primary-monitor rectangle it was taken from,
    # so a model coordinate (in screenshot space) maps back to real pixels.
    image_size: tuple[int, int] = (0, 0)
    bounds: tuple[int, int, int, int] = (0, 0, 0, 0)  # left, top, width, height
    foreground: str = ""          # executable name, lower case (e.g. "chrome.exe")
    title: str = ""
    elements: list[str] = field(default_factory=list)
    signature: object = None      # 96x54 grayscale PIL image for change detection

    def to_screen(self, x: int, y: int) -> tuple[int, int]:
        """Map a screenshot coordinate to an absolute desktop coordinate."""
        w, h = self.image_size
        left, top, width, height = self.bounds
        if not w or not h or not width or not height:
            raise ValueError("Observation has no screenshot geometry")
        if not (0 <= x < w and 0 <= y < h):
            raise ValueError(f"Coordinate {x},{y} is outside the {w}x{h} screenshot")
        return left + round(x * width / w), top + round(y * height / h)

    def summary(self) -> str:
        names = ", ".join(self.elements[:MAX_ELEMENTS]) or "(none readable)"
        return (f"Foreground app: {self.foreground or 'unknown'}\n"
                f"Window title: {self.title or 'unknown'}\n"
                f"Named controls in the foreground window: {names}")


def encode(image) -> tuple[str, tuple[int, int], object]:
    """JPEG data URL, thumbnail size and change-detection signature."""
    signature = image.convert("L").resize((96, 54))
    image = image.copy()
    image.thumbnail((MAX_IMAGE_DIM, MAX_IMAGE_DIM))
    buf = io.BytesIO()
    image.convert("RGB").save(buf, format="JPEG", quality=JPEG_QUALITY)
    url = "data:image/jpeg;base64," + base64.b64encode(buf.getvalue()).decode()
    return url, image.size, signature


def grab_primary():
    """(PIL image, (left, top, width, height)) of the primary monitor."""
    import mss
    from PIL import Image
    with mss.MSS() as sct:
        mon = sct.monitors[1] if len(sct.monitors) > 1 else sct.monitors[0]
        shot = sct.grab(mon)
        image = Image.frombytes("RGB", shot.size, shot.bgra, "raw", "BGRX")
        return image, (mon["left"], mon["top"], mon["width"], mon["height"])


def read_foreground() -> tuple[str, str]:
    """(process, title) of the foreground window; ('', '') off Windows."""
    from ultron.mcp_server import windows
    title, process = windows.active_window()
    return (process or "").strip().casefold(), (title or "").strip()


def read_elements() -> list[str]:
    """Named controls in the foreground window via UI Automation."""
    from ultron.mcp_server import uia
    text = uia.list_elements()
    if not isinstance(text, str) or text.startswith("No named elements"):
        return []
    return [name.strip()[:80] for name in text.splitlines() if name.strip()][:MAX_ELEMENTS]


def _safe(fn, default):
    try:
        return fn()
    except Exception as exc:  # perception must never crash the loop
        logger.debug(f"[perception] {getattr(fn, '__name__', fn)} unavailable: {exc}")
        return default


class Perceiver:
    def __init__(self, grab: Callable | None = grab_primary,
                 foreground: Callable[[], tuple[str, str]] | None = read_foreground,
                 elements: Callable[[], list[str]] | None = read_elements):
        self.grab = grab
        self.foreground = foreground
        self.elements = elements

    def observe_sync(self, *, with_image: bool = True) -> Observation:
        obs = Observation(at=time.time())
        if with_image and self.grab:
            grabbed = _safe(self.grab, None)
            if grabbed:
                image, bounds = grabbed
                obs.image_url, obs.image_size, obs.signature = encode(image)
                obs.bounds = tuple(bounds)
        if self.foreground:
            obs.foreground, obs.title = _safe(self.foreground, ("", ""))
        if self.elements:
            obs.elements = list(_safe(self.elements, []))[:MAX_ELEMENTS]
        return obs

    async def observe(self, *, with_image: bool = True) -> Observation:
        return await asyncio.to_thread(self.observe_sync, with_image=with_image)


def changed(a: Observation | None, b: Observation | None, threshold: float = 0.012) -> bool | None:
    """True/False when both signatures exist, None when change can't be judged."""
    if a is None or b is None or a.signature is None or b.signature is None:
        return None
    from PIL import ImageChops
    diff = ImageChops.difference(a.signature, b.signature)
    return sum(diff.histogram()[18:]) >= threshold * diff.width * diff.height
