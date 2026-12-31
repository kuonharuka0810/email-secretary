"""Firestore backend for `Store`.

Layout, all under `users/{user_id}`:
  events/{id}      the event inbox
  timers/{id}      follow-ups and schedules
  sessions/{id}    conversation transcript per email thread
  links/{hash}     email Message-ID -> session id
  memory/{hash}    memory files ({path, content})
  runs/{id}        one row per agent run
  (the user doc itself holds the worker lease)
"""

from __future__ import annotations

import hashlib
from datetime import datetime, timedelta

from google.api_core.exceptions import AlreadyExists
from google.cloud import firestore

from .store import Store


def _key(text: str) -> str:
    return hashlib.sha256(text.encode()).hexdigest()[:40]


class FirestoreStore(Store):
    def __init__(self, user_id: str, client: firestore.Client | None = None) -> None:
        self.db = client or firestore.Client()
        self.user = self.db.collection("users").document(user_id)

    def _col(self, name: str):
        return self.user.collection(name)

    # --- events ---
    def add_event(self, event: dict) -> bool:
        try:
            self._col("events").document(event["id"]).create(event)
            return True
        except AlreadyExists:
            return False

    def events_with_status(self, status: str) -> list[dict]:
        docs = self._col("events").where(filter=firestore.FieldFilter("status", "==", status)).stream()
        return sorted((d.to_dict() for d in docs), key=lambda e: e["created_at"])

    def update_event(self, event_id: str, fields: dict) -> None:
        self._col("events").document(event_id).update(fields)

    # --- timers ---
    def add_timer(self, timer: dict) -> None:
        self._col("timers").document(timer["id"]).set(timer)

    def active_timers(self) -> list[dict]:
        docs = self._col("timers").where(filter=firestore.FieldFilter("status", "==", "active")).stream()
        return sorted((d.to_dict() for d in docs), key=lambda t: t["due_at"])

    def update_timer(self, timer_id: str, fields: dict) -> None:
        self._col("timers").document(timer_id).update(fields)

    def get_timer(self, timer_id: str) -> dict | None:
        snap = self._col("timers").document(timer_id).get()
        return snap.to_dict() if snap.exists else None

    # --- sessions ---
    def get_session(self, session_id: str) -> dict | None:
        snap = self._col("sessions").document(session_id).get()
        return snap.to_dict() if snap.exists else None

    def save_session(self, session: dict) -> None:
        self._col("sessions").document(session["id"]).set(session)

    def link_message(self, message_id: str, session_id: str) -> None:
        self._col("links").document(_key(message_id)).set(
            {"message_id": message_id, "session_id": session_id}
        )

    def session_for_message(self, message_id: str) -> str | None:
        snap = self._col("links").document(_key(message_id)).get()
        return snap.to_dict()["session_id"] if snap.exists else None

    # --- memory ---
    def read_memory(self, path: str) -> str | None:
        snap = self._col("memory").document(_key(path)).get()
        return snap.to_dict()["content"] if snap.exists else None

    def write_memory(self, path: str, content: str) -> None:
        self._col("memory").document(_key(path)).set({"path": path, "content": content})

    def delete_memory(self, path: str) -> None:
        self._col("memory").document(_key(path)).delete()

    def list_memory(self) -> list[str]:
        return sorted(d.to_dict()["path"] for d in self._col("memory").stream())

    # --- lease ---
    def acquire_lease(self, owner: str, now: datetime, ttl_seconds: int) -> bool:
        ref = self.user

        @firestore.transactional
        def take(tx) -> bool:
            snap = ref.get(transaction=tx)
            lease = (snap.to_dict() or {}).get("lease") if snap.exists else None
            if lease and lease["owner"] != owner and lease["until"] > now:
                return False
            tx.set(
                ref, {"lease": {"owner": owner, "until": now + timedelta(seconds=ttl_seconds)}}, merge=True
            )
            return True

        return take(self.db.transaction())

    def release_lease(self, owner: str) -> None:
        ref = self.user

        @firestore.transactional
        def drop(tx) -> None:
            snap = ref.get(transaction=tx)
            lease = (snap.to_dict() or {}).get("lease") if snap.exists else None
            if lease and lease["owner"] == owner:
                tx.update(ref, {"lease": firestore.DELETE_FIELD})

        drop(self.db.transaction())

    # --- runs ---
    def record_run(self, run: dict) -> None:
        self._col("runs").document(run["id"]).set(run)
