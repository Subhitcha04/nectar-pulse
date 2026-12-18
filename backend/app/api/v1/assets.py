import json
from fastapi import APIRouter, Depends, Query
from sqlalchemy import select, text
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.db import get_session
from app.core.deps import building_scope, get_current_user, require_role
from app.core.errors import AppError
from app.models.asset import Asset
from app.ingest import refdata
from app.schemas.inventory import AssetIn, AssetOut, AssetPatch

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


async def _check_parent(session: AsyncSession, parent_id: int | None, building_id: int, self_id: int | None = None) -> None:
    """The parent is the upstream asset whose failure cascades to this one: it must exist, sit in the same
    building, and not lead back to this asset (a loop would break incident grouping)."""
    if parent_id is None:
        return
    if parent_id == self_id:
        raise AppError(422, "VALIDATION_ERROR", "An asset cannot be its own parent")
    parent = await session.get(Asset, parent_id)
    if parent is None or parent.building_id != building_id:
        raise AppError(422, "VALIDATION_ERROR", "parent_asset_id must be an existing asset in the same building")
    node, hops = parent, 0
    while self_id is not None and node is not None and node.parent_asset_id is not None and hops < 20:
        if node.parent_asset_id == self_id:      # walking up from the new parent reaches this asset: A -> B -> A
            raise AppError(422, "VALIDATION_ERROR", "That parent would create a loop")
        node = await session.get(Asset, node.parent_asset_id)
        hops += 1


@router.post("", response_model=AssetOut, status_code=201)
async def create_asset(body: AssetIn, session: AsyncSession = Depends(get_session),
                       user=Depends(require_role("admin"))):
    if (await session.execute(text("SELECT 1 FROM buildings WHERE id = :i"), {"i": body.building_id})).first() is None:
        raise AppError(422, "VALIDATION_ERROR", "building_id does not exist")
    await _check_parent(session, body.parent_asset_id, body.building_id)
    asset = Asset(**body.model_dump(), status="active")
    session.add(asset)
    try:
        await session.flush()
    except IntegrityError:
        # the unique index on asset_ref decides: a SELECT-then-INSERT check would race
        await session.rollback()
        raise AppError(409, "ASSET_REF_EXISTS", "An asset with this asset_ref already exists")
    await session.execute(text("INSERT INTO audit_log (actor_id, entity, entity_id, action, diff) VALUES (:u,'asset',:i,'create',:d)"),
                          {"u": user.id, "i": asset.id, "d": body.model_dump_json()})
    await session.commit()
    refdata.invalidate()          # this process sees the new asset_ref at once; the worker's cache refreshes within its TTL
    return asset


@router.patch("/{asset_id}", response_model=AssetOut)
async def update_asset(asset_id: int, body: AssetPatch, session: AsyncSession = Depends(get_session),
                       user=Depends(require_role("admin"))):
    asset = await session.get(Asset, asset_id)
    if asset is None:
        raise AppError(404, "NOT_FOUND", "Asset not found")
    changes = body.model_dump(exclude_unset=True)
    if not changes:
        raise AppError(422, "VALIDATION_ERROR", "Send at least one field to change")
    if "parent_asset_id" in changes:
        await _check_parent(session, changes["parent_asset_id"], asset.building_id, asset.id)
    before = {k: getattr(asset, k) for k in changes}
    for k, v in changes.items():
        setattr(asset, k, v)
    await session.execute(text("INSERT INTO audit_log (actor_id, entity, entity_id, action, diff) VALUES (:u,'asset',:i,'update',:d)"),
                          {"u": user.id, "i": asset.id, "d": json.dumps({"before": before, "after": changes}, default=str)})
    await session.commit()
    return asset
