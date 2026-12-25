from datetime import datetime

from fastapi import APIRouter, Depends
from pydantic import BaseModel, ConfigDict, Field
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.db import get_session
from app.core.deps import stream_user_id
from app.models import ChatMessage, ChatThread
from app.services import chats

router = APIRouter(prefix="/api/chats", tags=["chat history"])


class ThreadOut(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    thread_id: str
    title: str
    snippet: str
    message_count: int
    updated_at: datetime


class MessageOut(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    seq: int
    role: str
    text: str
    events: list[dict]
    meta: dict


class ThreadDetail(ThreadOut):
    messages: list[MessageOut]
    confirmation_id: str | None
    awaiting_amount: bool
    awaiting_cancel: bool


class RenameIn(BaseModel):
    model_config = ConfigDict(str_strip_whitespace=True)

    title: str = Field(min_length=1, max_length=120)


@router.get("", response_model=list[ThreadOut])
async def list_chats(user_id: str = Depends(stream_user_id), session: AsyncSession = Depends(get_session)):
    return (
        await session.scalars(
            select(ChatThread)
            .where(ChatThread.user_id == user_id)
            .order_by(ChatThread.updated_at.desc(), ChatThread.id.desc())
        )
    ).all()


@router.get("/{thread_id}", response_model=ThreadDetail)
async def detail(
    thread_id: str, user_id: str = Depends(stream_user_id), session: AsyncSession = Depends(get_session)
):
    thread = await chats.owned_thread(session, user_id, thread_id)
    messages = list(
        (
            await session.scalars(
                select(ChatMessage).where(ChatMessage.thread_pk == thread.id).order_by(ChatMessage.seq)
            )
        ).all()
    )
    return ThreadDetail(
        **ThreadOut.model_validate(thread).model_dump(),
        messages=[MessageOut.model_validate(message) for message in messages],
        **await chats.live_controls(session, user_id, thread_id, messages),
    )


@router.patch("/{thread_id}", response_model=ThreadOut)
async def rename(
    thread_id: str,
    body: RenameIn,
    user_id: str = Depends(stream_user_id),
    session: AsyncSession = Depends(get_session),
):
    thread = await chats.owned_thread(session, user_id, thread_id)
    thread.title = body.title
    await session.commit()
    return thread


@router.delete("/{thread_id}", status_code=204)
async def remove(
    thread_id: str, user_id: str = Depends(stream_user_id), session: AsyncSession = Depends(get_session)
):
    await chats.remove_thread(session, user_id, thread_id)
