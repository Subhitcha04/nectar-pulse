"""Shared by the JSON and CSV endpoints: batch bookkeeping + pushing accepted rows onto the Redis stream.

Delivery contract with the worker (S4): at-least-once. The API acks the caller only after every accepted row
is in the stream; the worker XACKs only after the DB commit; the DB insert is idempotent (PK = asset, metric, ts)."""
import asyncio
import json
from collections import Counter

from redis.exceptions import RedisError
from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.errors import AppError
from app.core.redis_client import STREAM_RAW, redis_client

MAX_STREAM_BACKLOG = 500_000   # E8: beyond this we push back (503) instead of letting Redis eat all RAM
CHUNK = 2000
MAX_DLQ_PER_BATCH = 200        # counts are exact, but we only keep the first N bad rows (a 1M-row bad file must not flood the DB)
MAX_ERRORS_IN_RESPONSE = 50


async def open_batch(session: AsyncSession, source: str, user_id: int) -> int:
    res = await session.execute(
        text("INSERT INTO ingest_batches (source, created_by) VALUES (:s, :u)"), {"s": source, "u": user_id}
    )
    return int(res.lastrowid)


async def close_batch(
    session: AsyncSession, batch_id: int, accepted: int, rejected: int,
    reasons: Counter, errors: list[dict], dlq: list[tuple[str, dict, str]],
) -> None:
    report = {"reasons": dict(reasons), "samples": errors[:20]}
    await session.execute(
        text("UPDATE ingest_batches SET accepted=:a, rejected=:r, error_report=:e WHERE id=:id"),
        {"a": accepted, "r": rejected, "e": json.dumps(report), "id": batch_id},
    )
    if dlq:
        await session.execute(
            text("INSERT INTO dead_letters (stream_id, payload, reason) VALUES (:s, :p, :r)"),
            [{"s": k[:40], "p": json.dumps(p, default=str), "r": why[:255]} for k, p, why in dlq],
        )


async def enqueue(rows: list[tuple], batch_id: int, max_wait_s: float = 0.0) -> None:
    """XADD accepted rows in pipelined chunks. Backpressure is checked before every chunk."""
    r = redis_client
    try:
        for i in range(0, len(rows), CHUNK):
            waited = 0.0
            while await r.xlen(STREAM_RAW) > MAX_STREAM_BACKLOG:
                if waited >= max_wait_s:
                    raise AppError(503, "QUEUE_FULL", "Ingest queue is full, retry shortly",
                                   {"enqueued_before_stop": i})
                await asyncio.sleep(0.5)
                waited += 0.5
            pipe = r.pipeline(transaction=False)
            for a, m, t, v, f in rows[i:i + CHUNK]:
                pipe.xadd(STREAM_RAW, {"a": a, "m": m, "t": t, "v": repr(v), "b": batch_id, "f": f})
            await pipe.execute()
    except RedisError:
        raise AppError(503, "QUEUE_UNAVAILABLE", "Ingest queue is unavailable, retry shortly")
