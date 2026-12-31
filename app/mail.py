"""Email in and out: IMAP polling for new mail, SMTP for replies."""

from __future__ import annotations

import email
import imaplib
import logging
import re
import smtplib
from collections.abc import Iterable, Iterator
from dataclasses import dataclass, field
from email.header import decode_header, make_header
from email.message import EmailMessage
from email.policy import default as default_policy
from email.utils import make_msgid, parseaddr
from typing import Protocol

from .config import Settings
from .sanitize import CleanText, plain_text, split_forwarded, visible_html_text

log = logging.getLogger(__name__)

MAX_BODY_CHARS = 8000
# The name each IMAP host's mail server signs its Authentication-Results headers with.
AUTH_SERVERS = {"imap.gmail.com": "mx.google.com"}
# A connection that dies half-open would otherwise block the daemon's only loop forever.
NET_TIMEOUT_SECONDS = 60


@dataclass
class IncomingMail:
    message_id: str
    sender: str
    subject: str
    body: str
    in_reply_to: str | None = None
    references: list[str] = field(default_factory=list)
    # The receiving server vouches that the mail really came from the sender's domain.
    authenticated: bool = False
    # Text after a "Forwarded message" marker: written by someone else.
    forwarded: str = ""
    # Something a reader could not see (hidden HTML, zero-width characters) was dropped.
    hidden_removed: bool = False
    # The topmost Authentication-Results header: what the secretary's own mail server saw.
    auth_header: str = ""
    # Set by the intake when it could not store the mail: leave it unread, to be read again.
    retry: bool = False


class Mailer(Protocol):
    def fetch_new(self) -> Iterable[IncomingMail]:
        """Unread mail. Each one counts as read only once the caller asks for the next."""

    def send(
        self,
        to: str,
        subject: str,
        body: str,
        in_reply_to: str | None = None,
        references: list[str] | None = None,
    ) -> str:
        """Send a plain-text mail and return its Message-ID."""


def _auth_results(header: str) -> tuple[str, list[tuple[str, str, dict[str, str]]]]:
    """An Authentication-Results header as (server name, [(method, result, properties)]).

    Quoted strings and comments go first: they can hold text the sender chose
    (the envelope address), which must not read as a result of its own.
    """
    text = re.sub(r'"(?:\\.|[^"\\])*"', '""', header.lower())
    while (stripped := re.sub(r"\([^()]*\)", " ", text)) != text:
        text = stripped
    server, *parts = text.split(";")
    results = []
    for part in parts:
        pairs = [w.partition("=") for w in part.split() if "=" in w]
        if pairs:
            (method, _, result), *props = pairs
            results.append((method, result, {k: v for k, _, v in props}))
    return server.strip(), results


def sender_authenticated(auth_header: str, sender: str, server: str = "") -> bool:
    """True when the receiving server confirmed the domain in the From line.

    auth_header is the topmost Authentication-Results header, the only one the
    receiving server wrote itself. An SPF or DKIM pass alone proves only that
    *some* domain sent the mail, so the pass has to be for the sender's own
    domain. DMARC is that same comparison and wins when the server reports a pass
    or a fail; without one (no DMARC record) it is made here. With `server`, the header
    must carry that server's name.
    """
    domain = sender.lower().rpartition("@")[2]
    name, results = _auth_results(auth_header)
    if not domain or (server and name.split(" ")[0] != server):
        return False
    dmarc = [(result, props) for method, result, props in results if method == "dmarc" and result in ("pass", "fail")]
    if dmarc:
        return all(result == "pass" and props.get("header.from") == domain for result, props in dmarc)
    proven = {"dkim": ("header.i", "header.d"), "spf": ("smtp.mailfrom",)}
    return any(
        result == "pass" and any(props.get(k, "").rpartition("@")[2] == domain for k in proven.get(method, ()))
        for method, result, props in results
    )


def _readable_body(msg: email.message.EmailMessage) -> CleanText:
    """What a person opening the mail would read.

    When there is an HTML part, that is what the mail app shows, so its visible
    text wins over the text/plain part, which nobody looks at and a sender can
    fill with something else.
    """
    html = msg.get_body(preferencelist=("html",))
    if html is not None:
        clean = visible_html_text(html.get_content())
        plain = msg.get_body(preferencelist=("plain",))
        if plain is not None and not clean.text:
            text = plain_text(plain.get_content())
            return CleanText(text.text, text.hidden_removed or clean.hidden_removed)
        return clean
    plain = msg.get_body(preferencelist=("plain",))
    return plain_text(plain.get_content()) if plain is not None else CleanText("", False)


def _raw_header(msg: email.message.EmailMessage, name: str) -> str:
    """The first such header as sent, without the policy parsing it (which can raise)."""
    for key, value in msg.raw_items():
        if key.lower() == name.lower():
            # Raw non-ASCII bytes arrive as surrogates, which cannot be stored.
            return str(value).encode("utf-8", "surrogateescape").decode("utf-8", "replace")
    return ""


def _header_text(msg: email.message.EmailMessage, name: str) -> str:
    """A header as text. Senders sometimes put a line break inside an encoded
    name (seen in a bank's From line); the strict parser rejects that, so fall
    back to decoding it by hand with the line breaks taken out."""
    try:
        return str(msg.get(name) or "")
    except (ValueError, TypeError, IndexError):
        raw = _raw_header(msg, name)
        try:
            text = str(make_header(decode_header(raw)))
        except (ValueError, LookupError, UnicodeDecodeError):
            text = raw
        return re.sub(r"[\r\n]+", " ", text).strip()


def parse_mail(raw: bytes, auth_server: str = "") -> IncomingMail:
    msg = email.message_from_bytes(raw, policy=default_policy)
    refs = (msg.get("References") or "").split()
    clean = _readable_body(msg)
    own, forwarded = split_forwarded(clean.text[: MAX_BODY_CHARS * 2])
    # Both as sent: decoding first would let encoded text turn into an address or a result.
    sender = parseaddr(" ".join(_raw_header(msg, "From").split()))[1].lower()
    auth_header = " ".join(_raw_header(msg, "Authentication-Results").split())
    one_from = sum(key.lower() == "from" for key, _ in msg.raw_items()) == 1  # two: which one was checked?
    return IncomingMail(
        message_id=(msg.get("Message-ID") or "").strip(),
        sender=sender,
        subject=_header_text(msg, "Subject"),
        body=own[:MAX_BODY_CHARS],
        in_reply_to=(msg.get("In-Reply-To") or "").strip() or None,
        references=refs,
        authenticated=one_from and sender_authenticated(auth_header, sender, auth_server),
        forwarded=forwarded[:MAX_BODY_CHARS],
        hidden_removed=clean.hidden_removed,
        auth_header=auth_header,
    )


def gmail_message_id(settings: Settings, message_id: str) -> str:
    """Gmail's own id (hex) for the mail with this Message-ID in the secretary's
    mailbox, or "" when it cannot be found. Read-only: nothing is marked."""
    mid = (message_id or "").strip().strip("<>").strip()
    if not mid or '"' in mid or "\\" in mid:
        return ""
    with imaplib.IMAP4_SSL(settings.imap_host, timeout=NET_TIMEOUT_SECONDS) as imap:
        imap.login(settings.agent_email, settings.mail_password)
        if "X-GM-EXT-1" not in imap.capabilities:
            return ""
        box = "INBOX"
        status, boxes = imap.list()
        for line in boxes if status == "OK" else []:
            text = line.decode("utf-8", "replace") if isinstance(line, bytes) else str(line)
            if "\\All" in text:
                box = text.rsplit(' "/" ', 1)[-1].strip()
                break
        if imap.select(box, readonly=True)[0] != "OK":
            return ""
        status, data = imap.search(None, "X-GM-RAW", f'"rfc822msgid:{mid}"')
        nums = data[0].split() if status == "OK" and data and data[0] else []
        if not nums:
            return ""
        status, parts = imap.fetch(nums[-1], "(X-GM-MSGID)")
        head = parts[0] if status == "OK" and parts else b""
        head = head[0] if isinstance(head, tuple) else head
        m = re.search(rb"X-GM-MSGID (\d+)", head or b"")
        return format(int(m.group(1)), "x") if m else ""


class SmtpImapMailer:
    """Works with any IMAP/SMTP mailbox; tested against Gmail with an app password."""

    def __init__(self, settings: Settings) -> None:
        self.s = settings

    def fetch_new(self) -> Iterator[IncomingMail]:
        """Yield unread mail, marking each \\Seen after the caller has stored it.

        A connection lost or a crash at any point leaves the mail unread, so the next
        round reads it again; the event id keeps a mail that was already stored from
        being handled twice.
        """
        auth_server = AUTH_SERVERS.get(self.s.imap_host.lower(), "")
        with imaplib.IMAP4_SSL(self.s.imap_host, timeout=NET_TIMEOUT_SECONDS) as imap:
            imap.login(self.s.agent_email, self.s.mail_password)
            imap.select("INBOX")
            status, data = imap.search(None, "UNSEEN")
            if status != "OK":
                return
            for num in data[0].split():
                status, parts = imap.fetch(num, "(BODY.PEEK[])")  # PEEK: does not mark it \Seen
                if status != "OK" or not parts or not isinstance(parts[0], tuple):
                    continue
                try:
                    mail = parse_mail(parts[0][1], auth_server)
                except Exception:
                    # One broken mail must not stop the others from being read.
                    log.exception("could not parse mail %s, skipped", num.decode())
                else:
                    yield mail
                    if mail.retry:
                        continue
                if imap.store(num, "+FLAGS", "(\\Seen)")[0] != "OK":
                    log.warning("could not mark mail %s as read", num.decode())

    def send(self, to, subject, body, in_reply_to=None, references=None) -> str:
        msg = EmailMessage()
        msg["From"] = self.s.agent_email
        msg["To"] = to
        msg["Subject"] = subject
        domain = self.s.agent_email.split("@")[-1] or None
        message_id = make_msgid(domain=domain)
        msg["Message-ID"] = message_id
        if in_reply_to:
            msg["In-Reply-To"] = in_reply_to
        if references:
            msg["References"] = " ".join(references)
        msg.set_content(body)
        with smtplib.SMTP_SSL(self.s.smtp_host, self.s.smtp_port, timeout=NET_TIMEOUT_SECONDS) as smtp:
            smtp.login(self.s.agent_email, self.s.mail_password)
            smtp.send_message(msg)
        return message_id


class FakeMailer:
    """In-memory mailer for tests and local dry runs."""

    def __init__(self) -> None:
        self.inbox: list[IncomingMail] = []
        self.sent: list[dict] = []
        self._n = 0

    def fetch_new(self) -> list[IncomingMail]:
        new, self.inbox = self.inbox, []
        return new

    def send(self, to, subject, body, in_reply_to=None, references=None) -> str:
        self._n += 1
        message_id = f"<sent-{self._n}@secretary.test>"
        self.sent.append(
            {
                "to": to,
                "subject": subject,
                "body": body,
                "in_reply_to": in_reply_to,
                "references": list(references or []),
                "message_id": message_id,
            }
        )
        return message_id


class FileMailer:
    """Writes outgoing mail to a JSON-lines file instead of sending it.

    For trying the daemon without a mailbox, and for tests that cross a
    process boundary (the MCP server).
    """

    def __init__(self, path: str) -> None:
        self.path = path

    def fetch_new(self) -> list[IncomingMail]:
        return []

    def send(self, to, subject, body, in_reply_to=None, references=None) -> str:
        import json
        import uuid

        message_id = f"<{uuid.uuid4().hex}@secretary.local>"
        record = {
            "to": to,
            "subject": subject,
            "body": body,
            "in_reply_to": in_reply_to,
            "references": list(references or []),
            "message_id": message_id,
        }
        with open(self.path, "a", encoding="utf-8") as fh:
            fh.write(json.dumps(record, ensure_ascii=False) + "\n")
        return message_id
