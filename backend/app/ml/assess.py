"""One asset, one window of 5-minute means -> health Results. Pure (no DB): the service feeds it, the tests call it."""
import pandas as pd

from app.ml import features as F
from app.ml import model as M
from app.ml import scoring as S

STEP = pd.Timedelta(minutes=5)


def assess(ref: str, atype: str, rated_kw: float, df: pd.DataFrame, ambient: pd.Series | None, asset_base: dict,
           bundle: M.Bundle, *, runtime: pd.Series | None = None, since: pd.Timestamp | None = None,
           step_h: int | None = None, explain: bool = True) -> list[S.Result]:
    """since=None: score the newest hour only (live). since=T with step_h: score every step_h-th hour from T (history backfill)."""
    live = since is None
    df = df.sort_index().asfreq("5min")
    mode = F.detect_mode(df["power"], rated_kw) if "power" in df else pd.Series("unknown", index=df.index)
    base = {m: v[0] for m, v in asset_base.items()}
    peer_frac = sum(1 for v in asset_base.values() if v[1] == "peer") / max(len(asset_base), 1)
    notes = []
    if S.counter_reset(runtime):
        notes.append("runtime counter went backwards (controller reset); ignored, not treated as a repair")
    n_flat = 0
    if live:
        flat = S.flatlined(df, mode, [m for m in F.COND_METRICS if m in df])
        if flat:
            n_flat = len(flat)
            df = df.copy()
            df.loc[df.index[-S.FLAT_BUCKETS:], flat] = float("nan")          # a stuck sensor must not look like a steady one
            notes.append("sensor stuck (constant while running), excluded: " + ", ".join(flat))
    tail = df.iloc[-288:]
    completeness = float(tail[[m for m in base if m in tail]].notna().mean().mean()) if len(tail) and base else 0.0
    ft = F.hourly_features(df, mode, base, atype, ambient)
    if live:
        ft = ft.iloc[[-1]]
    else:
        ft = ft[(ft.index >= since) & (ft.index.hour % step_h == 0)]
    if ft.empty:
        return []
    res = S.score_frame(ft, bundle, peer_frac=peer_frac, completeness=completeness, n_flat=n_flat, notes=notes, explain=explain and live)
    if live:
        r = res[0]
        r.ts = min(r.ts, df.index[-1] + STEP)                               # the newest hour is partial: stamp it with the data's end
        if (mode.iloc[-6:] == "unknown").all():
            r.state, r.band, r.score, r.p_fail, r.rul_hours = "sensor_fault", "unknown", None, None, None
            r.confidence = 0.0
            r.top_factors = {"factors": [], "notes": notes + ["no power signal: cannot tell whether the asset is running"]}
    return res
