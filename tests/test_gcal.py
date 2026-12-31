from __future__ import annotations

from datetime import UTC, datetime

from app.config import Settings
from app.gcal import mail_link, notices_in_month, record_payment_notice
from app.mail import FakeMailer
from app.store import MemoryStore
from app.toolbox import Toolbox

TZ = "Asia/Taipei"


class FakeCalendar:
    def __init__(self):
        self.events: dict[str, dict] = {}

    def search(self, prop, value):
        return [e for e in self.events.values() if e["extendedProperties"]["private"].get(prop) == value]

    def insert(self, event):
        event = {**event, "id": f"ev{len(self.events) + 1}"}
        self.events[event["id"]] = event
        return event


def test_event_on_local_day_received():
    cal = FakeCalendar()
    # 2026-11-30 17:00 UTC is already 12-01 in Taipei.
    now = datetime(2026, 11, 30, 17, 0, tzinfo=UTC)
    status = record_payment_notice(cal, now, TZ, "電信公司", "電信費", "500元", "2026/12/20", "<abc@x.com>")
    assert status == ("created", "2026-12-01")
    ev = cal.events["ev1"]
    assert ev["summary"] == "繳費通知：電信公司 500元"
    assert ev["visibility"] == "private"
    assert ev["start"] == {"date": "2026-12-01"} and ev["end"] == {"date": "2026-12-02"}
    lines = ev["description"].splitlines()
    assert lines[:4] == ["寄信者：電信公司", "內容：電信費", "金額：500元", "期限：2026/12/20"]
    link = "https://mail.google.com/mail/#search/rfc822msgid%3Aabc%40x.com"
    assert link in lines[4]
    assert ev["source"] == {"title": "原郵件", "url": link}
    assert ev["extendedProperties"]["private"]["secretaryNoticeMonth"] == "2026-12"


def test_unstated_fields_and_same_day_duplicate():
    cal = FakeCalendar()
    now = datetime(2026, 12, 7, 10, 0, tzinfo=UTC)
    assert record_payment_notice(cal, now, TZ, "範例銀行", "信用卡帳單")[0] == "created"
    assert record_payment_notice(cal, now, TZ, "範例銀行", "信用卡帳單")[0] == "duplicate"
    ev = cal.events["ev1"]
    assert ev["summary"] == "繳費通知：範例銀行"
    assert "金額：未載明" in ev["description"] and "期限：未載明" in ev["description"]
    assert "原郵件" not in ev["description"] and "source" not in ev
    # The same notice on another day is a new event.
    assert record_payment_notice(cal, datetime(2026, 12, 9, tzinfo=UTC), TZ, "範例銀行", "信用卡帳單")[0] == "created"
    assert len(cal.events) == 2


def test_notices_in_month():
    cal = FakeCalendar()
    record_payment_notice(cal, datetime(2026, 11, 21, tzinfo=UTC), TZ, "自來水公司", "水費", "120元", "115/12/18")
    record_payment_notice(cal, datetime(2026, 12, 2, tzinfo=UTC), TZ, "台電", "電費")
    nov = notices_in_month(cal, "2026-11")
    assert nov == [{"sender": "自來水公司", "item": "水費", "amount": "120元", "due_date": "115/12/18", "day": "2026-11-21"}]
    assert len(notices_in_month(cal, "2026-12")) == 1


def test_mail_link_empty():
    assert mail_link("") == "" and mail_link("<>") == ""


def test_mail_link_opens_mail_directly_with_gmail_id():
    assert mail_link("<a@b>", "1a2b", "sec@gmail.com") == "https://mail.google.com/mail/?authuser=sec@gmail.com#all/1a2b"
    cal = FakeCalendar()
    record_payment_notice(
        cal, datetime(2026, 12, 8, tzinfo=UTC), TZ, "範例銀行", "卡費", message_id="<a@b>", gmail_id="1a2b", account="sec@gmail.com"
    )
    desc = cal.events["ev1"]["description"]
    assert "在你的 Gmail 搜尋" in desc and "#all/1a2b" in desc and "在秘書信箱直接開啟" in desc
    assert "#search/" in cal.events["ev1"]["source"]["url"]


def test_toolbox_tool_and_missing_token(tmp_path):
    s = Settings(owner_email="o@example.com", data_dir=str(tmp_path), store="memory")
    now = datetime(2026, 11, 21, tzinfo=UTC)
    cal = FakeCalendar()
    session = {"id": "s1", "thread": {"last_message_id": "<m1@x>"}}
    tb = Toolbox(MemoryStore(), FakeMailer(), s, session, now, calendar=cal)
    text, err = tb.call("add_payment_notice", {"sender": "自來水公司", "item": "水費", "amount": "300"})
    assert not err and "2026-11-21" in text and "繳費通知：自來水公司 300" in text
    # Falls back to the session's newest mail when no message_id is given.
    assert cal.events["ev1"]["source"]["url"].endswith("m1%40x")
    tb.call("add_payment_notice", {"sender": "台電", "item": "電費", "message_id": "<m2@x>"})
    assert cal.events["ev2"]["source"]["url"].endswith("m2%40x")

    tb2 = Toolbox(MemoryStore(), FakeMailer(), s, {"id": "s1", "thread": {}}, now)
    text, err = tb2.call("add_payment_notice", {"sender": "x", "item": "y"})
    assert err and "google-token.json" in text
