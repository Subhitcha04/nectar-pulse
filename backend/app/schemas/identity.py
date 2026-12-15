from typing import Literal

from pydantic import BaseModel, ConfigDict, EmailStr, Field

Role = Literal["admin", "manager", "technician"]


class SignupIn(BaseModel):
    email: EmailStr
    # max 64: bcrypt silently ignores everything after 72 BYTES, so cap well below it
    password: str = Field(min_length=8, max_length=64)
    full_name: str = Field(min_length=1, max_length=120)


class LoginIn(BaseModel):
    email: EmailStr
    password: str = Field(min_length=1, max_length=64)


class RefreshIn(BaseModel):
    refresh_token: str


class TokenOut(BaseModel):
    access_token: str
    refresh_token: str
    token_type: str = "bearer"
    expires_in: int  # seconds until the access token expires


class UserOut(BaseModel):
    model_config = ConfigDict(from_attributes=True)
    id: int
    email: str
    full_name: str
    role: str
    is_active: bool


class MeOut(UserOut):
    building_ids: list[int]


class UserCreate(SignupIn):
    """Admin creating a user with an explicit role (public signup always makes a technician)."""
    role: Role
    building_ids: list[int] = []


class BuildingAssign(BaseModel):
    building_ids: list[int]
