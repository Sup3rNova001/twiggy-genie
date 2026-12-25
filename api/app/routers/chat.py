import json
import secrets
from collections.abc import AsyncIterator
from contextlib import aclosing

from anyio import CancelScope
from fastapi import APIRouter, Depends, Request
from pydantic import BaseModel, Field
from sse_starlette.sse import EventSourceResponse

from app.agent.runtime import run_turn
from app.core.deps import extract_token, stream_user_id
from app.services import chats

router = APIRouter(prefix="/api", tags=["genie"])


class ChatIn(BaseModel):
    message: str = Field(min_length=1, max_length=2000)
    thread_id: str | None = Field(None, pattern=r"^[A-Za-z0-9_.-]{1,64}$")
    # Resume the turn that just failed instead of starting a new one (no duplicate user message).
    retry: bool = False


async def chat_slot(body: ChatIn, user_id: str = Depends(stream_user_id)) -> AsyncIterator[str]:
    thread_id = body.thread_id or secrets.token_hex(8)
    with chats.reserve(user_id, thread_id):
        yield thread_id


@router.post("/chat")
async def chat(
    body: ChatIn,
    request: Request,
    user_id: str = Depends(stream_user_id),
    thread_id: str = Depends(chat_slot),
):
    """Stream one Genie turn as Server-Sent Events."""
    token = extract_token(request)
    assert token is not None
    thread_pk, seq, prior_events = await chats.begin_turn(user_id, thread_id, body.message, body.retry)

    async def stream():
        recorder = chats.TurnRecorder(events=prior_events)
        try:
            yield {"event": "thread", "data": json.dumps({"thread_id": thread_id})}
            async with aclosing(
                run_turn(user_id, token, thread_id, body.message, resume=body.retry)
            ) as events:
                async for ev in events:
                    event, data = ev["event"], ev["data"]
                    payload = json.dumps(data, default=str)
                    recorder.record(event, json.loads(payload))
                    if event in {"done", "error"}:
                        with CancelScope(shield=True):
                            await recorder.save(thread_pk, seq)
                    yield {"event": event, "data": payload}
        finally:
            if not recorder.finished:
                with CancelScope(shield=True):
                    await recorder.save(thread_pk, seq)

    return EventSourceResponse(stream(), ping=15)
