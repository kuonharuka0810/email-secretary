"""Claude Code brain: one run = one `claude -p` call, signed in with your subscription.

Claude Code gets no built-in tools (no shell, no files). Its only tools are
the secretary's, served by mcp_server.py. Each email thread keeps its own
Claude Code session, resumed with --resume, so a reply continues the same
conversation.
"""

from __future__ import annotations

import json
import logging
import os
import shutil
import subprocess
import sys
from datetime import datetime
from pathlib import Path

from . import memory, timers
from .agent import SYSTEM_PROMPT, RunResult, describe_events
from .config import Settings
from .store import Store

log = logging.getLogger(__name__)

REPO_ROOT = Path(__file__).resolve().parent.parent
# Start a fresh Claude Code session after this many runs in one thread.
MAX_RUNS_PER_CC_SESSION = 30


class ClaudeCodeError(RuntimeError):
    pass


class SessionNotFound(ClaudeCodeError):
    """--resume named a conversation this computer does not have; nothing was run."""


def python_for_mcp() -> str:
    """The MCP server talks over stdio, so it needs python.exe, not pythonw.exe."""
    exe = Path(sys.executable)
    if exe.name.lower() == "pythonw.exe" and (exe.parent / "python.exe").exists():
        return str(exe.parent / "python.exe")
    return sys.executable


def claude_command(settings: Settings) -> str:
    found = shutil.which(settings.claude_bin)
    if not found:
        raise ClaudeCodeError(f"找不到 Claude Code 執行檔：{settings.claude_bin}（請先安裝並登入）")
    return found


def parse_output(stdout: str) -> dict:
    """`--output-format json` prints one result object (some versions print a list of events)."""
    data = json.loads(stdout)
    if isinstance(data, list):
        results = [d for d in data if isinstance(d, dict) and d.get("type") == "result"]
        data = results[-1] if results else {}
    return data


class ClaudeCodeRun:
    def __init__(self, settings: Settings, store: Store, session: dict, now: datetime, runner=subprocess.run):
        self.s = settings
        self.store = store
        self.session = session
        self.now = now
        self.runner = runner  # swapped in tests

    def _workspace(self) -> Path:
        ws = Path(self.s.data_dir).resolve() / "workspace"
        ws.mkdir(parents=True, exist_ok=True)
        return ws

    def _mcp_config(self, ws: Path) -> Path:
        config = {
            "mcpServers": {
                "secretary": {
                    "type": "stdio",
                    "command": python_for_mcp(),
                    "args": ["-m", "app.mcp_server"],
                    "env": {
                        "PYTHONPATH": str(REPO_ROOT),
                        "PYTHONIOENCODING": "utf-8",
                        "SECRETARY_ENV_FILE": os.environ.get("SECRETARY_ENV_FILE", ""),
                        "SECRETARY_SESSION_ID": self.session["id"],
                        "DATA_DIR": str(Path(self.s.data_dir).resolve()),
                    },
                }
            }
        }
        path = ws / f"mcp-{self.session['id']}.json"
        path.write_text(json.dumps(config), encoding="utf-8")
        return path

    def _prompt(self, events: list[dict]) -> str:
        return (
            f"現在時間：{timers.fmt_local(self.now, self.s.timezone)}（{self.s.timezone}）\n\n"
            f"<memory>\n{memory.load_core(self.store)}\n</memory>\n\n"
            f"<events>\n{describe_events(events)}\n</events>"
        )

    def _invoke(self, prompt: str, mcp_path: Path, ws: Path, resume: str | None) -> dict:
        cmd = [
            claude_command(self.s),
            "-p",
            "--output-format", "json",
            "--tools", "",  # no shell, no file access: only the secretary's tools
            "--mcp-config", str(mcp_path),
            "--strict-mcp-config",
            "--allowedTools", "mcp__secretary",
            "--permission-mode", "dontAsk",
            "--append-system-prompt", SYSTEM_PROMPT,
        ]  # fmt: skip
        if self.s.claude_model:
            cmd += ["--model", self.s.claude_model]
        if resume:
            cmd += ["--resume", resume]
        proc = self.runner(
            cmd,
            input=prompt,
            capture_output=True,
            text=True,
            encoding="utf-8",
            cwd=ws,
            timeout=self.s.claude_timeout_seconds,
            # No console window flashing up when the daemon runs in the background.
            creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
        )
        if proc.returncode != 0 and not proc.stdout.strip():
            if resume and "No conversation found" in (proc.stderr or ""):
                raise SessionNotFound(f"找不到 Claude Code 對話：{resume}")
            raise ClaudeCodeError(f"claude 結束碼 {proc.returncode}：{(proc.stderr or '').strip()[:500]}")
        try:
            out = parse_output(proc.stdout)
        except json.JSONDecodeError as exc:
            raise ClaudeCodeError(f"無法解析 claude 輸出：{proc.stdout[:300]}") from exc
        if out.get("type") != "result":  # a run that worked always prints one, even with an empty answer
            raise ClaudeCodeError(f"claude 結束碼 {proc.returncode}，沒有結果：{(proc.stderr or '').strip()[:500]}")
        return out

    def execute(self, events: list[dict]) -> RunResult:
        # The MCP server reads the session from the store, so save it first.
        if self.session.get("cc_runs", 0) >= MAX_RUNS_PER_CC_SESSION:
            self.session.pop("cc_session_id", None)
            self.session["cc_runs"] = 0
        self.store.save_session(self.session)
        sent_before = self.session.get("emails_sent_total", 0)

        ws = self._workspace()
        mcp_path = self._mcp_config(ws)
        prompt = self._prompt(events)
        resume = self.session.get("cc_session_id")
        try:
            out = self._invoke(prompt, mcp_path, ws, resume)
            if resume and out.get("is_error") and not out.get("session_id"):
                log.info("resume of %s failed, starting a new Claude Code session", resume)
                out = self._invoke(prompt, mcp_path, ws, None)
        except SessionNotFound:
            log.info("Claude Code session %s is gone, starting a new one", resume)
            # Forget it before trying again, so a failure here does not bring it back.
            self.session.pop("cc_session_id", None)
            self.session["cc_runs"] = 0
            self.store.save_session(self.session)
            out = self._invoke(prompt, mcp_path, ws, None)
        finally:
            mcp_path.unlink(missing_ok=True)

        # Pick up what the MCP server changed (email thread, counters).
        self.session = self.store.get_session(self.session["id"]) or self.session
        if out.get("is_error"):
            raise ClaudeCodeError(
                f"Claude Code 回報錯誤：{str(out.get('result') or out.get('subtype'))[:500]}"
            )
        if out.get("session_id"):
            self.session["cc_session_id"] = out["session_id"]
        self.session["cc_runs"] = self.session.get("cc_runs", 0) + 1
        self.store.save_session(self.session)

        result = RunResult()
        result.emails_sent = self.session.get("emails_sent_total", 0) - sent_before
        result.outcome = "sent" if result.emails_sent else "no_message"
        result.usage = {"cost_usd": out.get("total_cost_usd"), "turns": out.get("num_turns")}
        return result
