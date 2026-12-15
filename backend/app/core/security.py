import asyncio
from datetime import datetime, timedelta, timezone

import bcrypt
import jwt

from app.core.config import settings


def hash_password_sync(password: str) -> str:
    return bcrypt.hashpw(password.encode(), bcrypt.gensalt(rounds=12)).decode()


def _verify_sync(password: str, hashed: str) -> bool:
    try:
        return bcrypt.checkpw(password.encode(), hashed.encode())
    except ValueError:
        return False


# PITFALL: bcrypt takes ~250 ms of pure CPU. Calling it directly inside `async def` freezes the whole
# event loop (every other request waits). Push it to a worker thread.
async def hash_password(password: str) -> str:
    return await asyncio.to_thread(hash_password_sync, password)


async def verify_password(password: str, hashed: str) -> bool:
    return await asyncio.to_thread(_verify_sync, password, hashed)


# Verified against when the email is unknown, so "no such user" and "wrong password" take the same
# time (otherwise response time reveals which emails exist).
DUMMY_HASH = hash_password_sync("not-a-real-password")


def create_token(user_id: int, role: str, kind: str) -> str:
    """kind = 'access' (15 min) or 'refresh' (7 days). The `type` claim stops a refresh token
    being used as an access token."""
    now = datetime.now(timezone.utc)
    ttl = (
        timedelta(minutes=settings.access_token_minutes)
        if kind == "access"
        else timedelta(days=settings.refresh_token_days)
    )
    payload = {"sub": str(user_id), "role": role, "type": kind, "iat": now, "exp": now + ttl}
    return jwt.encode(payload, settings.jwt_secret, algorithm=settings.jwt_algorithm)


def decode_token(token: str, kind: str) -> dict:
    try:
        payload = jwt.decode(token, settings.jwt_secret, algorithms=[settings.jwt_algorithm])
    except jwt.PyJWTError as exc:
        raise ValueError("invalid or expired token") from exc
    if payload.get("type") != kind:
        raise ValueError("wrong token type")
    return payload
