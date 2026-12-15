r"""Train the health model from the history in `readings_5m` and print the numeric exit gates.

  docker compose run --rm --no-deps -v "${PWD}\simulator\out:/data:ro" -v "${PWD}\backend\models:/app/models" api `
      python -m app.ml.train --truth /data/ground_truth.csv

What it does: loads trusted 5-minute means (readings_5m: v_sum / n; quality='ok' rows only, see the rollup filter),
builds per-asset baselines, hourly features and labels (failure within 72 h), runs leave-asset-out cross validation and a
time hold-out, fits the final model, saves it as models/health-<stamp>.joblib and registers it in model_versions
(is_active=1, previous version deactivated) together with the baselines table.

PITFALLS
  * ground_truth.csv is the SIMULATOR's answer key. It is used only to make labels for training/evaluation; the live
    scorer never sees it.
  * Training reads ~9 M rows (about 1 GB of RAM as DataFrames). Run it with the stack idle.
  * 5-minute history buckets have n=1, live buckets n~5: always use v_sum/n (a mean), never v_sum.
"""
import argparse
import json
import time
from datetime import datetime, timezone
from pathlib import Path

import joblib
import numpy as np
import pandas as pd
from sklearn.metrics import average_precision_score, roc_auc_score
from sqlalchemy import create_engine, text

from app.core.config import settings
from app.ml import features as F
from app.ml import model as M
from app.ml import pipeline as P

RATED_KW = {"chiller": 350.0, "pump": 30.0, "ahu": 15.0, "generator": 500.0, "elevator": 20.0}   # fallback only
GATES = {"cv_auc": 0.95, "min_detect_rate": 1.0, "min_median_lead_h": 24.0, "max_false_alarm_rate": 0.01,
         "holdout_auc": 0.95}
STRONG_ROWS = 24     # an event with fewer observable hours (standby generators) is reported separately


def load_assets(engine) -> tuple[list[P.AssetData], dict[str, int], dict[str, int]]:
    with engine.connect() as c:
        metrics = dict(c.execute(text("SELECT name, id FROM metrics")).all())
        arows = c.execute(text("SELECT id, asset_ref, asset_type, rated_power_kw FROM assets ORDER BY id")).all()
    mid = {metrics[m]: m for m in F.ML_METRICS if m in metrics}
    ids = ",".join(str(i) for i in mid)
    assets, asset_ids = [], {}
    for aid, ref, atype, rated in arows:
        q = text(f"SELECT metric_id, bucket, v_sum / n AS v FROM readings_5m "
                 f"WHERE asset_id = :a AND metric_id IN ({ids})")
        long = pd.read_sql(q, engine, params={"a": aid})
        if long.empty:
            continue
        long["metric"] = long["metric_id"].map(mid)
        wide = long.pivot(index="bucket", columns="metric", values="v").sort_index()
        wide.index = pd.DatetimeIndex(wide.index)
        wide = wide.asfreq("5min")
        assets.append(P.AssetData(ref, atype, float(rated or RATED_KW[atype]), wide))
        asset_ids[ref] = aid
    return assets, asset_ids, {name: i for i, name in mid.items()}        # metric name -> metric_id


def gates(cv: dict, hold: dict, hold_auc: float) -> dict:
    strong = [r for r in cv["per_event"] if r["observable_rows"] >= STRONG_ROWS]
    det = [r for r in strong if r["lead_h"] is not None]
    leads = [r["lead_h"] for r in det]
    g = {
        "cv_auc": (cv["auc"], cv["auc"] >= GATES["cv_auc"]),
        "detected_strong_events": (f"{len(det)}/{len(strong)}", len(det) / max(len(strong), 1) >= GATES["min_detect_rate"]),
        "median_lead_h": (round(float(np.median(leads)), 1) if leads else None,
                          bool(leads) and float(np.median(leads)) >= GATES["min_median_lead_h"]),
        "false_alarm_rate": (round(cv["false_alarm_rate"], 4), cv["false_alarm_rate"] <= GATES["max_false_alarm_rate"]),
        "holdout_auc": (round(hold_auc, 4), hold_auc >= GATES["holdout_auc"]),
        "holdout_false_alarm_days": (hold["false_alarm_days"], hold["false_alarm_days"] == 0),
    }
    return g


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--truth", required=True, help="simulator/out/ground_truth.csv")
    ap.add_argument("--out", default="models")
    ap.add_argument("--holdout-days", type=int, default=30)
    ap.add_argument("--no-register", action="store_true")
    a = ap.parse_args()

    t0 = time.time()
    engine = create_engine(settings.sync_database_url, connect_args={"init_command": "SET time_zone='+00:00'"})
    assets, asset_ids, metric_names = load_assets(engine)
    print(f"loaded {len(assets)} assets, {sum(len(x.df) for x in assets):,} buckets in {time.time()-t0:.0f}s")
    amb = P.building_ambient(assets, lambda r: r.split("-")[1])
    for x in assets:
        x.ambient = amb.get(x.ref.split("-")[1])
    end = max(x.df.index.max() for x in assets)

    truth = pd.read_csv(a.truth)
    truth["failure_ts"] = pd.to_datetime(truth["failure_ts"], utc=True).dt.tz_localize(None)
    hist = truth[truth["kind"] == "history"]

    base = P.build_baselines(assets)
    X = M.label_frame(P.build_features(assets, base), hist, end)
    D = X[F.scoreable(X) & ~X["censored"]].copy()
    print(f"features: {len(D):,} scoreable hours, {int(D['y'].sum())} positive ({time.time()-t0:.0f}s)")

    cv = M.cv_report(D, hist)
    # time hold-out: baselines and training see only data BEFORE the cut; the test is everything after it
    cut = end.floor("D") - pd.Timedelta(days=a.holdout_days)
    b2 = P.build_baselines(assets, until=cut)
    X2 = M.label_frame(P.build_features(assets, b2), hist, end)
    ok = F.scoreable(X2) & ~X2["censored"]
    tr, te = X2[ok & (X2["ts"] < cut - pd.Timedelta(hours=M.HORIZON_H))], X2[ok & (X2["ts"] >= cut)]
    hb = M.fit(tr)
    te = te.assign(p=hb.p_fail(te))
    hold_auc = float(roc_auc_score(te["y"], te["p"]))
    hold = M.event_report(te, te["p"], hist[hist["failure_ts"] >= cut + pd.Timedelta(hours=M.HORIZON_H)])

    print("\nper-event (leave-asset-out):")
    for r in cv["per_event"]:
        tag = "weak: standby asset, few run hours" if r["observable_rows"] < STRONG_ROWS else ""
        lead = "MISSED" if r["lead_h"] is None else f"{r['lead_h']:.0f} h ahead"
        print(f"  {r['asset']:9s} {r['mode']:8s} observable_h={r['observable_rows']:4d}  {lead:14s} {tag}")
    print(f"\nCV: AUC {cv['auc']:.4f}  PR-AUC {cv['pr_auc']:.3f}  base rate {cv['base_rate']:.4f}  RUL MAE {cv['rul_mae_h']} h (n={cv['rul_n']})")
    print(f"HOLDOUT (cut {cut:%Y-%m-%d}): AUC {hold_auc:.4f}  PR-AUC {average_precision_score(te['y'], te['p']):.3f}  "
          f"detected {hold['detected']}/{hold['observable']}  false-alarm days {hold['false_alarm_days']}/{hold['asset_days']}")

    g = gates(cv, hold, hold_auc)
    print("\nEXIT GATES")
    for k, (v, passed) in g.items():
        print(f"  [{'PASS' if passed else 'FAIL'}] {k}: {v}")

    final = M.fit(D)
    stamp = datetime.now(timezone.utc).strftime("%Y%m%d-%H%M%S")
    out = Path(a.out); out.mkdir(parents=True, exist_ok=True)
    path = out / f"health-{stamp}.joblib"
    metrics_json = {"cv_auc": cv["auc"], "cv_pr_auc": cv["pr_auc"], "holdout_auc": hold_auc,
                    "events": cv["events"], "false_alarm_rate": cv["false_alarm_rate"],
                    "rul_mae_h": cv["rul_mae_h"], "horizon_h": M.HORIZON_H, "alert_p": M.ALERT_P,
                    "trained_through": str(end), "gates": {k: bool(p) for k, (_, p) in g.items()}}
    final.meta = metrics_json
    joblib_payload = {"bundle": final, "baselines": base, "trained_through": end}
    joblib.dump(joblib_payload, path)
    print(f"\nsaved {path}")

    if not a.no_register:
        with engine.begin() as c:
            c.execute(text("UPDATE model_versions SET is_active = 0"))
            c.execute(text("INSERT INTO model_versions (trained_at, dataset, metrics, artifact_path, is_active) "
                           "VALUES (UTC_TIMESTAMP(3), 'sim', :m, :p, 1)"),
                      {"m": json.dumps(metrics_json), "p": f"models/{path.name}"})
            c.execute(text("DELETE FROM baselines"))
            rows = []
            for ref, per in base.items():
                for m, (b, src) in per.items():
                    rows.append({"a": asset_ids[ref], "m": metric_names[m],
                                 "mean": b.med, "std": b.sigma, "slope": b.slope or None,
                                 "n": b.n, "src": src})
            c.execute(text("INSERT INTO baselines (asset_id, metric_id, `mode`, mean_val, std_val, ambient_slope, n, source, valid_from) "
                           "VALUES (:a, :m, 'run', :mean, :std, :slope, :n, :src, UTC_TIMESTAMP(3))"), rows)
        print(f"registered model_versions row (active) + {len(rows)} baselines rows")
    print(f"done in {time.time()-t0:.0f}s")


if __name__ == "__main__":
    main()
