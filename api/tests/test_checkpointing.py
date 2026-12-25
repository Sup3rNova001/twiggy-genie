"""Genie's chat memory survives a restart on a real database and never blocks boot when the store is down."""

import time

import pytest
from langchain_core.messages import AIMessage

from app.agent import checkpointing, runtime
from app.agent.runtime import run_turn
from app.core.config import Settings
from app.core.security import decode_token


class Replier:
    """A chat model that answers every message with one fixed reply and remembers what it was shown."""

    def __init__(self, text: str):
        self.text = text
        self.seen: list = []

    def bind_tools(self, _tools):
        return self

    async def ainvoke(self, messages):
        self.seen = list(messages)
        return AIMessage(self.text)


async def _say(headers: dict, thread: str, text: str, llm: Replier) -> dict:
    token = headers["Authorization"].split()[1]
    events = [e async for e in run_turn(decode_token(token)["sub"], token, thread, text, llm=llm, tools=[])]
    assert events[-1]["event"] == "done", events[-1]
    return events[-1]["data"]


def _key(headers: dict, thread: str) -> dict:
    uid = decode_token(headers["Authorization"].split()[1])["sub"]
    return {"configurable": {"thread_id": f"{uid}:{thread}"}}


@pytest.mark.parametrize(
    ("raw", "expected"),
    [
        ("postgresql+asyncpg://u:p@h:5432/db?ssl=require", "postgresql://u:p@h:5432/db?sslmode=require"),
        (
            "postgres://u:p@h/db?sslmode=require&channel_binding=require",
            "postgresql://u:p@h/db?sslmode=require&channel_binding=require",
        ),
        ("postgresql://u:p@h:5432/railway", "postgresql://u:p@h:5432/railway"),
    ],
)
def test_libpq_url_translates_the_asyncpg_spelling(raw, expected):
    assert checkpointing.libpq_url(raw) == expected


async def test_a_chat_survives_a_restart(tmp_path, make_user):
    settings = Settings(database_url=f"sqlite+aiosqlite:///{(tmp_path / 'genie.db').as_posix()}")
    headers = await make_user()

    async with checkpointing.running(settings) as store:
        assert (store.kind, store.degraded) == ("sqlite", False)
        assert runtime.current_graph().checkpointer is store.saver
        assert (await _say(headers, "t1", "hello", Replier("Hi there")))["text"] == "Hi there"

    assert checkpointing.current().kind == "memory"  # closed: Genie is back on the in-memory default

    async with checkpointing.running(settings):  # a new process: a new connection and a new graph
        remembered = await runtime.current_graph().aget_state(_key(headers, "t1"))
        assert [m.content for m in remembered.values["messages"]] == ["hello", "Hi there"]

        llm = Replier("Still here")
        await _say(headers, "t1", "what did I say first?", llm)
        assert "hello" in [m.content for m in llm.seen]  # the model was shown the earlier turn

        await checkpointing.delete_thread(_key(headers, "t1")["configurable"]["thread_id"])
        assert not (await runtime.current_graph().aget_state(_key(headers, "t1"))).values


async def test_chats_are_kept_apart_per_user_and_thread(tmp_path, make_user):
    settings = Settings(database_url=f"sqlite+aiosqlite:///{(tmp_path / 'genie.db').as_posix()}")
    alice, bob = await make_user(), await make_user()

    async with checkpointing.running(settings):
        await _say(alice, "t1", "hello", Replier("one"))
        await _say(alice, "t2", "hello again", Replier("two"))
        await _say(bob, "t1", "hi", Replier("three"))
        await checkpointing.delete_thread(_key(alice, "t1")["configurable"]["thread_id"])

        graph = runtime.current_graph()
        assert not (await graph.aget_state(_key(alice, "t1"))).values
        assert (await graph.aget_state(_key(alice, "t2"))).values["messages"][0].content == "hello again"
        assert (await graph.aget_state(_key(bob, "t1"))).values["messages"][0].content == "hi"


@pytest.mark.parametrize(
    "overrides",
    [
        {"database_url": "sqlite+aiosqlite:///./never-created.db", "checkpointer": "memory"},
        {"database_url": "sqlite+aiosqlite:///:memory:"},
    ],
    ids=["switched-off", "in-memory-database"],
)
async def test_process_memory_is_used_when_asked_for_or_when_nothing_can_be_shared(overrides):
    async with checkpointing.running(Settings(**overrides)) as store:
        assert (store.kind, store.degraded) == ("memory", False)


async def test_unreachable_postgres_falls_back_without_blocking_boot(monkeypatch):
    monkeypatch.setattr(checkpointing, "CONNECT_TIMEOUT", 1.0)
    settings = Settings(database_url="postgresql://twiggy:pw@127.0.0.1:1/twiggy")
    started = time.monotonic()
    async with checkpointing.running(settings) as store:
        assert (store.kind, store.degraded) == ("memory", True)
        assert checkpointing.current() is store
    assert time.monotonic() - started < 15


async def test_health_reports_where_chats_are_kept(client):
    assert (await client.get("/health")).json() == {"ok": True, "chat_memory": "memory"}
