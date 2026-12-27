"""Fast and deep reasoning for the autonomous loop, over OpenAI-compatible APIs.

The fast brain is usually a local model (LM Studio, Ollama) and decides most
steps. The deep brain is optional (any OpenAI-compatible endpoint, for example
OpenRouter) and takes over after a failure, after invalid output from the fast
brain, or when the fast brain says it is unsure. With no deep brain configured,
the fast brain handles everything. Nothing here touches the desktop.

Environment (all optional; each falls back to the general LLM_* settings):
  AGENT_FAST_BASE_URL, AGENT_FAST_MODEL, AGENT_FAST_API_KEY
  AGENT_DEEP_BASE_URL, AGENT_DEEP_MODEL, AGENT_DEEP_API_KEY
"""
from __future__ import annotations

import json
import os
import re
from dataclasses import dataclass

import httpx
from loguru import logger


class BrainError(RuntimeError):
    pass


def extract_object(text: str) -> dict:
    """First JSON object in a model reply (tolerates fences and commentary)."""
    text = (text or "").strip()
    text = re.sub(r"^```(?:json)?|```$", "", text, flags=re.M).strip()
    try:
        value = json.loads(text)
    except json.JSONDecodeError:
        match = re.search(r"\{.*\}", text, re.DOTALL)
        if not match:
            raise BrainError(f"No JSON object in model output: {text[:160]!r}") from None
        try:
            value = json.loads(match.group(0))
        except json.JSONDecodeError as exc:
            raise BrainError(f"Invalid JSON in model output: {exc}") from None
    if not isinstance(value, dict):
        raise BrainError("Model output is not a JSON object")
    return value


@dataclass
class BrainConfig:
    base_url: str
    model: str
    api_key: str = "local"
    name: str = "fast"
    timeout: float = 30.0
    max_tokens: int = 500

    @classmethod
    def from_env(cls, tier: str) -> "BrainConfig | None":
        prefix = f"AGENT_{tier.upper()}_"
        base = os.getenv(prefix + "BASE_URL") or (os.getenv("LLM_BASE_URL") if tier == "fast" else None)
        model = os.getenv(prefix + "MODEL") or (os.getenv("LLM_MODEL") if tier == "fast" else None)
        if not base or not model:
            return None
        key = os.getenv(prefix + "API_KEY")
        if not key:
            key = (os.getenv("OPENROUTER_API_KEY") if "openrouter.ai" in base
                   else os.getenv("LLM_API_KEY")) or "local"
        return cls(base_url=base.rstrip("/"), model=model, api_key=key, name=tier)


class ModelBrain:
    """One chat-completions endpoint that returns a JSON object per call."""

    def __init__(self, config: BrainConfig, transport: httpx.AsyncBaseTransport | None = None):
        self.config = config
        self.transport = transport
        self.calls = 0

    @property
    def name(self) -> str:
        return self.config.name

    async def ask(self, system: str, text: str, images: list[str] | None = None) -> dict:
        content: list[dict] | str = text
        if images:
            content = [{"type": "text", "text": text}] + [
                {"type": "image_url", "image_url": {"url": url}} for url in images if url]
        body = {
            "model": self.config.model,
            "messages": [{"role": "system", "content": system},
                         {"role": "user", "content": content}],
            "temperature": 0,
            "max_tokens": self.config.max_tokens,
        }
        if "openrouter.ai" not in self.config.base_url and "api.openai.com" not in self.config.base_url:
            # Local reasoning models (Gemma qat on LM Studio) otherwise spend the
            # whole budget thinking and return empty content.
            body["reasoning_effort"] = "none"
        self.calls += 1
        try:
            async with httpx.AsyncClient(timeout=self.config.timeout, transport=self.transport) as http:
                resp = await http.post(f"{self.config.base_url}/chat/completions", json=body,
                                       headers={"Authorization": f"Bearer {self.config.api_key}"})
            resp.raise_for_status()
            reply = resp.json()["choices"][0]["message"].get("content") or ""
        except httpx.HTTPError as exc:
            raise BrainError(f"{self.name} brain request failed: {type(exc).__name__}") from None
        except (KeyError, IndexError, ValueError) as exc:
            raise BrainError(f"{self.name} brain returned an unexpected response: {exc}") from None
        return extract_object(reply)


class BrainRouter:
    """Pick fast or deep reasoning per call and fall back when one fails."""

    def __init__(self, fast: ModelBrain | None, deep: ModelBrain | None = None):
        if fast is None and deep is None:
            raise ValueError("Configure LLM_BASE_URL/LLM_MODEL or AGENT_FAST_*/AGENT_DEEP_*")
        self.fast = fast or deep
        self.deep = deep
        self.last_tier = ""

    @classmethod
    def from_env(cls) -> "BrainRouter":
        fast, deep = BrainConfig.from_env("fast"), BrainConfig.from_env("deep")
        return cls(ModelBrain(fast) if fast else None, ModelBrain(deep) if deep else None)

    def choose(self, *, failures: int = 0, prefer_deep: bool = False) -> list[ModelBrain]:
        """Ordered brains to try. Deep first after a failure or when asked."""
        if self.deep and self.deep is not self.fast and (failures > 0 or prefer_deep):
            return [self.deep, self.fast]
        return [self.fast] + ([self.deep] if self.deep and self.deep is not self.fast else [])

    async def ask(self, system: str, text: str, images: list[str] | None = None, *,
                  failures: int = 0, prefer_deep: bool = False,
                  validate=None) -> dict:
        errors = []
        seen = set()
        deferred = None
        for brain in self.choose(failures=failures, prefer_deep=prefer_deep):
            if id(brain) in seen:
                continue
            seen.add(id(brain))
            try:
                reply = await brain.ask(system, text, images)
                if validate:
                    validate(reply)
                # The fast brain may defer explicitly; escalate if a deep brain exists.
                if (brain is self.fast and self.deep and self.deep is not self.fast
                        and str(reply.get("confidence", "")).lower() == "low"):
                    errors.append(f"{brain.name}: low confidence")
                    deferred = reply
                    continue
                self.last_tier = brain.name
                return reply
            except (BrainError, ValueError) as exc:
                logger.warning(f"[brains] {brain.name} failed: {exc}")
                errors.append(f"{brain.name}: {exc}")
        if deferred is not None:
            self.last_tier = self.fast.name
            return deferred
        raise BrainError("; ".join(errors) or "no brain available")
