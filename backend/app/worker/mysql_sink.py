"""The real sink: stream messages -> MySQL, then mark assets for scoring.

Per batch (about 1000 messages):
  1. parse + quality-gate each reading (E3: outside the asset type's physical range => quality='bad')
  2. ONE multi-row INSERT ... ON DUPLICATE KEY UPDATE <no-op>   (idempotent: redelivery/duplicates change nothing)
  3. Redis bookkeeping: scoring:dirty / scoring:backfill (E8), last-seen timestamps (E1/E2), and the touched
     5-minute buckets go into the `rollup:dirty` set
  4. A background loop (rollup_loop) rebuilds each dirty bucket FROM THE RAW ROWS, once per second no matter how
     many batches touched it (never increment: a redelivered or late row must not be counted twice)
Any exception => nothing is acked => the consumer retries the batch; steps 2-3 are all safe to repeat.

PITFALLS
  * Rows are sorted by primary key before inserting: two workers inserting the same keys in different orders
    can deadlock on InnoDB gap locks. A deadlock (1213) / lock timeout (1205) is retried here 3x.
  * Why debounce: with live data every bucket is touched ~5 times (once per minute) and a CSV drain touches
    ~350 buckets per batch; rebuilding per batch made the drain CPU-bound on the rollup join (~2k rows/s).
  * The loop MOVES buckets rollup:dirty -> rollup:inflight before rebuilding and deletes them from inflight only
    after the rebuild succeeded. A write that lands mid-rebuild re-adds the bucket to dirty, so it is rebuilt
    again (deleting from dirty after the rebuild would lose it). A worker that dies mid-rebuild leaves its buckets
    in inflight; recover_inflight() puts them back on the next worker start. (First version deleted from dirty
    up front: a SIGKILL test left 4 stale buckets.) A duplicate rebuild is harmless: it is rebuilt from raw rows.
  * ts is formatted as a UTC string in Python: DATETIME has no zone, and this avoids float rounding in
    FROM_UNIXTIME()."""
import asyncio
import logging
import time
from collections import defaultdict
from datetime import datetime, timedelta

from sqlalchemy.exc import OperationalError

from app.core.db import SessionLocal
from app.core.redis_client import BACKFILL_SET, DIRTY_SET, redis_client
from app.ingest.refdata import get_refdata
from app.worker.messages import Reading, parse_message

log = logging.getLogger("worker.mysql")

LASTSEEN_ASSET = "lastseen:asset"      # ZSET asset_id -> newest reading ts (epoch ms)
LASTSEEN_SERIES = "lastseen:series"    # ZSET "asset_id:metric_id" -> newest reading ts
RANGE_BAD = "range:bad"          # ZSET of fresh impossible readings, read by the alert engine (out_of_range)
ROLLUP_DIRTY = "rollup:dirty"          # SET of "asset_id:metric_id:bucket_start_ms" waiting for a rebuild
ROLLUP_INFLIGHT = "rollup:inflight"    # buckets a worker has taken but not finished (re-queued on worker start)
ROLLUP_EVERY_S = 1.0
FRESH_MS = 15 * 60 * 1000              # older than this = backfill data: score it, never alert on it (E8)
BUCKET_MS = 5 * 60 * 1000
_EPOCH = datetime(1970, 1, 1)


def ts_str(ms: int) -> str:
    return (_EPOCH + timedelta(milliseconds=ms)).strftime("%Y-%m-%d %H:%M:%S.%f")[:-3]


def quality_of(r: Reading, ref) -> str:
    rng = ref.ranges.get((ref.type_by_id.get(r.asset_id), r.metric_id))
    if rng is not None and (r.value < rng[0] or r.value > rng[1]):
        return "bad"                       # physically impossible: stored, but never scored (E3)
    if "U" in r.flags:
        return "suspect"                   # unit was declared differently from the registered one (E5)
    return "ok"


def insert_sql(n: int) -> str:
    return ("INSERT INTO readings (asset_id, metric_id, ts, `value`, quality, ingest_id) VALUES "
            + ",".join(["(%s,%s,%s,%s,%s,%s)"] * n)
            + " ON DUPLICATE KEY UPDATE asset_id = asset_id")


def rollup_sql(n: int) -> str:
    # t = the touched (asset, metric, bucket) triples; join back to the raw rows of exactly those buckets.
    # REPLACE (delete + insert of the same key) instead of ON DUPLICATE KEY UPDATE VALUES(col): that form is
    # deprecated and makes the driver log a warning per batch. No FKs point at readings_5m, so REPLACE is safe.
    return ("REPLACE INTO readings_5m (asset_id, metric_id, bucket, n, v_sum, v_min, v_max) "
            "SELECT t.asset_id, t.metric_id, t.bucket, COUNT(*), SUM(r.`value`), MIN(r.`value`), MAX(r.`value`) "
            "FROM (VALUES " + ",".join(["ROW(%s, %s, CAST(%s AS DATETIME))"] * n) + ") AS t(asset_id, metric_id, bucket) "
            "JOIN readings r ON r.asset_id = t.asset_id AND r.metric_id = t.metric_id AND r.quality = 'ok' "
            "AND r.ts >= t.bucket AND r.ts < t.bucket + INTERVAL 5 MINUTE AND r.ts >= %s AND r.ts < %s "
            "GROUP BY t.asset_id, t.metric_id, t.bucket")


class MySQLSink:
    def __init__(self, session_factory=SessionLocal, redis=redis_client, clock=time.time):
        self.sf, self.redis, self.clock = session_factory, redis, clock
        self._t: dict[str, float] = defaultdict(float)
        self._batches = 0

    async def write(self, msgs: list[tuple[str, dict]]) -> None:
        readings = [parse_message(f) for _id, f in msgs]          # PermanentError => consumer dead-letters it
        async with self.sf() as s:
            ref = await get_refdata(s)

        rows: dict[tuple[int, int, int], tuple] = {}
        for r in readings:                                        # in-batch duplicates: first one wins
            rows.setdefault((r.asset_id, r.metric_id, r.ts_ms),
                            (r.asset_id, r.metric_id, ts_str(r.ts_ms), r.value, quality_of(r, ref), r.ingest_id))
        ordered = [rows[k] for k in sorted(rows)]
        buckets = sorted({(a, m, ts // BUCKET_MS * BUCKET_MS) for a, m, ts in rows})

        t0 = time.perf_counter()
        await self._retry(self._insert, ordered)
        t1 = time.perf_counter()
        bad = [(a, m, ts, row[3]) for (a, m, ts), row in rows.items() if row[4] == "bad"]
        await self._mark(readings, buckets, bad)
        t2 = time.perf_counter()
        self._t["insert"] += t1 - t0
        self._t["mark"] += t2 - t1
        self._batches += 1
        if self._batches % 50 == 0:
            log.info("avg per batch over last 50: insert=%.0fms redis-mark=%.0fms",
                     self._t["insert"] * 20, self._t["mark"] * 20)
            self._t.clear()

    async def _insert(self, ordered) -> None:
        async with self.sf() as s, s.begin():
            conn = await s.connection()
            params = tuple(x for row in ordered for x in row)
            await conn.exec_driver_sql(insert_sql(len(ordered)), params)

    async def _rollup(self, buckets) -> None:
        # One statement per UTC day, with constant ts bounds: MySQL can then prune to that day's single partition
        # instead of probing all of them for every bucket.
        by_day = defaultdict(list)
        for a, m, b in buckets:
            by_day[b // 86_400_000].append((a, m, b))
        async with self.sf() as s, s.begin():
            conn = await s.connection()
            for _day, bs in sorted(by_day.items()):
                lo, hi = min(b for _, _, b in bs), max(b for _, _, b in bs) + BUCKET_MS
                params = tuple(x for a, m, b in bs for x in (a, m, ts_str(b))) + (ts_str(lo), ts_str(hi))
                await conn.exec_driver_sql(rollup_sql(len(bs)), params)

    async def _retry(self, fn, arg, tries: int = 3) -> None:
        for i in range(tries):
            try:
                return await fn(arg)
            except OperationalError as e:
                code = getattr(e.orig, "args", [None])[0]
                if code in (1213, 1205) and i < tries - 1:        # deadlock / lock wait timeout
                    log.warning("mysql lock error %s, retry %d", code, i + 1)
                    await asyncio.sleep(0.05 * (i + 1))
                    continue
                raise

    async def flush_rollups(self, chunk: int = 500) -> int:
        """Rebuild every bucket currently in rollup:dirty. Returns how many were rebuilt."""
        done = 0
        while True:
            members = await self.redis.srandmember(ROLLUP_DIRTY, chunk)
            if not members:
                return done
            pipe = self.redis.pipeline(transaction=False)
            for m in members:
                pipe.smove(ROLLUP_DIRTY, ROLLUP_INFLIGHT, m)      # take it, but keep a record until it is rebuilt
            await pipe.execute()
            try:
                buckets = sorted(tuple(int(x) for x in m.split(":")) for m in members)
                await self._retry(self._rollup, buckets)
            except Exception:
                await self.redis.sadd(ROLLUP_DIRTY, *members)     # not rebuilt: put them back
                await self.redis.srem(ROLLUP_INFLIGHT, *members)
                raise
            await self.redis.srem(ROLLUP_INFLIGHT, *members)      # rebuilt: only now forget it
            done += len(members)

    async def recover_inflight(self) -> int:
        """Re-queue buckets that a dead worker had taken. Safe if another worker is alive: it just rebuilds twice."""
        members = await self.redis.smembers(ROLLUP_INFLIGHT)
        if members:
            await self.redis.sadd(ROLLUP_DIRTY, *members)
            await self.redis.srem(ROLLUP_INFLIGHT, *members)
        return len(members)

    async def rollup_loop(self, stop: asyncio.Event) -> None:
        try:
            n = await self.recover_inflight()
            if n:
                log.warning("re-queued %d rollup buckets left by a dead worker", n)
        except Exception as e:
            log.warning("recover_inflight failed: %s: %s", type(e).__name__, e)
        while not stop.is_set():
            t0 = time.perf_counter()
            try:
                n = await self.flush_rollups()
                if n >= 200:
                    log.info("rollup rebuilt %d buckets in %.2fs", n, time.perf_counter() - t0)
            except Exception as e:                                 # keep looping: Redis/MySQL may be restarting
                log.warning("rollup flush failed: %s: %s", type(e).__name__, e)
            try:
                await asyncio.wait_for(stop.wait(), timeout=ROLLUP_EVERY_S)
            except asyncio.TimeoutError:
                pass
        try:
            await self.flush_rollups()                             # last pass on shutdown
        except Exception:
            pass

    async def _mark(self, readings: list[Reading], buckets: list[tuple[int, int, int]], bad=()) -> None:
        now_ms = int(self.clock() * 1000)
        fresh, old = set(), set()
        last_asset: dict[int, int] = {}
        last_series: dict[str, int] = {}
        for r in readings:
            (fresh if r.ts_ms >= now_ms - FRESH_MS else old).add(r.asset_id)
            last_asset[r.asset_id] = max(last_asset.get(r.asset_id, 0), r.ts_ms)
            k = f"{r.asset_id}:{r.metric_id}"
            last_series[k] = max(last_series.get(k, 0), r.ts_ms)
        old -= fresh                                              # an asset with any fresh data is a live asset
        pipe = self.redis.pipeline(transaction=False)
        if fresh:
            pipe.sadd(DIRTY_SET, *fresh)
        if old:
            pipe.sadd(BACKFILL_SET, *old)
        if buckets:
            pipe.sadd(ROLLUP_DIRTY, *[f"{a}:{m}:{b}" for a, m, b in buckets])
        for a, m, ts, v in bad:
            if ts >= now_ms - FRESH_MS:                               # old (backfilled) impossible values never alert (E8)
                pipe.zadd(RANGE_BAD, {f"{a}:{m}:{ts}:{v}": ts})
        pipe.zremrangebyscore(RANGE_BAD, 0, now_ms - 3_600_000)
        pipe.zadd(LASTSEEN_ASSET, last_asset, gt=True)            # GT: a late old row never moves last-seen backwards
        pipe.zadd(LASTSEEN_SERIES, last_series, gt=True)
        await pipe.execute()
