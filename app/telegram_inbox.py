"""Take commands from your Telegram bot, the same way the secretary takes email.

A background thread long-polls the Bot API (getUpdates). Only text messages
from TELEGRAM_CHAT_ID, sent in your private chat with the bot, are accepted;
everything else is dropped. Each message becomes a pending event in one
continuing Telegram session, and the daemon is woken to run it. The
secretary's replies in that session go back to Telegram instead of email.
"""

from __future__ import annotations

import json
import logging
import threading
import urllib.request
from collections.abc import Callable
from datetime import UTC, datetime
from pathlib import Path

from .config import Settings
from .store import Store, event_id

log = logging.getLogger(__name__)

SESSION_ID = "telegram"
POLL_TIMEOUT = 50
MAX_TEXT_CHARS = 8000

GetUpdates = Callable[[int, int], list]


def make_get_updates(token: str) -> GetUpdates:
    def get_updates(offset: int, timeout: int) -> list:
        query = f"offset={offset}&timeout={timeout}&allowed_updates=%5B%22message%22%5D"
        url = f"https://api.telegram.org/bot{token}/getUpdates?{query}"
        with urllib.request.urlopen(url, timeout=timeout + 15) as resp:
            data = json.loads(resp.read().decode("utf-8"))
        return data.get("result", []) if data.get("ok") else []

    return get_updates


def accept(update: dict, chat_id: str) -> str | None:
    """The message text if it is a text message from the owner's private chat."""
    msg = update.get("message") or {}
    chat = msg.get("chat") or {}
    sender = msg.get("from") or {}
    if str(chat.get("id")) != str(chat_id) or str(sender.get("id")) != str(chat_id):
        if msg:
            log.warning("ignored Telegram message from chat %s", chat.get("id"))
        return None
    if chat.get("type") != "private" or not isinstance(msg.get("text"), str):
        return None
    return msg["text"][:MAX_TEXT_CHARS]


def ingest(store: Store, updates: list, chat_id: str, now: datetime) -> tuple[int, int]:
    """Add events for accepted messages. Returns (events added, next offset)."""
    added, offset = 0, 0
    for up in updates:
        offset = max(offset, int(up.get("update_id", 0)) + 1)
        text = accept(up, chat_id)
        if text is None:
            continue
        added += store.add_event(
            {
                "id": event_id("telegram", str(up["update_id"])),
                "source": "telegram",
                "session_id": SESSION_ID,
                "status": "pending",
                "attempts": 0,
                "created_at": now,
                # A message forwarded to the bot comes from the owner, but someone else wrote it.
                "payload": {"text": text, "forwarded": "forward_origin" in up["message"]},
            }
        )
    return added, offset


class TelegramInbox(threading.Thread):
    def __init__(
        self, settings: Settings, store: Store, wake: threading.Event, get_updates: GetUpdates | None = None
    ) -> None:
        super().__init__(name="telegram-inbox", daemon=True)
        self.s = settings
        self.store = store
        self.wake = wake
        self.stop_event = threading.Event()
        self.get_updates = get_updates or make_get_updates(settings.telegram_bot_token)
        self.offset_file = Path(settings.data_dir) / "telegram-offset.txt"

    def stop(self) -> None:
        self.stop_event.set()

    def _offset(self) -> int:
        try:
            return int(self.offset_file.read_text().strip())
        except (OSError, ValueError):
            return 0

    def run_once(self, timeout: int = POLL_TIMEOUT) -> int:
        offset = self._offset()
        updates = self.get_updates(offset, timeout)
        added, nxt = ingest(self.store, updates, self.s.telegram_chat_id, datetime.now(UTC))
        if nxt > offset:
            self.offset_file.write_text(str(nxt))
        if added:
            log.info("Telegram message received")
            self.wake.set()
        return added

    def run(self) -> None:
        log.info("Telegram inbox started")
        backoff = 5
        while not self.stop_event.is_set():
            try:
                self.run_once()
                backoff = 5
            except Exception as exc:  # noqa: BLE001 - nothing restarts this thread if it dies
                # Never log the exception text: the URL contains the bot token.
                log.warning("Telegram poll failed (%s), retrying in %ss", type(exc).__name__, backoff)
                self.stop_event.wait(backoff)
                backoff = min(backoff * 2, 300)
