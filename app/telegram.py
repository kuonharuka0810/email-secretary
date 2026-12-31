"""Forward every mail the secretary sends you to a Telegram chat as well.

Email stays the main channel: Telegram is a best-effort copy, so a failed
Telegram call is logged and never stops the mail from counting as sent.
"""

from __future__ import annotations

import json
import logging
import urllib.request
from collections.abc import Callable

from .mail import Mailer

log = logging.getLogger(__name__)

# Telegram rejects messages longer than 4096 characters.
MAX_CHARS = 4000


def format_message(subject: str, body: str) -> str:
    text = f"{subject}\n\n{body}".strip() if subject else body.strip()
    if len(text) > MAX_CHARS:
        text = text[: MAX_CHARS - 1] + "…"
    return text


def split_message(text: str) -> list[str]:
    """`text` in parts that Telegram accepts, cut at a line end if that does not make a short part."""
    parts = []
    text = text.strip()
    while len(text) > MAX_CHARS:
        cut = text.rfind("\n", 0, MAX_CHARS)
        cut = cut if cut > MAX_CHARS // 2 else MAX_CHARS
        parts.append(text[:cut])
        text = text[cut:].removeprefix("\n")
    return [*parts, text]


def send_telegram(token: str, chat_id: str, text: str, timeout: float = 15) -> None:
    data = json.dumps({"chat_id": chat_id, "text": text}).encode()
    req = urllib.request.Request(
        f"https://api.telegram.org/bot{token}/sendMessage",
        data=data,
        headers={"Content-Type": "application/json"},
    )
    with urllib.request.urlopen(req, timeout=timeout) as resp:
        resp.read()


class TelegramForwardingMailer:
    """Wraps a Mailer: after each successful send, post a copy to Telegram."""

    def __init__(
        self,
        inner: Mailer,
        token: str,
        chat_id: str,
        sender: Callable[[str, str, str], None] = send_telegram,
    ) -> None:
        self.inner = inner
        self.token = token
        self.chat_id = chat_id
        self.sender = sender

    def fetch_new(self):
        return self.inner.fetch_new()

    def send(self, to, subject, body, in_reply_to=None, references=None) -> str:
        message_id = self.inner.send(to, subject, body, in_reply_to=in_reply_to, references=references)
        try:
            self.sender(self.token, self.chat_id, format_message(subject, body))
        except Exception as exc:  # noqa: BLE001 - never let Telegram break mail
            # Do not log the exception text: urllib errors can include the URL with the token.
            log.warning("Telegram forward failed (%s)", type(exc).__name__)
        return message_id
