"""Durable state behind the agent: inbox, timers, sessions, memory, runs.

`Store` is the interface the rest of the code uses. `MemoryStore` keeps
everything in process (tests, local runs); `FirestoreStore` in
`firestore_store.py` is the production backend.

Every record is a plain dict so both backends store the same shape.
"""

from __future__ import annotations

import copy
import hashlib
import threading
import uuid
from abc import ABC, abstractmethod
from datetime import datetime, timedelta


def event_id(source: str, source_id: str) -> str:
    """Deterministic id, so the same upstream event is stored only once."""
    return hashlib.sha256(f"{source}:{source_id}".encode()).hexdigest()[:32]


def new_id() -> str:
    return uuid.uuid4().hex


class Store(ABC):
    # --- event inbox -------------------------------------------------------
    @abstractmethod
    def add_event(self, event: dict) -> bool:
        """Insert `event` (must carry `id`). Returns False if it already exists."""

    @abstractmethod
    def events_with_status(self, status: str) -> list[dict]:
        """Events in `status`, oldest first."""

    @abstractmethod
    def update_event(self, event_id: str, fields: dict) -> None: ...

    # --- timers ------------------------------------------------------------
    @abstractmethod
    def add_timer(self, timer: dict) -> None: ...

    @abstractmethod
    def active_timers(self) -> list[dict]:
        """Active timers, soonest first."""

    @abstractmethod
    def update_timer(self, timer_id: str, fields: dict) -> None: ...

    @abstractmethod
    def get_timer(self, timer_id: str) -> dict | None: ...

    # --- sessions ----------------------------------------------------------
    @abstractmethod
    def get_session(self, session_id: str) -> dict | None: ...

    @abstractmethod
    def save_session(self, session: dict) -> None: ...

    @abstractmethod
    def link_message(self, message_id: str, session_id: str) -> None:
        """Remember which session an email Message-ID belongs to."""

    @abstractmethod
    def session_for_message(self, message_id: str) -> str | None: ...

    # --- memory files --------------------------------------------------------
    @abstractmethod
    def read_memory(self, path: str) -> str | None: ...

    @abstractmethod
    def write_memory(self, path: str, content: str) -> None: ...

    @abstractmethod
    def delete_memory(self, path: str) -> None: ...

    @abstractmethod
    def list_memory(self) -> list[str]: ...

    # --- worker lease ----------------------------------------------------------
    @abstractmethod
    def acquire_lease(self, owner: str, now: datetime, ttl_seconds: int) -> bool:
        """Take the single-worker lease unless someone else holds a live one."""

    @abstractmethod
    def release_lease(self, owner: str) -> None: ...

    # --- run log -----------------------------------------------------------
    @abstractmethod
    def record_run(self, run: dict) -> None: ...


class MemoryStore(Store):
    def __init__(self) -> None:
        self._lock = threading.Lock()
        self.events: dict[str, dict] = {}
        self.timers: dict[str, dict] = {}
        self.sessions: dict[str, dict] = {}
        self.message_links: dict[str, str] = {}
        self.memory: dict[str, str] = {}
        self.runs: list[dict] = []
        self.lease: dict | None = None

    def add_event(self, event: dict) -> bool:
        with self._lock:
            if event["id"] in self.events:
                return False
            self.events[event["id"]] = copy.deepcopy(event)
            return True

    def events_with_status(self, status: str) -> list[dict]:
        found = [copy.deepcopy(e) for e in self.events.values() if e["status"] == status]
        return sorted(found, key=lambda e: e["created_at"])

    def update_event(self, event_id: str, fields: dict) -> None:
        self.events[event_id].update(copy.deepcopy(fields))

    def add_timer(self, timer: dict) -> None:
        self.timers[timer["id"]] = copy.deepcopy(timer)

    def active_timers(self) -> list[dict]:
        found = [copy.deepcopy(t) for t in self.timers.values() if t["status"] == "active"]
        return sorted(found, key=lambda t: t["due_at"])

    def update_timer(self, timer_id: str, fields: dict) -> None:
        self.timers[timer_id].update(copy.deepcopy(fields))

    def get_timer(self, timer_id: str) -> dict | None:
        t = self.timers.get(timer_id)
        return copy.deepcopy(t) if t else None

    def get_session(self, session_id: str) -> dict | None:
        s = self.sessions.get(session_id)
        return copy.deepcopy(s) if s else None

    def save_session(self, session: dict) -> None:
        self.sessions[session["id"]] = copy.deepcopy(session)

    def link_message(self, message_id: str, session_id: str) -> None:
        self.message_links[message_id] = session_id

    def session_for_message(self, message_id: str) -> str | None:
        return self.message_links.get(message_id)

    def read_memory(self, path: str) -> str | None:
        return self.memory.get(path)

    def write_memory(self, path: str, content: str) -> None:
        self.memory[path] = content

    def delete_memory(self, path: str) -> None:
        self.memory.pop(path, None)

    def list_memory(self) -> list[str]:
        return sorted(self.memory)

    def acquire_lease(self, owner: str, now: datetime, ttl_seconds: int) -> bool:
        with self._lock:
            lease = self.lease
            if lease and lease["owner"] != owner and lease["until"] > now:
                return False
            self.lease = {"owner": owner, "until": now + timedelta(seconds=ttl_seconds)}
            return True

    def release_lease(self, owner: str) -> None:
        with self._lock:
            if self.lease and self.lease["owner"] == owner:
                self.lease = None

    def record_run(self, run: dict) -> None:
        self.runs.append(copy.deepcopy(run))
