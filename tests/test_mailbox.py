"""Reading the mailbox: every mail is taken in once, whatever breaks on the way."""

from __future__ import annotations

import socket
import threading
import time
from datetime import UTC, datetime

import pytest

from app import mail as mail_module
from app.config import Settings
from app.inbox import ingest_mail
from app.mail import SmtpImapMailer, gmail_message_id

from .conftest import OWNER

NOW = datetime(2026, 12, 11, tzinfo=UTC)
SETTINGS = Settings(owner_email=OWNER, agent_email="bot@example.com", mail_password="x")


def raw(n: int, mid: bool = True) -> bytes:
    auth = "Authentication-Results: mx.google.com; dmarc=pass header.from=example.com\r\n"
    message_id = f"Message-ID: <{n}@example.com>\r\n" if mid else ""
    return f"{auth}From: {OWNER}\r\nSubject: s{n}\r\n{message_id}\r\nremind me {n}\r\n".encode()


class Mailbox:
    """An IMAP server's side: flags outlive the connection, and only PEEK leaves them alone."""

    def __init__(self, *mails: bytes) -> None:
        self.mails = {str(i).encode(): m for i, m in enumerate(mails, 1)}
        self.seen: set[bytes] = set()
        self.fail: dict[tuple[str, bytes], object] = {}  # (command, number): raised or returned once

    def __call__(self, host, timeout=None):
        return self

    def __enter__(self):
        return self

    def __exit__(self, *exc):
        return None

    def login(self, user, password): ...

    def select(self, name): ...

    def search(self, charset, what):
        return "OK", [b" ".join(n for n in self.mails if n not in self.seen)]

    def _maybe_fail(self, command, num):
        problem = self.fail.pop((command, num), None)
        if isinstance(problem, Exception):
            raise problem
        return problem

    def fetch(self, num, what):
        self._maybe_fail("fetch", num)
        if "PEEK" not in what:
            self.seen.add(num)
        return "OK", [(num + b" (BODY[] {9}", self.mails[num]), b")"]

    def store(self, num, command, flags):
        if answer := self._maybe_fail("store", num):
            return answer, [None]
        assert (command, flags) == ("+FLAGS", "(\\Seen)")
        self.seen.add(num)
        return "OK", [None]


@pytest.fixture
def mailbox(monkeypatch):
    box = Mailbox(raw(1), raw(2), raw(3))
    monkeypatch.setattr(mail_module.imaplib, "IMAP4_SSL", box)
    return box


def ingest(store) -> int:
    return ingest_mail(store, SmtpImapMailer(SETTINGS), SETTINGS, NOW)


def bodies(store, status="pending") -> list[str]:
    return sorted(e["payload"]["body"] for e in store.events_with_status(status))


ALL = ["remind me 1", "remind me 2", "remind me 3"]


def test_mail_is_marked_read_after_it_is_stored(mailbox, store):
    assert ingest(store) == 3 and bodies(store) == ALL
    assert mailbox.seen == {b"1", b"2", b"3"}
    assert ingest(store) == 0


def test_lost_connection_does_not_lose_mail(mailbox, store):
    mailbox.fail["fetch", b"2"] = OSError("connection lost")
    with pytest.raises(OSError):
        ingest(store)
    assert bodies(store) == ALL[:1] and mailbox.seen == {b"1"}
    assert ingest(store) == 2 and bodies(store) == ALL


@pytest.mark.parametrize("mid", [True, False])
@pytest.mark.parametrize("problem", [OSError("connection lost"), "NO"])
def test_stored_but_not_marked_read_is_handled_once(mailbox, store, mid, problem):
    mailbox.mails = {b"1": raw(1, mid)}
    mailbox.fail["store", b"1"] = problem
    if problem == "NO":
        ingest(store)
    else:
        with pytest.raises(OSError):
            ingest(store)
    assert mailbox.seen == set()
    [event] = store.events_with_status("pending")
    store.update_event(event["id"], {"status": "done"})  # answered before the next round

    assert ingest(store) == 0 and mailbox.seen == {b"1"}
    assert store.events_with_status("pending") == [] and bodies(store, "done") == ALL[:1]


def test_mail_that_could_not_be_stored_stays_unread(mailbox, store, monkeypatch):
    add_event, broken = store.add_event, True

    def failing(event):
        if broken and event["payload"]["body"] == "remind me 1":
            raise RuntimeError("database is locked")
        return add_event(event)

    monkeypatch.setattr(store, "add_event", failing)
    assert ingest(store) == 2 and bodies(store) == ALL[1:]  # one bad mail does not hold up the rest
    assert mailbox.seen == {b"2", b"3"}
    broken = False
    assert ingest(store) == 1 and bodies(store) == ALL


def test_unreadable_mail_is_skipped_for_good(mailbox, store, monkeypatch):
    parse = mail_module.parse_mail

    def failing(data, server=""):
        if data == raw(1):
            raise ValueError("broken")
        return parse(data, server)

    monkeypatch.setattr(mail_module, "parse_mail", failing)
    assert ingest(store) == 2 and mailbox.seen == {b"1", b"2", b"3"}


@pytest.mark.parametrize(
    "call",
    [
        lambda: list(SmtpImapMailer(SETTINGS).fetch_new()),
        lambda: SmtpImapMailer(SETTINGS).send(OWNER, "s", "b"),
        lambda: gmail_message_id(SETTINGS, "<1@example.com>"),
    ],
    ids=["read", "send", "look up"],
)
def test_silent_server_times_out(monkeypatch, call):
    monkeypatch.setattr(mail_module, "NET_TIMEOUT_SECONDS", 0.2, raising=False)
    with socket.create_server(("127.0.0.1", 0)) as server:  # accepts, then never says anything
        connect = socket.create_connection
        monkeypatch.setattr(
            socket, "create_connection", lambda addr, *a, **kw: connect(server.getsockname(), *a, **kw)
        )
        errors = []

        def run():
            try:
                call()
            except OSError as exc:
                errors.append(exc)

        thread = threading.Thread(target=run, daemon=True)
        started = time.monotonic()
        thread.start()
        thread.join(5)
        assert not thread.is_alive() and errors and time.monotonic() - started < 5
