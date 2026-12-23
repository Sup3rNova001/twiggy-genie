from dataclasses import dataclass

from fastapi import Depends, HTTPException, Request
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.db import get_session
from app.core.security import decode_token
from app.models import Profile, User
from app.services.users import get_user


@dataclass
class CurrentUser:
    user: User

    @property
    def id(self) -> str:
        return self.user.id

    @property
    def profile(self) -> Profile:
        return self.user.profile


def extract_token(request: Request) -> str | None:
    auth = request.headers.get("authorization", "")
    if auth.lower().startswith("bearer "):
        return auth[7:].strip()
    return None


async def current_user(request: Request, session: AsyncSession = Depends(get_session)) -> CurrentUser:
    token = extract_token(request)
    claims = decode_token(token) if token else None
    if not claims:
        raise HTTPException(
            status_code=401, detail="Missing or invalid bearer token", headers={"WWW-Authenticate": "Bearer"}
        )
    user = await get_user(session, claims["sub"])
    return CurrentUser(user=user)


async def stream_user_id(
    request: Request, session: AsyncSession = Depends(get_session, scope="function")
) -> str:
    """Release the auth connection before a potentially minutes-long SSE response starts."""
    return (await current_user(request, session)).id
