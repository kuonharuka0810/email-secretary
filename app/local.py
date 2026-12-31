"""Try the secretary in a terminal: real Claude, fake mailbox, in-memory store.

    ANTHROPIC_API_KEY=... python -m app.local

Type a message to "email" the secretary. Commands:
    /wait 90      move the clock forward 90 minutes (timers fire)
    /timers       show active timers
    /memory       list memory files
    /quit
"""

from __future__ import annotations

import logging
from datetime import timedelta

import anthropic

from .config import Settings
from .deps import Deps, utcnow
from .mail import FakeMailer, IncomingMail
from .store import MemoryStore
from .tick import tick
from .timers import fmt_local


def main() -> None:
    logging.basicConfig(level=logging.WARNING)
    settings = Settings(owner_email="me@example.com", agent_email="secretary@example.com", store="memory")
    offset = timedelta()
    mailer, store = FakeMailer(), MemoryStore()
    deps = Deps(settings, store, mailer, anthropic.Anthropic(), clock=lambda: utcnow() + offset)
    n = 0

    def show_sent(start: int) -> None:
        for mail in mailer.sent[start:]:
            print(f"\n📧 {mail['subject']}\n{mail['body']}\n")

    print("輸入訊息寄給秘書；/wait 分鐘、/timers、/memory、/quit")
    while True:
        try:
            line = input(f"[{fmt_local(deps.clock(), settings.timezone)}] > ").strip()
        except EOFError:
            break
        if not line:
            continue
        if line == "/quit":
            break
        if line == "/timers":
            for t in store.active_timers():
                print(
                    f"  {t['id']} {fmt_local(t['due_at'], settings.timezone)} {t.get('cron') or ''} {t['note']}"
                )
            continue
        if line == "/memory":
            for path in store.list_memory():
                print(f"--- {path}\n{store.read_memory(path)}")
            continue
        if line.startswith("/wait"):
            minutes = int(line.split()[1]) if len(line.split()) > 1 else 60
            offset += timedelta(minutes=minutes)
        else:
            n += 1
            last = mailer.sent[-1] if mailer.sent else None
            mailer.inbox.append(
                IncomingMail(
                    message_id=f"<local-{n}@example.com>",
                    sender=settings.owner_email,
                    subject=last["subject"] if last else "待辦",
                    body=line,
                    in_reply_to=last["message_id"] if last else None,
                    authenticated=True,
                )
            )
        start = len(mailer.sent)
        summary = tick(deps)
        show_sent(start)
        if not mailer.sent[start:]:
            print(f"（沒有寄信：{summary['runs'] or '沒有要處理的事件'}）")


if __name__ == "__main__":
    main()
