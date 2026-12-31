from __future__ import annotations

from datetime import UTC, date, datetime

import pytest

from app import monthly_bills as mb
from app.config import Settings
from app.gcal import record_payment_notice
from tests.test_gcal import FakeCalendar

TZ = "Asia/Taipei"


def at(y, m, d, h, mi=0):
    """A Taipei wall-clock time as UTC."""
    from zoneinfo import ZoneInfo

    return datetime(y, m, d, h, mi, tzinfo=ZoneInfo(TZ)).astimezone(UTC)


def test_month_due():
    assert mb.month_due(at(2027, 1, 1, 8, 59), TZ, "2026-11") is None
    assert mb.month_due(at(2027, 1, 1, 9, 0), TZ, "2026-11") == "2026-12"
    assert mb.month_due(at(2027, 1, 1, 9, 0), TZ, "2026-12") is None
    # Computer was off on the 1st: sent on the next start.
    assert mb.month_due(at(2027, 1, 3, 20, 0), TZ, "2026-11") == "2026-12"
    # Before 09:00 on the 1st, a missed older month still goes out.
    assert mb.month_due(at(2027, 1, 1, 7, 0), TZ, "2026-10") == "2026-11"


def test_next_send_time():
    assert mb.next_send_time(at(2026, 12, 19, 15), TZ) == at(2027, 1, 1, 9)
    assert mb.next_send_time(at(2027, 1, 1, 8), TZ) == at(2027, 1, 1, 9)
    assert mb.next_send_time(at(2027, 1, 31, 23), TZ) == at(2027, 2, 1, 9)


def test_parsers():
    assert mb.parse_due("115/12/18") == date(2026, 12, 18)
    assert mb.parse_due("2026年10月5日") == date(2026, 10, 5)
    assert mb.parse_due("暫無需繳款") is None
    assert mb.parse_due("") is None
    assert mb.parse_amount("NT$1,234") == 1234
    assert mb.parse_amount("500元") == 500
    assert mb.parse_amount("") is None


def test_build_message_sorted_with_total():
    text = mb.build_message(
        "2026-12",
        [
            {"sender": "自來水公司", "item": "水費", "amount": "120元", "due_date": "115/12/18", "day": "2026-12-10"},
            {"sender": "範例銀行", "item": "卡費", "amount": "", "due_date": "", "day": "2026-12-06"},
            {"sender": "電信公司", "item": "電話費", "amount": "NT$1,200", "due_date": "2026/12/15", "day": "2026-12-12"},
        ],
    )
    lines = text.splitlines()
    assert lines[0] == "2026年12月繳費通知彙整（3 筆）"
    body = [ln for ln in lines if ln.startswith("- ")]
    assert body[0].startswith("- 電信公司") and body[1].startswith("- 自來水公司") and body[2].startswith("- 範例銀行")
    assert "- 範例銀行｜卡費｜未載明｜期限 未載明" in body[2]
    assert lines[-1] == "載明金額合計：1,320 元（另有 1 筆未載明金額）"


@pytest.mark.parametrize(
    "amount", ["US$20.00", "USD 20", "20 美元", "¥1,000", "HK$ 88", "-500元", "NT$-500", "-NT$500", "－500元", "退費 500 元", "500元（退費）", "-新台幣500元", "20元美金", "US＄20", "20 dollars", "NT$620 (US$20)"]
)
def test_total_leaves_out_what_may_not_be_nt_dollars_to_pay(amount):
    text = mb.build_message("2026-12", [{"amount": a} for a in (amount, "500元", "")])
    assert f"｜{amount}｜" in text
    assert text.endswith("載明金額合計：500 元（另有 1 筆未載明金額、1 筆不是單純的台幣金額，未計入）")


@pytest.mark.parametrize("amount", ["NT$620", "nt$ 620", "NTD$620", "$620", "新台幣 620 元整", "TWD 620"])
def test_total_counts_nt_dollars(amount):
    assert mb.build_message("2026-12", [{"amount": amount}]).endswith("載明金額合計：620 元")


def test_build_message_empty():
    assert "上個月沒有登記繳費通知" in mb.build_message("2026-12", [])


def test_run_if_due_first_run_then_send(tmp_path):
    s = Settings(
        owner_email="o@example.com", data_dir=str(tmp_path), store="memory",
        telegram_bot_token="t", telegram_chat_id="c",
    )
    cal = FakeCalendar()
    record_payment_notice(cal, at(2026, 12, 6, 22), TZ, "範例銀行", "卡費", "100元")
    sent = []

    def sender(token, chat, text):
        sent.append(text)

    # First run only records the previous month.
    assert mb.run_if_due(s, at(2026, 12, 19, 15), cal, sender) is None
    assert (tmp_path / mb.STATE_FILE).read_text(encoding="utf-8") == "2026-11"
    assert mb.run_if_due(s, at(2026, 12, 25, 15), cal, sender) is None
    assert mb.run_if_due(s, at(2027, 1, 1, 9, 1), cal, sender) == "2026-12"
    assert "範例銀行｜卡費｜100元" in sent[0]
    assert mb.run_if_due(s, at(2027, 1, 1, 10), cal, sender) is None
    assert len(sent) == 1


def test_failed_send_is_retried(tmp_path):
    s = Settings(
        owner_email="o@example.com", data_dir=str(tmp_path), store="memory",
        telegram_bot_token="t", telegram_chat_id="c",
    )
    (tmp_path / mb.STATE_FILE).write_text("2026-11", encoding="utf-8")

    def broken(token, chat, text):
        raise OSError("down")

    with pytest.raises(OSError):
        mb.run_if_due(s, at(2027, 1, 1, 9), FakeCalendar(), broken)
    assert (tmp_path / mb.STATE_FILE).read_text(encoding="utf-8") == "2026-11"
    sent = []
    assert mb.run_if_due(s, at(2027, 1, 1, 10), FakeCalendar(), lambda *a: sent.append(a)) == "2026-12"
    assert len(sent) == 1


def test_no_google_calendar_does_nothing(tmp_path):
    s = Settings(data_dir=str(tmp_path), telegram_bot_token="t", telegram_chat_id="c")
    (tmp_path / mb.STATE_FILE).write_text("2026-11", encoding="utf-8")
    assert mb.run_if_due(s, at(2027, 1, 1, 9), sender=lambda *a: pytest.fail("sent")) is None
    assert (tmp_path / mb.STATE_FILE).read_text(encoding="utf-8") == "2026-11"


def test_no_telegram_does_nothing(tmp_path):
    s = Settings(owner_email="o@example.com", data_dir=str(tmp_path), store="memory")
    assert mb.run_if_due(s, at(2027, 1, 1, 9), FakeCalendar(), lambda *a: None) is None
    assert not (tmp_path / mb.STATE_FILE).exists()
