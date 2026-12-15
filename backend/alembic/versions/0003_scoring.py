"""operating modes, baselines, model versions, health snapshots

Revision ID: 0003
Revises: 0002
"""
from alembic import op

revision = "0003"
down_revision = "0002"
branch_labels = None
depends_on = None

TAIL = "ENGINE=InnoDB DEFAULT CHARSET=utf8mb4"


def upgrade() -> None:
    op.execute(f"""
        CREATE TABLE asset_modes (
          asset_id INT UNSIGNED NOT NULL,
          ts       DATETIME(3)  NOT NULL,
          `mode`   ENUM('off','idle','run') NOT NULL,
          PRIMARY KEY (asset_id, ts),
          CONSTRAINT fk_modes_asset FOREIGN KEY (asset_id) REFERENCES assets (id)
        ) {TAIL}""")

    op.execute(f"""
        CREATE TABLE baselines (
          id            BIGINT UNSIGNED NOT NULL AUTO_INCREMENT,
          asset_id      INT UNSIGNED      NOT NULL,
          metric_id     SMALLINT UNSIGNED NOT NULL,
          `mode`        ENUM('off','idle','run') NOT NULL,
          mean_val      DOUBLE NOT NULL,
          std_val       DOUBLE NOT NULL,
          ambient_slope DOUBLE NULL COMMENT 'value change per degC of ambient (E11)',
          n             INT UNSIGNED NOT NULL,
          source        ENUM('own','peer') NOT NULL,
          valid_from    DATETIME(3) NOT NULL COMMENT 'moved forward after a fixed work order (E14)',
          PRIMARY KEY (id),
          KEY ix_baseline_lookup (asset_id, metric_id, `mode`, valid_from),
          CONSTRAINT fk_bl_asset  FOREIGN KEY (asset_id)  REFERENCES assets (id),
          CONSTRAINT fk_bl_metric FOREIGN KEY (metric_id) REFERENCES metrics (id)
        ) {TAIL}""")

    op.execute(f"""
        CREATE TABLE model_versions (
          id            INT UNSIGNED NOT NULL AUTO_INCREMENT,
          trained_at    DATETIME(3) NOT NULL,
          dataset       ENUM('sim','metropt') NOT NULL,
          metrics       JSON NOT NULL,
          artifact_path VARCHAR(255) NOT NULL,
          is_active     TINYINT(1) NOT NULL DEFAULT 0,
          PRIMARY KEY (id)
        ) {TAIL}""")

    op.execute(f"""
        CREATE TABLE health_snapshots (
          id            BIGINT UNSIGNED NOT NULL AUTO_INCREMENT,
          asset_id      INT UNSIGNED NOT NULL,
          ts            DATETIME(3)  NOT NULL,
          score         DOUBLE NOT NULL,
          band          ENUM('good','watch','critical') NOT NULL,
          p_fail        DOUBLE NULL,
          rul_hours     DOUBLE NULL,
          confidence    DOUBLE NOT NULL,
          top_factors   JSON NULL,
          model_version INT UNSIGNED NULL COMMENT 'NULL = rule-based score (E23)',
          PRIMARY KEY (id),
          KEY ix_snap_asset_ts (asset_id, ts),
          CONSTRAINT fk_snap_asset FOREIGN KEY (asset_id) REFERENCES assets (id)
        ) {TAIL}""")


def downgrade() -> None:
    for t in ("health_snapshots", "model_versions", "baselines", "asset_modes"):
        op.execute(f"DROP TABLE IF EXISTS {t}")
