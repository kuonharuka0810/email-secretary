"""Sending mail to the owner inside a session's email thread."""

from __future__ import annotations

from datetime import datetime

from . import memory, timers
from .config import Settings
from .mail import Mailer
from .store import Store


def send_in_session(
    store: Store,
    mailer: Mailer,
    settings: Settings,
    session: dict,
    now: datetime,
    body: str,
    subject: str | None = None,
) -> str:
    """Reply in the session's thread, or start one. Returns the subject used."""
    thread = session.setdefault("thread", {})
    if thread.get("channel") == "telegram" and settings.telegram_bot_token and settings.telegram_chat_id:
        # A conversation started on Telegram is answered on Telegram, not by email.
        from .telegram import send_telegram, split_message

        result, parts = "Telegram", split_message(body)
        for n, part in enumerate(parts):
            try:
                send_telegram(settings.telegram_bot_token, settings.telegram_chat_id, part)
            except OSError:
                if n == 0:
                    raise
                result = f"Telegram，但只送達前 {n} 段，共 {len(parts)} 段；請從這裡接著重寄：{part[:60]}"
                break
        memory.append_reported(store, timers.fmt_local(now, settings.timezone), "Telegram", body)
        return result
    # A run started by timers can hold several reminders: each subject gets its own thread.
    # Later runs, such as a follow-up, stay in the last one unless they give the subject of another.
    topic = (subject or "").strip().removeprefix("Re: ")
    for started in session.get("reminders", []):
        if started["subject"] == topic and not set(started["references"]) & set(thread.get("references", [])):
            thread = session["thread"] = started
            break
    other_topic = thread.get("started_at") == now.isoformat() and topic and topic != thread["subject"]
    if thread.get("last_message_id") and not other_topic:
        base = thread.get("subject") or subject or "提醒"
        subj = base if base.lower().startswith("re:") else f"Re: {base}"
        message_id = mailer.send(
            settings.owner_email,
            subj,
            body,
            in_reply_to=thread["last_message_id"],
            references=thread.get("references", []),
        )
    else:
        subj = (subject or "提醒").strip()
        thread["subject"] = subj
        thread["references"] = []
        thread["started_at"] = now.isoformat()
        message_id = mailer.send(settings.owner_email, subj, body)
    thread["references"] = [*thread.get("references", []), message_id][-20:]
    thread["last_message_id"] = message_id
    if thread.get("started_at") == now.isoformat():
        others = [t for t in session.get("reminders", []) if t["subject"] != thread["subject"]]
        session["reminders"] = [*others, dict(thread)]
    store.link_message(message_id, session["id"])
    memory.append_reported(store, timers.fmt_local(now, settings.timezone), subj, body)
    return subj
