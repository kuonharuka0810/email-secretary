"""Wait for new mail with IMAP IDLE, so the secretary reacts within seconds.

The mail server pushes a notice when a message arrives; this thread then
sets `wake` and the daemon runs a tick. Nothing polls the model: the tick
itself only calls Claude when there is an event to handle.
"""

from __future__ import annotations

import contextlib
import imaplib
import logging
import threading

from .config import Settings

log = logging.getLogger(__name__)

# Servers drop an IDLE after about 29 minutes, so renew it well before that.
IDLE_SECONDS = 10 * 60
MIN_BACKOFF_SECONDS = 5
MAX_BACKOFF_SECONDS = 300
# imapclient raises imaplib errors; network trouble shows up as OSError.
NETWORK_ERRORS = (OSError, imaplib.IMAP4.error)


def _has_new_mail(responses) -> bool:
    return any(len(r) > 1 and r[1] in (b"EXISTS", b"RECENT") for r in responses)


class IdleWatcher(threading.Thread):
    def __init__(self, settings: Settings, wake: threading.Event, client_factory=None) -> None:
        super().__init__(name="imap-idle", daemon=True)
        self.s = settings
        self.wake = wake
        self.stop_event = threading.Event()
        self.backoff = MIN_BACKOFF_SECONDS
        self.client_factory = client_factory or self._connect

    def _connect(self):
        from imapclient import IMAPClient

        client = IMAPClient(self.s.imap_host, ssl=True, timeout=60)
        client.login(self.s.agent_email, self.s.mail_password)
        client.select_folder("INBOX")
        return client

    def stop(self) -> None:
        self.stop_event.set()

    def _back_off(self) -> None:
        self.stop_event.wait(self.backoff)
        self.backoff = min(self.backoff * 2, MAX_BACKOFF_SECONDS)

    def run(self) -> None:
        while not self.stop_event.is_set():
            try:
                client = self.client_factory()
            except NETWORK_ERRORS as exc:
                log.warning("IMAP connect failed (%s), retrying in %ss", exc, self.backoff)
                self._back_off()
                continue
            # Mail may have arrived while we were disconnected.
            self.wake.set()
            try:
                self._watch(client)
            except NETWORK_ERRORS as exc:
                log.warning("IMAP IDLE dropped (%s), reconnecting in %ss", exc, self.backoff)
            finally:
                with contextlib.suppress(*NETWORK_ERRORS):
                    client.logout()
            self._back_off()

    def _watch(self, client) -> None:
        while not self.stop_event.is_set():
            client.idle()
            self.backoff = MIN_BACKOFF_SECONDS  # only now: a server can take the login and refuse IDLE
            try:
                responses = client.idle_check(timeout=IDLE_SECONDS)
            finally:
                client.idle_done()
            if _has_new_mail(responses):
                log.info("new mail notice")
                self.wake.set()
