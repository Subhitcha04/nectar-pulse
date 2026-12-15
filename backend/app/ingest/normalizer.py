"""Pure functions: one raw reading in -> either an accepted tuple or a Reject. No DB, no Redis, so it is
unit-tested exhaustively and reused by the CSV path, the API path (and later the MQTT path).

Accepted tuple: (asset_id, metric_id, ts_ms, value_canonical, flags)
flags: ''  = converted with the registered mapping
       'U' = the row DECLARED a unit different from the registered one; converted by the declared unit (E5)

Range checks (E3: negative temperature etc.) are deliberately NOT done here. An impossible value is still
a fact about the sensor, so it is stored and marked quality='bad' by the worker (S4); rejecting it here
would hide the broken sensor from the dashboard."""
import math
from datetime import datetime, timezone
from typing import Any, NamedTuple

from app.ingest.refdata import RefData

MAX_FUTURE_MS = 5 * 60 * 1000            # E17: a gateway with a wrong clock
MAX_AGE_MS = 14 * 24 * 3600 * 1000       # older than the partition window we keep hot

# reasons (stable strings: they are stored in dead_letters and shown in the UI)
MALFORMED_ROW = "MALFORMED_ROW"
UNKNOWN_ASSET = "UNKNOWN_ASSET"
UNKNOWN_TAG = "UNKNOWN_TAG"
METRIC_NOT_FOR_ASSET = "METRIC_NOT_FOR_ASSET_TYPE"
BAD_TIMESTAMP = "BAD_TIMESTAMP"
FUTURE_TIMESTAMP = "FUTURE_TIMESTAMP"
TOO_OLD = "TOO_OLD"
NON_NUMERIC = "NON_NUMERIC"
UNIT_MISMATCH = "UNIT_MISMATCH"

# (declared unit, canonical unit) -> (factor, offset); canonical = raw*factor + offset
TO_CANON: dict[tuple[str, str], tuple[float, float]] = {
    ("degF", "degC"): (5 / 9, -160 / 9),
    ("K", "degC"): (1.0, -273.15),
    ("psi", "kPa"): (6.89476, 0.0),
    ("bar", "kPa"): (100.0, 0.0),
    ("kPa", "Pa"): (1000.0, 0.0),
    ("inH2O", "Pa"): (249.089, 0.0),
    ("hp", "kW"): (0.7457, 0.0),
    ("W", "kW"): (0.001, 0.0),
    ("MW", "kW"): (1000.0, 0.0),
    ("in/s", "mm/s"): (25.4, 0.0),
    ("min", "h"): (1 / 60, 0.0),
}


class Reject(NamedTuple):
    reason: str
    detail: str


def parse_ts_ms(s: Any) -> int | None:
    """ISO-8601 -> epoch milliseconds (UTC). A timestamp without a zone is taken as UTC."""
    if not isinstance(s, str):
        return None
    try:
        dt = datetime.fromisoformat(s.strip())
    except ValueError:
        return None
    if dt.tzinfo is None:
        dt = dt.replace(tzinfo=timezone.utc)
    try:
        return int(round(dt.timestamp() * 1000))
    except (OverflowError, OSError, ValueError):
        return None


def normalize(row: Any, ref: RefData, now_ms: int, scope: set[int] | None) -> tuple | Reject:
    if not isinstance(row, dict):
        return Reject(MALFORMED_ROW, "row is not an object")
    asset_ref, raw_tag = row.get("asset_ref"), row.get("raw_tag")
    if not isinstance(asset_ref, str) or not asset_ref or not isinstance(raw_tag, str) or not raw_tag:
        return Reject(MALFORMED_ROW, "asset_ref and raw_tag must be non-empty strings")
    vendor = row.get("vendor") or "generic"
    unit = row.get("unit") or None
    if not isinstance(vendor, str) or (unit is not None and not isinstance(unit, str)):
        return Reject(MALFORMED_ROW, "vendor and unit must be strings")

    v = row.get("value")
    if isinstance(v, bool) or not isinstance(v, (int, float)):
        return Reject(NON_NUMERIC, f"value {str(v)[:30]!r} is not a number")
    v = float(v)
    if not math.isfinite(v):
        return Reject(NON_NUMERIC, "value is NaN or infinite")

    ts_ms = parse_ts_ms(row.get("ts"))
    if ts_ms is None:
        return Reject(BAD_TIMESTAMP, f"cannot parse ts {str(row.get('ts'))[:40]!r}")
    if ts_ms > now_ms + MAX_FUTURE_MS:
        return Reject(FUTURE_TIMESTAMP, "ts is more than 5 minutes in the future")
    if ts_ms < now_ms - MAX_AGE_MS:
        return Reject(TOO_OLD, "ts is more than 14 days old")

    # unknown asset and out-of-scope asset look identical on purpose (no hint that it exists)
    asset = ref.assets.get(asset_ref)
    if asset is None or (scope is not None and asset.building_id not in scope):
        return Reject(UNKNOWN_ASSET, f"unknown asset_ref {asset_ref[:40]!r}")

    m = ref.mappings.get((vendor, raw_tag))
    if m is None:
        return Reject(UNKNOWN_TAG, f"no mapping for vendor={vendor[:20]!r} tag={raw_tag[:40]!r}")
    if (asset.asset_type, m.metric_id) not in ref.valid_pairs:
        return Reject(METRIC_NOT_FOR_ASSET, f"{asset.asset_type} has no such metric")

    if unit is None or unit == m.unit_in:
        return (asset.id, m.metric_id, ts_ms, v * m.factor + m.offset, "")

    # The row declares a unit other than the registered one (E5: a sensor reporting degF on a degC/K tag).
    # Trust the declared unit, convert it to the metric's canonical unit, and flag it for the audit trail.
    canon = ref.metric_unit[m.metric_id]
    if unit == canon:
        return (asset.id, m.metric_id, ts_ms, v, "U")
    conv = TO_CANON.get((unit, canon))
    if conv is None:
        return Reject(UNIT_MISMATCH, f"cannot convert {unit[:20]!r} to {canon}")
    return (asset.id, m.metric_id, ts_ms, v * conv[0] + conv[1], "U")
