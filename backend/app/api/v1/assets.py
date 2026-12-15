from fastapi import APIRouter, Depends, Query
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.db import get_session
from app.core.deps import building_scope, get_current_user
from app.core.errors import AppError
from app.models.asset import Asset
from app.schemas.inventory import AssetOut

router = APIRouter(prefix="/assets", tags=["assets"], dependencies=[Depends(get_current_user)])


@router.get("", response_model=list[AssetOut])
async def list_assets(
    building_id: int | None = None,
    asset_type: str | None = None,
    limit: int = Query(50, ge=1, le=200),
    offset: int = Query(0, ge=0),
    scope: list[int] | None = Depends(building_scope),
    session: AsyncSession = Depends(get_session),
):
    q = select(Asset).order_by(Asset.id).limit(limit).offset(offset)
    if scope is not None:
        q = q.where(Asset.building_id.in_(scope))
    # A building outside the user's scope simply yields an empty list (no hint that it exists)
    if building_id is not None:
        q = q.where(Asset.building_id == building_id)
    if asset_type is not None:
        q = q.where(Asset.asset_type == asset_type)
    return (await session.execute(q)).scalars().all()


@router.get("/{asset_id}", response_model=AssetOut)
async def get_asset(
    asset_id: int,
    scope: list[int] | None = Depends(building_scope),
    session: AsyncSession = Depends(get_session),
):
    asset = await session.get(Asset, asset_id)
    # 404, not 403, for out-of-scope assets: 403 would confirm the asset exists
    if asset is None or (scope is not None and asset.building_id not in scope):
        raise AppError(404, "NOT_FOUND", "Asset not found")
    return asset
