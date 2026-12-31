"""Everything a tick needs, bundled so tests can swap in fakes."""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

from .config import Settings
from .mail import Mailer
from .store import Store


def utcnow() -> datetime:
    return datetime.now(UTC)


@dataclass
class Deps:
    settings: Settings
    store: Store
    mailer: Mailer
    client: Any  # anthropic.Anthropic, or a fake in tests
    clock: Callable[[], datetime] = utcnow


def build(settings: Settings) -> Deps:
    import anthropic

    client = anthropic.Anthropic() if settings.brain == "api" else None
    return Deps(settings=settings, store=make_store(settings), mailer=make_mailer(settings), client=client)


def make_mailer(settings: Settings) -> Mailer:
    from .mail import FileMailer, SmtpImapMailer

    mailer: Mailer
    if settings.mail_transport == "file":
        Path(settings.data_dir).mkdir(parents=True, exist_ok=True)
        mailer = FileMailer(str(Path(settings.data_dir) / "outbox.jsonl"))
    else:
        mailer = SmtpImapMailer(settings)
    if settings.telegram_bot_token and settings.telegram_chat_id:
        from .telegram import TelegramForwardingMailer

        mailer = TelegramForwardingMailer(mailer, settings.telegram_bot_token, settings.telegram_chat_id)
    return mailer


def make_store(settings: Settings) -> Store:
    if settings.store == "memory":
        from .store import MemoryStore

        return MemoryStore()
    if settings.store == "sqlite":
        from .sqlite_store import SqliteStore

        return SqliteStore(Path(settings.data_dir) / "secretary.db")
    from .firestore_store import FirestoreStore

    return FirestoreStore(settings.user_id)
