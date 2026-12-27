"""Optional local interim captions and read-only app lookup during a voice turn."""
import asyncio
import re

from loguru import logger
from pipecat.frames.frames import InputAudioRawFrame, UserStartedSpeakingFrame, UserStoppedSpeakingFrame
from pipecat.processors.frame_processor import FrameProcessor

from .app_indexer import app_indexer


def decode(model, pcm):
    import numpy as np
    samples = np.frombuffer(pcm, dtype=np.int16).astype(np.float32) / 32768
    segments, _ = model.transcribe(samples, language="en", beam_size=1)
    return " ".join(segment.text.strip() for segment in segments if segment.no_speech_prob < .65)


class SpeechPreview(FrameProcessor):
    def __init__(self, stt, overlay, on_partial=None):
        super().__init__()
        self.stt = stt
        self.overlay = overlay
        # Read-only hook for speculative preparation (duplex.TaskVoiceControl).
        # A preview never authorizes execution.
        self.on_partial = on_partial
        self.turn = 0
        self.audio = None
        self.pending = None
        self.new_bytes = 0

    async def process_frame(self, frame, direction):
        await super().process_frame(frame, direction)
        if isinstance(frame, (UserStartedSpeakingFrame, UserStoppedSpeakingFrame)):
            self.turn += 1
            self.audio = bytearray() if isinstance(frame, UserStartedSpeakingFrame) else None
            self.new_bytes = 0
            self.overlay.set_text("")
        elif (self.audio is not None and isinstance(frame, InputAudioRawFrame)
              and frame.sample_rate == 16000 and frame.num_channels == 1):
            self.audio.extend(frame.audio)
            del self.audio[:-160000]
            self.new_bytes += len(frame.audio)
            model = getattr(self.stt, "_model", None)
            if (model is not None and self.new_bytes >= 24000
                    and (self.pending is None or self.pending.done())):
                self.new_bytes = 0
                self.pending = asyncio.create_task(self.preview(model, bytes(self.audio), self.turn))
        await self.push_frame(frame, direction)

    async def preview(self, model, pcm, turn):
        try:
            text = await asyncio.to_thread(decode, model, pcm)
            if turn != self.turn or not text:
                return
            if self.on_partial:
                try:
                    self.on_partial(text)
                except Exception:
                    logger.debug("speculative preparation unavailable")
            match = re.fullmatch(r"(?:open|launch) ([\w .-]+)", text, re.I)
            if match and app_indexer.resolve(match[1]):
                text = "Found app • " + text
            self.overlay.set_text(text, ttl=1.5)
        except Exception:
            logger.warning("Interim speech preview unavailable")

    async def cleanup(self):
        self.turn += 1
        if self.pending:
            self.pending.cancel()
            await asyncio.gather(self.pending, return_exceptions=True)
        await super().cleanup()
