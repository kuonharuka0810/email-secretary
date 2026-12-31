"""MCP server that gives Claude Code the secretary's tools.

Claude Code starts this process for one run (see brain_cc.py) and talks to
it over stdio. It reads the same settings file as the daemon and works on
the same SQLite store, scoped to one session:

    SECRETARY_ENV_FILE    path of secretary.env
    SECRETARY_SESSION_ID  the session this run belongs to
"""

from __future__ import annotations

import os

from mcp.server.fastmcp import FastMCP
from mcp.server.fastmcp.exceptions import ToolError as McpToolError

from .config import load_env_file, load_settings
from .deps import make_mailer, make_store, utcnow
from .toolbox import Toolbox

mcp = FastMCP("secretary")
_toolbox: Toolbox | None = None


def toolbox() -> Toolbox:
    global _toolbox
    if _toolbox is None:
        load_env_file(os.environ.get("SECRETARY_ENV_FILE", "secretary.env"))
        settings = load_settings()
        store = make_store(settings)
        session_id = os.environ["SECRETARY_SESSION_ID"]
        session = store.get_session(session_id) or {"id": session_id, "thread": {}}
        _toolbox = Toolbox(store, make_mailer(settings), settings, session, utcnow(), persist_session=True)
    return _toolbox


def _call(name: str, **args) -> str:
    args = {k: v for k, v in args.items() if v not in (None, "")}
    text, is_error = toolbox().call(name, args)
    if is_error:
        raise McpToolError(text)
    return text


@mcp.tool()
def send_email(body: str, subject: str = "") -> str:
    """Email the user. In an existing thread this replies in that thread.
    Give a subject when starting a new thread (for example a timer-triggered reminder), or when
    following up on one of several reminders: then the subject that reminder had."""
    return _call("send_email", body=body, subject=subject)


@mcp.tool()
def set_timer(note: str, at: str = "", cron: str = "", follow_up: bool = False) -> str:
    """Schedule a future wake-up. Give exactly one of `at` (one-off, ISO time such as
    2026-11-21T09:00) or `cron` (recurring, 5-field cron in the user's time zone).
    Set follow_up to true to continue this conversation when it fires."""
    return _call("set_timer", note=note, at=at, cron=cron, follow_up=follow_up or None)


@mcp.tool()
def list_timers() -> str:
    """List active timers with their ids and due times."""
    return _call("list_timers")


@mcp.tool()
def cancel_timer(timer_id: str) -> str:
    """Cancel an active timer by id."""
    return _call("cancel_timer", timer_id=timer_id)


@mcp.tool()
def list_memory() -> str:
    """List memory file paths."""
    return _call("list_memory")


@mcp.tool()
def read_memory(path: str) -> str:
    """Read a memory file."""
    return _call("read_memory", path=path)


@mcp.tool()
def write_memory(path: str, content: str) -> str:
    """Create or overwrite a memory file (Markdown). Paths look like progress/dentist.md."""
    return _call("write_memory", path=path, content=content)


@mcp.tool()
def delete_memory(path: str) -> str:
    """Delete a memory file, for example a finished to-do."""
    return _call("delete_memory", path=path)


@mcp.tool()
def add_payment_notice(
    sender: str, item: str, amount: str = "", due_date: str = "", message_id: str = ""
) -> str:
    """Record one forwarded payment notice as its own private all-day Google Calendar event on the
    day it was received. sender: who sent the original
    notice; item: what is being paid; amount and due_date: only if the notice states them, as written;
    message_id: the message_id attribute of the email event carrying this notice (links the event to it)."""
    return _call(
        "add_payment_notice", sender=sender, item=item, amount=amount, due_date=due_date, message_id=message_id
    )


if __name__ == "__main__":
    mcp.run()
