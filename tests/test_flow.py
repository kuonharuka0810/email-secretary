"""End-to-end ticks with a fake model, fake mailbox and in-memory store."""

from __future__ import annotations

from app import memory, timers
from app.tick import tick

from .conftest import lease_of, mail, reply, sessions_of, text, tool


def test_new_request_is_recorded_scheduled_and_confirmed(deps, clock):
    deps.mailer.inbox.append(mail("明天早上九點提醒我繳電話費"))
    deps.client.script = [
        reply(
            tool("write_memory", path="progress/phone-bill.md", content="繳電話費，11/21 09:00 提醒"),
            tool("set_timer", note="提醒繳電話費", at="2026-11-21T09:00"),
        ),
        reply(tool("send_email", body="好的，明天 09:00 提醒你繳電話費。")),
        reply(text("done")),
    ]

    summary = tick(deps)

    assert summary["mail"] == 1
    assert summary["runs"][0]["outcome"] == "sent"
    sent = deps.mailer.sent
    assert len(sent) == 1
    assert sent[0]["to"] == "owner@example.com"
    assert sent[0]["subject"] == "Re: 待辦"
    assert sent[0]["in_reply_to"] == "<in-1@example.com>"
    [timer] = deps.store.active_timers()
    assert timer["due_at"].isoformat() == "2026-11-21T01:00:00+00:00"  # 09:00 Taipei
    assert "繳電話費" in deps.store.read_memory("progress/phone-bill.md")
    assert "繳電話費" in deps.store.read_memory(memory.REPORTED)
    # The run saw the memory files and the event.
    first_turn = deps.client.calls[0]["messages"][0]["content"][0]["text"]
    assert "instructions.md" in first_turn and "明天早上九點" in first_turn
    # Request shape: caching, effort and refusal fallback are on.
    call = deps.client.calls[0]
    assert call["cache_control"] == {"type": "ephemeral"}
    assert call["output_config"] == {"effort": "medium"}
    assert call["fallbacks"] == "default"


def test_due_timer_wakes_agent_in_same_session(deps, clock):
    deps.mailer.inbox.append(mail("一小時後提醒我打電話給媽媽"))
    deps.client.script = [
        reply(tool("set_timer", note="提醒打電話給媽媽", at="2026-11-20T11:00", follow_up=True)),
        reply(tool("send_email", body="好，11:00 提醒你。")),
        reply(text("ok")),
    ]
    tick(deps)
    session_id = deps.store.events_with_status("done")[0]["session_id"]

    clock.advance(minutes=30)
    tick(deps)  # not due yet: no API call
    assert len(deps.client.calls) == 3

    clock.advance(minutes=31)
    deps.client.script = [reply(tool("send_email", body="該打電話給媽媽了。")), reply(text("ok"))]
    summary = tick(deps)

    assert summary["timers"] == 1
    assert deps.mailer.sent[-1]["body"] == "該打電話給媽媽了。"
    assert deps.mailer.sent[-1]["in_reply_to"] == deps.mailer.sent[0]["message_id"]
    timer_event = next(e for e in deps.store.events_with_status("done") if e["source"] == "timer")
    assert timer_event["session_id"] == session_id
    assert deps.store.active_timers() == []
    # The resumed run carried the earlier transcript.
    assert len(deps.client.calls[-2]["messages"]) > 1


def test_reply_resumes_session_of_thread(deps):
    deps.mailer.inbox.append(mail("幫我記得買牛奶"))
    deps.client.script = [reply(tool("send_email", body="記下了。要提醒嗎？")), reply(text("ok"))]
    tick(deps)
    asked = deps.mailer.sent[0]["message_id"]

    deps.mailer.inbox.append(mail("晚上八點提醒", n=2, in_reply_to=asked))
    deps.client.script = [reply(text("ok"))]
    tick(deps)

    sessions = {e["session_id"] for e in deps.store.events_with_status("done")}
    assert len(sessions) == 1


def test_several_mails_are_batched_into_one_run(deps):
    deps.mailer.inbox += [mail("買牛奶", n=1), mail("還有雞蛋", n=2), mail("跟麵包", n=3)]
    deps.client.script = [reply(tool("send_email", body="記下三樣。")), reply(text("ok"))]
    summary = tick(deps)
    assert len(summary["runs"]) == 1
    turn = deps.client.calls[0]["messages"][0]["content"][0]["text"]
    assert "買牛奶" in turn and "還有雞蛋" in turn and "跟麵包" in turn
    assert len(deps.mailer.sent) == 1


def test_run_can_end_without_email(deps):
    deps.mailer.inbox.append(mail("謝謝"))
    deps.client.script = [reply(text("Nothing to send."))]
    summary = tick(deps)
    assert summary["runs"][0]["outcome"] == "no_message"
    assert deps.mailer.sent == []


def test_recurring_schedule_advances(deps, clock):
    deps.mailer.inbox.append(mail("每天早上八點提醒我吃藥"))
    deps.client.script = [reply(tool("set_timer", note="提醒吃藥", cron="0 8 * * *")), reply(text("ok"))]
    tick(deps)
    [timer] = deps.store.active_timers()
    assert timer["due_at"].isoformat() == "2026-11-21T00:00:00+00:00"

    clock.advance(hours=22, minutes=1)  # 2026-11-21 08:01 Taipei
    deps.client.script = [
        reply(tool("send_email", body="吃藥時間到了", subject="吃藥提醒")),
        reply(text("ok")),
    ]
    tick(deps)
    [timer] = deps.store.active_timers()
    assert timer["due_at"].isoformat() == "2026-11-22T00:00:00+00:00"
    assert deps.mailer.sent[-1]["subject"] == "吃藥提醒"
    assert deps.mailer.sent[-1]["in_reply_to"] is None  # a schedule starts a new thread


def test_two_reminders_in_one_run_do_not_share_a_subject(deps, clock):
    for note in ("繳電費", "看牙醫"):
        timers.create_timer(deps.store, "Asia/Taipei", clock(), note, at="2026-11-20T10:05")
    clock.advance(minutes=6)
    deps.client.script = [
        reply(tool("send_email", body="今天要繳電費", subject="繳電費")),
        reply(tool("send_email", body="下午看牙醫", subject="看牙醫")),
        reply(tool("send_email", body="記得帶健保卡", subject="看牙醫")),
        reply(text("ok")),
    ]
    tick(deps)
    first, second, third = deps.mailer.sent
    assert [m["subject"] for m in deps.mailer.sent] == ["繳電費", "看牙醫", "Re: 看牙醫"]
    assert second["in_reply_to"] is None and third["in_reply_to"] == second["message_id"]

    # An answer to the first one stays in its thread, whatever subject is given.
    deps.mailer.inbox.append(mail("繳了", subject="Re: 繳電費", in_reply_to=first["message_id"]))
    deps.client.script = [reply(tool("send_email", body="好", subject="已完成")), reply(text("ok"))]
    tick(deps)
    answer = deps.mailer.sent[-1]
    assert answer["subject"] == "Re: 繳電費" and answer["in_reply_to"] == "<in-1@example.com>"
    assert answer["references"] == [first["message_id"], "<in-1@example.com>"]

    # Then an answer to the second one, in its own thread too.
    deps.mailer.inbox.append(mail("看了", n=2, subject="Re: 看牙醫", in_reply_to=third["message_id"]))
    deps.client.script = [reply(tool("send_email", body="好")), reply(text("ok"))]
    tick(deps)
    answer = deps.mailer.sent[-1]
    assert answer["subject"] == "Re: 看牙醫" and answer["in_reply_to"] == "<in-2@example.com>"
    assert answer["references"] == [third["message_id"], "<in-2@example.com>"]


def test_follow_up_with_another_subject_stays_in_the_thread(deps, clock):
    timers.create_timer(deps.store, "Asia/Taipei", clock(), "繳電費", at="2026-11-20T10:05")
    clock.advance(minutes=6)
    follow_up = tool("set_timer", note="追問電費", at="2026-11-20T18:00", follow_up=True)
    deps.client.script = [reply(tool("send_email", body="今天要繳電費", subject="繳電費"), follow_up), reply(text("ok"))]
    tick(deps)
    clock.advance(hours=8)
    deps.client.script = [reply(tool("send_email", body="繳了嗎？", subject="電費繳了嗎")), reply(text("ok"))]
    tick(deps)
    first, second = deps.mailer.sent
    assert second["subject"] == "Re: 繳電費" and second["in_reply_to"] == first["message_id"]


def test_follow_ups_of_two_reminders_go_to_their_own_threads(deps, clock):
    for note in ("繳電費", "看牙醫"):
        timers.create_timer(deps.store, "Asia/Taipei", clock(), note, at="2026-11-20T10:05")
    clock.advance(minutes=6)
    follow_ups = [tool("set_timer", note=n, at="2026-11-20T18:00", follow_up=True) for n in ("追問電費", "追問牙醫")]
    deps.client.script = [
        reply(tool("send_email", body="今天要繳電費", subject="繳電費"), tool("send_email", body="下午看牙醫", subject="看牙醫")),
        reply(*follow_ups),
        reply(text("ok")),
    ]
    tick(deps)
    clock.advance(hours=8)
    deps.client.script = [
        reply(tool("send_email", body="繳了嗎？", subject="繳電費"), tool("send_email", body="看了嗎？", subject="Re: 看牙醫")),
        reply(text("ok")),
    ]
    tick(deps)
    bill, dentist, *later = deps.mailer.sent
    assert [(m["subject"], m["in_reply_to"]) for m in later] == [
        ("Re: 繳電費", bill["message_id"]),
        ("Re: 看牙醫", dentist["message_id"]),
    ]


def test_idle_tick_makes_no_calls_and_takes_no_lease(deps):
    assert tick(deps) == {"mail": 0, "timers": 0, "runs": []}
    assert deps.client.calls == []
    assert lease_of(deps.store) is None


def test_long_session_rolls_over_but_keeps_thread(deps, settings):
    from dataclasses import replace

    deps.settings = replace(settings, max_session_messages=2)
    deps.mailer.inbox.append(mail("第一件事"))
    deps.client.script = [reply(tool("send_email", body="收到")), reply(text("ok"))]
    tick(deps)
    first = deps.mailer.sent[0]["message_id"]

    deps.mailer.inbox.append(mail("第二件事", n=2, in_reply_to=first))
    deps.client.script = [reply(tool("send_email", body="也收到")), reply(text("ok"))]
    tick(deps)

    assert len(sessions_of(deps.store)) == 2
    assert len(deps.client.calls[-2]["messages"]) == 1  # fresh transcript
    assert deps.mailer.sent[-1]["in_reply_to"] == "<in-2@example.com>"  # same email thread
