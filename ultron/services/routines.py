"""User-approved recurring routine definitions."""
from dataclasses import dataclass
from pathlib import Path
import json

@dataclass
class Routine:
    name: str
    prompt: str
    schedule: str
    enabled: bool = False

class RoutineStore:
    def __init__(self, path: str | Path = "routines.json"):
        self.path = Path(path); self.items: dict[str, Routine] = {}
        if self.path.exists():
            self.items = {x["name"]: Routine(**x) for x in json.loads(self.path.read_text(encoding="utf-8"))}
    def propose(self, name: str, prompt: str, schedule: str) -> Routine:
        routine = Routine(name.strip(), prompt.strip(), schedule.strip(), False)
        if not routine.name or not routine.prompt or not routine.schedule: raise ValueError("routine fields are required")
        self.items[routine.name] = routine; self._save(); return routine
    def enable(self, name: str) -> Routine:
        routine = self.items[name]; routine.enabled = True; self._save(); return routine
    def disable(self, name: str) -> Routine:
        routine = self.items[name]; routine.enabled = False; self._save(); return routine
    def _save(self):
        self.path.parent.mkdir(parents=True, exist_ok=True)
        self.path.write_text(json.dumps([r.__dict__ for r in self.items.values()], indent=2), encoding="utf-8")
