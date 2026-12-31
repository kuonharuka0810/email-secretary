"""Timers: follow-ups the agent sets for itself, and recurring schedules.

A timer never starts a run on its own. Each tick, `fire_due` turns due
timers into inbox events, then marks follow-ups done or advances schedules.
"""

from __future__ import annotations

from datetime import UTC, datetime, timedelta
from zoneinfo import ZoneInfo

from croniter import croniter

from .store import Store, event_id, new_id


class TimerError(ValueError):
    pass


def to_local(dt: datetime, tz: str) -> datetime:
    return dt.astimezone(ZoneInfo(tz))


def fmt_local(dt: datetime, tz: str) -> str:
    return to_local(dt, tz).strftime("%Y-%m-%d %H:%M")


def parse_local(at: str, tz: str) -> datetime:
    """Parse an ISO time; a time without an offset is read in the user's zone."""
    try:
        dt = datetime.fromisoformat(at.strip())
    except ValueError as exc:
        raise TimerError(f"無法解析時間：{at!r}，請用 ISO 格式，例如 2026-11-21T09:00") from exc
    if dt.tzinfo is None:
        dt = dt.replace(tzinfo=ZoneInfo(tz))
    return dt.astimezone(UTC)


def next_cron(expr: str, after: datetime, tz: str) -> datetime:
    if not croniter.is_valid(expr):
        raise TimerError(f"無效的 cron 表達式：{expr!r}")
    local = croniter(expr, to_local(after, tz)).get_next(datetime)
    return local.astimezone(UTC)


def create_timer(
    store: Store,
    tz: str,
    now: datetime,
    note: str,
    at: str | None = None,
    cron: str | None = None,
    follow_up: bool = False,
    session_id: str | None = None,
) -> dict:
    if bool(at) == bool(cron):
        raise TimerError("at 與 cron 必須擇一提供")
    if not note.strip():
        raise TimerError("note 不可為空")
    if at:
        due = parse_local(at, tz)
        if due < now - timedelta(minutes=1):
            raise TimerError(f"時間已經過去：{fmt_local(due, tz)}")
    else:
        due = next_cron(cron, now, tz)
    timer = {
        "id": new_id()[:12],
        "note": note.strip(),
        "due_at": due,
        "cron": cron,
        "follow_up": bool(follow_up),
        "session_id": session_id if follow_up else None,
        "status": "active",
        "created_at": now,
    }
    store.add_timer(timer)
    return timer


def fire_due(store: Store, tz: str, now: datetime) -> int:
    """Move every due timer into the inbox. Returns how many fired."""
    fired = 0
    for timer in store.active_timers():
        due = timer["due_at"]
        if due > now:
            break
        store.add_event(
            {
                "id": event_id("timer", f"{timer['id']}@{due.isoformat()}"),
                "source": "timer",
                "session_id": timer.get("session_id"),
                "status": "pending",
                "attempts": 0,
                "created_at": now,
                "payload": {
                    "timer_id": timer["id"],
                    "note": timer["note"],
                    "cron": timer.get("cron"),
                    "due_local": fmt_local(due, tz),
                },
            }
        )
        if timer.get("cron"):
            # Skip any occurrences missed while asleep; fire once, then move on.
            store.update_timer(timer["id"], {"due_at": next_cron(timer["cron"], max(now, due), tz)})
        else:
            store.update_timer(timer["id"], {"status": "done"})
        fired += 1
    return fired
