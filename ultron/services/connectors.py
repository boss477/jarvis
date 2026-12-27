"""Connector registry; actual OAuth providers plug into this contract."""
from dataclasses import dataclass, field

@dataclass
class Connector:
    name: str
    capabilities: set[str] = field(default_factory=set)
    connected: bool = False
    account: str = ""

class ConnectorRegistry:
    def __init__(self): self._items: dict[str, Connector] = {}
    def register(self, name: str, capabilities: set[str]) -> Connector:
        item = Connector(name, set(capabilities)); self._items[name] = item; return item
    def connect(self, name: str, account: str = "") -> Connector:
        item = self._items[name]; item.connected = True; item.account = account; return item
    def list(self) -> list[Connector]: return list(self._items.values())
    def require(self, name: str, capability: str) -> Connector:
        item = self._items[name]
        if not item.connected: raise PermissionError(f"connector is not connected: {name}")
        if capability not in item.capabilities: raise PermissionError(f"capability not granted: {capability}")
        return item
