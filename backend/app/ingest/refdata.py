"""Reference data the ingest edge and the worker need on every request: which assets exist, how vendor tags
map to metrics, which metrics are valid for which asset type, and each type's plausible value range.
Cached in memory for 60 s so a 5000-row batch costs zero DB queries, and a newly registered asset (E6) is
accepted within a minute.

PITFALL: partitioned tables cannot have foreign keys, so this cache IS the asset_id integrity check."""
import asyncio
import time
from dataclasses import dataclass, field

from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncSession

TTL_S = 60.0


@dataclass(frozen=True, slots=True)
class AssetInfo:
    id: int
    building_id: int
    asset_type: str


@dataclass(frozen=True, slots=True)
class Mapping:
    metric_id: int
    unit_in: str
    factor: float
    offset: float


@dataclass
class RefData:
    assets: dict[str, AssetInfo] = field(default_factory=dict)
    mappings: dict[tuple[str, str], Mapping] = field(default_factory=dict)   # (vendor, raw_tag)
    metric_unit: dict[int, str] = field(default_factory=dict)                # metric_id -> canonical unit
    valid_pairs: set[tuple[str, int]] = field(default_factory=set)           # (asset_type, metric_id)
    ranges: dict[tuple[str, int], tuple[float, float]] = field(default_factory=dict)  # -> (valid_min, valid_max)
    type_by_id: dict[int, str] = field(default_factory=dict)                 # asset_id -> asset_type


_cache: RefData | None = None
_loaded_at = 0.0
_lock = asyncio.Lock()


async def load_refdata(session: AsyncSession) -> RefData:
    ref = RefData()
    for r in await session.execute(text("SELECT id, asset_ref, building_id, asset_type FROM assets")):
        ref.assets[r.asset_ref] = AssetInfo(r.id, r.building_id, r.asset_type)
        ref.type_by_id[r.id] = r.asset_type
    for r in await session.execute(text("SELECT id, canonical_unit FROM metrics")):
        ref.metric_unit[r.id] = r.canonical_unit
    for r in await session.execute(
        text("SELECT vendor, raw_tag, metric_id, unit_in, factor, offset_val FROM channel_mappings")
    ):
        ref.mappings[(r.vendor, r.raw_tag)] = Mapping(r.metric_id, r.unit_in, r.factor, r.offset_val)
    for r in await session.execute(text("SELECT asset_type, metric_id, valid_min, valid_max FROM asset_type_profiles")):
        ref.valid_pairs.add((r.asset_type, r.metric_id))
        ref.ranges[(r.asset_type, r.metric_id)] = (r.valid_min, r.valid_max)
    return ref


async def get_refdata(session: AsyncSession) -> RefData:
    global _cache, _loaded_at
    if _cache is not None and time.monotonic() - _loaded_at < TTL_S:
        return _cache
    async with _lock:  # one reload at a time; the others wait and reuse the result
        if _cache is None or time.monotonic() - _loaded_at >= TTL_S:
            _cache = await load_refdata(session)
            _loaded_at = time.monotonic()
        return _cache


def invalidate() -> None:
    global _cache
    _cache = None
