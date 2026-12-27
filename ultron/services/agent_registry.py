"""Named specialist agents with isolated prompt and capability metadata."""
from dataclasses import dataclass, field

@dataclass
class AgentProfile:
    name: str
    role: str
    capabilities: set[str] = field(default_factory=set)
    memory_namespace: str = ""

class AgentRegistry:
    def __init__(self): self._agents: dict[str, AgentProfile] = {}
    def register(self, name: str, role: str, capabilities: set[str]) -> AgentProfile:
        profile = AgentProfile(name, role, set(capabilities), f"agent:{name}")
        self._agents[name] = profile; return profile
    def choose(self, capability: str) -> AgentProfile:
        for agent in self._agents.values():
            if capability in agent.capabilities: return agent
        raise LookupError(f"no specialist agent for capability: {capability}")
    def list(self) -> list[AgentProfile]: return list(self._agents.values())
