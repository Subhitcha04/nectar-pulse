"""Pure alert rules (no DB, no clock): the caller passes data time, so replaying old data behaves like live data.

Health alert state machine, per asset:
  bad    score < 70 (warning) or < 40 (critical)        must persist: 30 min (warning) / 15 min (critical)  -> raise
  good   score >= 75                                     must persist: 30 min                                -> resolve
  70-75  neither: a hysteresis band, so a score hovering at 70 cannot flap open/closed
  a snapshot that is not 'scored' (standby asset not running, sensor fault) changes NOTHING: we cannot judge, so we
  neither raise nor resolve.
"""
from dataclasses import dataclass, field
from datetime import datetime, timedelta

WARN_BELOW, CRIT_BELOW, GOOD_FROM = 70.0, 40.0, 75.0
PENDING = {"warning": timedelta(minutes=30), "critical": timedelta(minutes=15)}
RESOLVE_AFTER = timedelta(minutes=30)
SEVERITY_RANK = {"info": 0, "warning": 1, "critical": 2}


@dataclass
class Track:
    bad_since: datetime | None = None
    good_since: datetime | None = None


@dataclass
class Step:
    action: str                       # none | raise | resolve
    severity: str | None = None
    track: Track = field(default_factory=Track)


def health_step(track: Track, ts: datetime, score: float | None, state: str) -> Step:
    t = Track(track.bad_since, track.good_since)
    if state != "scored" or score is None:
        return Step("none", None, t)
    sev = "critical" if score < CRIT_BELOW else "warning" if score < WARN_BELOW else None
    if sev:
        t.good_since = None
        t.bad_since = t.bad_since or ts
        if ts - t.bad_since >= PENDING[sev]:
            return Step("raise", sev, t)
        return Step("none", sev, t)
    if score >= GOOD_FROM:
        t.bad_since = None
        t.good_since = t.good_since or ts
        if ts - t.good_since >= RESOLVE_AFTER:
            return Step("resolve", None, t)
        return Step("none", None, t)
    t.good_since = None               # 70..75: not bad enough to count, not good enough to resolve
    return Step("none", None, t)


def stale_severity(age_min: float) -> str | None:
    """No reading for 15 min = warning, 60 min = critical (E1)."""
    return "critical" if age_min > 60 else "warning" if age_min > 15 else None


def is_gateway_outage(stale: int, live: int, min_assets: int = 3, min_fraction: float = 0.5) -> bool:
    """Many assets of one building silent at once is one gateway problem, not N sensor problems."""
    return stale >= min_assets and live > 0 and stale / live >= min_fraction


def fuel_severity(pct: float) -> str | None:
    return "critical" if pct < 10 else "warning" if pct < 20 else None


FUEL_CLEAR = 25.0                     # resolve only once comfortably above the warning level
READINESS_DAYS = 8                    # a standby generator must run (weekly test) at least this often
# ---- out-of-range readings (E3): physically impossible values, e.g. a negative temperature on a running chiller.
# The sink already stores them as quality 'bad' and keeps them out of the score; this makes a human hear about it.
RANGE_WINDOW = timedelta(minutes=15)
RANGE_CLEAR_AFTER = timedelta(minutes=30)       # no impossible reading for this long = the sensor is fine again
RANGE_WARN_N, RANGE_CRIT_N = 2, 5               # impossible readings inside RANGE_WINDOW (one lone glitch does not page anyone)


def range_severity(n_bad: int) -> str | None:
    return "critical" if n_bad >= RANGE_CRIT_N else "warning" if n_bad >= RANGE_WARN_N else None