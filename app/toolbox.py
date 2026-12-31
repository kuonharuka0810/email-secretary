"""The secretary's tools, shared by every brain.

The Messages API loop (agent.py) calls these in process. The Claude Code
brain reaches the same functions through the MCP server (mcp_server.py).
"""

from __future__ import annotations

import logging
from datetime import datetime

from . import memory, outbox, timers
from .config import Settings
from .mail import Mailer
from .store import Store

log = logging.getLogger(__name__)

MAX_EMAILS_PER_RUN = 3


class ToolError(Exception):
    pass


class Toolbox:
    def __init__(
        self,
        store: Store,
        mailer: Mailer,
        settings: Settings,
        session: dict,
        now: datetime,
        persist_session: bool = False,
        calendar=None,
    ) -> None:
        # A gcal.CalendarApi; built from the stored Google token on first use.
        self._calendar = calendar
        self.store = store
        self.mailer = mailer
        self.s = settings
        self.session = session
        self.now = now
        # True when another process owns the run (Claude Code + MCP): save thread
        # changes right away so the worker sees them.
        self.persist_session = persist_session
        self.emails_sent = 0

    def send_email(self, body: str, subject: str | None = None) -> str:
        if self.emails_sent >= MAX_EMAILS_PER_RUN:
            raise ToolError(f"每次執行最多寄 {MAX_EMAILS_PER_RUN} 封信")
        if self.persist_session:
            self.session = self.store.get_session(self.session["id"]) or self.session
        subj = outbox.send_in_session(self.store, self.mailer, self.s, self.session, self.now, body, subject)
        if self.persist_session:
            self.session["emails_sent_total"] = self.session.get("emails_sent_total", 0) + 1
            self.store.save_session(self.session)
        self.emails_sent += 1
        return f"已寄出（{subj}）"

    def set_timer(
        self, note: str, at: str | None = None, cron: str | None = None, follow_up: bool = False
    ) -> str:
        try:
            t = timers.create_timer(
                self.store,
                self.s.timezone,
                self.now,
                note,
                at=at,
                cron=cron,
                follow_up=follow_up,
                session_id=self.session["id"],
            )
        except timers.TimerError as exc:
            raise ToolError(str(exc)) from exc
        return f"已設定 timer {t['id']}，下次觸發 {timers.fmt_local(t['due_at'], self.s.timezone)}"

    def list_timers(self) -> str:
        rows = [
            f"- {t['id']}｜{timers.fmt_local(t['due_at'], self.s.timezone)}"
            f"{'｜' + t['cron'] if t.get('cron') else ''}｜{t['note']}"
            for t in self.store.active_timers()
        ]
        return "\n".join(rows) or "（沒有進行中的 timer）"

    def cancel_timer(self, timer_id: str) -> str:
        t = self.store.get_timer(timer_id)
        if not t or t["status"] != "active":
            raise ToolError(f"找不到進行中的 timer：{timer_id}")
        self.store.update_timer(timer_id, {"status": "cancelled"})
        return f"已取消 {timer_id}"

    def list_memory(self) -> str:
        return "\n".join(self.store.list_memory()) or "（沒有記憶檔）"

    def read_memory(self, path: str) -> str:
        content = self.store.read_memory(self._path(path))
        if content is None:
            raise ToolError(f"沒有這個檔案：{path}")
        return content

    def write_memory(self, path: str, content: str) -> str:
        path = self._path(path)
        if len(content) > memory.MAX_FILE_CHARS:
            raise ToolError(f"內容超過 {memory.MAX_FILE_CHARS} 字，請拆成較小的檔案")
        self.store.write_memory(path, content)
        return f"已寫入 {path}"

    def delete_memory(self, path: str) -> str:
        path = self._path(path)
        if path in (memory.INSTRUCTIONS, memory.REPORTED):
            raise ToolError(f"{path} 不能刪除")
        self.store.delete_memory(path)
        return f"已刪除 {path}"

    def add_payment_notice(
        self, sender: str, item: str, amount: str = "", due_date: str = "", message_id: str = ""
    ) -> str:
        from . import gcal

        message_id = message_id or (self.session.get("thread") or {}).get("last_message_id", "")
        gmail_id = ""
        if message_id and self.s.mail_transport == "smtp" and self.s.agent_email and self.s.mail_password:
            from .mail import gmail_message_id

            try:
                gmail_id = gmail_message_id(self.s, message_id)
            except Exception:  # the link falls back to a Gmail search
                gmail_id = ""
        try:
            if self._calendar is None:
                self._calendar = gcal.GoogleCalendar(gcal.token_path(self.s.data_dir))
            status, day = gcal.record_payment_notice(
                self._calendar,
                self.now,
                self.s.timezone,
                sender,
                item,
                amount,
                due_date,
                message_id,
                gmail_id,
                self.s.agent_email,
            )
        except gcal.CalendarError as exc:
            raise ToolError(str(exc)) from exc
        return {
            "created": f"已在 {day} 建立「{gcal.notice_title(sender, amount)}」",
            "duplicate": f"{day} 已有完全相同的一筆繳費通知，沒有重複加入",
        }[status]

    def _path(self, path: str) -> str:
        try:
            return memory.check_path(path)
        except memory.MemoryPathError as exc:
            raise ToolError(str(exc)) from exc

    NAMES = (
        "send_email",
        "set_timer",
        "list_timers",
        "cancel_timer",
        "list_memory",
        "read_memory",
        "write_memory",
        "delete_memory",
        "add_payment_notice",
    )

    def call(self, name: str, args: dict) -> tuple[str, bool]:
        """Run a tool by name. Returns (text, is_error); never raises."""
        if name not in self.NAMES or not isinstance(args, dict):
            return f"未知的工具：{name}", True
        try:
            return getattr(self, name)(**args), False
        except ToolError as exc:
            return str(exc), True
        except TypeError as exc:
            return f"參數錯誤：{exc}", True
        except Exception as exc:  # e.g. SMTP down: report it to the model
            log.exception("tool %s failed", name)
            return f"工具執行失敗：{type(exc).__name__}", True
