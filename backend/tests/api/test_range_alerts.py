"""out_of_range alerts end to end: worker sink -> Redis feed -> range_sweep -> alert (real MySQL + Redis db 15)."""
import time

from sqlalchemy import text

from app.alerts import engine
from app.core.db import SessionLocal
from app.core.redis_client import redis_client as r
from app.worker.mysql_sink import MySQLSink

SUPPLY, RETURN = 1, 2                      # metric ids; chiller valid range: supply 2..20, return 5..30


def msg(a, m, t, v):
    return ("0-0", {"a": a, "m": m, "t": t, "v": repr(float(v)), "b": 1, "f": ""})


async def _asset(ref):
    async with SessionLocal() as s:
        return (await s.execute(text("SELECT id FROM assets WHERE asset_ref=:r"), {"r": ref})).scalar_one()


async def _alerts(a):
    async with SessionLocal() as s:
        return (await s.execute(text("SELECT id, kind, severity, state, occurrence_count, message FROM alerts "
                                     "WHERE asset_id=:a AND fingerprint LIKE '%-range-%' ORDER BY id"), {"a": a})).all()


async def _clean(a, t0, t1):
    async with SessionLocal() as s, s.begin():
        await s.execute(text("DELETE FROM audit_log WHERE entity='alert' AND entity_id IN "
                             "(SELECT id FROM alerts WHERE asset_id=:a AND fingerprint LIKE '%-range-%')"), {"a": a})
        await s.execute(text("DELETE FROM alerts WHERE asset_id=:a AND fingerprint LIKE '%-range-%'"), {"a": a})
        await s.execute(text("DELETE FROM readings WHERE asset_id=:a AND ts >= :t0 AND ts < :t1"), {"a": a, "t0": t0, "t1": t1})
    await r.delete(engine.RANGE_KEY)


async def test_impossible_readings_raise_one_grouped_alert_then_clear():
    a = await _asset("CH-B1-01")
    now = int(time.time() * 1000)
    stamp = lambda ms: time.strftime("%Y-%m-%d %H:%M:%S", time.gmtime(ms / 1000))   # noqa: E731
    await _clean(a, stamp(now - 300_000_000), stamp(now + 3_600_000))
    sink = MySQLSink()
    try:
        # one lone impossible value: stored as 'bad', but nobody is paged for a single glitch
        await sink.write([msg(a, RETURN, now - 5_000, 99.0)])
        assert (await engine.range_sweep(now))["raised"] == 0 and await _alerts(a) == []

        # the brief's example: a negative temperature on a running chiller, repeated
        await sink.write([msg(a, SUPPLY, now - i * 1000, -4.0) for i in range(3)])
        assert (await engine.range_sweep(now))["raised"] == 1
        rows = await _alerts(a)
        assert len(rows) == 1 and rows[0].kind == "out_of_range" and rows[0].severity == "warning" and rows[0].state == "open"
        assert "supply_temp" in rows[0].message and "-4" in rows[0].message

        # sweeping again does not duplicate the alert (E10); it counts another occurrence
        await engine.range_sweep(now + 60_000)
        rows = await _alerts(a)
        assert len(rows) == 1 and rows[0].occurrence_count >= 2

        # more bad readings: the SAME alert escalates to critical
        await sink.write([msg(a, SUPPLY, now - 10_000 - i * 1000, -9.0) for i in range(4)])
        await engine.range_sweep(now + 60_000)
        rows = await _alerts(a)
        assert len(rows) == 1 and rows[0].severity == "critical"

        # backfilled (old) impossible data never alerts (E8): it is stored but never reaches the feed
        before = await r.zcard(engine.RANGE_KEY)
        await sink.write([msg(a, SUPPLY, now - 2 * 86_400_000 - i * 1000, -4.0) for i in range(5)])
        assert await r.zcard(engine.RANGE_KEY) == before

        # 31 quiet minutes later the sensor is considered fine again and the alert resolves
        res = await engine.range_sweep(now + 31 * 60_000)
        rows = await _alerts(a)
        assert res["resolved"] == 1 and rows[0].state == "resolved"
    finally:
        await _clean(a, stamp(now - 300_000_000), stamp(now + 3_600_000))