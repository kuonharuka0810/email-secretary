"""Settings read from environment variables."""

from __future__ import annotations

import os
from dataclasses import dataclass


def _bool(name: str, default: bool) -> bool:
    raw = os.environ.get(name)
    if raw is None:
        return default
    return raw.strip().lower() in {"1", "true", "yes", "on"}


@dataclass(frozen=True)
class Settings:
    # Who the secretary works for. Only mail from this address is accepted.
    owner_email: str = ""
    # The secretary's own mailbox (a dedicated Gmail account is recommended).
    agent_email: str = ""
    mail_password: str = ""
    imap_host: str = "imap.gmail.com"
    smtp_host: str = "smtp.gmail.com"
    smtp_port: int = 465
    # Reject mail the receiving server did not confirm as sent by the From domain
    # (DMARC, or SPF/DKIM for that same domain), so a forged From: line cannot drive the agent.
    require_sender_auth: bool = True
    # "smtp" sends real mail; "file" writes it to <data_dir>/outbox.jsonl (dry run).
    mail_transport: str = "smtp"

    timezone: str = "Asia/Taipei"
    user_id: str = "owner"

    model: str = "claude-opus-5-5"
    effort: str = "medium"
    max_tool_rounds: int = 12
    # Start a fresh session once a thread's history grows past this many messages.
    max_session_messages: int = 60

    store: str = "firestore"  # "firestore", "sqlite" or "memory"
    # Where the SQLite file, logs and the Claude Code workspace live (local runs).
    data_dir: str = "data"

    # "api": Messages API with ANTHROPIC_API_KEY (billed per token).
    # "claude-code": run `claude -p` signed in with your Claude subscription.
    brain: str = "api"
    claude_bin: str = "claude"
    claude_model: str = ""  # empty: Claude Code's default model
    claude_timeout_seconds: int = 600
    lease_seconds: int = 600
    max_event_attempts: int = 3

    # Optional: also forward every mail sent to the owner to this Telegram chat.
    telegram_bot_token: str = ""
    telegram_chat_id: str = ""

    # Optional: watch pull requests on these repositories (owner/repo) and email a report.
    github_repos: tuple[str, ...] = ()
    github_token: str = ""  # empty: use `gh auth token`
    github_poll_seconds: int = 300


def load_settings() -> Settings:
    env = os.environ
    return Settings(
        owner_email=env.get("OWNER_EMAIL", "").strip().lower(),
        agent_email=env.get("AGENT_EMAIL", "").strip(),
        mail_password=env.get("MAIL_PASSWORD", ""),
        imap_host=env.get("IMAP_HOST", "imap.gmail.com"),
        smtp_host=env.get("SMTP_HOST", "smtp.gmail.com"),
        smtp_port=int(env.get("SMTP_PORT", "465")),
        require_sender_auth=_bool("REQUIRE_SENDER_AUTH", True),
        mail_transport=env.get("MAIL_TRANSPORT", "smtp").strip().lower(),
        timezone=env.get("TIMEZONE", "Asia/Taipei"),
        user_id=env.get("USER_ID", "owner"),
        model=env.get("MODEL", "claude-opus-5-5"),
        effort=env.get("EFFORT", "medium"),
        max_tool_rounds=int(env.get("MAX_TOOL_ROUNDS", "12")),
        max_session_messages=int(env.get("MAX_SESSION_MESSAGES", "60")),
        store=env.get("STORE", "firestore"),
        data_dir=env.get("DATA_DIR", "data"),
        brain=env.get("BRAIN", "api").strip().lower(),
        claude_bin=env.get("CLAUDE_BIN", "claude"),
        claude_model=env.get("CLAUDE_MODEL", ""),
        claude_timeout_seconds=int(env.get("CLAUDE_TIMEOUT_SECONDS", "600")),
        lease_seconds=int(env.get("LEASE_SECONDS", "600")),
        max_event_attempts=int(env.get("MAX_EVENT_ATTEMPTS", "3")),
        telegram_bot_token=env.get("TELEGRAM_BOT_TOKEN", "").strip(),
        telegram_chat_id=env.get("TELEGRAM_CHAT_ID", "").strip(),
        github_repos=tuple(r.strip() for r in env.get("GITHUB_REPOS", "").split(",") if r.strip()),
        github_token=env.get("GITHUB_TOKEN", "").strip(),
        github_poll_seconds=int(env.get("GITHUB_POLL_SECONDS", "300")),
    )


def load_env_file(path: str) -> None:
    """Read KEY=VALUE lines into os.environ (existing variables win)."""
    if not os.path.exists(path):
        return
    with open(path, encoding="utf-8") as fh:
        for raw in fh:
            line = raw.strip()
            if not line or line.startswith("#") or "=" not in line:
                continue
            key, value = line.split("=", 1)
            os.environ.setdefault(key.strip(), value.strip().strip('"').strip("'"))
