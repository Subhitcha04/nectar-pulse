"""Turn the simulator's training history (parquet) into a bulk load for MySQL.

  python -m simulator.to_mysql --parquet simulator\\out\\train.parquet --out seed_data [--keep-existing] [--keep-stage]

writes  seed_data/train.csv         (raw feed rows: asset_ref, vendor, raw_tag, unit, ts, value)
        seed_data/load_history.sql  (the whole load, run INSIDE the mysql container, see below)

Why this shape: 9 M rows through the HTTP API would take ~35 min and the API rejects rows older than 14 days.
Instead the CSV goes into a staging table with LOAD DATA INFILE (fast, no per-row parsing), and ONE
INSERT ... SELECT per day maps raw tags -> metrics, converts units (the same table as the ingest normalizer's
TO_CANON, read from its source file so the two cannot drift), sets quality (E3 'bad', E5 'suspect'), and writes
rows sorted by primary key into that day's partition. Re-running is safe: duplicates are no-ops (first wins).

  docker compose exec -T mysql sh -c 'mysql -uroot -p$MYSQL_ROOT_PASSWORD nectar < /var/lib/mysql-files/load_history.sql'

NOTE the default TRUNCATEs `readings` and `readings_5m` first (the dev data from the earlier S2-S4 tests would
otherwise mix 1-minute test rows into the same days). --keep-existing skips that."""
import argparse
import ast
import json
from pathlib import Path

import pandas as pd

ROOT = Path(__file__).resolve().parent.parent
NORMALIZER = ROOT / "backend" / "app" / "ingest" / "normalizer.py"
SQL_DIR = "/var/lib/mysql-files"          # secure_file_priv folder inside the container (host: ./seed_data)


def read_to_canon() -> dict:
    """TO_CANON out of normalizer.py's source (it contains 5 / 9 style arithmetic, so literal_eval is not enough;
    the expression is our own source file and is evaluated with no builtins)."""
    tree = ast.parse(NORMALIZER.read_text(encoding="utf-8"))
    for node in tree.body:
        if isinstance(node, ast.AnnAssign) and getattr(node.target, "id", None) == "TO_CANON":
            return eval(compile(ast.Expression(node.value), "TO_CANON", "eval"), {"__builtins__": {}})
    raise SystemExit("TO_CANON not found in normalizer.py")


DAY_SQL = """
SELECT CONCAT(NOW(), '  loading {day}') AS progress;
INSERT INTO readings (asset_id, metric_id, ts, `value`, quality, ingest_id)
SELECT q.aid, q.mid, q.ts, q.v,
       CASE WHEN q.v < q.vmin OR q.v > q.vmax THEN 'bad' WHEN q.flag = 1 THEN 'suspect' ELSE 'ok' END, @b
FROM (
  SELECT a.id AS aid, cm.metric_id AS mid, s.ts AS ts,
         (NULLIF(s.unit, '') IS NOT NULL AND s.unit <> cm.unit_in) AS flag,
         CASE WHEN NULLIF(s.unit, '') IS NULL OR s.unit = cm.unit_in THEN s.`value` * cm.factor + cm.offset_val
              WHEN s.unit = m.canonical_unit THEN s.`value`
              ELSE s.`value` * uc.factor + uc.offset_val END AS v,
         p.valid_min AS vmin, p.valid_max AS vmax
  FROM readings_stage s
  JOIN assets a ON a.asset_ref = s.asset_ref
  JOIN channel_mappings cm ON cm.vendor = COALESCE(NULLIF(s.vendor, ''), 'generic') AND cm.raw_tag = s.raw_tag
  JOIN metrics m ON m.id = cm.metric_id
  JOIN asset_type_profiles p ON p.asset_type = a.asset_type AND p.metric_id = cm.metric_id
  LEFT JOIN stage_unit_conv uc ON uc.from_unit = s.unit AND uc.to_unit = m.canonical_unit
  WHERE s.ts >= '{day} 00:00:00' AND s.ts < '{nxt} 00:00:00'
    AND (NULLIF(s.unit, '') IS NULL OR s.unit = cm.unit_in OR s.unit = m.canonical_unit OR uc.from_unit IS NOT NULL)
) q
ORDER BY q.aid, q.mid, q.ts
ON DUPLICATE KEY UPDATE readings.asset_id = readings.asset_id;
SET @acc = @acc + ROW_COUNT();
REPLACE INTO readings_5m (asset_id, metric_id, bucket, n, v_sum, v_min, v_max)
SELECT asset_id, metric_id, TIMESTAMP(DATE(ts), SEC_TO_TIME(FLOOR(TIME_TO_SEC(ts) / 300) * 300)),
       COUNT(*), SUM(`value`), MIN(`value`), MAX(`value`)
FROM readings WHERE quality = 'ok' AND ts >= '{day} 00:00:00' AND ts < '{nxt} 00:00:00' GROUP BY 1, 2, 3;
"""


def build_sql(days, conv, expected, keep_existing, keep_stage) -> str:
    out = ["SET NAMES utf8mb4;", "SET time_zone = '+00:00';", "SET SESSION sort_buffer_size = 64 * 1024 * 1024;",
           "SELECT CONCAT(NOW(), '  start') AS progress;"]
    if not keep_existing:
        out += ["TRUNCATE TABLE readings;", "TRUNCATE TABLE readings_5m;"]
    out += ["DROP TABLE IF EXISTS readings_stage;",
            "CREATE TABLE readings_stage (asset_ref VARCHAR(64) NOT NULL, vendor VARCHAR(40) NOT NULL, "
            "raw_tag VARCHAR(80) NOT NULL, unit VARCHAR(20) NULL, ts DATETIME(3) NOT NULL, `value` DOUBLE NOT NULL) ENGINE=InnoDB;",
            "DROP TEMPORARY TABLE IF EXISTS stage_unit_conv;",
            "CREATE TEMPORARY TABLE stage_unit_conv (from_unit VARCHAR(20) NOT NULL, to_unit VARCHAR(20) NOT NULL, "
            "factor DOUBLE NOT NULL, offset_val DOUBLE NOT NULL, PRIMARY KEY (from_unit, to_unit));"]
    rows = ", ".join(f"('{a}', '{b}', {f!r}, {o!r})" for (a, b), (f, o) in conv.items())
    out += [f"INSERT INTO stage_unit_conv VALUES {rows};",
            "SELECT CONCAT(NOW(), '  LOAD DATA (about 1-2 min)') AS progress;",
            f"LOAD DATA INFILE '{SQL_DIR}/train.csv' INTO TABLE readings_stage CHARACTER SET utf8mb4 "
            "FIELDS TERMINATED BY ',' LINES TERMINATED BY '\\n' IGNORE 1 LINES "
            "(asset_ref, vendor, raw_tag, unit, ts, `value`);",
            "SELECT CONCAT(NOW(), '  index on ts') AS progress;",
            "ALTER TABLE readings_stage ADD INDEX ix_ts (ts);",
            "SELECT COUNT(*) INTO @stage FROM readings_stage;",
            "INSERT INTO ingest_batches (source) VALUES ('csv');",
            "SET @b = LAST_INSERT_ID();", "SET @acc = 0;"]
    for day, nxt in days:
        out.append(DAY_SQL.format(day=day, nxt=nxt))
    out += ["UPDATE ingest_batches SET accepted = @acc WHERE id = @b;",
            "SELECT CONCAT(NOW(), '  done') AS progress;",
            f"SELECT @stage AS stage_rows, {expected if expected else 'NULL'} AS expected_unique_rows, @acc AS loaded_rows;",
            "SELECT quality, COUNT(*) AS n FROM readings WHERE ingest_id = @b GROUP BY quality;",
            "SELECT COUNT(*) AS raw_rows FROM readings;",
            "SELECT SUM(n) AS rows_in_rollup, COUNT(*) AS buckets_5m FROM readings_5m;",
            "EXPLAIN SELECT COUNT(*) FROM readings WHERE ts >= '2026-12-01' AND ts < '2026-12-02';"]
    if not keep_stage:
        out += ["DROP TABLE readings_stage;"]
    return "\n".join(out) + "\n"


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--parquet", default="simulator/out/train.parquet")
    ap.add_argument("--out", default="seed_data")
    ap.add_argument("--stats", default="simulator/out/stats_train.json")
    ap.add_argument("--keep-existing", action="store_true")
    ap.add_argument("--keep-stage", action="store_true")
    ap.add_argument("--skip-csv", action="store_true", help="only (re)write the .sql; train.csv is already there")
    a = ap.parse_args()
    out = Path(a.out)
    out.mkdir(exist_ok=True)
    df = pd.read_parquet(a.parquet)
    print(f"{len(df):,} rows, {df.ts.min()} .. {df.ts.max()}")
    if not a.skip_csv:
        df.to_csv(out / "train.csv", index=False, date_format="%Y-%m-%d %H:%M:%S", lineterminator="\n")
        print("wrote", out / "train.csv")
    d0, d1 = df.ts.min().normalize(), df.ts.max().normalize()
    days = [(str(d.date()), str((d + pd.Timedelta(days=1)).date())) for d in pd.date_range(d0, d1)]
    expected = None
    sp = Path(a.stats)
    if sp.exists():
        st = json.loads(sp.read_text())
        expected = st.get("kept_rows")
    sql = build_sql(days, read_to_canon(), expected, a.keep_existing, a.keep_stage)
    (out / "load_history.sql").write_text(sql, encoding="utf-8", newline="\n")
    print(f"wrote {out / 'load_history.sql'}  ({len(days)} days, first {days[0][0]}, last {days[-1][0]})")
    print(f"ensure partitions first:  python -m app.maintenance.partitions ensure --from {days[0][0]}")


if __name__ == "__main__":
    main()
