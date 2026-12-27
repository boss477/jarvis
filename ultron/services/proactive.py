"""Proactive suggestions are proposed, never silently enabled or executed."""
from dataclasses import dataclass
import time

@dataclass
class Suggestion:
    text: str
    source: str
    created_at: float
    approved: bool = False

class SuggestionStore:
    def __init__(self): self.items: list[Suggestion] = []
    def propose(self, text: str, source: str) -> Suggestion:
        item = Suggestion(text, source, time.time()); self.items.append(item); return item
    def approve(self, index: int) -> Suggestion:
        item = self.items[index]; item.approved = True; return item
