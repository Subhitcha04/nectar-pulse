"""Features for the health model. PURE pandas/numpy (no DB, no Redis): training and live scoring call exactly
the same functions, so there is no train/serve skew.

Input per asset: a DataFrame indexed by UTC timestamp (5-minute buckets), one column per metric name, holding
TRUSTED values only (quality 'bad' already removed: that is the whole point of the quality gate).

Pipeline
  detect_mode()    off / idle / run from power vs the asset's rated power          (a standby generator is not "healthy",
                                                                                   it is simply not being exercised)
  make_baseline()  per metric, RUN-mode samples only: median + robust sigma        (median/MAD: the few degraded days in
                                                                                   the history cannot drag the baseline)
  hourly_features() per hour: z-scores vs baseline in run mode -> 4 numbers per metric  (6 h mean, 24 h mean, 6 h max,
                                                                                   72 h slope in z per day)
PITFALLS
  * Everything is computed on RUN samples only. Vibration of an idle pump is ~0.05 mm/s whatever its bearing looks
    like; averaging it in would hide the wear (a standby generator: bearing wear is invisible until it is started).
  * z uses a floor on sigma (2 % of the median) so a very steady metric cannot produce z = 400 from rounding noise.
  * min_periods everywhere: a window with too few run samples gives NaN ("no evidence"), never a made-up 0."""
from dataclasses import dataclass

import numpy as np
import pandas as pd

ML_METRICS = ["supply_temp", "return_temp", "coolant_temp", "ambient_temp", "motor_temp",
              "vibration", "pressure", "delta_p", "power", "load_pct"]
STAT_NAMES = ["z6", "z24", "zmax6", "slope72"]
ASSET_TYPES = ["chiller", "pump", "ahu", "generator", "elevator"]
COND_METRICS = [m for m in ML_METRICS if m not in ("ambient_temp", "load_pct")]    # metrics that can show wear
AGG_NAMES = ["agg_z6_max", "agg_z6_min", "agg_slope_absmax", "agg_zmax6_max", "agg_n_dev"]
FEATURE_NAMES = ([f"{m}_{s}" for m in ML_METRICS for s in STAT_NAMES] + AGG_NAMES + ["asset_type"])
EXTRA_NAMES = ["run_frac_24h", "n_run_24h"]        # confidence inputs, deliberately NOT model inputs (they leak asset kind)

RUN_FRAC_OF_RATED = 0.04      # power at or above 4 % of rated = running
OFF_FRAC_OF_RATED = 0.01      # below 1 % of rated = off (tripped / de-energised); in between = idle / standby
SIGMA_FLOOR_FRAC = 0.02
BUCKET = pd.Timedelta(minutes=5)


def detect_mode(power: pd.Series, rated_kw: float) -> pd.Series:
    """'off' / 'idle' / 'run' per bucket. Missing power = 'unknown' (never silently 'run')."""
    mode = pd.Series("unknown", index=power.index, dtype=object)
    ok = power.notna()
    mode[ok & (power >= RUN_FRAC_OF_RATED * rated_kw)] = "run"
    mode[ok & (power < RUN_FRAC_OF_RATED * rated_kw)] = "idle"
    mode[ok & (power < OFF_FRAC_OF_RATED * rated_kw)] = "off"
    return mode


@dataclass
class Baseline:
    """What 'normal' looks like for ONE metric of ONE asset in RUN mode.
    expected(t) = prof[hour_of_week] + slope * (ambient(t) - amb_ref)
      prof   : median by hour-of-week (168 bins): removes the daily/weekly occupancy and load rhythm
      slope  : change per degC of outside temperature (E11: a hot afternoon is not a fault)
      sigma  : robust spread of what is left"""
    med: float
    sigma: float
    n: int
    slope: float = 0.0
    amb_ref: float = 0.0
    prof: np.ndarray | None = None


def _how(index: pd.DatetimeIndex) -> np.ndarray:
    return (index.dayofweek * 24 + index.hour).to_numpy()


def make_baseline(df: pd.DataFrame, mode: pd.Series, ambient: pd.Series | None = None,
                  min_n: int = 48, min_bin: int = 6) -> dict[str, Baseline]:
    """metric -> Baseline over RUN samples. Metrics with fewer than min_n run samples are left out (peers fill in).
    `ambient` is the outside temperature series for this asset's building (aligned to df.index)."""
    run = (mode == "run").reindex(df.index, fill_value=False)
    amb = ambient.reindex(df.index) if ambient is not None else None
    out = {}
    for m in ML_METRICS:
        if m not in df or m == "ambient_temp":
            continue
        x = df.loc[run, m].dropna()
        if len(x) < min_n:
            continue
        med = float(x.median())
        how = _how(x.index)
        xv = x.to_numpy()
        a = amb.reindex(x.index).to_numpy() if amb is not None else None
        use_amb = a is not None and np.isfinite(a).sum() >= min_n and np.nanstd(a) > 0.5
        amb_ref = float(np.nanmean(a)) if use_amb else 0.0
        ac = np.where(np.isfinite(a), a, amb_ref) - amb_ref if use_amb else np.zeros(len(xv))
        slope = 0.0
        if use_amb:
            # Frisch-Waugh: the slope of x on ambient AFTER removing each hour-of-week bin's own mean from both. Outside
            # temperature is itself daily-shaped, so fitting profile and slope one after the other would attenuate it.
            gx, ga = pd.Series(xv).groupby(how).transform("mean").to_numpy(), pd.Series(ac).groupby(how).transform("mean").to_numpy()
            xt, at_ = xv - gx, ac - ga
            lo, hi = np.percentile(xt, [2, 98])                          # winsorise: a few degraded days cannot tilt the line
            xt = np.clip(xt, lo, hi)
            if np.dot(at_, at_) > 0:
                slope = float(np.dot(at_, xt - xt.mean()) / np.dot(at_, at_))
        adj = xv - slope * ac
        g = pd.Series(adj).groupby(how)
        cnt, mdn = g.count(), g.median()
        prof = np.full(168, float(np.median(adj)))
        ok = cnt[cnt >= min_bin].index
        prof[ok.to_numpy()] = mdn.loc[ok].to_numpy()
        resid = xv - prof[how] - slope * ac
        sig = float(1.4826 * np.median(np.abs(resid - np.median(resid))))
        out[m] = Baseline(med, max(sig, SIGMA_FLOOR_FRAC * abs(med), 1e-6), int(len(x)), slope, amb_ref, prof)
    return out


def peer_baseline(bases: list[dict[str, Baseline]]) -> dict[str, Baseline]:
    """Baseline for an asset with too little run history of its own (a standby generator, a new asset, E7):
    the median across its same-type peers, flat (no hour-of-week profile). Marked source='peer'; confidence is reduced."""
    out = {}
    for m in ML_METRICS:
        vals = [b[m] for b in bases if m in b]
        if vals:
            out[m] = Baseline(float(np.median([v.med for v in vals])), float(np.median([v.sigma for v in vals])), 0)
    return out


def _roll_slope(zh: pd.Series, window: int = 72, min_valid: int = 24) -> pd.Series:
    """slope of hourly z over the last `window` hours, in z per DAY; NaN-aware least squares from rolling sums."""
    y = zh.to_numpy(dtype=float)
    ok = np.isfinite(y)
    x = np.arange(len(y), dtype=float)
    yy = np.where(ok, y, 0.0)
    w = ok.astype(float)

    def rs(a):
        return pd.Series(a).rolling(window, min_periods=1).sum().to_numpy()

    n, sx, sy = rs(w), rs(w * x), rs(yy)
    sxy, sxx = rs(w * x * yy), rs(w * x * x)
    den = n * sxx - sx ** 2
    with np.errstate(divide="ignore", invalid="ignore"):
        slope = (n * sxy - sx * sy) / den
    slope[(n < min_valid) | ~np.isfinite(slope)] = np.nan
    return pd.Series(slope * 24.0, index=zh.index)


def hourly_features(df: pd.DataFrame, mode: pd.Series, base: dict[str, Baseline], asset_type: str,
                    ambient: pd.Series | None = None) -> pd.DataFrame:
    """One row per hour (index = hour END), FEATURE_NAMES columns. Rows are NaN where there is no run evidence."""
    run = (mode == "run").reindex(df.index, fill_value=False)
    cols = {}
    for m in ML_METRICS:
        if m not in df or m not in base:
            for s in STAT_NAMES:
                cols[f"{m}_{s}"] = None
            continue
        b = base[m]
        expected = b.med if b.prof is None else b.prof[_how(df.index)]
        if b.slope and ambient is not None:
            expected = expected + b.slope * (ambient.reindex(df.index).ffill(limit=6).to_numpy() - b.amb_ref)
        z = ((df[m] - expected) / b.sigma).where(run)
        g = z.resample("1h", closed="left", label="right")
        zh, zmax = g.mean(), g.max()
        nh = g.count()
        zh = zh.where(nh >= 3)                    # an hour needs 3 of its 12 buckets in run mode
        zmax = zmax.where(nh >= 3)
        cols[f"{m}_z6"] = zh.rolling(6, min_periods=1).mean()
        cols[f"{m}_z24"] = zh.rolling(24, min_periods=1).mean()
        cols[f"{m}_zmax6"] = zmax.rolling(6, min_periods=1).max()
        cols[f"{m}_slope72"] = _roll_slope(zh)
    idx = next((v.index for v in cols.values() if v is not None),
               df.resample("1h", closed="left", label="right").size().index)
    out = pd.DataFrame({k: (v if v is not None else pd.Series(np.nan, index=idx)) for k, v in cols.items()}, index=idx)
    # cross-metric summaries: they let the model recognise "something is drifting" for a failure mode it has
    # rarely or never seen (the history has no leak / cavitation events; the demo has both)
    z6 = out[[f"{m}_z6" for m in COND_METRICS]]
    out["agg_z6_max"] = z6.max(axis=1)
    out["agg_z6_min"] = z6.min(axis=1)
    out["agg_slope_absmax"] = out[[f"{m}_slope72" for m in COND_METRICS]].abs().max(axis=1)
    out["agg_zmax6_max"] = out[[f"{m}_zmax6" for m in COND_METRICS]].max(axis=1)
    out["agg_n_dev"] = (z6.abs() > 4).sum(axis=1).where(z6.notna().any(axis=1))
    r = run.astype(float).resample("1h", closed="left", label="right")
    out["run_frac_24h"] = r.mean().rolling(24, min_periods=1).mean()
    out["n_run_24h"] = r.sum().rolling(24, min_periods=1).sum()
    out["asset_type"] = ASSET_TYPES.index(asset_type)
    return out[FEATURE_NAMES + EXTRA_NAMES]


def scoreable(feat: pd.DataFrame, min_run_24h: int = 6) -> pd.Series:
    """There is run evidence to judge on: at least 6 run buckets in the last 24 h AND a z-score in the last 6 h.
    A standby generator is scoreable only for ~6 h after its weekly test run; the rest of the week it is
    'not exercised', which the scoring layer reports as low confidence, never as 'healthy'."""
    has_z = feat[[f"{m}_z6" for m in COND_METRICS]].notna().any(axis=1)
    return (feat["n_run_24h"] >= min_run_24h) & has_z
