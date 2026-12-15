import time

import jwt
import pytest

from app.core.config import settings
from app.core.security import (
    create_token,
    decode_token,
    hash_password_sync,
    verify_password,
)


async def test_password_hash_and_verify():
    h = hash_password_sync("Correct#Horse1")
    assert h != "Correct#Horse1"
    assert await verify_password("Correct#Horse1", h) is True
    assert await verify_password("wrong", h) is False


def test_access_token_roundtrip():
    tok = create_token(7, "manager", "access")
    payload = decode_token(tok, "access")
    assert payload["sub"] == "7" and payload["role"] == "manager"


def test_refresh_token_is_not_an_access_token():
    tok = create_token(7, "manager", "refresh")
    with pytest.raises(ValueError):
        decode_token(tok, "access")


def test_expired_token_rejected():
    expired = jwt.encode(
        {"sub": "1", "type": "access", "exp": int(time.time()) - 10},
        settings.jwt_secret,
        algorithm=settings.jwt_algorithm,
    )
    with pytest.raises(ValueError):
        decode_token(expired, "access")


def test_tampered_token_rejected():
    tok = create_token(1, "admin", "access")
    with pytest.raises(ValueError):
        decode_token(tok[:-3] + "abc", "access")
