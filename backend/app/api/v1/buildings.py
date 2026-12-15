from fastapi import APIRouter, Depends
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.db import get_session
from app.core.deps import building_scope, get_current_user
from app.models.org import Building
from app.schemas.inventory import BuildingOut

router = APIRouter(prefix="/buildings", tags=["buildings"], dependencies=[Depends(get_current_user)])


@router.get("", response_model=list[BuildingOut])
async def list_buildings(
    scope: list[int] | None = Depends(building_scope),
    session: AsyncSession = Depends(get_session),
):
    q = select(Building).order_by(Building.id)
    if scope is not None:
        q = q.where(Building.id.in_(scope))  # empty scope -> no rows, never "everything"
    return (await session.execute(q)).scalars().all()
