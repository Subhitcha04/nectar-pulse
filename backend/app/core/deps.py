from fastapi import Depends
from fastapi.security import HTTPAuthorizationCredentials, HTTPBearer
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.db import get_session
from app.core.errors import AppError
from app.core.security import decode_token
from app.models.user import User, user_buildings

bearer = HTTPBearer(auto_error=False)  # auto_error=False so WE return the standard error shape


async def get_current_user(
    creds: HTTPAuthorizationCredentials | None = Depends(bearer),
    session: AsyncSession = Depends(get_session),
) -> User:
    if creds is None:
        raise AppError(401, "UNAUTHENTICATED", "Missing bearer token")
    try:
        payload = decode_token(creds.credentials, "access")
    except ValueError:
        raise AppError(401, "INVALID_TOKEN", "Invalid or expired token")
    user = await session.get(User, int(payload["sub"]))
    if user is None or not user.is_active:
        raise AppError(401, "INVALID_TOKEN", "User no longer exists or is disabled")
    return user


def require_role(*roles: str):
    """Usage: user: User = Depends(require_role('admin', 'manager')).
    PITFALL: the role is read from the DB row, not the JWT claim, so demoting a user takes effect
    immediately instead of after the token expires."""

    async def checker(user: User = Depends(get_current_user)) -> User:
        if user.role not in roles:
            raise AppError(403, "FORBIDDEN", "Your role is not allowed to do this")
        return user

    return checker


async def building_scope(
    user: User = Depends(get_current_user),
    session: AsyncSession = Depends(get_session),
) -> list[int] | None:
    """None = unrestricted (admin). Otherwise the building ids this user may see.
    Every query on buildings/assets/alerts/work orders must filter with this."""
    if user.role == "admin":
        return None
    rows = await session.execute(
        select(user_buildings.c.building_id).where(user_buildings.c.user_id == user.id)
    )
    return [r[0] for r in rows]
