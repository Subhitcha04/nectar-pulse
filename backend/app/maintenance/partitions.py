"""Partition maintenance for `readings` (daily RANGE COLUMNS(ts) partitions p<YYYYMMDD>, plus pmax).

Why it exists: without it the last partition boundary passes and every new row lands in pmax, which can no
longer be dropped cheaply. This keeps AHEAD_DAYS of empty partitions in front of "today" and drops partitions
older than RAW_RETENTION_DAYS (DROP PARTITION is instant; DELETE of a day's rows is not).

  python -m app.maintenance.partitions status
  python -m app.maintenance.partitions ensure [--from 2026-09-15] [--dry-run]    (--from: also add OLDER days)
The worker also runs maintain() hourly (see maintenance_loop), guarded by a MySQL named lock so that several
workers never run DDL at the same time.

PITFALLS
  * New FUTURE days are added by REORGANIZE PARTITION pmax; new OLDER days by REORGANIZE of the FIRST partition
    (a RANGE partition set can only be extended at its two ends). Both are metadata + copy of the rows in that one
    partition, so they are cheap while pmax / the first partition are empty or small.
  * The first partition also holds every row older than its boundary. Dropping it drops those rows too (intended).
  * DDL waits for running statements on the table (metadata lock); lock_wait_timeout=15 s makes it fail fast, and the
    loop retries in 5 minutes instead of blocking inserts for long.
  * The named lock is per (database, table): the test database must not block the real one."""
import argparse
import asyncio
import logging
import os
import re
from datetime import date, datetime, timedelta, timezone

from sqlalchemy import text

log = logging.getLogger("maintenance.partitions")

AHEAD_DAYS = int(os.environ.get("PARTITION_AHEAD_DAYS", "3"))
RETENTION_DAYS = int(os.environ.get("RAW_RETENTION_DAYS", "120"))
CHECK_EVERY_S = 3600
RETRY_EVERY_S = 300

Existing = list[tuple[str, date]]       # (partition name, exclusive upper bound), pmax excluded, oldest first


def pname(d: date) -> str:
    return f"p{d:%Y%m%d}"


def _def(d: date) -> str:
    return f"PARTITION {pname(d)} VALUES LESS THAN ('{d + timedelta(days=1):%Y-%m-%d}')"


def parse_bound(desc: str | None) -> date | None:
    """information_schema PARTITION_DESCRIPTION of a RANGE COLUMNS(ts) partition: `'2026-12-04'` or MAXVALUE."""
    if not desc or "MAXVALUE" in desc.upper():
        return None
    m = re.search(r"(\d{4}-\d{2}-\d{2})", desc)
    return date.fromisoformat(m.group(1)) if m else None


def plan_add(existing: Existing, want_from: date | None, want_to: date, table: str = "readings") -> list[str]:
    """ALTER statements that make the partitions cover [want_from, want_to] (days, inclusive). Idempotent."""
    if not existing:
        raise ValueError("table has no dated partitions to extend")
    out: list[str] = []
    first_name, first_bound = existing[0]
    first_day = first_bound - timedelta(days=1)
    if want_from is not None and want_from < first_day:
        days = [want_from + timedelta(days=i) for i in range((first_day - want_from).days)]
        defs = ", ".join(_def(d) for d in days)
        out.append(f"ALTER TABLE {table} REORGANIZE PARTITION {first_name} INTO "
                   f"({defs}, PARTITION {first_name} VALUES LESS THAN ('{first_bound:%Y-%m-%d}'))")
    last_bound = existing[-1][1]
    if last_bound <= want_to:
        days = [last_bound + timedelta(days=i) for i in range((want_to - last_bound).days + 1)]
        defs = ", ".join(_def(d) for d in days)
        out.append(f"ALTER TABLE {table} REORGANIZE PARTITION pmax INTO "
                   f"({defs}, PARTITION pmax VALUES LESS THAN (MAXVALUE))")
    return out


def plan_drop(existing: Existing, keep_from: date, table: str = "readings") -> list[str]:
    """Drop whole-day partitions that end on or before keep_from. Never drops the newest one."""
    old = [name for name, bound in existing[:-1] if bound <= keep_from]
    return [f"ALTER TABLE {table} DROP PARTITION {', '.join(old)}"] if old else []


def _check_table(table: str) -> str:
    if not re.fullmatch(r"[a-z][a-z0-9_]{0,40}", table):
        raise ValueError(f"bad table name {table!r}")
    return table


async def existing_partitions(conn, table: str) -> Existing:
    rows = await conn.execute(text(
        "SELECT PARTITION_NAME, PARTITION_DESCRIPTION FROM information_schema.PARTITIONS "
        "WHERE TABLE_SCHEMA = DATABASE() AND TABLE_NAME = :t ORDER BY PARTITION_ORDINAL_POSITION"), {"t": table})
    out: Existing = []
    for name, desc in rows:
        b = parse_bound(desc)
        if b is not None:
            out.append((name, b))
    return out


async def maintain(*, want_from: date | None = None, today: date | None = None, table: str = "readings",
                   retention_days: int | None = None, ahead: int | None = None, dry_run: bool = False) -> list[str]:
    """Run the plan; returns the statements it ran (or would run). Several workers may call it: the loser returns []."""
    from app.core.db import engine
    table = _check_table(table)
    today = today or datetime.now(timezone.utc).date()
    ahead = AHEAD_DAYS if ahead is None else ahead
    retention_days = RETENTION_DAYS if retention_days is None else retention_days
    async with engine.connect() as conn:
        conn = await conn.execution_options(isolation_level="AUTOCOMMIT")
        db = (await conn.execute(text("SELECT DATABASE()"))).scalar()
        lock = f"nectar_part:{db}:{table}"[:64]
        if (await conn.execute(text("SELECT GET_LOCK(:n, 0)"), {"n": lock})).scalar() != 1:
            return []
        try:
            await conn.execute(text("SET SESSION lock_wait_timeout = 15"))
            existing = await existing_partitions(conn, table)
            stmts = plan_add(existing, want_from, today + timedelta(days=ahead), table)
            if want_from is None:           # extending into the past on purpose must not be undone by retention
                stmts += plan_drop(existing, today - timedelta(days=retention_days), table)
            if not dry_run:
                for s in stmts:
                    log.info("partition DDL: %s", s[:160])
                    await conn.execute(text(s))
            return stmts
        finally:
            await conn.execute(text("SELECT RELEASE_LOCK(:n)"), {"n": lock})


async def maintenance_loop(stop: asyncio.Event) -> None:
    while not stop.is_set():
        wait = CHECK_EVERY_S
        try:
            done = await maintain()
            if done:
                log.info("partition maintenance ran %d statement(s)", len(done))
        except Exception as e:                      # DDL timed out behind a long statement, MySQL restarting, ...
            log.warning("partition maintenance failed: %s: %s (retry in %ds)", type(e).__name__, e, RETRY_EVERY_S)
            wait = RETRY_EVERY_S
        try:
            await asyncio.wait_for(stop.wait(), timeout=wait)
        except asyncio.TimeoutError:
            pass


async def _status(table: str) -> None:
    from app.core.db import engine
    async with engine.connect() as conn:
        rows = await conn.execute(text(
            "SELECT PARTITION_NAME, PARTITION_DESCRIPTION, TABLE_ROWS FROM information_schema.PARTITIONS "
            "WHERE TABLE_SCHEMA = DATABASE() AND TABLE_NAME = :t ORDER BY PARTITION_ORDINAL_POSITION"), {"t": table})
        rows = rows.all()
    print(f"{table}: {len(rows)} partitions (TABLE_ROWS is an estimate)")
    shown = rows if len(rows) <= 8 else rows[:3] + [("...", "", "")] + rows[-3:]
    for r in shown:
        print(f"  {r[0]:<10} < {str(r[1]):<14} ~{r[2]}")


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("cmd", choices=["status", "ensure"])
    ap.add_argument("--from", dest="want_from", help="also add older daily partitions back to this date (YYYY-MM-DD)")
    ap.add_argument("--table", default="readings")
    ap.add_argument("--dry-run", action="store_true")
    a = ap.parse_args()
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(name)s: %(message)s")
    if a.cmd == "status":
        asyncio.run(_status(a.table))
        return
    want_from = date.fromisoformat(a.want_from) if a.want_from else None
    stmts = asyncio.run(maintain(want_from=want_from, table=a.table, dry_run=a.dry_run))
    print(("would run" if a.dry_run else "ran"), len(stmts), "statement(s)")
    for s in stmts:
        print(" ", s[:200] + (" ..." if len(s) > 200 else ""))


if __name__ == "__main__":
    main()
