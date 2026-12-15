"""S1 exit gates. Run after `backfill` and `train` with the SAME --end.
   python -m simulator.validate"""
import json
import sys
from pathlib import Path

import numpy as np
import pandas as pd

from .run import OUT, load_cfg

ok_all = True


def gate(name, ok, detail):
    global ok_all
    ok_all &= bool(ok)
    print(f"[{'PASS' if ok else 'FAIL'}] {name}: {detail}")


def main():
    cfg = load_cfg()
    st = json.load(open(OUT / "state.json"))
    anchor = st["anchor_min"]
    gt = pd.read_csv(OUT / "ground_truth.csv", parse_dates=["onset_ts", "warning_ts", "failure_ts", "down_until_ts"])
    df = pd.read_parquet(OUT / "train.parquet")
    df["ts"] = pd.to_datetime(df["ts"], utc=True) if df["ts"].dt.tz is None else df["ts"]
    ts_anchor = pd.Timestamp(anchor * 60, unit="s", tz="UTC")

    # 1. failing share of fleet inside the 90-day window
    win = gt[(gt.failure_ts >= ts_anchor - pd.Timedelta(days=90)) & (gt.failure_ts <= ts_anchor)]
    share = win.asset_ref.nunique() / 60
    gate("failing assets in 90d", 0.15 <= share <= 0.20, f"{win.asset_ref.nunique()}/60 = {share:.1%} (want 15-20%), {len(win)} failure events")

    # 2. fault rates vs config (+-10% relative)
    s = json.load(open(OUT / "stats_train.json"))
    f = cfg["faults"]
    rates = {
        "missing": (s["missing_rows"] / s["candidate_rows"], f["missing_rate"]),
        "spike": (s["spike_rows"] / s["spike_candidates"], f["spike_rate"]),
        "duplicate": (s["dup_rows"] / s["kept_rows"], f["duplicate_rate"]),
        "out_of_order": (s["ooo_rows"] / s["kept_rows"], f["out_of_order_rate"]),
    }
    for k, (got, want) in rates.items():
        gate(f"fault rate {k}", abs(got - want) / want <= 0.10, f"{got:.4%} vs {want:.4%}")

    # 3. values inside asset_type_profiles ranges (except injected rows)
    PROFILES = load_profiles()
    atype = {"CH": "chiller", "PU": "pump", "AH": "ahu", "GN": "generator", "EL": "elevator"}
    canon = canonical(df, cfg)
    canon["atype"] = canon.asset_ref.str[:2].map(atype)
    bad = 0
    for (at, metric), g in canon.groupby(["atype", "metric"], observed=True):
        lo, hi = PROFILES[at][metric]
        out = g[(g.value < lo) | (g.value > hi)]
        # spikes (x3-8) are *meant* to leave the range sometimes; count only non-spike-explainable overs
        bad += len(out)
    inj_rows = 0
    gate("range violations are rare (spikes+injections only)", bad / len(canon) < 0.003, f"{bad:,} of {len(canon):,} rows = {bad/len(canon):.3%}")

    # 4. healthy generic-vendor chillers: power vs ambient correlation
    ch = canon[(canon.atype == "chiller") & canon.asset_ref.str.contains("-B[136]-")]
    piv = ch.pivot_table(index=["asset_ref", "ts"], columns="metric", values="value")
    piv = piv.dropna(subset=["power", "ambient_temp"])
    fail_assets = gt[gt.asset_ref.str.startswith("CH")]
    healthy_idx = []
    for ref, g in piv.groupby(level=0):
        fl = fail_assets[fail_assets.asset_ref == ref]
        t = g.index.get_level_values("ts")
        m = np.ones(len(g), dtype=bool)
        for _, r in fl.iterrows():
            m &= ~((t > r.onset_ts - pd.Timedelta(days=1)) & (t < r.down_until_ts + pd.Timedelta(days=1)))
        healthy_idx.append(g[m])
    h = pd.concat(healthy_idx)
    h = h[(h.power > 50) & (h.power < 400) & (h.ambient_temp > 20) & (h.ambient_temp < 55)]
    r = np.corrcoef(h.power, h.ambient_temp)[0, 1]
    gate("healthy chiller power~ambient r", r > 0.6, f"r = {r:.3f} on {len(h):,} points")

    # 5. bearing wear: vibration reaches 2.5x the asset's own healthy baseline near warning_ts, 24-72h before failure
    offs, leads = [], []
    ev = gt[(gt["mode"] == "bearing") & (gt.kind == "history") & ~gt.asset_ref.str.startswith("GN")]  # generators idle: no signal
    for _, fl in ev.iterrows():
        v = canon[(canon.asset_ref == fl.asset_ref) & (canon.metric == "vibration")].set_index("ts").value.sort_index()
        v = v[v > 0.3]                                                    # running samples only
        base = v[(v.index >= fl.onset_ts - pd.Timedelta(days=5)) & (v.index < fl.onset_ts - pd.Timedelta(hours=6))]
        if len(base) < 100:
            continue
        w = v[(v.index >= fl.onset_ts) & (v.index < fl.failure_ts)].rolling("2h").median()
        cross = w[w > 2.5 * base.median()]
        if cross.empty:
            continue
        offs.append((cross.index[0] - fl.warning_ts).total_seconds() / 3600)
        leads.append((fl.failure_ts - cross.index[0]).total_seconds() / 3600)
    gate("bearing events measurable", len(offs) >= 3, f"{len(offs)} events (of {len(ev)})")
    if offs:
        gate("2.5x-baseline crossing vs warning_ts", np.median(np.abs(offs)) <= 8, f"median |offset| {np.median(np.abs(offs)):.1f}h, offsets {np.round(offs, 1).tolist()}")
        gate("lead time before failure", 24 <= np.median(leads) <= 72, f"median {np.median(leads):.1f}h, range {min(leads):.0f}-{max(leads):.0f}h")

    print("\nALL GATES PASS" if ok_all else "\nSOME GATES FAILED")
    sys.exit(0 if ok_all else 1)


def load_profiles():
    """Read PROFILES out of backend/seed/seed.py without importing it (importing needs DB settings)."""
    import ast
    src = (Path(__file__).parent.parent / "backend" / "seed" / "seed.py").read_text(encoding="utf-8")
    for node in ast.parse(src).body:
        if isinstance(node, ast.Assign) and getattr(node.targets[0], "id", "") == "PROFILES":
            return ast.literal_eval(node.value)
    raise SystemExit("PROFILES not found in seed.py")


def canonical(df, cfg):
    """raw (vendor, tag, unit) -> (metric, canonical value), as S2's normalizer will do it."""
    maps = {(v, m[0]): (metric, m[1], m[2], m[3]) for v, mm in cfg["vendors"].items() for metric, m in mm.items()}
    out = df.copy()
    out["metric"] = out["raw_tag"].astype(str)
    out["value"] = out["value"].astype(float)
    key = list(zip(out["vendor"].astype(str), out["raw_tag"].astype(str)))
    uniq = {k: maps.get(k) for k in set(key)}
    metric = np.array([uniq[k][0] if uniq[k] else k[1] for k in key])
    factor = np.array([uniq[k][2] if uniq[k] else 1.0 for k in key])
    offset = np.array([uniq[k][3] if uniq[k] else 0.0 for k in key])
    val = out["value"].to_numpy() * factor + offset
    # declared-unit override (E5): rows that say degF but whose tag expects degC/K are converted by the declared unit
    isf = (out["unit"].astype(str) == "degF").to_numpy()
    expect_f = np.array([(uniq[k][1] == "degF") if uniq[k] else False for k in key])
    fix = isf & ~expect_f
    val[fix] = (out["value"].to_numpy()[fix] - 32) * 5 / 9
    out["metric"], out["value"] = metric, val
    return out


if __name__ == "__main__":
    main()
