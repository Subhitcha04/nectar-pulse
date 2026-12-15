"""Redis Streams consumer-group loop: at-least-once delivery with retries and a dead-letter stream.

Message life cycle
  XADD (API) -> XREADGROUP (this consumer) -> sink.write() -> XACK + XDEL
  * sink fails           -> message stays PENDING; after min_idle_ms any consumer reclaims it (XAUTOCLAIM)
  * delivered max_attempts times, or PermanentError -> copied to the DLQ stream, then acked+deleted
  * consumer crashes     -> its pending messages are reclaimed by the others after min_idle_ms
PITFALL: XACK alone leaves the entry in the stream forever (memory leak, and XLEN would stop meaning
"backlog" for the API's backpressure check). So every ack is paired with an XDEL, in one MULTI."""
import asyncio
import logging
import time

from redis.asyncio import Redis
from redis.exceptions import RedisError, ResponseError

from app.worker.messages import PermanentError
from app.worker.sinks import Sink

log = logging.getLogger("worker")


class StreamConsumer:
    def __init__(self, redis: Redis, stream: str, group: str, name: str, sink: Sink, dlq_stream: str, *,
                 batch: int = 1000, block_ms: int = 2000, min_idle_ms: int = 5000, max_attempts: int = 5):
        self.r, self.stream, self.group, self.name = redis, stream, group, name
        self.sink, self.dlq = sink, dlq_stream
        self.batch, self.block_ms, self.min_idle_ms, self.max_attempts = batch, block_ms, min_idle_ms, max_attempts
        self.stats = {"ok": 0, "dlq": 0, "failed_attempts": 0, "reclaimed": 0}

    async def ensure_group(self) -> None:
        # id="0": a group created AFTER messages were published still sees the whole backlog
        try:
            await self.r.xgroup_create(self.stream, self.group, id="0", mkstream=True)
        except ResponseError as e:
            if "BUSYGROUP" not in str(e):
                raise

    async def _ack(self, ids: list[str]) -> None:
        if ids:
            pipe = self.r.pipeline(transaction=True)
            pipe.xack(self.stream, self.group, *ids)
            pipe.xdel(self.stream, *ids)
            await pipe.execute()

    async def _to_dlq(self, msg_id: str, fields: dict, reason: str, attempts: int) -> None:
        await self.r.xadd(self.dlq, {**fields, "reason": reason[:300], "attempts": attempts, "orig_id": msg_id,
                                     "failed_at": int(time.time() * 1000)})
        await self._ack([msg_id])
        self.stats["dlq"] += 1
        log.warning("dead-lettered %s after %d attempt(s): %s", msg_id, attempts, reason[:200])

    async def _deliveries(self, msg_id: str) -> int:
        rows = await self.r.xpending_range(self.stream, self.group, min=msg_id, max=msg_id, count=1)
        return int(rows[0]["times_delivered"]) if rows else 1

    async def _process(self, msgs: list[tuple[str, dict]]) -> None:
        try:
            await self.sink.write(msgs)
            await self._ack([m[0] for m in msgs])
            self.stats["ok"] += len(msgs)
            return
        except Exception as e:
            if len(msgs) == 1:
                err = e
            else:
                log.warning("batch of %d failed (%s: %s); retrying message by message", len(msgs), type(e).__name__, e)
                err = None
        if err is None:
            # one bad message must not block its 999 neighbours: isolate it
            for m in msgs:
                await self._process([m])
            return
        msg_id, fields = msgs[0]
        if isinstance(err, PermanentError):
            await self._to_dlq(msg_id, fields, str(err), await self._deliveries(msg_id))
            return
        attempts = await self._deliveries(msg_id)
        self.stats["failed_attempts"] += 1
        if attempts >= self.max_attempts:
            await self._to_dlq(msg_id, fields, f"{type(err).__name__}: {err}", attempts)
        else:
            log.warning("message %s failed (attempt %d/%d): %s: %s", msg_id, attempts, self.max_attempts,
                        type(err).__name__, err)       # stays pending; reclaimed after min_idle_ms

    async def run_once(self) -> int:
        """One reclaim pass + one read. Returns how many messages were handled (0 = idle)."""
        handled = 0
        claimed = await self.r.xautoclaim(self.stream, self.group, self.name,
                                          min_idle_time=self.min_idle_ms, start_id="0-0", count=self.batch)
        retry = [(i, f) for i, f in claimed[1] if f]            # f is None for entries deleted while pending
        if retry:
            self.stats["reclaimed"] += len(retry)
            await self._process(retry)
            handled += len(retry)
        res = await self.r.xreadgroup(self.group, self.name, {self.stream: ">"}, count=self.batch,
                                      block=None if handled else self.block_ms)
        if res:
            msgs = res[0][1]
            await self._process(msgs)
            handled += len(msgs)
        return handled

    async def run(self, stop: asyncio.Event) -> None:
        backoff = 1.0
        last_log, last_ok = time.monotonic(), 0
        while not stop.is_set():
            try:
                await self.ensure_group()
                n = await self.run_once()
                backoff = 1.0
            except (RedisError, OSError) as e:                  # redis restarting / network blip
                log.error("redis error: %s; retrying in %.0fs", e, backoff)
                await asyncio.sleep(backoff)
                backoff = min(backoff * 2, 10.0)
                continue
            now = time.monotonic()
            if now - last_log >= 5 and (n or self.stats["ok"] != last_ok):
                rate = (self.stats["ok"] - last_ok) / (now - last_log)
                try:
                    backlog = await self.r.xlen(self.stream)
                except RedisError:
                    backlog = -1
                log.info("ok=%d (%.0f/s) backlog=%d dlq=%d failed_attempts=%d reclaimed=%d",
                         self.stats["ok"], rate, backlog, self.stats["dlq"],
                         self.stats["failed_attempts"], self.stats["reclaimed"])
                last_log, last_ok = now, self.stats["ok"]
        log.info("stopped cleanly: %s", self.stats)
