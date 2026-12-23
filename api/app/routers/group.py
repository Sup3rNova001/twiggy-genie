from fastapi import APIRouter, Depends
from pydantic import BaseModel, Field
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.db import get_session
from app.core.deps import CurrentUser, current_user
from app.schemas import PreviewOut
from app.services import group, orders

router = APIRouter(prefix="/api/groups", tags=["group orders"])


class CreateGroupIn(BaseModel):
    restaurant_id: str


class GroupAddIn(BaseModel):
    dish_id: str
    qty: int = Field(1, ge=1, le=20)


@router.post("", response_model=group.GroupOut, status_code=201)
async def create(
    body: CreateGroupIn, cu: CurrentUser = Depends(current_user), s: AsyncSession = Depends(get_session)
):
    return await group.create_group(s, cu.id, body.restaurant_id)


@router.get("/{code}", response_model=group.GroupOut)
async def get(code: str, _: CurrentUser = Depends(current_user), s: AsyncSession = Depends(get_session)):
    return await group.get_group(s, code)


@router.post("/{code}/items", response_model=group.GroupOut)
async def add(
    code: str,
    body: GroupAddIn,
    cu: CurrentUser = Depends(current_user),
    s: AsyncSession = Depends(get_session),
):
    return await group.add_item(s, cu.user, cu.profile, code, body.dish_id, body.qty)


@router.delete("/{code}/items/{item_id}", response_model=group.GroupOut)
async def remove(
    code: str, item_id: int, cu: CurrentUser = Depends(current_user), s: AsyncSession = Depends(get_session)
):
    return await group.remove_item(s, cu.id, code, item_id)


@router.post("/{code}/preview", response_model=PreviewOut)
async def preview(code: str, cu: CurrentUser = Depends(current_user), s: AsyncSession = Depends(get_session)):
    g = await group.get_group(s, code)
    return await orders.preview_order(s, cu.id, cu.profile, group_id=g.group_id)
