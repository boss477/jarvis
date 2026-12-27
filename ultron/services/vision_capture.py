"""Capture the primary screen as a small JPEG data URL for the vision model."""

import asyncio
import base64
import io
from loguru import logger
from PIL import Image, ImageGrab

MAX_DIM = 1024
JPEG_QUALITY = 70

def _image_to_data_url(img) -> str:
    img.thumbnail((MAX_DIM, MAX_DIM))
    buf = io.BytesIO()
    img.convert("RGB").save(buf, format="JPEG", quality=JPEG_QUALITY)
    return f"data:image/jpeg;base64,{base64.b64encode(buf.getvalue()).decode()}"


def _grab_image():
    """Grab the primary screen.
    Attempts mss first for fast capture, falling back to PIL ImageGrab.
    """
    img = None

    # Try mss (fast capture)
    try:
        import mss
        with mss.MSS() as sct:
            # Monitor 1 is primary monitor
            monitor = sct.monitors[1] if len(sct.monitors) > 1 else sct.monitors[0]
            sct_img = sct.grab(monitor)
            img = Image.frombytes("RGB", sct_img.size, sct_img.bgra, "raw", "BGRX")
    except Exception as exc:
        logger.debug(f"[vision_capture] mss grab unavailable ({exc}); falling back to ImageGrab")

    # Fallback to ImageGrab
    if img is None:
        try:
            img = ImageGrab.grab()
        except Exception as exc:
            logger.warning(f"[vision_capture] ImageGrab failed: {exc}")
            raise

    return img


def _grab_to_data_url():
    return _image_to_data_url(_grab_image())


async def capture_screen_data_url() -> str:
    """Async wrapper — runs the blocking grab/encode off the event loop."""
    return await asyncio.to_thread(_grab_to_data_url)


def _grab_region_to_data_url(box):
    image = ImageGrab.grab(bbox=box)
    return _image_to_data_url(image)


async def capture_region_data_url(box) -> str:
    """Capture a user-selected screen rectangle."""
    return await asyncio.to_thread(_grab_region_to_data_url, box)
