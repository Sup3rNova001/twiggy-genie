from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.errors import Conflict, DomainError, NotFound
from app.core.security import hash_password, verify_password
from app.models import Profile, User
from app.schemas import ProfileIn, ProfileOut, UserOut
from app.services import geo
from app.services.guardrails import normalize_allergens


def profile_out(p: Profile) -> ProfileOut:
    return ProfileOut(
        address_text=p.address_text,
        city=p.city,
        lat=p.lat,
        lng=p.lng,
        diet=p.diet,
        allergens=list(p.allergens or []),
        default_budget=p.default_budget,
    )


def user_out(u: User) -> UserOut:
    return UserOut(id=u.id, email=u.email, name=u.name, profile=profile_out(u.profile))


def apply_profile(p: Profile, data: ProfileIn) -> None:
    if data.city is not None:
        city = geo.normalize_city(data.city)
        if not city:
            raise DomainError("CITY_NOT_SERVED", f"Twiggy delivers in: {', '.join(geo.CITY_CENTRES)}.")
        city_changed = city != p.city
        p.city = city
        if city_changed and (data.lat is None or data.lng is None):
            p.lat, p.lng = geo.CITY_CENTRES[city]
        if city_changed and data.address_text is None:
            p.address_text = f"{city} city centre"
    if data.lat is not None and data.lng is not None:
        p.lat, p.lng = data.lat, data.lng
    if data.address_text is not None:
        if not data.address_text.strip():
            raise DomainError("INVALID_ADDRESS", "Please provide a delivery address.")
        p.address_text = data.address_text.strip()
    if data.diet is not None:
        p.diet = data.diet
    if data.allergens is not None:
        p.allergens = normalize_allergens(data.allergens)
    if data.default_budget is not None:
        p.default_budget = data.default_budget


def new_profile(user_id: str, data: ProfileIn | None) -> Profile:
    city = "Bengaluru"
    lat, lng = geo.CITY_CENTRES[city]
    p = Profile(
        user_id=user_id,
        city=city,
        lat=lat,
        lng=lng,
        address_text=f"{city} city centre",
        diet="nonveg",
        allergens=[],
        default_budget=1000,
    )
    if data:
        apply_profile(p, data)
        if not data.address_text:
            p.address_text = f"{p.city} city centre"
    return p


async def create_user(
    session: AsyncSession,
    email: str,
    password: str,
    name: str,
    profile: ProfileIn | None,
    is_eval: bool = False,
) -> User:
    email = email.strip().lower()
    if await session.scalar(select(User.id).where(User.email == email)):
        raise Conflict("EMAIL_TAKEN", "An account with this email already exists.")
    user = User(email=email, password_hash=hash_password(password), name=name.strip(), is_eval=is_eval)
    session.add(user)
    await session.flush()
    session.add(new_profile(user.id, profile))
    await session.commit()
    return await get_user(session, user.id)


async def authenticate(session: AsyncSession, email: str, password: str) -> User:
    user = await session.scalar(select(User).where(User.email == email.strip().lower()))
    if not user or not verify_password(password, user.password_hash):
        raise DomainError("INVALID_CREDENTIALS", "Wrong email or password.", status_code=401)
    return user


async def get_user(session: AsyncSession, user_id: str) -> User:
    user = await session.get(User, user_id, populate_existing=True)
    if not user or not user.profile:
        raise NotFound("USER_NOT_FOUND", "User not found.")
    return user
