"""Registry of named agents for the task orchestrator.

Two styles share one registry:

* ``register(name, agent)`` stores any agent object (``get``/``require``).
* ``register(name, role, capabilities)`` stores an :class:`AgentProfile`
  for a named specialist that ``choose(capability)`` can pick.
"""
from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any


@dataclass
class AgentProfile:
    name: str
    role: str
    capabilities: set[str] = field(default_factory=set)
    memory_namespace: str = ""


class AgentRegistry:
    def __init__(self) -> None:
        self._items: dict[str, Any] = {}

    def register(self, name: str, agent_or_role: Any, capabilities: set[str] | None = None) -> Any:
        if not name:
            raise ValueError("agent name must not be empty")
        if capabilities is not None:
            agent: Any = AgentProfile(name, str(agent_or_role), set(capabilities), f"agent:{name}")
        else:
            agent = agent_or_role
        self._items[name] = agent
        return agent

    def get(self, name: str) -> Any | None:
        return self._items.get(name)

    def require(self, name: str) -> Any:
        try:
            return self._items[name]
        except KeyError as exc:
            raise LookupError(f"agent not registered: {name}") from exc

    def unregister(self, name: str) -> Any | None:
        return self._items.pop(name, None)

    def names(self) -> tuple[str, ...]:
        return tuple(self._items)

    def choose(self, capability: str) -> AgentProfile:
        for agent in self._items.values():
            if capability in getattr(agent, "capabilities", ()):
                return agent
        raise LookupError(f"no specialist agent for capability: {capability}")

    def list(self) -> list[Any]:
        return list(self._items.values())
