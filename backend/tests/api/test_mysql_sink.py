"""MySQLSink against the real nectar_test DB + Redis db 15. Each test uses its own random 5-minute bucket
a few days back, and fresh() clears leftovers from earlier runs in that bucket."""
import random
import time

import pytest
from sqlalchemy import text

from app.core.db import SessionLocal
from app.core.redis_client import BACKFILL_SET, DIRTY_SET, redis_client as r
from app.worker.messages import PermanentError
from app.worker.mysql_sink import LASTSEEN_ASSET, LASTSEEN_SERIES, ROLLUP_DIRTY, ROLLUP_INFLIGHT, MySQLSink, ts_str

SUPPLY, POWER = 1, 9          # metric ids (fixed in the seed)
BUCKET = 300_000


async def asset_id(ref):
    async with SessionLocal() as s:
        return (await s.execute(text("SELECT id FROM assets WHERE asset_ref=:r"), {"r": ref})).scalar_one()


def bucket_ms():
    """random 5-min-aligned instant 2-6 days ago (inside the existing partitions)"""
    now = int(time.time() * 1000)
    return (now - random.randrange(2, 6) * 86_400_000 - random.randrange(0, 80_000) * 1000) // BUCKET * BUCKET


def msg(a, m, t, v, f="", b=1):
    return ("0-0", {"a": a, "m": m, "t": t, "v": repr(float(v)), "b": b, "f": f})


async def rows(a, m, t0, t1):
    async with SessionLocal() as s:
        q = text("SELECT ts, `value`, quality FROM readings WHERE asset_id=:a AND metric_id=:m AND ts>=:t0 AND ts<:t1 ORDER BY ts")
        return (await s.execute(q, {"a": a, "m": m, "t0": ts_str(t0), "t1": ts_str(t1)})).all()


async def rollup(a, m, b):
    async with SessionLocal() as s:
        q = text("SELECT n, v_sum, v_min, v_max FROM readings_5m WHERE asset_id=:a AND metric_id=:m AND bucket=:b")
        return (await s.execute(q, {"a": a, "m": m, "b": ts_str(b)})).one_or_none()


async def fresh(ref, metric):
    """asset id + a random bucket, with anything earlier runs left there removed (the test DB persists between runs)"""
    a, b = await asset_id(ref), bucket_ms()
    prm = {"a": a, "m": metric, "lo": ts_str(b - BUCKET), "hi": ts_str(b + 3 * BUCKET)}
    async with SessionLocal() as s, s.begin():
        await s.execute(text("DELETE FROM readings WHERE asset_id=:a AND metric_id=:m AND ts>=:lo AND ts<:hi"), prm)
        await s.execute(text("DELETE FROM readings_5m WHERE asset_id=:a AND metric_id=:m AND bucket>=:lo AND bucket<:hi"), prm)
    return a, b


async def test_insert_is_idempotent_on_redelivery():
    a, b = await fresh("CH-B1-01", SUPPLY)
    batch = [msg(a, SUPPLY, b + i * 1000, 7.0 + i) for i in range(3)]
    sink = MySQLSink()
    await sink.write(batch)
    await sink.write(batch)                                   # at-least-once: the same batch arrives again
    got = await rows(a, SUPPLY, b, b + BUCKET)
    assert [round(g.value, 3) for g in got] == [7.0, 8.0, 9.0]


async def test_in_batch_duplicate_first_wins_and_late_duplicate_cannot_overwrite():
    a, b = await fresh("CH-B1-01", SUPPLY)
    sink = MySQLSink()
    await sink.write([msg(a, SUPPLY, b, 7.0), msg(a, SUPPLY, b, 99.0)])
    await sink.write([msg(a, SUPPLY, b, 55.0)])
    assert [g.value for g in await rows(a, SUPPLY, b, b + 1000)] == [7.0]


async def test_E3_E5_quality_gate():
    a, b = await fresh("CH-B1-01", SUPPLY)
    sink = MySQLSink()
    await sink.write([msg(a, SUPPLY, b, 7.0), msg(a, SUPPLY, b + 1000, -4.0),          # negative temp: impossible
                      msg(a, SUPPLY, b + 2000, 7.2, f="U"), msg(a, SUPPLY, b + 3000, 250.0)])
    assert [g.quality for g in await rows(a, SUPPLY, b, b + BUCKET)] == ["ok", "bad", "suspect", "bad"]


async def test_rollup_is_rebuilt_not_incremented():
    a, b = await fresh("CH-B1-02", POWER)
    sink = MySQLSink()
    first = [msg(a, POWER, b + i * 60_000, v) for i, v in enumerate([1, 2, 3, 10])]
    await sink.write(first)
    await sink.flush_rollups()
    n, s_, lo, hi = await rollup(a, POWER, b)
    assert (n, s_, lo, hi) == (4, 16.0, 1.0, 10.0)
    await sink.write(first)                                   # redelivery: must stay 4
    await sink.flush_rollups()
    assert (await rollup(a, POWER, b))[0] == 4
    await sink.write([msg(a, POWER, b + 30_000, 20.0)])       # late, out-of-order row inside the same bucket
    await sink.flush_rollups()
    n, s_, lo, hi = await rollup(a, POWER, b)
    assert (n, s_, lo, hi) == (5, 36.0, 1.0, 20.0)


async def test_rollup_spans_buckets_separately():
    a, b = await fresh("CH-B1-02", POWER)
    sink = MySQLSink()
    await sink.write([msg(a, POWER, b + 1000, 5.0), msg(a, POWER, b + BUCKET + 1000, 8.0)])
    await sink.flush_rollups()
    assert (await rollup(a, POWER, b))[:2] == (1, 5.0)
    assert (await rollup(a, POWER, b + BUCKET))[:2] == (1, 8.0)


async def test_E8_fresh_vs_backfill_marks_and_lastseen_never_moves_back():
    a_fresh, a_old = await asset_id("CH-B2-01"), await asset_id("CH-B2-02")
    await r.delete(DIRTY_SET, BACKFILL_SET, LASTSEEN_ASSET, LASTSEEN_SERIES)
    now = int(time.time() * 1000)
    old_t = bucket_ms()
    await MySQLSink().write([msg(a_fresh, SUPPLY, now - 30_000, 7.0), msg(a_old, SUPPLY, old_t, 7.0)])
    assert await r.smembers(DIRTY_SET) == {str(a_fresh)}
    assert await r.smembers(BACKFILL_SET) == {str(a_old)}
    newer = int(await r.zscore(LASTSEEN_ASSET, str(a_fresh)))
    await MySQLSink().write([msg(a_fresh, SUPPLY, now - 3_600_000, 7.0)])         # an hour-old row arrives late
    assert int(await r.zscore(LASTSEEN_ASSET, str(a_fresh))) == newer              # last-seen did not regress
    assert await r.zscore(LASTSEEN_SERIES, f"{a_fresh}:{SUPPLY}") is not None


async def test_malformed_message_is_permanent():
    with pytest.raises(PermanentError):
        await MySQLSink().write([("0-0", {"a": "1"})])


async def test_rollup_requests_are_coalesced_not_repeated():
    a, b = await fresh("CH-B3-01", POWER)
    sink = MySQLSink()
    member = f"{a}:{POWER}:{b}"
    for i in range(3):                                        # three separate batches touch the same bucket
        await sink.write([msg(a, POWER, b + i * 1000, 1.0 + i)])
    assert await r.sismember(ROLLUP_DIRTY, member)
    assert await r.scard(ROLLUP_DIRTY) >= 1
    await sink.flush_rollups()
    assert not await r.sismember(ROLLUP_DIRTY, member)        # drained: the bucket was rebuilt once
    assert (await rollup(a, POWER, b))[:2] == (3, 6.0)


async def test_inflight_buckets_are_requeued_after_a_crash():
    a, b = await fresh("CH-B3-01", POWER)
    sink = MySQLSink()
    await sink.write([msg(a, POWER, b + 1000, 2.0)])
    member = f"{a}:{POWER}:{b}"
    await r.smove(ROLLUP_DIRTY, ROLLUP_INFLIGHT, member)          # a worker took it, then was killed before rebuilding
    assert not await r.sismember(ROLLUP_DIRTY, member)
    assert await sink.recover_inflight() >= 1
    await sink.flush_rollups()
    assert (await rollup(a, POWER, b))[:2] == (1, 2.0)
    assert not await r.sismember(ROLLUP_INFLIGHT, member)