import numpy as np
import pandas as pd

from app.ml import features as F
from app.ml import scoring as S


def row(**z):
    r = {f"{m}_{s}": np.nan for m in F.ML_METRICS for s in F.STAT_NAMES}
    for k, v in z.items():
        r[k] = v
    return pd.Series(r)


def test_score_formula_and_bands():
    assert S.health_score(0.0) == 100.0
    assert 55 < S.health_score(0.5) < 70                       # a coin-flip failure is already "watch"
    assert S.health_score(0.97) < 10
    assert [S.band_of(x) for x in (95, 70, 69.9, 40, 39.9, None)] == ["good", "good", "watch", "watch", "critical", "unknown"]


def test_rule_needs_sustained_same_sign_deviation():
    assert S.rule_p(row(vibration_z6=20.0, vibration_z24=0.5))[0] == 0.0          # a spike, not a drift
    assert S.rule_p(row(vibration_z6=20.0, vibration_z24=-9.0))[0] == 0.0         # opposite signs
    p, who, z = S.rule_p(row(supply_temp_z6=9.0, supply_temp_z24=7.0))
    assert who == "supply_temp" and 0.4 < p < 0.8 and z == 9.0
    assert S.rule_p(row(power_z6=30.0, power_z24=30.0))[0] == 0.0                 # workload metrics are ignored
    assert S.rule_p(row(vibration_z6=3.0, vibration_z24=3.0))[0] == 0.0           # below the start threshold


def test_flatline_detects_a_stuck_sensor_only_while_running():
    idx = pd.date_range("2026-01-01", periods=24, freq="5min")
    df = pd.DataFrame({"vibration": 1.0, "pressure": np.random.default_rng(0).normal(5, .1, 24)}, index=idx)
    run = pd.Series("run", index=idx)
    assert S.flatlined(df, run, ["vibration", "pressure"]) == ["vibration"]
    assert S.flatlined(df, pd.Series("off", index=idx), ["vibration"]) == []      # an off machine is flat by nature


def test_counter_reset_is_a_drop_not_a_gap():
    ok = pd.Series([100.0, 101, 102, np.nan, 103])
    bad = pd.Series([5000.0, 5001, 12, 13])
    assert not S.counter_reset(ok) and S.counter_reset(bad) and not S.counter_reset(None)


def test_confidence_drops_with_peer_baseline_thin_evidence_and_stuck_sensors():
    full = S.confidence_of(0.0, 288, 1.0, 0)
    assert full == 1.0
    assert S.confidence_of(1.0, 288, 1.0, 0) < 0.7
    assert S.confidence_of(0.0, 20, 1.0, 0) < 0.3
    assert S.confidence_of(0.0, 288, 1.0, 2) < full
    assert S.confidence_of(0.0, 288, 1.0, 9) >= 0.25 * 1.0 - 1e-9
