"""readings (partitioned), 5-minute rollup, ingest batches, dead letters

Revision ID: 0002
Revises: 0001
"""
from datetime import datetime, timedelta, timezone

from alembic import op

revision = "0002"
down_revision = "0001"
branch_labels = None
depends_on = None

TAIL = "ENGINE=InnoDB DEFAULT CHARSET=utf8mb4"


def _partitions() -> str:
    """8 days of history (for the seed) + today + 3 future days, then pmax.
    scheduler.py (S5) keeps 3 future partitions ahead by splitting pmax."""
    today = datetime.now(timezone.utc).date()
    parts = []
    for i in range(-8, 4):
        d = today + timedelta(days=i)
        nxt = d + timedelta(days=1)
        parts.append(f"PARTITION p{d:%Y%m%d} VALUES LESS THAN ('{nxt:%Y-%m-%d}')")
    parts.append("PARTITION pmax VALUES LESS THAN (MAXVALUE)")
    return ",\n          ".join(parts)


def upgrade() -> None:
    # PITFALLS: (1) partitioned InnoDB tables cannot have foreign keys, so asset_id is validated at
    # ingest against a cached asset set. (2) every unique key (incl. the PK) must contain `ts`.
    # (3) alembic autogenerate cannot read PARTITION BY, which is why this is raw SQL.
    op.execute(f"""
        CREATE TABLE readings (
          asset_id  INT UNSIGNED      NOT NULL,
          metric_id SMALLINT UNSIGNED NOT NULL,
          ts        DATETIME(3)       NOT NULL COMMENT 'UTC always',
          `value`   DOUBLE            NOT NULL,
          quality   ENUM('ok','suspect','bad') NOT NULL DEFAULT 'ok',
          ingest_id BIGINT UNSIGNED   NOT NULL,
          PRIMARY KEY (asset_id, metric_id, ts)
        ) {TAIL}
        PARTITION BY RANGE COLUMNS(ts) (
          {_partitions()}
        )""")

    # rebuilt from raw rows for each touched bucket (idempotent), never incremented
    op.execute(f"""
        CREATE TABLE readings_5m (
          asset_id  INT UNSIGNED      NOT NULL,
          metric_id SMALLINT UNSIGNED NOT NULL,
          bucket    DATETIME          NOT NULL COMMENT 'UTC bucket start',
          n         INT UNSIGNED      NOT NULL,
          v_sum     DOUBLE NOT NULL,
          v_min     DOUBLE NOT NULL,
          v_max     DOUBLE NOT NULL,
          PRIMARY KEY (asset_id, metric_id, bucket)
        ) {TAIL}""")

    op.execute(f"""
        CREATE TABLE ingest_batches (
          id           BIGINT UNSIGNED NOT NULL AUTO_INCREMENT,
          source       ENUM('api','csv','mqtt') NOT NULL,
          accepted     INT UNSIGNED NOT NULL DEFAULT 0,
          rejected     INT UNSIGNED NOT NULL DEFAULT 0,
          error_report JSON NULL,
          created_by   INT UNSIGNED NULL,
          created_at   DATETIME(3) NOT NULL DEFAULT CURRENT_TIMESTAMP(3),
          PRIMARY KEY (id)
        ) {TAIL}""")

    op.execute(f"""
        CREATE TABLE dead_letters (
          id         BIGINT UNSIGNED NOT NULL AUTO_INCREMENT,
          stream_id  VARCHAR(40) NOT NULL,
          payload    JSON NOT NULL,
          reason     VARCHAR(255) NOT NULL,
          created_at DATETIME(3) NOT NULL DEFAULT CURRENT_TIMESTAMP(3),
          PRIMARY KEY (id)
        ) {TAIL}""")


def downgrade() -> None:
    for t in ("dead_letters", "ingest_batches", "readings_5m", "readings"):
        op.execute(f"DROP TABLE IF EXISTS {t}")
