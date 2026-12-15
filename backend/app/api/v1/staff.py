"""GET /staff?building_id=  -> who can be assigned work in a building (active managers/technicians with access to it)."""
from fastapi import APIRouter, Depends
from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.db import get_session
from app.core.deps import building_scope, require_role
from app.core.errors import AppError

router = APIRouter(tags=["staff"], dependencies=[Depends(require_role("admin", "manager"))])


@router.get("/staff")
async def staff(building_id: int, session: AsyncSession = Depends(get_session), scope=Depends(building_scope)):
    if scope is not None and building_id not in scope:
        raise AppError(404, "NOT_FOUND", "Building not found")
    rows = (await session.execute(text(
        "SELECT u.id, u.full_name, u.role FROM users u JOIN user_buildings ub ON ub.user_id = u.id "
        "WHERE ub.building_id = :b AND u.is_active = 1 AND u.role IN ('manager','technician') ORDER BY u.role, u.full_name"),
        {"b": building_id})).mappings().all()
    return [dict(r) for r in rows]