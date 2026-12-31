"""The worker: one at a time, pull pending events and run the agent on them."""

from __future__ import annotations

import json
import logging
import traceback
from datetime import datetime

from . import memory
from .agent import Run
from .brain_cc import ClaudeCodeRun
from .deps import Deps
from .store import new_id

log = logging.getLogger(__name__)

MAX_SESSION_BYTES = 600_000


def _group(events: list[dict]) -> list[tuple[str | None, list[dict]]]:
    """Batch events per session; all events with no session share one new session."""
    groups: dict[str | None, list[dict]] = {}
    for ev in events:
        groups.setdefault(ev.get("session_id"), []).append(ev)
    return list(groups.items())


def _new_session(now: datetime, thread: dict | None = None, session_id: str | None = None) -> dict:
    return {
        "id": session_id or new_id(),
        "created_at": now,
        "messages": [],
        "thread": dict(thread or {}),
    }


def _load_session(deps: Deps, session_id: str | None, now: datetime) -> dict:
    from .telegram_inbox import SESSION_ID as TELEGRAM_SESSION

    session = deps.store.get_session(session_id) if session_id else None
    if session is None and session_id == TELEGRAM_SESSION:
        # The one ongoing Telegram conversation: replies go back to Telegram.
        return _new_session(now, {"channel": "telegram"}, TELEGRAM_SESSION)
    if session is None:
        return _new_session(now)
    messages = session.get("messages", [])
    too_big = len(json.dumps(messages, default=str)) > MAX_SESSION_BYTES  # Firestore docs cap at 1 MiB
    if len(messages) > deps.settings.max_session_messages or too_big:
        # Too long to keep resending: start fresh but stay in the same email thread.
        # Anything that matters should already be in memory files.
        log.info("rolling over session %s", session_id)
        keep_id = session_id if session_id == TELEGRAM_SESSION else None
        return _new_session(now, session.get("thread"), keep_id)
    return session


def _attach_mail(deps: Deps, session: dict, events: list[dict]) -> None:
    """Point the session's email thread at the newest incoming mail."""
    for ev in events:
        if ev["source"] != "email":
            continue
        p = ev["payload"]
        thread = session.setdefault("thread", {})
        thread.pop("started_at", None)
        if not set(p.get("references", [])) & set(thread.get("references", [])):
            # A new mail, or an answer to another reminder of this session than the last one.
            thread["subject"] = p.get("subject") or "提醒"
            thread["references"] = []
        mid = p.get("message_id")
        if mid:
            refs = [r for r in [*p.get("references", []), *thread.get("references", [])] if r != mid]
            thread["references"] = list(dict.fromkeys([*refs, mid]))[-20:]
            thread["last_message_id"] = mid
            deps.store.link_message(mid, session["id"])


def run_group(deps: Deps, session_id: str | None, events: list[dict], now: datetime) -> dict:
    store = deps.store
    ids = [e["id"] for e in events]
    for ev in events:
        store.update_event(ev["id"], {"status": "processing", "attempts": ev.get("attempts", 0) + 1})

    session = _load_session(deps, session_id, now)
    run = {"id": new_id(), "started_at": now, "event_ids": ids, "session_id": session["id"]}
    try:
        _attach_mail(deps, session, events)
        if deps.settings.brain == "claude-code":
            brain = ClaudeCodeRun(deps.settings, store, session, now)
            result = brain.execute(events)
            session = brain.session
        else:
            result = Run(deps.client, store, deps.mailer, deps.settings, session, now).execute(events)
        run.update(outcome=result.outcome, emails_sent=result.emails_sent, usage=result.usage)
        for ev in events:
            store.update_event(ev["id"], {"status": "done", "session_id": session["id"]})
    except Exception as exc:
        log.exception("run failed")
        run.update(outcome="error", error="".join(traceback.format_exception_only(exc)).strip())
        for ev in events:
            attempts = ev.get("attempts", 0) + 1
            status = "failed" if attempts >= deps.settings.max_event_attempts else "pending"
            store.update_event(ev["id"], {"status": status})
    finally:
        if deps.settings.brain == "claude-code":
            # Another process (the MCP server) may have updated it during the run.
            session = store.get_session(session["id"]) or session
        store.save_session(session)
        run["ended_at"] = deps.clock()
        store.record_run(run)
    return run


def run_once(deps: Deps, now: datetime) -> list[dict]:
    store = deps.store
    if not store.events_with_status("pending") and not store.events_with_status("processing"):
        return []  # nothing to do: skip the lease write entirely
    owner = new_id()
    if not store.acquire_lease(owner, now, deps.settings.lease_seconds):
        log.info("another worker holds the lease")
        return []
    try:
        # We hold the only lease, so anything still "processing" was left by a dead worker.
        for ev in store.events_with_status("processing"):
            store.update_event(ev["id"], {"status": "pending"})
        memory.ensure_defaults(store)
        return [run_group(deps, sid, evs, now) for sid, evs in _group(store.events_with_status("pending"))]
    finally:
        store.release_lease(owner)
