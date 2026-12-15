"""Health read API. Every query is filtered by the caller's building scope; out-of-scope assets are 404, not 403."""
import json
import time
from datetime import datetime, timezone

from fastapi import APIRouter, Depends, Query
from pydantic import BaseModel
from sqlalchemy import bindparam, text
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.db import get_session
from app.core.deps import building_scope, get_current_user
from app.core.errors import AppError
from app.core.redis_client import redis_client

router = APIRouter(tags=["health"], dependencies=[Depends(get_current_user)])
STALE_MS = 15 * 60 * 1000          # no reading for 15 min = stale (E1/E2): the dashboard must say so, not show a calm score


class Snapshot(BaseModel):
    ts: datetime
    state: str                      # scored | not_exercised | sensor_fault
    band: str                       # good | watch | critical | unknown
    score: float | None
    p_fail: float | None
    rul_hours: float | None
    confidence: float
    top_factors: dict | None
    model_version: int | None


class Freshness(BaseModel):
    last_reading_ts: datetime | None
    age_minutes: float | None
    stale: bool


class AssetHealth(BaseModel):
    asset_id: int
    asset_ref: str
    latest: Snapshot | None
    last_scored: Snapshot | None    # the newest real score, shown greyed when `latest` could not be scored
    freshness: Freshness


class HistoryPoint(BaseModel):
    ts: datetime
    score: float | None
    band: str
    state: str
    p_fail: float | None


class SummaryItem(BaseModel):
    asset_id: int
    asset_ref: str
    name: str
    asset_type: str
    building_id: int
    ts: datetime
    state: str
    band: str
    score: float | None
    confidence: float
    p_fail: float | None = None
    rul_hours: float | None = None


class Summary(BaseModel):
    counts: dict[str, int]
    assets: list[SummaryItem]


class ModelInfo(BaseModel):
    id: int
    trained_at: datetime
    dataset: str
    metrics: dict
    artifact_path: str


def _utc(d: datetime | None) -> datetime | None:
    return None if d is None else d.replace(tzinfo=timezone.utc)


def _snap(r) -> Snapshot:
    tf = r.top_factors
    if isinstance(tf, (str, bytes)):
        tf = json.loads(tf)
    return Snapshot(ts=_utc(r.ts), state=r.state, band=r.band, score=r.score, p_fail=r.p_fail, rul_hours=r.rul_hours,
                    confidence=r.confidence, top_factors=tf, model_version=r.model_version)


async def _asset_or_404(session: AsyncSession, asset_id: int, scope: list[int] | None):
    row = (await session.execute(text("SELECT id, asset_ref, building_id FROM assets WHERE id = :i"), {"i": asset_id})).first()
    if row is None or (scope is not None and row.building_id not in scope):
        raise AppError(404, "NOT_FOUND", "Asset not found")
    return row


COLS = "ts, state, band, score, p_fail, rul_hours, confidence, top_factors, model_version"


@router.get("/assets/{asset_id}/health", response_model=AssetHealth)
async def asset_health(asset_id: int, scope: list[int] | None = Depends(building_scope),
                       session: AsyncSession = Depends(get_session)):
    a = await _asset_or_404(session, asset_id, scope)
    latest = (await session.execute(text(f"SELECT {COLS} FROM health_snapshots WHERE asset_id = :a ORDER BY ts DESC LIMIT 1"),
                                    {"a": asset_id})).first()
    scored = latest
    if latest is not None and latest.state != "scored":
        scored = (await session.execute(text(f"SELECT {COLS} FROM health_snapshots WHERE asset_id = :a AND state = 'scored' "
                                             f"ORDER BY ts DESC LIMIT 1"), {"a": asset_id})).first()
    seen = await redis_client.zscore("lastseen:asset", str(asset_id))
    if seen is None:
        fresh = Freshness(last_reading_ts=None, age_minutes=None, stale=False)
    else:
        age_ms = time.time() * 1000 - seen
        fresh = Freshness(last_reading_ts=datetime.fromtimestamp(seen / 1000, tz=timezone.utc),
                          age_minutes=round(age_ms / 60000, 1), stale=age_ms > STALE_MS)
    return AssetHealth(asset_id=a.id, asset_ref=a.asset_ref, latest=_snap(latest) if latest else None,
                       last_scored=_snap(scored) if scored is not None and scored is not latest else None, freshness=fresh)


@router.get("/assets/{asset_id}/health/history", response_model=list[HistoryPoint])
async def asset_health_history(asset_id: int, hours: int = Query(168, ge=1, le=24 * 60), limit: int = Query(500, ge=1, le=2000),
                               scope: list[int] | None = Depends(building_scope),
                               session: AsyncSession = Depends(get_session)):
    await _asset_or_404(session, asset_id, scope)
    # relative to the asset's NEWEST snapshot, so a demo dataset whose "now" is in the past still draws a chart
    rows = (await session.execute(text(
        "SELECT ts, score, band, state, p_fail FROM health_snapshots WHERE asset_id = :a "
        "AND ts >= (SELECT MAX(ts) - INTERVAL :h HOUR FROM health_snapshots WHERE asset_id = :a) ORDER BY ts LIMIT :l"),
        {"a": asset_id, "h": hours, "l": limit})).all()
    return [HistoryPoint(ts=_utc(r.ts), score=r.score, band=r.band, state=r.state, p_fail=r.p_fail) for r in rows]


@router.get("/health/summary", response_model=Summary)
async def health_summary(building_id: int | None = None, scope: list[int] | None = Depends(building_scope),
                         session: AsyncSession = Depends(get_session)):
    q = ("SELECT a.id, a.asset_ref, a.name, a.asset_type, a.building_id, s.ts, s.state, s.band, s.score, s.confidence, s.p_fail, s.rul_hours "
         "FROM assets a JOIN health_snapshots s ON s.asset_id = a.id "
         "JOIN (SELECT asset_id, MAX(ts) AS mts FROM health_snapshots GROUP BY asset_id) m ON m.asset_id = s.asset_id AND m.mts = s.ts "
         "WHERE 1 = 1")
    params: dict = {}
    binds = []
    if scope is not None:
        q += " AND a.building_id IN :scope"
        params["scope"] = scope or [0]
        binds.append(bindparam("scope", expanding=True))
    if building_id is not None:
        q += " AND a.building_id = :b"
        params["b"] = building_id
    q += " ORDER BY (s.score IS NULL), s.score, a.id"           # worst first; unscored assets last
    rows = (await session.execute(text(q).bindparams(*binds), params)).all()
    counts = {"good": 0, "watch": 0, "critical": 0, "unknown": 0}
    items = []
    for r in rows:
        counts[r.band] += 1
        items.append(SummaryItem(asset_id=r.id, asset_ref=r.asset_ref, name=r.name, asset_type=r.asset_type, building_id=r.building_id,
                                 ts=_utc(r.ts), state=r.state, band=r.band, score=r.score, confidence=r.confidence, p_fail=r.p_fail, rul_hours=r.rul_hours))
    return Summary(counts=counts, assets=items)


@router.get("/model", response_model=ModelInfo)
async def active_model(session: AsyncSession = Depends(get_session)):
    r = (await session.execute(text("SELECT id, trained_at, dataset, metrics, artifact_path FROM model_versions "
                                    "WHERE is_active = 1 ORDER BY id DESC LIMIT 1"))).first()
    if r is None:
        raise AppError(404, "NOT_FOUND", "No active model")
    m = json.loads(r.metrics) if isinstance(r.metrics, (str, bytes)) else r.metrics
    return ModelInfo(id=r.id, trained_at=_utc(r.trained_at), dataset=r.dataset, metrics=m, artifact_path=r.artifact_path)
