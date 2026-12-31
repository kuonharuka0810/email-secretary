from __future__ import annotations

import copy
import itertools
from datetime import UTC, datetime, timedelta

import pytest
from anthropic.types.beta import BetaMessage

from app.config import Settings
from app.deps import Deps
from app.mail import FakeMailer, IncomingMail
from app.sqlite_store import SqliteStore
from app.store import MemoryStore

OWNER = "owner@example.com"
START = datetime(2026, 11, 20, 2, 0, tzinfo=UTC)  # 10:00 in Taipei

_ids = itertools.count(1)


def tool(name: str, **args) -> dict:
    return {"type": "tool_use", "id": f"toolu_{next(_ids)}", "name": name, "input": args}


def text(t: str) -> dict:
    return {"type": "text", "text": t}


def reply(*blocks: dict, stop: str | None = None) -> BetaMessage:
    """A response as the API would return it."""
    if stop is None:
        stop = "tool_use" if any(b["type"] == "tool_use" for b in blocks) else "end_turn"
    return BetaMessage.model_validate(
        {
            "id": f"msg_{next(_ids)}",
            "type": "message",
            "role": "assistant",
            "model": "claude-opus-5-5",
            "content": list(blocks),
            "stop_reason": stop,
            "stop_sequence": None,
            "usage": {"input_tokens": 100, "output_tokens": 20, "cache_read_input_tokens": 50},
        }
    )


class FakeClient:
    """Stands in for anthropic.Anthropic: returns scripted responses in order."""

    def __init__(self) -> None:
        self.script: list = []
        self.calls: list[dict] = []
        self.beta = self
        self.messages = self

    def create(self, **kwargs):
        # Snapshot the messages, since the caller keeps appending to the same list.
        self.calls.append(copy.deepcopy(kwargs))
        if not self.script:
            raise AssertionError("unexpected API call")
        item = self.script.pop(0)
        if isinstance(item, Exception):
            raise item
        return item


class Clock:
    def __init__(self, now: datetime = START) -> None:
        self.now = now

    def __call__(self) -> datetime:
        return self.now

    def advance(self, **kw) -> None:
        self.now += timedelta(**kw)


@pytest.fixture
def clock() -> Clock:
    return Clock()


@pytest.fixture
def settings() -> Settings:
    return Settings(owner_email=OWNER, agent_email="bot@example.com", store="memory")


@pytest.fixture(params=["memory", "sqlite"])
def store(request, tmp_path):
    if request.param == "sqlite":
        return SqliteStore(tmp_path / "secretary.db")
    return MemoryStore()


@pytest.fixture
def deps(settings, clock, store) -> Deps:
    return Deps(settings=settings, store=store, mailer=FakeMailer(), client=FakeClient(), clock=clock)


def mail(
    body: str,
    *,
    n: int = 1,
    sender: str = OWNER,
    subject: str = "待辦",
    in_reply_to=None,
    authenticated: bool = True,
) -> IncomingMail:
    return IncomingMail(
        message_id=f"<in-{n}@example.com>",
        sender=sender,
        subject=subject,
        body=body,
        in_reply_to=in_reply_to,
        references=[in_reply_to] if in_reply_to else [],
        authenticated=authenticated,
    )


def sessions_of(store) -> list[dict]:
    if isinstance(store, SqliteStore):
        return store._all("sessions")
    return list(store.sessions.values())


def runs_of(store) -> list[dict]:
    return store._all("runs") if isinstance(store, SqliteStore) else list(store.runs)


def lease_of(store):
    if isinstance(store, SqliteStore):
        return store._get("meta", "lease")
    return store.lease
