"""Always-on secretary for your own computer.

    python -m app.daemon                # uses secretary.env in the current folder
    python -m app.daemon --env-file D:\\secretary\\secretary.env
    python -m app.daemon --once         # one tick, then exit (for checking setup)

The process sleeps until something happens: new mail (IMAP IDLE) or the
next timer coming due. Only then does it run a tick, and a tick only calls
Claude when there is an event to handle.
"""

from __future__ import annotations

import argparse
import logging
import os
import sys
import threading
from datetime import datetime
from logging.handlers import RotatingFileHandler
from pathlib import Path

from . import monthly_bills
from .config import Settings, load_env_file, load_settings
from .deps import build
from .store import Store
from .tick import tick

log = logging.getLogger("app.daemon")

# Even with nothing scheduled, look again after this long. A safety net in
# case an IDLE connection dies silently; an empty tick never calls Claude.
MAX_SLEEP_SECONDS = 15 * 60


def seconds_until_next_timer(store: Store, now: datetime, cap: float = MAX_SLEEP_SECONDS) -> float:
    timers = store.active_timers()
    if not timers:
        return cap
    wait = (min(t["due_at"] for t in timers) - now).total_seconds()
    return max(1.0, min(cap, wait + 1))


def check_settings(s: Settings) -> list[str]:
    problems = []
    if not s.owner_email:
        problems.append("OWNER_EMAIL 未設定")
    if s.mail_transport == "smtp" and not (s.agent_email and s.mail_password):
        problems.append("AGENT_EMAIL / MAIL_PASSWORD 未設定")
    if s.store == "firestore":
        problems.append("本機請設 STORE=sqlite")
    return problems


def setup_logging(data_dir: str) -> None:
    Path(data_dir).mkdir(parents=True, exist_ok=True)
    handlers: list[logging.Handler] = [
        RotatingFileHandler(
            Path(data_dir) / "secretary.log", maxBytes=2_000_000, backupCount=3, encoding="utf-8"
        )
    ]
    if sys.stderr is not None:  # None under pythonw.exe
        handlers.append(logging.StreamHandler())
    logging.basicConfig(
        level=logging.INFO, format="%(asctime)s %(levelname)s %(name)s: %(message)s", handlers=handlers
    )


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="python -m app.daemon")
    parser.add_argument("--env-file", default=os.environ.get("SECRETARY_ENV_FILE", "secretary.env"))
    parser.add_argument("--once", action="store_true", help="run one tick and exit")
    args = parser.parse_args(argv)

    env_file = str(Path(args.env_file).resolve())
    load_env_file(env_file)
    # The MCP server started by Claude Code reads the same file.
    os.environ["SECRETARY_ENV_FILE"] = env_file
    os.environ.setdefault("STORE", "sqlite")
    os.environ.setdefault("BRAIN", "claude-code")
    settings = load_settings()
    setup_logging(settings.data_dir)

    problems = check_settings(settings)
    if problems:
        for p in problems:
            log.error("設定錯誤：%s（%s）", p, env_file)
        return 2

    deps = build(settings)
    if args.once:
        log.info("tick: %s", tick(deps))
        return 0

    wake = threading.Event()
    watcher = None
    if settings.mail_transport == "smtp":
        from .idle import IdleWatcher

        watcher = IdleWatcher(settings, wake)
        watcher.start()
    telegram = None
    if settings.telegram_bot_token and settings.telegram_chat_id:
        from .telegram_inbox import TelegramInbox

        telegram = TelegramInbox(settings, deps.store, wake)
        telegram.start()
    github = None
    if settings.github_repos:
        from .github_watch import GithubWatchThread

        github = GithubWatchThread(settings, deps.mailer)
        github.start()
    monthly = bool(settings.telegram_bot_token and settings.telegram_chat_id)
    log.info("secretary started (brain=%s, store=%s)", settings.brain, settings.store)
    try:
        while True:
            wake.clear()
            try:
                summary = tick(deps)
                if summary["mail"] or summary["timers"] or summary["runs"]:
                    log.info("tick: %s", summary)
            except Exception:
                log.exception("tick failed")
            now = deps.clock()
            if monthly:
                monthly_bills.safe_run_if_due(settings, now)
                to_monthly = (monthly_bills.next_send_time(now, settings.timezone) - now).total_seconds()
                wait = min(seconds_until_next_timer(deps.store, now), max(1.0, to_monthly + 1))
            else:
                wait = seconds_until_next_timer(deps.store, now)
            wake.wait(wait)
    except KeyboardInterrupt:
        log.info("stopped")
    finally:
        if watcher:
            watcher.stop()
        if github:
            github.stop()
        if telegram:
            telegram.stop()
    return 0


if __name__ == "__main__":
    sys.exit(main())
