from fastapi import APIRouter, Depends
from sqlalchemy import delete, insert, select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.db import get_session
from app.core.deps import require_role
from app.core.errors import AppError
from app.core.security import hash_password
from app.models.org import Building
from app.models.user import User, user_buildings
from app.schemas.identity import BuildingAssign, MeOut, UserCreate, UserOut

router = APIRouter(prefix="/users", tags=["users"], dependencies=[Depends(require_role("admin"))])


async def _set_buildings(session: AsyncSession, user_id: int, building_ids: list[int]) -> list[int]:
    ids = sorted(set(building_ids))
    if ids:
        found = (await session.execute(select(Building.id).where(Building.id.in_(ids)))).scalars().all()
        missing = sorted(set(ids) - set(found))
        if missing:
            raise AppError(422, "UNKNOWN_BUILDING", "Some building ids do not exist", {"missing": missing})
    await session.execute(delete(user_buildings).where(user_buildings.c.user_id == user_id))
    if ids:
        await session.execute(
            insert(user_buildings), [{"user_id": user_id, "building_id": b} for b in ids]
        )
    return ids


@router.get("", response_model=list[UserOut])
async def list_users(session: AsyncSession = Depends(get_session)):
    return (await session.execute(select(User).order_by(User.id))).scalars().all()


@router.post("", response_model=MeOut, status_code=201)
async def create_user(body: UserCreate, session: AsyncSession = Depends(get_session)):
    user = User(
        email=body.email.lower(),
        password_hash=await hash_password(body.password),
        full_name=body.full_name.strip(),
        role=body.role,
    )
    session.add(user)
    try:
        await session.flush()  # assigns user.id, still inside the transaction
    except IntegrityError:
        await session.rollback()
        raise AppError(409, "EMAIL_EXISTS", "An account with this email already exists")
    ids = await _set_buildings(session, user.id, body.building_ids)
    await session.commit()
    return MeOut(
        id=user.id, email=user.email, full_name=user.full_name, role=user.role,
        is_active=user.is_active, building_ids=ids,
    )


@router.put("/{user_id}/buildings", response_model=BuildingAssign)
async def assign_buildings(
    user_id: int, body: BuildingAssign, session: AsyncSession = Depends(get_session)
):
    if await session.get(User, user_id) is None:
        raise AppError(404, "NOT_FOUND", "User not found")
    ids = await _set_buildings(session, user_id, body.building_ids)
    await session.commit()
    return BuildingAssign(building_ids=ids)
