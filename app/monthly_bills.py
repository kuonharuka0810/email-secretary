"""Monthly Telegram summary of last month's payment notices.

On the 1st of each month at 09:00 (local time), read the notices that
app/gcal.py registered during the previous month and send them as one
Telegram message: one line per notice, sorted by due date, then the total of
the amounts that were stated. Claude is not involved.

The last month sent is kept in <data_dir>/monthly-bills-sent.txt. If the
computer was off at 09:00 on the 1st, the summary goes out at the next start.
The first run only records the previous month, so nothing old is resent.
"""

from __future__ import annotations

import logging
import re
from collections.abc import Callable
from datetime import date, datetime, timedelta
from pathlib import Path
from zoneinfo import ZoneInfo

from . import gcal
from .config import Settings
from .telegram import format_message, send_telegram

log = logging.getLogger(__name__)

SEND_HOUR = 9
STATE_FILE = "monthly-bills-sent.txt"


# Only this is sure to be NT$ to pay: the amount is copied from the notice, so it can also be
# foreign money, a refund or a range, and adding those would make the total wrong.
_NT_DOLLARS = re.compile(
    r"(?:NTD?|TWD|新?[台臺]幣)?\s*[$＄]?\s*\d[\d,]*(?:\.\d+)?\s*(?:元整?|NTD|TWD)?", re.IGNORECASE
)


def previous_month(day: date) -> str:
    return (day.replace(day=1) - timedelta(days=1)).strftime("%Y-%m")


def month_due(now: datetime, tz: str, last_sent: str | None) -> str | None:
    """The month whose summary should go out now, or None."""
    local = now.astimezone(ZoneInfo(tz))
    if local.day == 1 and local.hour < SEND_HOUR:
        # Before 09:00 on the 1st, the newest summary is still the one before.
        month = previous_month(local.date() - timedelta(days=1))
    else:
        month = previous_month(local.date())
    return month if (last_sent or "") < month else None


def next_send_time(now: datetime, tz: str) -> datetime:
    local = now.astimezone(ZoneInfo(tz))
    target = local.replace(day=1, hour=SEND_HOUR, minute=0, second=0, microsecond=0)
    if target <= local:
        nxt = (target.replace(day=28) + timedelta(days=4)).replace(day=1)
        target = nxt
    return target


def parse_due(text: str) -> date | None:
    """Read a due date written as Y/M/D (also ROC years like 115/12/18 and 年月日)."""
    m = re.search(r"(\d{2,4})\s*[/\-.年]\s*(\d{1,2})\s*[/\-.月]\s*(\d{1,2})", text or "")
    if not m:
        return None
    y, mo, d = (int(g) for g in m.groups())
    if y < 1911:
        y += 1911
    try:
        return date(y, mo, d)
    except ValueError:
        return None


def parse_amount(text: str) -> int | None:
    m = re.search(r"\d[\d,]*(?:\.\d+)?", text or "")
    if not m:
        return None
    return round(float(m.group().replace(",", "")))


def build_message(month: str, notices: list[dict]) -> str:
    year, mon = month.split("-")
    subject = f"{int(year)}年{int(mon)}月繳費通知彙整（{len(notices)} 筆）"
    if not notices:
        return format_message(subject, "上個月沒有登記繳費通知。")

    def sort_key(n: dict):
        due = parse_due(n.get("due_date", ""))
        return (due is None, due or date.max, n.get("day", ""))

    lines, total, unknown, left_out = [], 0, 0, 0
    for n in sorted(notices, key=sort_key):
        amount = n.get("amount") or gcal.UNSTATED
        due = n.get("due_date") or gcal.UNSTATED
        lines.append(f"- {n.get('sender') or '（未知）'}｜{n.get('item') or gcal.UNSTATED}｜{amount}｜期限 {due}")
        value = parse_amount(n.get("amount", ""))
        if value is None:
            unknown += 1
        elif not _NT_DOLLARS.fullmatch(n["amount"].strip()):
            left_out += 1
        else:
            total += value
    footer = f"載明金額合計：{total:,} 元"
    notes = [f"{unknown} 筆未載明金額"] if unknown else []
    if left_out:
        notes.append(f"{left_out} 筆不是單純的台幣金額，未計入")
    if notes:
        footer += f"（另有 {'、'.join(notes)}）"
    return format_message(subject, "\n".join(lines) + "\n\n" + footer)


def run_if_due(
    settings: Settings,
    now: datetime,
    calendar: gcal.CalendarApi | None = None,
    sender: Callable[[str, str, str], None] = send_telegram,
) -> str | None:
    """Send the summary if one is due. Returns the month sent, or None."""
    if not (settings.telegram_bot_token and settings.telegram_chat_id):
        return None
    if calendar is None and not gcal.token_path(settings.data_dir).exists():
        return None  # Google Calendar is optional too
    state = Path(settings.data_dir) / STATE_FILE
    if not state.exists():
        first = previous_month(now.astimezone(ZoneInfo(settings.timezone)).date())
        state.write_text(first, encoding="utf-8")
        log.info("monthly bills: starting after %s", first)
        return None
    month = month_due(now, settings.timezone, state.read_text(encoding="utf-8").strip())
    if month is None:
        return None
    if calendar is None:
        calendar = gcal.GoogleCalendar(gcal.token_path(settings.data_dir))
    text = build_message(month, gcal.notices_in_month(calendar, month))
    sender(settings.telegram_bot_token, settings.telegram_chat_id, text)
    state.write_text(month, encoding="utf-8")
    log.info("monthly bills: sent summary for %s", month)
    return month


def safe_run_if_due(settings: Settings, now: datetime) -> None:
    try:
        run_if_due(settings, now)
    except Exception as exc:  # retried on the next loop; never log the bot URL
        log.warning("monthly bills: failed (%s), will retry", type(exc).__name__)
