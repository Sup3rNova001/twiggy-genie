"""User-owned chat transcripts. LangGraph keeps the separate working state for each thread."""

from collections.abc import Iterator
from contextlib import contextmanager
from dataclasses import dataclass, field
from datetime import UTC, datetime

from sqlalchemy import delete, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.agent import checkpointing, runtime
from app.core.db import SessionLocal
from app.core.errors import Conflict, NotFound
from app.models import ChatMessage, ChatThread, OrderConfirmation
from app.services.simulator import as_utc

_active: set[str] = set()


@contextmanager
def reserve(user_id: str, thread_id: str) -> Iterator[None]:
    key = runtime.thread_key(user_id, thread_id)
    if key in _active:
        raise Conflict("TURN_IN_PROGRESS", "This chat is busy. Wait for Genie to finish.")
    _active.add(key)
    try:
        yield
    finally:
        _active.remove(key)


async def owned_thread(session: AsyncSession, user_id: str, thread_id: str) -> ChatThread:
    thread = await session.scalar(
        select(ChatThread).where(ChatThread.user_id == user_id, ChatThread.thread_id == thread_id)
    )
    if thread is None:
        raise NotFound("CHAT_NOT_FOUND", "This conversation was not found.")
    return thread


async def begin_turn(user_id: str, thread_id: str, text: str, retry: bool) -> tuple[int, int, list[dict]]:
    async with SessionLocal() as session:
        thread = await session.scalar(
            select(ChatThread).where(ChatThread.user_id == user_id, ChatThread.thread_id == thread_id)
        )
        prior_events: list[dict] = []
        if retry:
            if thread is None:
                raise Conflict("NO_TURN_TO_RETRY", "There is no saved turn to retry. Send a new message.")
            last_two = (
                await session.scalars(
                    select(ChatMessage)
                    .where(ChatMessage.thread_pk == thread.id)
                    .order_by(ChatMessage.seq.desc())
                    .limit(2)
                )
            ).all()
            if (
                len(last_two) != 2
                or last_two[0].role != "assistant"
                or not last_two[0].meta.get("error", {}).get("retryable")
                or last_two[1].role != "user"
                or last_two[1].text != text
            ):
                raise Conflict("NO_TURN_TO_RETRY", "Only the latest failed turn can be retried.")
            failed, _ = last_two
            prior_events = failed.events
            await session.delete(failed)
            thread.message_count -= 1
        else:
            if thread is None:
                thread = ChatThread(user_id=user_id, thread_id=thread_id, title=" ".join(text.split())[:60])
                session.add(thread)
                await session.flush()
            session.add(
                ChatMessage(thread_pk=thread.id, seq=thread.message_count + 1, role="user", text=text)
            )
            thread.message_count += 1
        thread.snippet = text[:200]
        thread.updated_at = datetime.now(UTC)
        await session.commit()
        return thread.id, thread.message_count + 1, prior_events


@dataclass
class TurnRecorder:
    text: str = ""
    events: list[dict] = field(default_factory=list)
    meta: dict = field(default_factory=dict)
    finished: bool = False

    def record(self, event: str, data: dict) -> None:
        if event == "token":
            self.text += data["text"]
        elif event == "replace":
            self.text = data["text"]
        elif event in {"tool_call", "tool_result", "preview", "order", "group"}:
            self.events.append({"event": event, "data": data})
        elif event == "error":
            self.meta["error"] = data
            self.finished = True
        elif event == "done":
            self.text = data["text"]
            self.meta = {key: value for key, value in data.items() if key != "text"}
            self.finished = True

    async def save(self, thread_pk: int, seq: int) -> None:
        if not self.finished:
            self.meta["interrupted"] = True
        async with SessionLocal() as session:
            session.add(
                ChatMessage(
                    thread_pk=thread_pk,
                    seq=seq,
                    role="assistant",
                    text=self.text,
                    events=self.events,
                    meta=self.meta,
                )
            )
            thread = await session.get_one(ChatThread, thread_pk)
            thread.message_count = seq
            if self.text.strip():
                thread.snippet = self.text[:200]
            thread.updated_at = datetime.now(UTC)
            await session.commit()


async def live_controls(
    session: AsyncSession, user_id: str, thread_id: str, messages: list[ChatMessage]
) -> dict:
    state = (
        await runtime.current_graph().aget_state(
            {"configurable": {"thread_id": runtime.thread_key(user_id, thread_id)}}
        )
    ).values
    out = {"confirmation_id": None, "awaiting_amount": False, "awaiting_cancel": False}
    if not messages or messages[-1].role != "assistant" or messages[-1].meta.get("interrupted"):
        return out
    if messages[-1].meta.get("error"):
        return out
    out["awaiting_cancel"] = bool(state.get("pending_cancel"))
    if pending := state.get("pending"):
        conf = await session.get(OrderConfirmation, pending["confirmation_id"])
        if (
            conf
            and conf.user_id == user_id
            and conf.used_at is None
            and as_utc(conf.expires_at) > datetime.now(UTC)
        ):
            out["confirmation_id"] = conf.id
            out["awaiting_amount"] = bool(pending.get("awaiting_amount"))
    return out


async def remove_thread(session: AsyncSession, user_id: str, thread_id: str) -> None:
    with reserve(user_id, thread_id):
        thread = await owned_thread(session, user_id, thread_id)
        await checkpointing.delete_thread(runtime.thread_key(user_id, thread_id))
        await session.execute(delete(ChatMessage).where(ChatMessage.thread_pk == thread.id))
        await session.delete(thread)
        await session.commit()
