"""The Claude Code brain, the MCP server and the local daemon."""

from __future__ import annotations

import json
import subprocess
import sys
import threading
from dataclasses import replace
from datetime import timedelta
from pathlib import Path

import pytest

from app import brain_cc, daemon, idle
from app.tick import tick
from app.toolbox import Toolbox

from .conftest import START, mail


class FakeClaude:
    """Stands in for `claude -p`: runs the secretary's tools the way the MCP server would."""

    def __init__(self, store, settings, mailer):
        self.store, self.settings, self.mailer = store, settings, mailer
        self.calls: list[dict] = []
        self.script: list = []  # each item: list of (tool, args), or a dict to print as output

    def __call__(self, cmd, **kw):
        mcp = json.loads(Path(cmd[cmd.index("--mcp-config") + 1]).read_text(encoding="utf-8"))
        env = mcp["mcpServers"]["secretary"]["env"]
        self.calls.append({"cmd": cmd, "input": kw["input"], "cwd": kw["cwd"], "env": env})
        step = self.script.pop(0)
        if isinstance(step, dict):
            out = step
        else:
            session = self.store.get_session(env["SECRETARY_SESSION_ID"])
            box = Toolbox(self.store, self.mailer, self.settings, session, START, persist_session=True)
            for name, args in step:
                text, is_error = box.call(name, args)
                assert not is_error, text
            out = {"type": "result", "is_error": False, "session_id": f"cc-{len(self.calls)}", "num_turns": 3}
        return subprocess.CompletedProcess(cmd, 0, stdout=json.dumps(out), stderr="")


@pytest.fixture
def cc(deps, settings, tmp_path, monkeypatch):
    deps.settings = replace(settings, brain="claude-code", data_dir=str(tmp_path))
    fake = FakeClaude(deps.store, deps.settings, deps.mailer)
    monkeypatch.setattr(brain_cc, "claude_command", lambda s: "claude")
    real_init = brain_cc.ClaudeCodeRun.__init__

    def init(self, *a, **kw):
        real_init(self, *a, **kw)
        self.runner = fake

    monkeypatch.setattr(brain_cc.ClaudeCodeRun, "__init__", init)
    return fake


def test_claude_code_handles_mail_with_only_secretary_tools(deps, cc):
    deps.mailer.inbox.append(mail("明天九點提醒我繳電話費"))
    cc.script = [
        [
            ("set_timer", {"note": "繳電話費", "at": "2026-11-21T09:00"}),
            ("send_email", {"body": "好，明天 09:00 提醒你。"}),
        ]
    ]

    summary = tick(deps)

    assert summary["runs"][0]["outcome"] == "sent"
    assert summary["runs"][0]["emails_sent"] == 1
    [sent] = deps.mailer.sent
    assert sent["subject"] == "Re: 待辦" and sent["in_reply_to"] == "<in-1@example.com>"
    assert len(deps.store.active_timers()) == 1
    call = cc.calls[0]
    cmd = call["cmd"]
    # No built-in tools; only the secretary's MCP tools, no permission prompts.
    assert cmd[cmd.index("--tools") + 1] == ""
    assert "--strict-mcp-config" in cmd and "--bare" not in cmd
    assert cmd[cmd.index("--allowedTools") + 1] == "mcp__secretary"
    assert "--resume" not in cmd
    assert "明天九點" in call["input"] and "instructions.md" in call["input"]
    # The MCP config file is removed after the run (it names the session).
    assert list((cc.calls[0]["cwd"]).glob("mcp-*.json")) == []


def test_reply_resumes_the_claude_code_session(deps, cc):
    deps.mailer.inbox.append(mail("提醒我買牛奶"))
    cc.script = [[("send_email", {"body": "好"})]]
    tick(deps)
    first = deps.mailer.sent[0]["message_id"]

    deps.mailer.inbox.append(mail("改成買豆漿", n=2, in_reply_to=first))
    cc.script = [[("send_email", {"body": "已改"})]]
    tick(deps)

    cmd = cc.calls[1]["cmd"]
    assert cmd[cmd.index("--resume") + 1] == "cc-1"
    assert cc.calls[0]["env"]["SECRETARY_SESSION_ID"] == cc.calls[1]["env"]["SECRETARY_SESSION_ID"]
    assert deps.mailer.sent[1]["in_reply_to"] == "<in-2@example.com>"


def gone(cmd):
    """What `claude -p --resume` prints for a conversation it does not have (2.1.358)."""
    err = f"No conversation found with session ID: {cmd[cmd.index('--resume') + 1]}\n"
    return subprocess.CompletedProcess(cmd, 1, stdout="", stderr=err)


def test_lost_claude_code_session_starts_a_new_one(deps, cc, clock, monkeypatch):
    deps.mailer.inbox.append(mail("提醒我買牛奶"))
    cc.script = [[("send_email", {"body": "好"})]]
    tick(deps)
    first = deps.mailer.sent[0]["message_id"]
    commands = []

    def run(self, cmd, **kw):
        commands.append(cmd)
        return gone(cmd) if "--resume" in cmd else real_call(self, cmd, **kw)

    real_call = FakeClaude.__call__
    monkeypatch.setattr(FakeClaude, "__call__", run)
    deps.mailer.inbox.append(mail("改成買豆漿", n=2, in_reply_to=first))
    # The new conversation fails once too: the lost id must not come back on the retry.
    cc.script = [{"type": "result", "is_error": True}, [("send_email", {"body": "已改"})]]
    assert tick(deps)["runs"][0]["outcome"] == "error"
    assert tick(deps)["runs"][0]["outcome"] == "sent"

    assert ["--resume" in c for c in commands] == [True, False, False]
    assert [m["body"] for m in deps.mailer.sent] == ["好", "已改"]
    session = deps.store.get_session(cc.calls[-1]["env"]["SECRETARY_SESSION_ID"])
    assert session["cc_session_id"] == f"cc-{len(cc.calls)}" and session["cc_runs"] == 1


@pytest.mark.parametrize("code, stdout", [(1, '[{"type": "system"}]'), (0, '[{"type": "system"}]'), (0, "{}")])
def test_output_without_a_result_is_an_error(deps, cc, monkeypatch, code, stdout):
    out = subprocess.CompletedProcess([], code, stdout=stdout, stderr="API Error: overloaded")
    monkeypatch.setattr(FakeClaude, "__call__", lambda self, cmd, **kw: out)
    deps.mailer.inbox.append(mail("hi"))
    [run] = tick(deps)["runs"]
    assert run["outcome"] == "error" and "overloaded" in run["error"]
    assert deps.store.events_with_status("pending")  # tried again later


def test_other_resume_errors_are_not_run_twice(deps, cc, monkeypatch):
    deps.store.save_session({"id": "s1", "cc_session_id": "cc-1"})
    calls = []

    def run(self, cmd, **kw):
        calls.append(cmd)
        return subprocess.CompletedProcess(cmd, 1, stdout="", stderr="API Error: overloaded")

    monkeypatch.setattr(FakeClaude, "__call__", run)
    brain = brain_cc.ClaudeCodeRun(deps.settings, deps.store, deps.store.get_session("s1"), START)
    with pytest.raises(brain_cc.ClaudeCodeError, match="overloaded"):
        brain.execute([])
    assert len(calls) == 1 and deps.store.get_session("s1")["cc_session_id"] == "cc-1"


def test_claude_code_error_retries_then_fails(deps, cc, clock):
    deps.mailer.inbox.append(mail("hi"))
    cc.script = [{"type": "result", "is_error": True, "subtype": "error_during_execution"}] * 3
    for _ in range(3):
        summary = tick(deps)
        clock.advance(minutes=1)
    assert summary["runs"][0]["error"]
    assert deps.store.events_with_status("failed")


def test_parse_output_accepts_event_lists():
    out = brain_cc.parse_output(json.dumps([{"type": "system"}, {"type": "result", "session_id": "x"}]))
    assert out["session_id"] == "x"


def test_mcp_server_serves_the_tools(tmp_path):
    """Start the real MCP server over stdio, as Claude Code would."""
    import anyio
    from mcp import ClientSession, StdioServerParameters
    from mcp.client.stdio import stdio_client

    from app.sqlite_store import SqliteStore

    env_file = tmp_path / "secretary.env"
    env_file.write_text(
        "OWNER_EMAIL=owner@example.com\nAGENT_EMAIL=bot@example.com\nSTORE=sqlite\nMAIL_TRANSPORT=file\n"
        f"DATA_DIR={tmp_path}\n",
        encoding="utf-8",
    )
    store = SqliteStore(tmp_path / "secretary.db")
    store.save_session({"id": "s1", "thread": {"subject": "待辦", "last_message_id": "<in-1@example.com>"}})
    run = brain_cc.ClaudeCodeRun(daemon_settings(tmp_path), store, {"id": "s1"}, START)
    server = json.loads(run._mcp_config(tmp_path).read_text(encoding="utf-8"))["mcpServers"]["secretary"]
    server["env"]["SECRETARY_ENV_FILE"] = str(env_file)

    async def go():
        params = StdioServerParameters(command=server["command"], args=server["args"], env=server["env"])
        async with stdio_client(params) as (r, w), ClientSession(r, w) as s:
            await s.initialize()
            names = {t.name for t in (await s.list_tools()).tools}
            sent = await s.call_tool("send_email", {"body": "測試"})
            bad = await s.call_tool("read_memory", {"path": "../x"})
            return names, sent, bad

    names, sent, bad = anyio.run(go)
    assert names == set(Toolbox.NAMES)
    assert not sent.isError and bad.isError
    [record] = [
        json.loads(line) for line in (tmp_path / "outbox.jsonl").read_text(encoding="utf-8").splitlines()
    ]
    assert record["to"] == "owner@example.com" and record["in_reply_to"] == "<in-1@example.com>"
    assert store.get_session("s1")["emails_sent_total"] == 1


def daemon_settings(tmp_path):
    from app.config import Settings

    return Settings(
        owner_email="owner@example.com", store="sqlite", data_dir=str(tmp_path), brain="claude-code"
    )


def test_daemon_sleeps_until_next_timer(deps):
    assert daemon.seconds_until_next_timer(deps.store, START) == daemon.MAX_SLEEP_SECONDS
    from app import timers

    timers.create_timer(deps.store, "Asia/Taipei", START, "x", at="2026-11-20T10:05")
    assert daemon.seconds_until_next_timer(deps.store, START) == 301
    assert daemon.seconds_until_next_timer(deps.store, START + timedelta(hours=1)) == 1.0


@pytest.fixture
def no_settings(monkeypatch):
    """daemon.main writes to os.environ. A variable that was missing is only removed again if it was set here first."""
    names = "OWNER_EMAIL AGENT_EMAIL MAIL_PASSWORD MAIL_TRANSPORT DATA_DIR STORE BRAIN SECRETARY_ENV_FILE"
    for key in names.split():
        monkeypatch.setenv(key, "")
        monkeypatch.delenv(key)


def test_daemon_once_with_dry_run_mailbox(tmp_path, no_settings):
    env_file = tmp_path / "secretary.env"
    env_file.write_text(
        f"OWNER_EMAIL=owner@example.com\nMAIL_TRANSPORT=file\nDATA_DIR={tmp_path}\n", encoding="utf-8"
    )
    assert daemon.main(["--env-file", str(env_file), "--once"]) == 0
    assert (tmp_path / "secretary.db").exists() and (tmp_path / "secretary.log").exists()


def test_daemon_refuses_missing_settings(tmp_path, no_settings, monkeypatch, caplog):
    monkeypatch.setenv("DATA_DIR", str(tmp_path))
    assert daemon.main(["--env-file", str(tmp_path / "missing.env"), "--once"]) == 2
    assert "OWNER_EMAIL" in caplog.text and "MAIL_PASSWORD" in caplog.text


class FakeImap:
    def __init__(self, responses):
        self.responses = responses
        self.idling = False

    def idle(self):
        self.idling = True

    def idle_check(self, timeout):
        if not self.responses:
            raise ConnectionError("gone")
        return self.responses.pop(0)

    def idle_done(self):
        self.idling = False

    def logout(self):
        pass


def test_idle_watcher_wakes_on_new_mail():
    from app.config import Settings

    wake = threading.Event()
    clients = [FakeImap([[], [(3, b"EXISTS")]])]

    def connect():
        if not clients:
            raise ConnectionError("offline")
        return clients.pop(0)

    watcher = idle.IdleWatcher(Settings(), wake, client_factory=connect)
    watcher.stop_event.wait = lambda t: watcher.stop()  # stop instead of backing off
    original_watch = watcher._watch
    seen = []

    def watch(client):
        wake.clear()  # ignore the wake from connecting
        try:
            original_watch(client)
        finally:
            seen.append(wake.is_set())

    watcher._watch = watch
    watcher.run()  # connect, two IDLE rounds, drop, stop
    assert seen == [True]


def test_idle_watcher_backs_off_when_the_server_refuses_idle():
    from app.config import Settings

    class NoIdle(FakeImap):
        def idle(self):
            raise ConnectionError("no IDLE")

    # Refused three times, then an IDLE that works for a while, then refused again.
    clients = [NoIdle([]), NoIdle([]), NoIdle([]), FakeImap([[]]), NoIdle([])]
    watcher = idle.IdleWatcher(Settings(), threading.Event(), client_factory=lambda: clients.pop(0))
    waits = []

    def wait(seconds):
        waits.append(seconds)
        if not clients:
            watcher.stop()

    watcher.stop_event.wait = wait
    watcher.run()
    assert waits == [5, 10, 20, 5, 10]


def test_mcp_uses_console_python(tmp_path, monkeypatch):
    assert brain_cc.python_for_mcp() == sys.executable
    windowless = tmp_path / "pythonw.exe"  # what the Windows scheduled task runs
    monkeypatch.setattr(sys, "executable", str(windowless))
    assert brain_cc.python_for_mcp() == str(windowless)  # no python.exe next to it
    (tmp_path / "python.exe").touch()
    assert brain_cc.python_for_mcp() == str(tmp_path / "python.exe")
