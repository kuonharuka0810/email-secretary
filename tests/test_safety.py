"""Inbox rules, dedupe, single worker, retries, and tool guards."""

from __future__ import annotations

import anthropic
import httpx

from app.mail import parse_mail
from app.tick import tick
from app.worker import run_once

from .conftest import mail, reply, runs_of, sessions_of, text, tool


def test_only_owner_mail_with_auth_pass_is_accepted(deps):
    deps.mailer.inbox += [
        mail("hi", n=1, sender="stranger@example.com"),
        mail("hi", n=2, authenticated=False),
    ]
    assert tick(deps)["mail"] == 0
    assert deps.client.calls == []


def test_same_message_is_queued_once(deps):
    deps.mailer.inbox += [mail("買牛奶"), mail("買牛奶")]
    deps.client.script = [reply(text("ok"))]
    assert tick(deps)["mail"] == 1


def test_second_worker_backs_off_while_lease_is_held(deps, clock):
    from app import inbox

    deps.mailer.inbox.append(mail("hi"))
    inbox.ingest_mail(deps.store, deps.mailer, deps.settings, clock())
    assert deps.store.acquire_lease("someone-else", clock(), 600)
    assert run_once(deps, clock()) == []
    assert deps.client.calls == []


def test_orphaned_processing_events_are_retried(deps, clock):
    from app import inbox

    deps.mailer.inbox.append(mail("hi"))
    inbox.ingest_mail(deps.store, deps.mailer, deps.settings, clock())
    [ev] = deps.store.events_with_status("pending")
    deps.store.update_event(ev["id"], {"status": "processing"})  # a worker died mid-run
    deps.client.script = [reply(text("ok"))]
    assert len(run_once(deps, clock())) == 1
    assert deps.store.events_with_status("done")


def test_api_errors_retry_then_fail(deps, clock):
    deps.mailer.inbox.append(mail("hi"))
    err = anthropic.APIConnectionError(request=httpx.Request("POST", "https://api.anthropic.com"))
    deps.client.script = [err, err, err]
    for _ in range(3):
        summary = tick(deps)
        assert summary["runs"][0]["outcome"] == "error"
    assert deps.store.events_with_status("failed")
    assert tick(deps)["runs"] == []
    assert len(runs_of(deps.store)) == 3


def test_tool_errors_are_returned_to_the_model(deps):
    deps.mailer.inbox.append(mail("hi"))
    deps.client.script = [
        reply(
            tool("write_memory", path="../secrets.md", content="x"),
            tool("set_timer", note="x", at="2020-01-01T00:00"),
            tool("delete_memory", path="instructions.md"),
            tool("no_such_tool"),
        ),
        reply(text("ok")),
    ]
    tick(deps)
    results = deps.client.calls[1]["messages"][-1]["content"]
    assert [r["is_error"] for r in results] == [True, True, True, True]
    assert deps.store.read_memory("../secrets.md") is None


def test_email_cap_per_run(deps):
    deps.mailer.inbox.append(mail("hi"))
    deps.client.script = [
        reply(*[tool("send_email", body=f"#{i}") for i in range(4)]),
        reply(text("ok")),
    ]
    tick(deps)
    assert len(deps.mailer.sent) == 3


def test_saved_transcript_stays_valid_after_max_tokens(deps):
    deps.mailer.inbox.append(mail("hi"))
    deps.client.script = [reply(tool("send_email", body="cut"), stop="max_tokens")]
    summary = tick(deps)
    assert summary["runs"][0]["outcome"] == "max_tokens"
    assert deps.mailer.sent == []
    [session] = sessions_of(deps.store)
    assert session["messages"][-1]["role"] == "user"
    assert session["messages"][-1]["content"][0]["type"] == "tool_result"


def test_parse_mail_reads_threading_and_auth():
    raw = (
        "From: Owner <Owner@Example.com>\r\n"
        "To: bot@example.com\r\n"
        "Subject: =?UTF-8?B?5b6F6L6m?=\r\n"
        "Message-ID: <abc@example.com>\r\n"
        "In-Reply-To: <sent-1@secretary.test>\r\n"
        "References: <root@x> <sent-1@secretary.test>\r\n"
        "Authentication-Results: mx.google.com; dkim=pass header.i=@example.com; spf=pass\r\n"
        "Content-Type: text/plain; charset=utf-8\r\n\r\n"
        "好的\r\n"
    ).encode()
    m = parse_mail(raw)
    assert m.sender == "owner@example.com"
    assert m.subject == "待辦"
    assert m.in_reply_to == "<sent-1@secretary.test>"
    assert m.references == ["<root@x>", "<sent-1@secretary.test>"]
    assert m.authenticated and m.body == "好的"


def test_http_endpoints(deps, monkeypatch):
    from fastapi.testclient import TestClient

    from app import main

    monkeypatch.setattr(main, "deps", lambda: deps)
    client = TestClient(main.app)
    assert client.get("/healthz").json() == {"ok": True}
    assert client.post("/tick").json() == {"mail": 0, "timers": 0, "runs": []}
