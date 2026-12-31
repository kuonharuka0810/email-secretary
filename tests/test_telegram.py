from __future__ import annotations

import pytest

from app.config import Settings
from app.deps import make_mailer
from app.mail import FakeMailer, FileMailer
from app.telegram import MAX_CHARS, TelegramForwardingMailer, format_message


def test_forwards_each_sent_mail():
    calls = []
    inner = FakeMailer()
    m = TelegramForwardingMailer(inner, "tok", "42", sender=lambda *a: calls.append(a))
    mid = m.send("o@example.com", "提醒", "喝水")
    assert inner.sent[0]["message_id"] == mid
    assert calls == [("tok", "42", "提醒\n\n喝水")]


def test_telegram_failure_does_not_break_mail():
    def boom(*a):
        raise OSError("down")

    inner = FakeMailer()
    m = TelegramForwardingMailer(inner, "tok", "42", sender=boom)
    assert m.send("o@example.com", "s", "b")
    assert len(inner.sent) == 1


def test_mail_failure_skips_telegram():
    calls = []

    class Broken(FakeMailer):
        def send(self, *a, **k):
            raise OSError("smtp down")

    m = TelegramForwardingMailer(Broken(), "tok", "42", sender=lambda *a: calls.append(a))
    with pytest.raises(OSError):
        m.send("o@example.com", "s", "b")
    assert calls == []


def test_long_message_is_trimmed():
    assert len(format_message("s", "x" * 10000)) == MAX_CHARS


def test_make_mailer_wraps_only_when_configured(tmp_path):
    plain = make_mailer(Settings(mail_transport="file", data_dir=str(tmp_path)))
    assert isinstance(plain, FileMailer)
    wrapped = make_mailer(
        Settings(mail_transport="file", data_dir=str(tmp_path), telegram_bot_token="t", telegram_chat_id="1")
    )
    assert isinstance(wrapped, TelegramForwardingMailer)
