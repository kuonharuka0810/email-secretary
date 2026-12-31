"""SQLite backend for `Store`, for running on your own computer.

One file holds everything. The daemon and the MCP server (a separate
process started by Claude Code) both open it, so every call uses its own
short connection and WAL mode lets them read and write side by side.
"""

from __future__ import annotations

import json
import sqlite3
from contextlib import contextmanager
from datetime import datetime, timedelta
from pathlib import Path

from .store import Store

TABLES = ("events", "timers", "sessions", "links", "memory", "runs", "meta")


def _encode(value):
    if isinstance(value, datetime):
        return {"$dt": value.isoformat()}
    if isinstance(value, dict):
        return {k: _encode(v) for k, v in value.items()}
    if isinstance(value, list | tuple):
        return [_encode(v) for v in value]
    return value


def _decode(value):
    if isinstance(value, dict):
        if set(value) == {"$dt"}:
            return datetime.fromisoformat(value["$dt"])
        return {k: _decode(v) for k, v in value.items()}
    if isinstance(value, list):
        return [_decode(v) for v in value]
    return value


def _dumps(doc: dict) -> str:
    return json.dumps(_encode(doc), ensure_ascii=False)


def _loads(text: str) -> dict:
    return _decode(json.loads(text))


class SqliteStore(Store):
    def __init__(self, path: str | Path) -> None:
        self.path = str(path)
        Path(self.path).parent.mkdir(parents=True, exist_ok=True)
        with self._db() as db:
            db.execute("PRAGMA journal_mode=WAL")
            for table in TABLES:
                db.execute(f"CREATE TABLE IF NOT EXISTS {table} (id TEXT PRIMARY KEY, doc TEXT NOT NULL)")

    @contextmanager
    def _db(self):
        db = sqlite3.connect(self.path, timeout=30, isolation_level=None)
        try:
            yield db
        finally:
            db.close()

    # --- generic helpers ---
    def _get(self, table: str, key: str) -> dict | None:
        with self._db() as db:
            row = db.execute(f"SELECT doc FROM {table} WHERE id = ?", (key,)).fetchone()
        return _loads(row[0]) if row else None

    def _put(self, table: str, key: str, doc: dict) -> None:
        with self._db() as db:
            db.execute(f"INSERT OR REPLACE INTO {table} (id, doc) VALUES (?, ?)", (key, _dumps(doc)))

    def _all(self, table: str) -> list[dict]:
        with self._db() as db:
            return [_loads(r[0]) for r in db.execute(f"SELECT doc FROM {table}")]

    def _merge(self, table: str, key: str, fields: dict) -> None:
        with self._db() as db:
            db.execute("BEGIN IMMEDIATE")
            row = db.execute(f"SELECT doc FROM {table} WHERE id = ?", (key,)).fetchone()
            if row is None:
                db.execute("ROLLBACK")
                raise KeyError(f"{table}/{key}")
            doc = _loads(row[0]) | fields
            db.execute(f"UPDATE {table} SET doc = ? WHERE id = ?", (_dumps(doc), key))
            db.execute("COMMIT")

    # --- events ---
    def add_event(self, event: dict) -> bool:
        with self._db() as db:
            cur = db.execute(
                "INSERT OR IGNORE INTO events (id, doc) VALUES (?, ?)", (event["id"], _dumps(event))
            )
            return cur.rowcount == 1

    def events_with_status(self, status: str) -> list[dict]:
        found = [e for e in self._all("events") if e["status"] == status]
        return sorted(found, key=lambda e: e["created_at"])

    def update_event(self, event_id: str, fields: dict) -> None:
        self._merge("events", event_id, fields)

    # --- timers ---
    def add_timer(self, timer: dict) -> None:
        self._put("timers", timer["id"], timer)

    def active_timers(self) -> list[dict]:
        found = [t for t in self._all("timers") if t["status"] == "active"]
        return sorted(found, key=lambda t: t["due_at"])

    def update_timer(self, timer_id: str, fields: dict) -> None:
        self._merge("timers", timer_id, fields)

    def get_timer(self, timer_id: str) -> dict | None:
        return self._get("timers", timer_id)

    # --- sessions ---
    def get_session(self, session_id: str) -> dict | None:
        return self._get("sessions", session_id)

    def save_session(self, session: dict) -> None:
        self._put("sessions", session["id"], session)

    def link_message(self, message_id: str, session_id: str) -> None:
        self._put("links", message_id, {"session_id": session_id})

    def session_for_message(self, message_id: str) -> str | None:
        doc = self._get("links", message_id)
        return doc["session_id"] if doc else None

    # --- memory ---
    def read_memory(self, path: str) -> str | None:
        doc = self._get("memory", path)
        return doc["content"] if doc else None

    def write_memory(self, path: str, content: str) -> None:
        self._put("memory", path, {"content": content})

    def delete_memory(self, path: str) -> None:
        with self._db() as db:
            db.execute("DELETE FROM memory WHERE id = ?", (path,))

    def list_memory(self) -> list[str]:
        with self._db() as db:
            return sorted(r[0] for r in db.execute("SELECT id FROM memory"))

    # --- lease ---
    def acquire_lease(self, owner: str, now: datetime, ttl_seconds: int) -> bool:
        with self._db() as db:
            db.execute("BEGIN IMMEDIATE")
            row = db.execute("SELECT doc FROM meta WHERE id = 'lease'").fetchone()
            lease = _loads(row[0]) if row else None
            if lease and lease["owner"] != owner and lease["until"] > now:
                db.execute("ROLLBACK")
                return False
            doc = {"owner": owner, "until": now + timedelta(seconds=ttl_seconds)}
            db.execute("INSERT OR REPLACE INTO meta (id, doc) VALUES ('lease', ?)", (_dumps(doc),))
            db.execute("COMMIT")
            return True

    def release_lease(self, owner: str) -> None:
        with self._db() as db:
            db.execute("BEGIN IMMEDIATE")
            row = db.execute("SELECT doc FROM meta WHERE id = 'lease'").fetchone()
            if row and _loads(row[0])["owner"] == owner:
                db.execute("DELETE FROM meta WHERE id = 'lease'")
            db.execute("COMMIT")

    # --- runs ---
    def record_run(self, run: dict) -> None:
        self._put("runs", run["id"], run)
