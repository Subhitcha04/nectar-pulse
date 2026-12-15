"""Needs only Redis (db 15 via conftest). Every test uses its own stream names."""
import uuid

import pytest

from app.core.redis_client import redis_client as r
from app.worker.consumer import StreamConsumer
from app.worker.messages import PermanentError, parse_message


class FakeSink:
    def __init__(self, fail_on=None, permanent_on=None):
        self.seen, self.calls, self.fail_on, self.permanent_on = [], 0, fail_on, permanent_on

    async def write(self, msgs):
        self.calls += 1
        for _id, f in msgs:
            if self.permanent_on and f.get("poison") == self.permanent_on:
                raise PermanentError("bad format")
            if self.fail_on and f.get("poison") == self.fail_on:
                raise RuntimeError("db exploded")
        self.seen.extend(f["a"] for _id, f in msgs)


@pytest.fixture
async def names():
    s = f"t.raw.{uuid.uuid4().hex[:8]}"
    d = f"t.dlq.{uuid.uuid4().hex[:8]}"
    yield s, d
    await r.delete(s, d)


def good(i, **extra):
    return {"a": i, "m": 1, "t": 1_800_000_000_000 + i, "v": "7.5", "b": 1, "f": "", **extra}


async def fill(stream, n, **extra):
    for i in range(n):
        await r.xadd(stream, good(i, **extra))


def consumer(names, sink, **kw):
    s, d = names
    kw.setdefault("block_ms", 50)
    kw.setdefault("min_idle_ms", 0)
    return StreamConsumer(r, s, "ingest", kw.pop("name", "c1"), sink, d, **kw)


async def drain(c, rounds=20):
    for _ in range(rounds):
        if await c.run_once() == 0:
            return


async def test_drains_backlog_published_before_the_group_existed(names):
    s, _ = names
    await fill(s, 2500)                                   # published first, group created after
    sink = FakeSink()
    c = consumer(names, sink, batch=1000)
    await c.ensure_group()
    await drain(c)
    assert len(sink.seen) == 2500
    assert await r.xlen(s) == 0                           # acked AND deleted: XLEN == real backlog
    assert (await r.xpending(s, "ingest"))["pending"] == 0


async def test_poison_message_goes_to_dlq_without_blocking_neighbours(names):
    s, d = names
    await fill(s, 5)
    await r.xadd(s, good(99, poison="x"))
    await fill(s, 5)
    sink = FakeSink(fail_on="x")
    c = consumer(names, sink, max_attempts=3)
    await c.ensure_group()
    await drain(c)
    assert len(sink.seen) == 10                           # all 10 good messages were stored
    dl = await r.xrange(d)
    assert len(dl) == 1 and dl[0][1]["attempts"] == "3" and "db exploded" in dl[0][1]["reason"]
    assert await r.xlen(s) == 0 and (await r.xpending(s, "ingest"))["pending"] == 0


async def test_permanent_error_is_dead_lettered_on_first_delivery(names):
    s, d = names
    await r.xadd(s, good(1, poison="p"))
    c = consumer(names, FakeSink(permanent_on="p"), max_attempts=5)
    await c.ensure_group()
    await drain(c)
    dl = await r.xrange(d)
    assert len(dl) == 1 and dl[0][1]["attempts"] == "1" and dl[0][1]["reason"].startswith("bad format")


async def test_crashed_consumer_messages_are_reclaimed(names):
    s, _ = names
    await fill(s, 30)
    dead = consumer(names, FakeSink(), name="dead")
    await dead.ensure_group()
    got = await r.xreadgroup("ingest", "dead", {s: ">"}, count=30)    # read, then "crash" before ack
    assert len(got[0][1]) == 30 and (await r.xpending(s, "ingest"))["pending"] == 30
    sink = FakeSink()
    alive = consumer(names, sink, name="alive")
    await drain(alive)
    assert len(sink.seen) == 30 and alive.stats["reclaimed"] == 30
    assert (await r.xpending(s, "ingest"))["pending"] == 0


async def test_two_consumers_split_the_work_without_duplicates(names):
    s, _ = names
    await fill(s, 400)
    a_sink, b_sink = FakeSink(), FakeSink()
    a, b = consumer(names, a_sink, name="a", batch=50), consumer(names, b_sink, name="b", batch=50)
    await a.ensure_group()
    for _ in range(12):
        await a.run_once()
        await b.run_once()
    assert sorted(a_sink.seen + b_sink.seen) == sorted(range(400)) or \
        sorted(map(int, a_sink.seen + b_sink.seen)) == list(range(400))
    assert a_sink.seen and b_sink.seen


def test_parse_message():
    ok = parse_message({"a": "1", "m": "2", "t": "3", "v": "4.5", "b": "6", "f": "U"})
    assert ok == (1, 2, 3, 4.5, 6, "U")
    for bad in ({}, {"a": "x", "m": "1", "t": "1", "v": "1", "b": "1"}, {"a": "1", "m": "1", "t": "1", "v": "nan", "b": "1"}):
        with pytest.raises(PermanentError):
            parse_message(bad)
