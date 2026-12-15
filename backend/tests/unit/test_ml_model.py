import numpy as np
import pandas as pd

from app.ml import features as F
from app.ml import model as M


def synth(n_assets=6, hours=900, seed=1):
    rng = np.random.default_rng(seed)
    parts = []
    for i in range(n_assets):
        ts = pd.date_range("2026-01-01", periods=hours, freq="1h")
        X = pd.DataFrame(rng.normal(0, 1, (hours, len(F.FEATURE_NAMES))), columns=F.FEATURE_NAMES)
        X["asset_type"] = i % 2
        X["agg_n_dev"] = 0.0
        X.insert(0, "ts", ts)
        X.insert(0, "asset_ref", f"PU-B1-0{i}")
        # one failure per asset at hour 700: vibration drifts up for the 100 h before it
        drift = np.clip((np.arange(hours) - 600) / 100, 0, 1) * 8
        X["vibration_z6"] += drift
        X["agg_z6_max"] = X[[f"{m}_z6" for m in F.COND_METRICS]].max(axis=1)
        X["constant_check"] = 1
        parts.append(X)
    return pd.concat(parts, ignore_index=True)


def fails(X):
    return pd.DataFrame({"asset_ref": sorted(X.asset_ref.unique()), "mode": "bearing",
                         "failure_ts": pd.Timestamp("2026-01-01") + pd.Timedelta(hours=700)})


def test_label_frame_marks_the_72h_before_each_failure():
    X = synth(2)
    X = M.label_frame(X, fails(X), X.ts.max())
    a = X[X.asset_ref == "PU-B1-00"]
    assert a.loc[a.h_to_fail.between(0.5, 72), "y"].eq(1).all()
    assert a.loc[a.h_to_fail > 72, "y"].eq(0).all()
    assert (a[a.ts > pd.Timestamp("2026-01-01") + pd.Timedelta(hours=700)].h_to_fail.isna()).all()   # nothing known after it


def test_usable_columns_drops_constants():
    D = synth(2)
    D["pressure_z6"] = np.nan
    D["power_z24"] = 3.0
    cols = M.usable_columns(D)
    assert "pressure_z6" not in cols and "power_z24" not in cols and "vibration_z6" in cols


def test_model_separates_and_survives_save_load(tmp_path):
    X = synth(6)
    X = M.label_frame(X, fails(X), X.ts.max())
    D = X[~X.censored]
    b = M.fit(D)
    p = b.p_fail(D)
    assert p[D.y == 1].mean() > 0.6 > 0.1 > p[D.h_to_fail.isna() | (D.h_to_fail > 240)].mean()
    M.save(b, str(tmp_path / "m.joblib"))
    b2 = M.load(str(tmp_path / "m.joblib"))
    assert np.allclose(b2.p_fail(D.head(50)), p[:50])


def test_leave_asset_out_report_has_event_level_numbers():
    X = synth(6)
    X = M.label_frame(X, fails(X), X.ts.max())
    D = X[~X.censored]
    r = M.cv_report(D, fails(X))
    assert r["auc"] > 0.9 and r["detected"] == r["observable"] == 6
    assert r["median_lead_h"] >= 24


def test_explain_names_the_metric_that_moved():
    X = synth(6)
    X = M.label_frame(X, fails(X), X.ts.max())
    D = X[~X.censored]
    b = M.fit(D)
    row = D[D.h_to_fail.between(5, 6)].head(1)
    top = M.explain(b, row)
    assert any(t["factor"] in ("vibration", "multi-metric drift") for t in top[:2])
