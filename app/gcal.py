"""Record each forwarded payment notice as its own all-day Google Calendar event.

The event sits on the day the secretary received the notice (local time), is
private, and is titled like 「繳費通知：電信公司 500元」. Private extended
properties keep the notice's fields and month, so the monthly summary
(app/monthly_bills.py) can read them back without parsing the description,
and a second identical notice on the same day is not added again.

Access uses an OAuth token for the secretary's Google account, created once
with scripts/google_auth.py and stored in <data_dir>/google-token.json.
"""

from __future__ import annotations

import hashlib
from urllib.parse import quote
from datetime import date, datetime, timedelta
from pathlib import Path
from typing import Protocol
from zoneinfo import ZoneInfo

SCOPES = ["https://www.googleapis.com/auth/calendar.events"]
TITLE_PREFIX = "繳費通知："
MONTH_PROP = "secretaryNoticeMonth"
KEY_PROP = "secretaryNoticeKey"
FIELD_PROPS = {"sender": "noticeSender", "item": "noticeItem", "amount": "noticeAmount", "due_date": "noticeDue"}
DAY_PROP = "noticeDay"
API = "https://www.googleapis.com/calendar/v3/calendars/primary/events"
MAX_FIELD_CHARS = 300  # extended property values are capped at 1024 bytes
UNSTATED = "未載明"


class CalendarError(RuntimeError):
    pass


class CalendarApi(Protocol):
    def search(self, prop: str, value: str) -> list[dict]: ...
    def insert(self, event: dict) -> dict: ...


def token_path(data_dir: str) -> Path:
    return Path(data_dir) / "google-token.json"


def local_day(now: datetime, tz: str) -> date:
    return now.astimezone(ZoneInfo(tz)).date()


def _clean(value: str) -> str:
    return " ".join((value or "").split())[:MAX_FIELD_CHARS]


def notice_title(sender: str, amount: str) -> str:
    return f"{TITLE_PREFIX}{_clean(sender) or '（未知）'}" + (f" {_clean(amount)}" if _clean(amount) else "")


def mail_link(message_id: str, gmail_id: str = "", account: str = "") -> str:
    """A Gmail link to the mail. With Gmail's own id it opens the mail itself in
    the secretary's account; otherwise it searches by Message-ID."""
    if gmail_id and account:
        return f"https://mail.google.com/mail/?authuser={quote(account, safe='@')}#all/{gmail_id}"
    mid = (message_id or "").strip().strip("<>").strip()
    if not mid:
        return ""
    return "https://mail.google.com/mail/#search/" + quote(f"rfc822msgid:{mid}", safe="")


def notice_description(
    sender: str, item: str, amount: str = "", due_date: str = "", link: str = "", direct_link: str = ""
) -> str:
    lines = [
        f"寄信者：{_clean(sender) or '（未知）'}",
        f"內容：{_clean(item) or UNSTATED}",
        f"金額：{_clean(amount) or UNSTATED}",
        f"期限：{_clean(due_date) or UNSTATED}",
    ]
    links = []
    if link:
        links.append(f'<a href="{link}">在你的 Gmail 搜尋</a>')
    if direct_link:
        links.append(f'<a href="{direct_link}">在秘書信箱直接開啟</a>')
    if links:
        lines.append("原郵件：" + "｜".join(links))
    return "\n".join(lines)


def notice_key(day: date, sender: str, item: str, amount: str, due_date: str) -> str:
    raw = "\x1f".join([day.isoformat(), _clean(sender), _clean(item), _clean(amount), _clean(due_date)])
    return hashlib.sha256(raw.encode("utf-8")).hexdigest()[:32]


def record_payment_notice(
    api: CalendarApi,
    now: datetime,
    tz: str,
    sender: str,
    item: str,
    amount: str = "",
    due_date: str = "",
    message_id: str = "",
    gmail_id: str = "",
    account: str = "",
) -> tuple[str, str]:
    """Add one notice on the day it was received. Returns (status, event date)."""
    day = local_day(now, tz)
    key = notice_key(day, sender, item, amount, due_date)
    if api.search(KEY_PROP, key):
        return "duplicate", day.isoformat()
    fields = {"sender": sender, "item": item, "amount": amount, "due_date": due_date}
    private = {MONTH_PROP: day.strftime("%Y-%m"), KEY_PROP: key, DAY_PROP: day.isoformat()}
    private.update({FIELD_PROPS[k]: _clean(v) for k, v in fields.items()})
    # The search link works in whichever account holds the mail (usually the
    # owner's own). Gmail's own id only exists in the secretary's mailbox, so
    # the direct link needs that account signed in.
    link = mail_link(message_id)
    direct = mail_link(message_id, gmail_id, account) if gmail_id and account else ""
    event = {
        "summary": notice_title(sender, amount),
        "description": notice_description(sender, item, amount, due_date, link, direct),
        "start": {"date": day.isoformat()},
        "end": {"date": (day + timedelta(days=1)).isoformat()},
        "visibility": "private",
        "transparency": "transparent",
        "extendedProperties": {"private": private},
    }
    if link:
        event["source"] = {"title": "原郵件", "url": link}
    api.insert(event)
    return "created", day.isoformat()


def notices_in_month(api: CalendarApi, month: str) -> list[dict]:
    """The notices registered in month (YYYY-MM), as plain dicts of their fields."""
    out = []
    for event in api.search(MONTH_PROP, month):
        private = (event.get("extendedProperties") or {}).get("private") or {}
        notice = {k: private.get(p, "") for k, p in FIELD_PROPS.items()}
        notice["day"] = private.get(DAY_PROP) or (event.get("start") or {}).get("date", "")
        out.append(notice)
    return out


class GoogleCalendar:
    """Calendar API over HTTPS with the stored OAuth token (refreshed automatically)."""

    def __init__(self, token_file: Path) -> None:
        if not token_file.exists():
            raise CalendarError("還沒連上 Google 日曆（找不到 google-token.json，請先執行授權）")
        from google.auth.transport.requests import AuthorizedSession
        from google.oauth2.credentials import Credentials

        creds = Credentials.from_authorized_user_file(str(token_file), SCOPES)
        self.http = AuthorizedSession(creds)

    def _check(self, resp) -> dict:
        if resp.status_code >= 400:
            raise CalendarError(f"Google 日曆回應錯誤 {resp.status_code}")
        return resp.json()

    def search(self, prop: str, value: str) -> list[dict]:
        items: list[dict] = []
        params = {"privateExtendedProperty": f"{prop}={value}", "maxResults": 250, "showDeleted": "false"}
        while True:
            data = self._check(self.http.get(API, params=params, timeout=30))
            items += [e for e in data.get("items", []) if e.get("status") != "cancelled"]
            token = data.get("nextPageToken")
            if not token:
                return items
            params = {**params, "pageToken": token}

    def insert(self, event: dict) -> dict:
        return self._check(self.http.post(API, json=event, timeout=30))
