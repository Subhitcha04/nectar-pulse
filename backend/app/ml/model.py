"""Health model: labels, training, evaluation, explanation, artifact I/O. Pure pandas/sklearn (no DB):
train.py loads data and calls these; the scorer (S6c) loads the artifact and calls predict()/explain().

Target: p_fail(72h) = P(the asset fails within the next 72 h | its last hours of RUN-mode behaviour).
RUL: for rows within 10 days of a failure, a second model predicts hours-to-failure (shown only when p_fail is high).

PITFALLS
  * Leave-ASSET-out CV (GroupKFold on asset_ref), not random row splits: hourly rows of one asset are almost copies of
    each other, so a random split would report a fantasy AUC.
  * The last 72 h of data are dropped from training: their labels are unknown, not 'no failure' (censored).
  * Classifier is NOT class-weighted, so predict_proba stays a probability on the training base rate (calibrated enough
    to drive the 0.7 score exponent), rather than an inflated 'alarm score'.
  * Columns with fewer than 2 distinct values are dropped before fitting (HistGradientBoosting cannot bin them);
    the artifact stores the exact column list used."""
import json
from dataclasses import dataclass

import joblib
import numpy as np
import pandas as pd
from sklearn.ensemble import HistGradientBoostingClassifier, HistGradientBoostingRegressor
from sklearn.metrics import average_precision_score, roc_auc_score
from sklearn.model_selection import GroupKFold

from app.ml import features as F

HORIZON_H = 72
RUL_WINDOW_H = 240
ALERT_P = 0.5


def label_frame(X: pd.DataFrame, failures: pd.DataFrame, data_end: pd.Timestamp) -> pd.DataFrame:
    """Adds h_to_fail (hours until that asset's next failure, NaN = none known) and y (failure within HORIZON_H).
    X needs columns asset_ref, ts. failures needs asset_ref, failure_ts (naive UTC)."""
    X = X.copy()
    X["h_to_fail"] = np.nan
    for ref, e in failures.groupby("asset_ref"):
        m = (X["asset_ref"] == ref).to_numpy()
        ts = X.loc[m, "ts"].to_numpy("datetime64[ns]")
        nxt = np.full(len(ts), np.datetime64("NaT", "ns"))
        for f in np.sort(e["failure_ts"].to_numpy("datetime64[ns]"))[::-1]:
            nxt = np.where(ts < f, f, nxt)
        X.loc[m, "h_to_fail"] = (nxt - ts) / np.timedelta64(1, "h")
    X["y"] = ((X["h_to_fail"] > 0) & (X["h_to_fail"] <= HORIZON_H)).astype(int)
    X["censored"] = X["ts"] > data_end - pd.Timedelta(hours=HORIZON_H)
    return X


def usable_columns(D: pd.DataFrame) -> list[str]:
    return [c for c in F.FEATURE_NAMES if D[c].nunique(dropna=True) >= 2]


def make_clf() -> HistGradientBoostingClassifier:
    return HistGradientBoostingClassifier(max_iter=200, learning_rate=0.06, max_depth=4, min_samples_leaf=40,
                                          l2_regularization=1.0, random_state=0)


def make_rul() -> HistGradientBoostingRegressor:
    return HistGradientBoostingRegressor(max_iter=150, learning_rate=0.06, max_depth=4, min_samples_leaf=20,
                                         l2_regularization=1.0, random_state=0)


@dataclass
class Bundle:
    clf: HistGradientBoostingClassifier
    rul: HistGradientBoostingRegressor | None
    columns: list[str]
    meta: dict
    rul_columns: list[str] | None = None

    def p_fail(self, feat: pd.DataFrame) -> np.ndarray:
        return self.clf.predict_proba(feat[self.columns])[:, 1]

    def rul_hours(self, feat: pd.DataFrame) -> np.ndarray:
        if self.rul is None:
            return np.full(len(feat), np.nan)
        return np.expm1(self.rul.predict(feat[self.rul_columns]))


def fit(D: pd.DataFrame, cols: list[str] | None = None) -> Bundle:
    cols = cols or usable_columns(D)
    clf = make_clf().fit(D[cols], D["y"])
    near = D[(D["h_to_fail"] > 0) & (D["h_to_fail"] <= RUL_WINDOW_H)]
    rcols = [c for c in cols if near[c].nunique(dropna=True) >= 2]       # a column constant in this subset cannot be binned
    rul = make_rul().fit(near[rcols], np.log1p(near["h_to_fail"])) if len(near) >= 200 and rcols else None
    return Bundle(clf, rul, cols, {}, rcols)


def event_report(D: pd.DataFrame, p: pd.Series, failures: pd.DataFrame, threshold: float = ALERT_P) -> dict:
    """Event level (what an operator cares about): was each failure flagged >= 24 h ahead, how early, how many false alarms."""
    D = D.assign(p=p.to_numpy())
    rows = []
    for _, e in failures.iterrows():
        w = D[(D["asset_ref"] == e["asset_ref"]) & (D["h_to_fail"] > 0) & (D["h_to_fail"] <= HORIZON_H)]
        hit = w[w["p"] >= threshold]
        rows.append({"asset": e["asset_ref"], "mode": e["mode"], "failure_ts": str(e["failure_ts"]),
                     "observable_rows": int(len(w)), "max_p": float(w["p"].max()) if len(w) else None,
                     "lead_h": float(hit["h_to_fail"].max()) if len(hit) else None})
    obs = [r for r in rows if r["observable_rows"] > 0]
    det = [r for r in obs if r["lead_h"] is not None]
    # a "false alarm day" = an asset-day with an alert and NO failure within the following 10 days
    far = D[(D["p"] >= threshold) & ~((D["h_to_fail"] > 0) & (D["h_to_fail"] <= RUL_WINDOW_H))]
    fa_days = int(far.assign(d=far["ts"].dt.floor("D")).groupby("asset_ref")["d"].nunique().sum())
    all_days = int(D.assign(d=D["ts"].dt.floor("D")).groupby("asset_ref")["d"].nunique().sum())
    leads = [r["lead_h"] for r in det]
    return {"events": len(rows), "observable": len(obs), "detected": len(det),
            "median_lead_h": float(np.median(leads)) if leads else None,
            "min_lead_h": float(np.min(leads)) if leads else None,
            "false_alarm_days": fa_days, "asset_days": all_days,
            "false_alarm_rate": fa_days / max(all_days, 1), "per_event": rows}


def cv_report(D: pd.DataFrame, failures: pd.DataFrame, n_splits: int = 5) -> dict:
    cols = usable_columns(D)
    oof = np.zeros(len(D))
    rul_err = []
    for tr, te in GroupKFold(n_splits=min(n_splits, D["asset_ref"].nunique())).split(D, D["y"], D["asset_ref"]):
        b = fit(D.iloc[tr], cols)
        oof[te] = b.p_fail(D.iloc[te])
        t = D.iloc[te]
        near = t[(t["h_to_fail"] > 0) & (t["h_to_fail"] <= RUL_WINDOW_H) & (oof[te] >= ALERT_P)]
        if len(near) and b.rul is not None:
            rul_err += list(np.abs(b.rul_hours(near) - near["h_to_fail"]))
    p = pd.Series(oof, index=D.index)
    out = {"auc": float(roc_auc_score(D["y"], p)), "pr_auc": float(average_precision_score(D["y"], p)),
           "base_rate": float(D["y"].mean()), "rul_mae_h": float(np.mean(rul_err)) if rul_err else None,
           "rul_n": len(rul_err)}
    out.update(event_report(D, p, failures))
    return out


def explain(bundle: Bundle, feat_row: pd.DataFrame, top: int = 3) -> list[dict]:
    """Top contributing METRICS (SHAP values of that metric's features summed, in log-odds); falls back to
    occlusion (set a metric's features to 'no deviation' and see how p moves) if SHAP is unavailable."""
    cols = bundle.columns
    x = feat_row[cols]
    contrib = None
    try:
        import shap
        sv = shap.TreeExplainer(bundle.clf).shap_values(x)
        contrib = pd.Series(np.asarray(sv).reshape(len(x), -1)[0], index=cols)
        how = "shap"
    except Exception:
        base = float(bundle.clf.predict_proba(x)[0, 1])
        contrib = pd.Series(0.0, index=cols)
        for m in F.ML_METRICS:
            mc = [c for c in cols if c.startswith(m + "_")]
            if mc:
                y = x.copy()
                y[mc] = 0.0
                contrib[mc] = (base - float(bundle.clf.predict_proba(y)[0, 1])) / len(mc)
        how = "occlusion"
    groups: dict[str, float] = {}
    for c, v in contrib.items():
        g = "multi-metric drift" if c.startswith("agg_") else ("asset type" if c == "asset_type" else c.rsplit("_", 1)[0])
        groups[g] = groups.get(g, 0.0) + float(v)
    out = []
    for g, v in sorted(groups.items(), key=lambda kv: -abs(kv[1]))[:top]:
        z = None
        if g in F.ML_METRICS and f"{g}_z6" in x and pd.notna(x[f"{g}_z6"].iloc[0]):
            z = float(x[f"{g}_z6"].iloc[0])
        out.append({"factor": g, "contribution": round(v, 3), "z6": None if z is None else round(z, 2), "method": how})
    return out


def save(bundle: Bundle, path: str) -> None:
    joblib.dump({"clf": bundle.clf, "rul": bundle.rul, "columns": bundle.columns, "meta": bundle.meta,
                 "rul_columns": bundle.rul_columns}, path)


def load(path: str) -> Bundle:
    d = joblib.load(path)
    return Bundle(d["clf"], d["rul"], d["columns"], d["meta"], d.get("rul_columns"))
