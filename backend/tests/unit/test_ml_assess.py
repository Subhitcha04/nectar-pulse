import numpy as np
import pandas as pd

from app.ml import assess as A
from app.ml import features as F

IDX = pd.date_range("2026-01-05", periods=288 * 12, freq="5min")


class Stub:                                    # a model that always says "healthy": isolates the rule layer and the plumbing
    def p_fail(self, X):
        return np.zeros(len(X))

    def rul_hours(self, X):
        return np.full(len(X), 120.0)


def window(pressure_shift=0.0, stuck=False, power=10.0, seed=0):
    rng = np.random.default_rng(seed)
    d = pd.DataFrame({"power": power + rng.normal(0, .1, len(IDX)),
                      "pressure": 500 + rng.normal(0, 5, len(IDX)),
                      "vibration": 1.0 + rng.normal(0, .05, len(IDX))}, index=IDX)
    d.loc[d.index[-288 * 2:], "pressure"] += pressure_shift          # the last 2 days drift
    if stuck:
        d.loc[d.index[-24:], "vibration"] = 1.0
    return d


def run(df, **kw):
    mode = F.detect_mode(df["power"], 30.0)
    base = F.make_baseline(df.iloc[:-288 * 2], F.detect_mode(df["power"].iloc[:-288 * 2], 30.0))
    ab = {m: (b, "own") for m, b in base.items()}
    return A.assess("PU-B1-01", "pump", 30.0, df, None, ab, Stub(), explain=False, **kw)[0]


def test_healthy_pump_scores_good():
    r = run(window())
    assert r.state == "scored" and r.band == "good" and r.score > 95 and r.rul_hours is None


def test_unseen_failure_mode_is_caught_by_the_rule_layer_not_the_model():
    r = run(window(pressure_shift=80.0))                    # pressure +16 sigma for 2 days; the stub model says p=0
    assert r.state == "scored" and r.top_factors["p_model"] == 0.0 and r.top_factors["p_rule"] > 0.5
    assert r.band in ("watch", "critical") and r.top_factors["factors"][0]["method"] == "rule"
    assert r.rul_hours == 120.0                             # shown only because p_eff is high


def test_asset_that_is_not_running_is_not_exercised_never_healthy():
    r = run(window(power=0.0))
    assert r.state == "not_exercised" and r.score is None and r.band == "unknown"


def test_stuck_sensor_is_excluded_and_lowers_confidence():
    ok, bad = run(window()), run(window(stuck=True))
    assert any("stuck" in n for n in bad.top_factors["notes"]) and bad.confidence < ok.confidence


def test_missing_power_signal_is_a_sensor_fault():
    df = window()
    df.loc[df.index[-60:], "power"] = np.nan
    r = run(df)
    assert r.state == "sensor_fault" and r.score is None


def test_runtime_counter_reset_is_noted_not_punished():
    rt = pd.Series(np.arange(len(IDX), dtype=float) / 12, index=IDX)
    rt.iloc[-100:] -= 5000
    r = run(window(), runtime=rt)
    assert any("counter" in n for n in r.top_factors["notes"]) and r.band == "good"


def test_history_mode_scores_every_nth_hour():
    df = window()
    base = F.make_baseline(df, F.detect_mode(df["power"], 30.0))
    res = A.assess("PU-B1-01", "pump", 30.0, df, None, {m: (b, "own") for m, b in base.items()}, Stub(),
                   since=df.index[-1] - pd.Timedelta(days=3), step_h=6)
    assert 10 <= len(res) <= 13 and all(r.ts.hour % 6 == 0 for r in res)
