"""From a window of 5-minute data to a health snapshot. Pure functions (no DB, no Redis): unit-tested.

  p_model   probability of failure within 72 h (the trained classifier)
  p_rule    "something has drifted a lot, for hours, on a condition metric" -- catches failure modes the history never
            contained (leak, cavitation). Needs |z6| AND |z24| high with the same sign, so a spike or a restart does not trip it.
  p_eff     max(p_model, p_rule)
  score     100 * (1 - p_eff) ** 0.7        bands: good >= 70, watch 40-69, critical < 40
  state     scored | not_exercised (standby asset with too little run time) | sensor_fault (no power signal)
  confidence 0..1: own vs peer baseline, run evidence, completeness, flatlined sensors (E1, E2, E7, E16)
"""
from dataclasses import dataclass, field

import numpy as np
import pandas as pd

from app.ml import features as F
from app.ml import model as M

RULE_START_Z = 3.0          # below this the rule says nothing
RULE_SPAN_Z = 5.0           # z = 8 -> severity 1
RULE_MAX_P = 0.8
RULE_METRICS = [m for m in F.COND_METRICS if m not in ("power", "load_pct")]    # workload metrics move with demand, not with wear
GOOD_MIN, WATCH_MIN = 70.0, 40.0
FLAT_BUCKETS = 12           # one hour of identical readings while running = a stuck sensor (E2)
EVIDENCE_FULL = 72          # 6 h of run buckets in the last 24 h = full evidence
RUL_MIN_P = 0.3             # RUL is only meaningful once the model thinks failure is near


def band_of(score: float | None) -> str:
    if score is None:
        return "unknown"
    return "good" if score >= GOOD_MIN else "watch" if score >= WATCH_MIN else "critical"


def health_score(p_eff: float) -> float:
    return float(100.0 * (1.0 - min(max(p_eff, 0.0), 1.0)) ** 0.7)


def rule_p(row: pd.Series) -> tuple[float, str | None, float | None]:
    """(p_rule, metric, z) from sustained, same-sign deviation of one condition metric."""
    best, who, zz = 0.0, None, None
    for m in RULE_METRICS:
        a, b = row.get(f"{m}_z6"), row.get(f"{m}_z24")
        if a is None or b is None or not np.isfinite(a) or not np.isfinite(b) or np.sign(a) != np.sign(b):
            continue
        v = min(abs(a), abs(b))
        if v > best:
            best, who, zz = v, m, float(a)
    sev = min(max((best - RULE_START_Z) / RULE_SPAN_Z, 0.0), 1.0)
    return RULE_MAX_P * sev, who, zz


def flatlined(df: pd.DataFrame, mode: pd.Series, metrics) -> list[str]:
    """Metrics whose last hour is perfectly constant while the asset ran (stuck sensor, E2)."""
    tail = df.iloc[-FLAT_BUCKETS:]
    if len(tail) < FLAT_BUCKETS or (mode.iloc[-FLAT_BUCKETS:] == "run").sum() < FLAT_BUCKETS - 2:
        return []
    out = []
    for m in metrics:
        if m in tail and tail[m].notna().sum() >= FLAT_BUCKETS - 2 and tail[m].nunique() == 1:
            out.append(m)
    return out


def counter_reset(runtime: pd.Series | None, min_drop: float = 1.0) -> bool:
    """runtime_hours must never go down. A drop means a controller swap / reset (E16): not a repair, not a fault."""
    if runtime is None:
        return False
    d = runtime.dropna().diff()
    return bool((d < -min_drop).any())


def confidence_of(peer_frac: float, n_run_24h: float, completeness: float, n_flat: int) -> float:
    c = (1.0 - 0.4 * peer_frac) * min(1.0, n_run_24h / EVIDENCE_FULL) * min(1.0, completeness)
    c *= max(0.25, 1.0 - 0.25 * n_flat)
    return float(min(max(c, 0.0), 1.0))


@dataclass
class Result:
    ts: pd.Timestamp
    state: str
    band: str
    score: float | None
    p_fail: float | None
    rul_hours: float | None
    confidence: float
    top_factors: dict = field(default_factory=dict)


def _num(x):
    return None if x is None or (isinstance(x, float) and not np.isfinite(x)) else float(x)


def score_frame(ft: pd.DataFrame, bundle: M.Bundle, *, peer_frac: float, completeness: float = 1.0, n_flat: int = 0,
                notes: list[str] | None = None, explain: bool = True) -> list[Result]:
    """Score every row of an hourly feature frame (index = hour end). Rows that cannot be judged get state not_exercised."""
    ok = F.scoreable(ft).to_numpy()
    p = np.full(len(ft), np.nan)
    rul = np.full(len(ft), np.nan)
    if ok.any():
        p[ok] = bundle.p_fail(ft[ok])
        rul[ok] = bundle.rul_hours(ft[ok])
    out = []
    for i, (ts, row) in enumerate(ft.iterrows()):
        n_run = float(row.get("n_run_24h") or 0.0)
        if not ok[i]:
            out.append(Result(ts, "not_exercised", "unknown", None, None, None,
                              confidence_of(peer_frac, n_run, completeness, n_flat) * 0.5,
                              {"factors": [], "notes": (notes or []) + ["too little run time in the last 24 h to judge this asset"]}))
            continue
        pr, who, z = rule_p(row)
        pm = float(p[i])
        pe = max(pm, pr)
        score = health_score(pe)
        factors = []
        if explain:
            factors = M.explain(bundle, ft.iloc[[i]])
        if pr > pm and who:
            factors = [{"factor": who, "contribution": None, "z6": round(z, 2), "method": "rule"}] + factors[:2]
        out.append(Result(ts, "scored", band_of(score), score, pe, _num(rul[i]) if pe >= RUL_MIN_P else None,
                          confidence_of(peer_frac, n_run, completeness, n_flat),
                          {"factors": factors, "notes": notes or [], "p_model": round(pm, 4), "p_rule": round(pr, 4)}))
    return out
