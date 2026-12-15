"""Partition planner (pure) + the real DDL on a scratch partitioned table in nectar_test.
Fixed dates in 2030 so the result never depends on today's date."""
from datetime import date

import pytest
from sqlalchemy import text

from app.core.db import SessionLocal
from app.maintenance.partitions import existing_partitions, maintain, parse_bound, plan_add, plan_drop

EX = [("p20300103", date(2030, 1, 4)), ("p20300104", date(2030, 1, 5)), ("p20300105", date(2030, 1, 6))]


def test_parse_bound():
    assert parse_bound("'2030-01-04'") == date(2030, 1, 4)
    assert parse_bound("MAXVALUE") is None and parse_bound(None) is None


def test_plan_add_future_days_split_pmax():
    (s,) = plan_add(EX, None, date(2030, 1, 8))
    assert s.startswith("ALTER TABLE readings REORGANIZE PARTITION pmax INTO (")
    for d in ("p20300106", "p20300107", "p20300108"):
        assert d in s
    assert "p20300109" not in s and s.endswith("PARTITION pmax VALUES LESS THAN (MAXVALUE))")


def test_plan_add_is_idempotent_when_covered():
    assert plan_add(EX, date(2030, 1, 3), date(2030, 1, 5)) == []


def test_plan_add_older_days_split_the_first_partition():
    (s,) = plan_add(EX, date(2030, 1, 1), date(2030, 1, 5))
    assert "REORGANIZE PARTITION p20300103 INTO (PARTITION p20300101" in s
    assert "PARTITION p20300102 VALUES LESS THAN ('2030-01-03')" in s
    assert s.endswith("PARTITION p20300103 VALUES LESS THAN ('2030-01-04'))")


def test_plan_drop_keeps_the_newest_and_anything_within_retention():
    assert plan_drop(EX, date(2030, 1, 5)) == ["ALTER TABLE readings DROP PARTITION p20300103, p20300104"]
    assert plan_drop(EX, date(2030, 1, 4)) == ["ALTER TABLE readings DROP PARTITION p20300103"]
    assert plan_drop(EX, date(2099, 1, 1)) == ["ALTER TABLE readings DROP PARTITION p20300103, p20300104"]  # never the newest
    assert plan_drop(EX, date(2030, 1, 3)) == []


async def _rows(table):
    async with SessionLocal() as s:
        return (await s.execute(text(f"SELECT COUNT(*) FROM {table}"))).scalar()


async def test_real_ddl_on_a_scratch_table():
    t = "readings_ptest"
    async with SessionLocal() as s:
        await s.execute(text(f"DROP TABLE IF EXISTS {t}"))
        await s.execute(text(
            f"CREATE TABLE {t} (asset_id INT NOT NULL, ts DATETIME(3) NOT NULL, PRIMARY KEY (asset_id, ts)) "
            "PARTITION BY RANGE COLUMNS(ts) ("
            "PARTITION p20300103 VALUES LESS THAN ('2030-01-04'), PARTITION p20300104 VALUES LESS THAN ('2030-01-05'), "
            "PARTITION p20300105 VALUES LESS THAN ('2030-01-06'), PARTITION pmax VALUES LESS THAN (MAXVALUE))"))
        await s.execute(text(f"INSERT INTO {t} VALUES (1,'2030-01-03 10:00:00'),(1,'2030-01-05 10:00:00')"))
        await s.commit()
    try:
        today = date(2030, 1, 5)
        ran = await maintain(table=t, today=today, ahead=3, retention_days=100)
        assert len(ran) == 1 and "REORGANIZE PARTITION pmax" in ran[0]
        async with SessionLocal() as s:
            names = [n for n, _ in await existing_partitions(await s.connection(), t)]
        assert names[-1] == "p20300108" and len(names) == 6
        assert await maintain(table=t, today=today, ahead=3, retention_days=100) == []      # idempotent

        ran = await maintain(table=t, want_from=date(2030, 1, 1), today=today, ahead=3)     # extend into the past
        assert len(ran) == 1 and "REORGANIZE PARTITION p20300103" in ran[0]
        assert await _rows(t) == 2                                                            # no row lost by REORGANIZE

        ran = await maintain(table=t, today=today, ahead=3, retention_days=2)               # keep days >= 2030-01-03
        assert len(ran) == 1 and "DROP PARTITION p20300101, p20300102" in ran[0]
        assert await _rows(t) == 2                                                            # those two were empty
        await maintain(table=t, today=date(2030, 1, 20), ahead=3, retention_days=2)         # now the old rows age out
        assert await _rows(t) == 0
    finally:
        async with SessionLocal() as s:
            await s.execute(text(f"DROP TABLE IF EXISTS {t}"))
            await s.commit()
