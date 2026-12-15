"""Stream message format (written by the ingest API, read by every worker sink).
Fields are flat strings: a=asset_id m=metric_id t=ts epoch-ms (UTC) v=value b=ingest batch id f=flags."""
import math
from typing import NamedTuple


class PermanentError(Exception):
    """Retrying cannot help (malformed message). The consumer sends it to the DLQ immediately."""


class Reading(NamedTuple):
    asset_id: int
    metric_id: int
    ts_ms: int
    value: float
    ingest_id: int
    flags: str


def parse_message(fields: dict) -> Reading:
    try:
        v = float(fields["v"])
        if not math.isfinite(v):
            raise ValueError("non-finite value")
        return Reading(int(fields["a"]), int(fields["m"]), int(fields["t"]), v, int(fields["b"]), fields.get("f", ""))
    except (KeyError, ValueError, TypeError) as e:
        raise PermanentError(f"malformed message: {type(e).__name__}: {e}") from e
