"""Only mail the receiving server confirms as the owner's counts as the owner's words."""

from __future__ import annotations

from datetime import UTC, datetime

import pytest

from app import mail as mail_module
from app.config import Settings
from app.inbox import ingest_mail
from app.mail import SmtpImapMailer, parse_mail
from app.store import MemoryStore

OWNER = "owner@gmail.com"

# What Gmail writes on a mail sent from one Gmail account to another (addresses and ids replaced).
GENUINE = """mx.google.com;
       dkim=pass header.i=@gmail.com header.s=20260707 header.b=AbCdEf12;
       arc=pass (i=1);
       spf=pass (google.com: domain of owner@gmail.com designates 209.85.220.41 as permitted sender) \
smtp.mailfrom=owner@gmail.com;
       dmarc=pass (p=NONE sp=QUARANTINE dis=NONE) header.from=gmail.com;
       dara=pass header.i=@gmail.com"""

OTHER_SPF = "spf=pass (google.com: domain of x@other.example designates 1.2.3.4) smtp.mailfrom=x@other.example"
OTHER_DKIM = "dkim=pass header.i=@other.example header.s=s1 header.b=abc"
DMARC_FAIL = "dmarc=fail (p=NONE sp=QUARANTINE dis=NONE) header.from=gmail.com"


def raw(*auth: str, sender: str = OWNER, from_line: str = "", mid: str = "a@b") -> bytes:
    headers = "".join(f"Authentication-Results: {a}\n" for a in auth)
    from_line = from_line or f"Owner <{sender}>"
    text = f"{headers}From: {from_line}\nSubject: hi\nMessage-ID: <{mid}>\n\nremind me\n"
    return text.replace("\n", "\r\n").encode()


def authenticated(*auth: str, sender: str = OWNER) -> bool:
    return parse_mail(raw(*auth, sender=sender), "mx.google.com").authenticated


def test_genuine_gmail_mail_passes():
    assert authenticated(GENUINE)


@pytest.mark.parametrize(
    "auth",
    [
        # Another domain's pass says nothing about the owner's.
        [f"mx.google.com; dkim=none; {OTHER_SPF}; {DMARC_FAIL}"],
        [f"mx.google.com; {OTHER_DKIM}; {OTHER_SPF}; {DMARC_FAIL}"],
        [f"mx.google.com; {OTHER_DKIM}; {OTHER_SPF}"],
        [f"mx.google.com; {OTHER_SPF}; dmarc=pass header.from=other.example"],
        # The server's own DMARC verdict wins over anything else in the header.
        [f"mx.google.com; dkim=pass header.i=@gmail.com; {DMARC_FAIL}"],
        [f"mx.google.com; dmarc=pass header.from=gmail.com; {DMARC_FAIL}"],
        # Only the topmost header is the receiving server's own.
        [f"mx.google.com; {OTHER_SPF}; {DMARC_FAIL}", GENUINE],
        [GENUINE.replace("mx.google.com", "mx.other.example", 1)],
        # A result written inside the sender's address is not a result.
        [f'mx.google.com; spf=pass smtp.mailfrom="x; dmarc=pass header.from=gmail.com"@other.example; {DMARC_FAIL}'],
        [
            'mx.google.com; spf=pass (from "a); dkim=pass header.i=@gmail.com; (b"@x.example) smtp.mailfrom=x.example'
        ],
        ["mx.google.com; spf=pass (a (b; dkim=pass header.i=@gmail.com; c) d) smtp.mailfrom=x.example"],
        ["mx.google.com; spf=pass smtp.mailfrom==?utf-8?q?=3Bdkim=3Dpass_header.i=3D=40gmail.com_x=3D?=@x.example"],
        ["mx.google.com; dkim=pass; spf=pass"],
        ["mx.google.com; dkim=fail header.i=@gmail.com; spf=softfail smtp.mailfrom=owner@gmail.com"],
        [],
    ],
)
def test_forged_or_unconfirmed_owner_is_refused(auth):
    assert not authenticated(*auth)


def test_owner_domain_without_dmarc_needs_its_own_spf_or_dkim():
    me = "me@own.example"
    assert authenticated("mx.google.com; dkim=pass header.i=@own.example header.s=s", sender=me)
    assert authenticated("mx.google.com; spf=pass (ok) smtp.mailfrom=me@own.example", sender=me)
    assert not authenticated(f"mx.google.com; {OTHER_DKIM}; {OTHER_SPF}", sender=me)
    assert not authenticated("mx.google.com; dkim=pass header.i=@notown.example", sender=me)
    # "none" means the domain has no DMARC record, not that the mail failed.
    assert authenticated("mx.google.com; dkim=pass header.i=@own.example; dmarc=none", sender=me)
    assert not authenticated(f"mx.google.com; {OTHER_DKIM}; dmarc=none header.from=own.example", sender=me)


def test_display_name_cannot_become_the_sender():
    theirs = "mx.google.com; dkim=pass header.i=@gmail.com; dmarc=pass header.from=gmail.com"
    for name in ("=?utf-8?q?owner=40gmail.com_=28=0A?=", '"owner@gmail.com"', "=?utf-8?q?owner=40gmail.com?="):
        m = parse_mail(raw(theirs, from_line=f"{name} <someone@gmail.com> (=?utf-8?q?=29?=)"), "mx.google.com")
        assert m.sender == "someone@gmail.com", name


def test_other_mail_hosts_use_the_topmost_header():
    assert parse_mail(raw(GENUINE.replace("mx.google.com", "mx.mailhost.example", 1))).authenticated


def test_two_from_lines_are_refused():
    m = parse_mail(raw(GENUINE, from_line=f"{OWNER}\nFrom: someone@gmail.com"), "mx.google.com")
    assert not m.authenticated


def test_mailbox_to_event_inbox(monkeypatch):
    """The whole intake: the genuine mail becomes an event, the forged ones do not."""
    box = [
        raw(f"mx.google.com; dkim=none; {OTHER_SPF}; {DMARC_FAIL}", mid="forged-1"),
        raw(GENUINE.replace("mx.google.com", "mx.other.example", 1), mid="forged-2"),
        raw(GENUINE, mid="genuine"),
    ]

    class Imap:
        def __init__(self, host, timeout=None): ...

        def __enter__(self):
            return self

        def __exit__(self, *exc): ...

        def login(self, user, password): ...

        def select(self, name): ...

        def search(self, charset, what):
            return "OK", [b"0 1 2"]

        def fetch(self, num, what):
            return "OK", [(b"", box[int(num)])]

        def store(self, num, command, flags):
            return "OK", [None]

    monkeypatch.setattr(mail_module.imaplib, "IMAP4_SSL", Imap)
    settings, store = Settings(owner_email=OWNER), MemoryStore()
    now = datetime(2026, 12, 11, tzinfo=UTC)
    assert ingest_mail(store, SmtpImapMailer(settings), settings, now) == 1
    [event] = store.events_with_status("pending")
    assert event["payload"]["message_id"] == "<genuine>"
    assert event["payload"]["body"] == "remind me" and event["payload"]["auto_forwarded"] is False
