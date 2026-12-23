import asyncio
import json

from fastapi import APIRouter, Depends, Query, Request
from pydantic import BaseModel, Field
from sqlalchemy.ext.asyncio import AsyncSession
from sse_starlette.sse import EventSourceResponse

from app.core.db import SessionLocal, get_session
from app.core.deps import CurrentUser, current_user, stream_user_id
from app.schemas import (
    CartMutationOut,
    CartOut,
    MenuOut,
    OrderListOut,
    OrderOut,
    PreviewOut,
    SearchDishesOut,
    SearchRestaurantsOut,
    UsualOut,
)
from app.services import cart, catalog, memory, orders
from app.services.catalog import DishFilters

router = APIRouter(prefix="/api", tags=["commerce"])


def _filters(q, cuisine, max_price, min_rating, max_eta, min_spice, max_spice) -> DishFilters:
    return DishFilters(
        query=q,
        cuisine=cuisine,
        max_price=max_price,
        min_rating=min_rating,
        max_eta_minutes=max_eta,
        min_spice=min_spice,
        max_spice=max_spice,
    )


@router.get("/restaurants", response_model=SearchRestaurantsOut)
async def search_restaurants(
    q: str | None = None,
    cuisine: str | None = None,
    city: str | None = None,
    veg_only: bool = False,
    max_price: int | None = Query(None, ge=0),
    min_rating: float | None = Query(None, ge=0, le=5),
    max_eta: int | None = Query(None, ge=1),
    min_spice: int | None = Query(None, ge=0, le=5),
    max_spice: int | None = Query(None, ge=0, le=5),
    include_closed: bool = False,
    sort: str = "rating",
    limit: int = Query(10, ge=1, le=30),
    cu: CurrentUser = Depends(current_user),
    session: AsyncSession = Depends(get_session),
):
    return await catalog.search_restaurants(
        session,
        cu.profile,
        _filters(q, cuisine, max_price, min_rating, max_eta, min_spice, max_spice),
        city=city,
        veg_only=veg_only,
        include_closed=include_closed,
        sort=sort,
        limit=limit,
    )


@router.get("/dishes", response_model=SearchDishesOut)
async def search_dishes(
    q: str | None = None,
    cuisine: str | None = None,
    city: str | None = None,
    max_price: int | None = Query(None, ge=0),
    min_rating: float | None = Query(None, ge=0, le=5),
    max_eta: int | None = Query(None, ge=1),
    min_spice: int | None = Query(None, ge=0, le=5),
    max_spice: int | None = Query(None, ge=0, le=5),
    sort: str = "rating",
    limit: int = Query(10, ge=1, le=50),
    cu: CurrentUser = Depends(current_user),
    session: AsyncSession = Depends(get_session),
):
    return await catalog.search_dishes(
        session,
        cu.profile,
        _filters(q, cuisine, max_price, min_rating, max_eta, min_spice, max_spice),
        city=city,
        sort=sort,
        limit=limit,
    )


@router.get("/restaurants/{restaurant_id}/menu", response_model=MenuOut)
async def menu(
    restaurant_id: str, cu: CurrentUser = Depends(current_user), session: AsyncSession = Depends(get_session)
):
    return await catalog.get_menu(session, cu.profile, restaurant_id)


class AddItemIn(BaseModel):
    dish_id: str
    qty: int = Field(1, ge=1, le=20)
    replace_cart: bool = False


class UpdateItemIn(BaseModel):
    qty: int = Field(ge=0, le=20)


@router.get("/cart", response_model=CartOut)
async def get_cart(cu: CurrentUser = Depends(current_user), session: AsyncSession = Depends(get_session)):
    return await cart.view_cart(session, cu.id, cu.profile)


@router.post("/cart/items", response_model=CartMutationOut)
async def add_item(
    body: AddItemIn, cu: CurrentUser = Depends(current_user), session: AsyncSession = Depends(get_session)
):
    return await cart.add_to_cart(
        session, cu.id, cu.profile, body.dish_id, body.qty, replace_cart=body.replace_cart
    )


@router.patch("/cart/items/{dish_id}", response_model=CartMutationOut)
async def update_item(
    dish_id: str,
    body: UpdateItemIn,
    cu: CurrentUser = Depends(current_user),
    session: AsyncSession = Depends(get_session),
):
    return await cart.update_cart_item(session, cu.id, cu.profile, dish_id, body.qty)


@router.delete("/cart", response_model=CartMutationOut)
async def clear(cu: CurrentUser = Depends(current_user), session: AsyncSession = Depends(get_session)):
    return await cart.clear_cart(session, cu.id, cu.profile)


class PreviewIn(BaseModel):
    max_total: int | None = Field(None, ge=0)


class PlaceIn(BaseModel):
    confirmation_id: str
    acknowledge_total: int | None = None


@router.post("/orders/preview", response_model=PreviewOut)
async def preview(
    body: PreviewIn | None = None,
    cu: CurrentUser = Depends(current_user),
    session: AsyncSession = Depends(get_session),
):
    return await orders.preview_order(session, cu.id, cu.profile, max_total=body.max_total if body else None)


@router.post("/orders", response_model=OrderOut, status_code=201)
async def place(
    body: PlaceIn, cu: CurrentUser = Depends(current_user), session: AsyncSession = Depends(get_session)
):
    return await orders.place_order(session, cu.id, cu.profile, body.confirmation_id, body.acknowledge_total)


@router.get("/orders", response_model=OrderListOut)
async def list_orders(cu: CurrentUser = Depends(current_user), session: AsyncSession = Depends(get_session)):
    return await orders.list_orders(session, cu.id)


@router.get("/orders/usual", response_model=UsualOut)
async def usual(cu: CurrentUser = Depends(current_user), session: AsyncSession = Depends(get_session)):
    return await memory.usual(session, cu.id)


@router.get("/orders/{order_id}", response_model=OrderOut)
async def track(
    order_id: str, cu: CurrentUser = Depends(current_user), session: AsyncSession = Depends(get_session)
):
    return await orders.track_order(session, cu.id, order_id)


@router.post("/orders/{order_id}/cancel", response_model=OrderOut)
async def cancel(
    order_id: str, cu: CurrentUser = Depends(current_user), session: AsyncSession = Depends(get_session)
):
    return await orders.cancel_order(session, cu.id, order_id)


@router.get("/orders/{order_id}/events")
async def order_events(order_id: str, request: Request, user_id: str = Depends(stream_user_id)):
    """SSE stream of status changes for one order (G3 live tracking)."""
    async with SessionLocal() as session:
        await orders.track_order(session, user_id, order_id)  # ownership check before streaming

    async def stream():
        last = None
        while not await request.is_disconnected():
            async with SessionLocal() as session:
                out = await orders.track_order(session, user_id, order_id)
            if out.status != last:
                last = out.status
                yield {"event": "status", "data": json.dumps(out.model_dump(mode="json"))}
            if out.status in ("DELIVERED", "CANCELLED"):
                break
            await asyncio.sleep(2)

    return EventSourceResponse(stream(), ping=15)
