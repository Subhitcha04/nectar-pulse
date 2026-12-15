"""Diagnostic: print what the baselines and features look like for a few known failures (compare two environments).
  docker compose run --rm --no-deps api python -m app.ml.debug"""
import numpy as np
import pandas as pd

from app.ml import features as F
from app.ml import pipeline as P

CASES = [("EL-B6-01", "2026-09-22 12:33", "vibration"), ("AH-B1-02", "2026-10-08 15:25", "vibration"),
         ("AH-B6-02", "2026-11-03 05:52", "delta_p")]


def table(X, truth_path: str) -> None:
    from app.ml import model as M
    truth = pd.read_csv(truth_path)
    truth["failure_ts"] = pd.to_datetime(truth["failure_ts"], utc=True).dt.tz_localize(None)
    hist = truth[truth["kind"] == "history"]
    end = X["ts"].max()
    L = M.label_frame(X, hist, end)
    ok = F.scoreable(L)
    print("\nper type: scoreable rows, mean agg_z6_max, mean vibration_z24")
    for pre in ["AH", "CH", "EL", "GN", "PU"]:
        s = L[L.asset_ref.str.startswith(pre) & ok]
        print(f"  {pre} {len(s):6d} {s['agg_z6_max'].mean():.4f} {s['vibration_z24'].mean():.4f}")
    print(f"labels: positives among scoreable={int(L[ok]['y'].sum())}  uncensored positives={int(L[ok & ~L['censored']]['y'].sum())}  end={end}")
    print("per event: asset, scoreable rows with 0<h<=72, max agg_z6_max")
    for _, e in hist.iterrows():
        w = L[(L.asset_ref == e.asset_ref) & ok & (L.h_to_fail > 0) & (L.h_to_fail <= 72)]
        print(f"  {e.asset_ref} {e.failure_ts:%m-%d %H:%M} {len(w):4d} {w['agg_z6_max'].max():.2f}")


def report(assets, truth_path: str | None = None) -> None:
    amb = P.building_ambient(assets, lambda r: r.split("-")[1])
    for x in assets:
        x.ambient = amb.get(x.ref.split("-")[1])
    base = P.build_baselines(assets)
    X = P.build_features(assets, base)
    byref = {a.ref: a for a in assets}
    print("dtypes:", dict(byref["EL-B6-01"].df.dtypes.astype(str)))
    for ref, f, m in CASES:
        b, src = base[ref][m]
        a = byref[ref]
        mode = F.detect_mode(a.df["power"], a.rated_kw)
        f = pd.Timestamp(f)
        print(f"\n{ref} {m}: baseline med={b.med:.4f} sigma={b.sigma:.4f} slope={b.slope:.4f} n={b.n} src={src}; "
              f"run buckets={int((mode == 'run').sum())}; ambient notna={int(a.ambient.notna().sum()) if a.ambient is not None else None}")
        w = X[(X.asset_ref == ref) & (X.ts > f - pd.Timedelta(hours=72)) & (X.ts <= f)]
        print(f"  72h before failure: rows={len(w)}  scoreable={int(F.scoreable(w).sum())}  "
              f"{m}_z6 max={w[m + '_z6'].max():.2f}  agg_z6_max max={w['agg_z6_max'].max():.2f}  n_run_24h med={w['n_run_24h'].median():.0f}")
        print("  raw daily mean:", a.df[m].loc[f - pd.Timedelta(days=3):f].resample("D").mean().round(2).tolist())
    if truth_path:
        table(X, truth_path)


if __name__ == "__main__":
    from sqlalchemy import create_engine
    from app.core.config import settings
    from app.ml.train import load_assets
    engine = create_engine(settings.sync_database_url, connect_args={"init_command": "SET time_zone='+00:00'"})
    import sys
    report(load_assets(engine)[0], sys.argv[1] if len(sys.argv) > 1 else None)
