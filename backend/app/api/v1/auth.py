from fastapi import APIRouter, Depends
from sqlalchemy import select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.config import settings
from app.core.db import get_session
from app.core.deps import get_current_user
from app.core.errors import AppError
from app.core.security import (
    DUMMY_HASH,
    create_token,
    decode_token,
    hash_password,
    verify_password,
)
from app.models.user import User, user_buildings
from app.schemas.identity import LoginIn, MeOut, RefreshIn, SignupIn, TokenOut, UserOut

router = APIRouter(prefix="/auth", tags=["auth"])


def _tokens(user: User) -> TokenOut:
    return TokenOut(
        access_token=create_token(user.id, user.role, "access"),
        refresh_token=create_token(user.id, user.role, "refresh"),
        expires_in=settings.access_token_minutes * 60,
    )


@router.post("/signup", response_model=UserOut, status_code=201)
async def signup(body: SignupIn, session: AsyncSession = Depends(get_session)):
    """Public signup always creates a technician with no buildings (sees nothing) until an admin
    assigns buildings or changes the role. Roles are never accepted from the public request body."""
    user = User(
        email=body.email.lower(),
        password_hash=await hash_password(body.password),
        full_name=body.full_name.strip(),
        role="technician",
    )
    session.add(user)
    try:
        await session.commit()
    except IntegrityError:
        # Catch the unique-index violation instead of "SELECT then INSERT": two simultaneous
        # signups with the same email would both pass a SELECT check.
        await session.rollback()
        raise AppError(409, "EMAIL_EXISTS", "An account with this email already exists")
    return user


@router.post("/login", response_model=TokenOut)
async def login(body: LoginIn, session: AsyncSession = Depends(get_session)):
    user = (
        await session.execute(select(User).where(User.email == body.email.lower()))
    ).scalar_one_or_none()
    ok = await verify_password(body.password, user.password_hash if user else DUMMY_HASH)
    if user is None or not ok or not user.is_active:
        # one message for all three cases: don't reveal which emails exist
        raise AppError(401, "INVALID_CREDENTIALS", "Incorrect email or password")
    return _tokens(user)


@router.post("/refresh", response_model=TokenOut)
async def refresh(body: RefreshIn, session: AsyncSession = Depends(get_session)):
    try:
        payload = decode_token(body.refresh_token, "refresh")
    except ValueError:
        raise AppError(401, "INVALID_TOKEN", "Invalid or expired refresh token")
    user = await session.get(User, int(payload["sub"]))
    if user is None or not user.is_active:
        raise AppError(401, "INVALID_TOKEN", "User no longer exists or is disabled")
    return _tokens(user)


@router.get("/me", response_model=MeOut)
async def me(user: User = Depends(get_current_user), session: AsyncSession = Depends(get_session)):
    rows = await session.execute(
        select(user_buildings.c.building_id).where(user_buildings.c.user_id == user.id)
    )
    return MeOut(
        id=user.id,
        email=user.email,
        full_name=user.full_name,
        role=user.role,
        is_active=user.is_active,
        building_ids=sorted(r[0] for r in rows),
    )
