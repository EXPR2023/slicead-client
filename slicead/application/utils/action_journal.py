from dataclasses import dataclass, field
import time
import uuid
from typing import Any


@dataclass
class ActionJournalEntry:
    id: str
    kind: str
    payload: dict[str, Any] = field(default_factory=dict)
    status: str = "committed"
    created_at: float = 0.0


class ActionJournal:
    def __init__(self, name: str = "default", max_entries: int = 200):
        self.name = str(name or "default").strip() or "default"
        self.max_entries = max(20, int(max_entries or 200))
        self._entries: list[ActionJournalEntry] = []

    def commit(self, kind: str, payload: dict[str, Any] | None = None) -> ActionJournalEntry:
        clean_kind = str(kind or "").strip().lower()
        entry = ActionJournalEntry(
            id=str(uuid.uuid4()),
            kind=clean_kind,
            payload=dict(payload) if isinstance(payload, dict) else {},
            status="committed",
            created_at=time.time(),
        )
        self._entries.append(entry)
        if len(self._entries) > self.max_entries:
            self._entries = self._entries[-self.max_entries :]
        return entry

    def append(self, kind: str, payload: dict[str, Any] | None = None) -> ActionJournalEntry:
        return self.commit(kind, payload)

    def pop_last_committed(self) -> ActionJournalEntry | None:
        for index in range(len(self._entries) - 1, -1, -1):
            entry = self._entries[index]
            if str(entry.status).lower() == "committed":
                return self._entries.pop(index)
        return None

    def pop_last_committed_matching(self, predicate) -> ActionJournalEntry | None:
        if not callable(predicate):
            return None
        for index in range(len(self._entries) - 1, -1, -1):
            entry = self._entries[index]
            if str(entry.status).lower() != "committed":
                continue
            try:
                matched = bool(predicate(entry))
            except Exception:
                matched = False
            if matched:
                return self._entries.pop(index)
        return None

    def size(self) -> int:
        return len(self._entries)

    def clear(self):
        self._entries = []
