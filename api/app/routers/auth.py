import secrets

from fastapi import APIRouter, Depends, HTTPException
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.config import get_settings
from app.core.db import get_session
from app.core.deps import CurrentUser, current_user
from app.core.security import create_token
from app.schemas import AuthOut, EvalTokenIn, EvalTokenOut, LoginIn, ProfileIn, ProfileOut, SignupIn, UserOut
from app.services import geo, users

router = APIRouter(prefix="/api", tags=["auth"])


@router.post("/auth/signup", response_model=AuthOut, status_code=201)
async def signup(body: SignupIn, session: AsyncSession = Depends(get_session)):
    user = await users.create_user(session, body.email, body.password, body.name, body.profile)
    return AuthOut(token=create_token(user.id), user=users.user_out(user))


@router.post("/auth/login", response_model=AuthOut)
async def login(body: LoginIn, session: AsyncSession = Depends(get_session)):
    user = await users.authenticate(session, body.email, body.password)
    user = await users.get_user(session, user.id)
    return AuthOut(token=create_token(user.id), user=users.user_out(user))


@router.get("/me", response_model=UserOut)
async def me(cu: CurrentUser = Depends(current_user)):
    return users.user_out(cu.user)


@router.get("/profile", response_model=ProfileOut)
async def get_profile(cu: CurrentUser = Depends(current_user)):
    return users.profile_out(cu.profile)


@router.put("/profile", response_model=ProfileOut)
async def update_profile(
    body: ProfileIn, cu: CurrentUser = Depends(current_user), session: AsyncSession = Depends(get_session)
):
    users.apply_profile(cu.profile, body)
    await session.commit()
    return users.profile_out(cu.profile)


@router.post("/eval/token", response_model=EvalTokenOut, tags=["eval"])
async def eval_token(body: EvalTokenIn, session: AsyncSession = Depends(get_session)):
    """Create a fresh throwaway user with the given profile and return an MCP bearer token for it."""
    if not get_settings().eval_enabled:
        raise HTTPException(status_code=404, detail="Not found")
    city = geo.normalize_city(body.city)
    if not city:
        raise HTTPException(status_code=422, detail=f"Twiggy delivers in: {', '.join(geo.CITY_CENTRES)}.")
    profile = ProfileIn(
        city=city,
        address_text=f"Eval user, {city} city centre",
        diet=body.diet,
        allergens=body.allergens,
        default_budget=body.budget,
    )
    user = await users.create_user(
        session,
        email=f"eval-{secrets.token_hex(6)}@eval.twiggy.local",
        password=secrets.token_urlsafe(24),
        name="Eval User",
        profile=profile,
        is_eval=True,
    )
    return EvalTokenOut(token=create_token(user.id, ttl_hours=48))
