import numpy as np
import pandas as pd
import pytest

from app.ml import features as F

IDX = pd.date_range("2026-01-05", periods=288 * 28, freq="5min")        # 28 days, starts on a Monday


def frame(shift_last_days=0.0, slope=0.4, noise=0.2, seed=0):
    rng = np.random.default_rng(seed)
    hod = np.asarray(IDX.hour + IDX.minute / 60)
    day_shift = np.repeat(rng.normal(0, 4, 28), 288)                                     # hot days and cool days (weather)
    amb = 18 + day_shift + 8 * np.sin((hod - 9) / 24 * 2 * np.pi) + rng.normal(0, .3, len(IDX))
    daily = 3 * np.sin(hod / 24 * 2 * np.pi)                                             # load rhythm
    v = 60 + daily + slope * (amb - 18) + rng.normal(0, noise, len(IDX))
    v[-288 * 2:] += shift_last_days
    return pd.DataFrame({"motor_temp": v, "power": 10.0}, index=IDX), pd.Series(amb, index=IDX)


def test_detect_mode_thresholds_and_unknown():
    p = pd.Series([0.0, 0.2, 1.0, 20.0, np.nan])
    m = F.detect_mode(p, rated_kw=100.0)                  # off <1 %, run >=4 %
    assert list(m) == ["off", "off", "idle", "run", "unknown"]


def test_baseline_learns_ambient_slope_and_tight_sigma():
    df, amb = frame()
    mode = F.detect_mode(df["power"], 20.0)
    b = F.make_baseline(df, mode, amb)["motor_temp"]
    assert abs(b.slope - 0.4) < 0.05                      # E11: a hot afternoon explains ~0.4 degC per degC
    assert b.sigma == pytest.approx(0.02 * b.med, rel=0.01)    # raw noise (0.2) is below the 2 % floor, so the floor applies


def test_baseline_ignores_a_degraded_tail():
    clean, amb = frame()
    dirty, _ = frame(shift_last_days=25.0)
    mode = F.detect_mode(clean["power"], 20.0)
    a = F.make_baseline(clean, mode, amb)["motor_temp"]
    b = F.make_baseline(dirty, mode, amb)["motor_temp"]
    assert abs(a.med - b.med) < 0.5 and abs(a.sigma - b.sigma) < 0.3      # median/MAD: 2 bad days of 28 do not move it


def test_hot_afternoon_is_not_a_fault_but_a_real_shift_is():
    df, amb = frame(shift_last_days=0.0)
    mode = F.detect_mode(df["power"], 20.0)
    base = F.make_baseline(df, mode, amb)
    ok = F.hourly_features(df, mode, base, "pump", amb)
    assert ok["motor_temp_z6"].abs().max() < 3                             # normal swings stay small
    bad, _ = frame(shift_last_days=6.0)
    ft = F.hourly_features(bad, mode, base, "pump", amb)
    assert ft["motor_temp_z6"].iloc[-1] > 4                                 # +6 degC = 5 sigma (sigma floored at 2 % of 60)
    assert ft["agg_z6_max"].iloc[-1] > 4


def test_scoreable_needs_run_hours_not_just_rows():
    df, amb = frame()
    df.loc[df.index[-288:], "power"] = 0.0                                  # last day off
    mode = F.detect_mode(df["power"], 20.0)
    base = F.make_baseline(df, mode, amb)
    ft = F.hourly_features(df, mode, base, "pump", amb)
    s = F.scoreable(ft)
    assert s.iloc[-1] is np.False_ or not bool(s.iloc[-1])                  # an off asset is never scored "healthy"
    assert bool(s.iloc[len(s) // 2])


def test_peer_baseline_is_the_median_of_peers():
    mk = lambda v: {"vibration": F.Baseline(v, 1.0, 100)}
    p = F.peer_baseline([mk(1.0), mk(2.0), mk(10.0)])
    assert p["vibration"].med == 2.0 and p["vibration"].n == 0
