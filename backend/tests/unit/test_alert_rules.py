from datetime import datetime, timedelta

from app.alerts import rules as R

T0 = datetime(2026, 12, 1, 10, 0)


def walk(points):
    """points = [(minutes, score, state)] -> list of actions"""
    t, out = R.Track(), []
    for m, s, st in points:
        step = R.health_step(t, T0 + timedelta(minutes=m), s, st)
        t = step.track
        out.append((step.action, step.severity))
    return out


def test_bad_score_must_persist_before_raising():
    a = walk([(0, 60, "scored"), (15, 58, "scored"), (30, 57, "scored")])
    assert [x[0] for x in a] == ["none", "none", "raise"] and a[2][1] == "warning"          # warning needs 30 min


def test_critical_needs_only_15_minutes_and_a_blip_resets_the_clock():
    assert [x[0] for x in walk([(0, 20, "scored"), (15, 20, "scored")])] == ["none", "raise"]
    blip = walk([(0, 20, "scored"), (10, 90, "scored"), (20, 20, "scored"), (30, 20, "scored")])
    assert [x[0] for x in blip] == ["none", "none", "none", "none"]                          # the good blip restarted the clock


def test_resolve_needs_30_minutes_of_good_and_hysteresis_prevents_flapping():
    a = walk([(0, 20, "scored"), (15, 20, "scored"), (30, 80, "scored"), (45, 80, "scored"), (60, 80, "scored")])
    assert [x[0] for x in a] == ["none", "raise", "none", "none", "resolve"]
    b = walk([(0, 20, "scored"), (15, 20, "scored"), (30, 72, "scored"), (45, 72, "scored"), (90, 72, "scored")])
    assert "resolve" not in [x[0] for x in b]                                                # 72 is inside the 70-75 band


def test_an_unscorable_snapshot_neither_raises_nor_resolves():
    a = walk([(0, 20, "scored"), (15, 20, "scored"), (30, None, "not_exercised"), (200, None, "sensor_fault")])
    assert [x[0] for x in a] == ["none", "raise", "none", "none"]


def test_stale_gateway_and_fuel_thresholds():
    assert [R.stale_severity(x) for x in (5, 16, 61)] == [None, "warning", "critical"]
    assert R.is_gateway_outage(5, 8) and not R.is_gateway_outage(2, 2) and not R.is_gateway_outage(3, 10)
    assert [R.fuel_severity(x) for x in (50, 19, 9)] == [None, "warning", "critical"]