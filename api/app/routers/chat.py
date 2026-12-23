import json
import secrets

from fastapi import APIRouter, Depends, Request
from pydantic import BaseModel, Field
from sse_starlette.sse import EventSourceResponse

from app.agent.runtime import run_turn
from app.core.deps import extract_token, stream_user_id

router = APIRouter(prefix="/api", tags=["genie"])


class ChatIn(BaseModel):
    message: str = Field(min_length=1, max_length=2000)
    thread_id: str | None = Field(None, max_length=64)


@router.post("/chat")
async def chat(body: ChatIn, request: Request, user_id: str = Depends(stream_user_id)):
    """Stream one Genie turn as Server-Sent Events."""
    thread_id = body.thread_id or secrets.token_hex(8)
    token = extract_token(request)

    async def stream():
        yield {"event": "thread", "data": json.dumps({"thread_id": thread_id})}
        async for ev in run_turn(user_id, token, thread_id, body.message):
            yield {"event": ev["event"], "data": json.dumps(ev["data"], default=str)}

    return EventSourceResponse(stream(), ping=15)
