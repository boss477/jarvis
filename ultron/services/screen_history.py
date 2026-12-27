"""Opt-in primary display sampling. No image files or network requests."""
import asyncio
from collections import deque
from dataclasses import dataclass
import time

from loguru import logger
from PIL import ImageChops

from .vision_capture import _grab_image, _image_to_data_url


@dataclass
class Sample:
    at: float
    url: str
    signature: object


def capture():
    image = _grab_image()
    signature = image.convert("L").resize((96, 54))
    return Sample(time.time(), _image_to_data_url(image), signature)


def changed(a, b):
    diff = ImageChops.difference(a.signature, b.signature)
    return sum(diff.histogram()[18:]) >= 0.012 * diff.width * diff.height


class ScreenHistory:
    def __init__(self, grab=capture):
        self.grab = grab
        self.frames = deque(maxlen=120)
        self.latest = None
        self.lock = asyncio.Lock()
        self.available = False

    async def sample(self):
        async with self.lock:
            try:
                frame = await asyncio.to_thread(self.grab)
            except Exception:
                if self.available or self.latest is None:
                    logger.warning("Screen sampling unavailable")
                self.frames.clear()
                self.latest = None
                self.available = False
                return None
            self.available = True
            self.latest = frame
            while self.frames and self.frames[0].at < frame.at - 120:
                self.frames.popleft()
            if not self.frames or changed(self.frames[-1], frame):
                self.frames.append(frame)
            return frame

    async def run(self):
        try:
            while True:
                await asyncio.sleep(0.4 if await self.sample() else 3)
        finally:
            self.frames.clear()
            self.available = False
            self.latest = None

    def recall(self, seconds, now=None):
        now = time.time() if now is None else now
        if not 0 <= seconds <= 120:
            return None
        return next((f for f in reversed(self.frames)
                     if now - 120 <= f.at <= now - seconds), None)

    async def feedback(self, before, timeout=1.5):
        """A visual change is evidence, never proof of task completion."""
        if before is None:
            return "unavailable"
        deadline = asyncio.get_running_loop().time() + timeout
        while True:
            await asyncio.sleep(0.15)
            after = await self.sample()
            if after is None:
                return "unavailable"
            if changed(before, after):
                return "changed"
            if asyncio.get_running_loop().time() >= deadline:
                return "unchanged"
