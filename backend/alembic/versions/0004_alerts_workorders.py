"""incidents, alerts (one open alert per fingerprint), work orders, history, audit log

Revision ID: 0004
Revises: 0003
"""
from alembic import op

revision = "0004"
down_revision = "0003"
branch_labels = None
depends_on = None

TAIL = "ENGINE=InnoDB DEFAULT CHARSET=utf8mb4"


def upgrade() -> None:
    op.execute(f"""
        CREATE TABLE incidents (
          id              BIGINT UNSIGNED NOT NULL AUTO_INCREMENT,
          root_asset_id   INT UNSIGNED NOT NULL,
          suspected_cause VARCHAR(255) NULL,
          opened_at       DATETIME(3) NOT NULL DEFAULT CURRENT_TIMESTAMP(3),
          PRIMARY KEY (id),
          CONSTRAINT fk_inc_asset FOREIGN KEY (root_asset_id) REFERENCES assets (id)
        ) {TAIL}""")

    # open_fp is NULL once resolved, and MySQL allows many NULLs in a UNIQUE index, so the database
    # guarantees at most ONE open alert per fingerprint even if two workers race (E10).
    op.execute(f"""
        CREATE TABLE alerts (
          id               BIGINT UNSIGNED NOT NULL AUTO_INCREMENT,
          asset_id         INT UNSIGNED NOT NULL,
          fingerprint      VARCHAR(64)  NOT NULL COMMENT 'asset-kind-metric',
          kind             ENUM('health','out_of_range','sensor','readiness','fuel','energy','gateway') NOT NULL,
          state            ENUM('open','acknowledged','resolved') NOT NULL DEFAULT 'open',
          severity         ENUM('info','warning','critical') NOT NULL,
          message          VARCHAR(255) NULL,
          first_seen       DATETIME(3) NOT NULL,
          last_seen        DATETIME(3) NOT NULL,
          occurrence_count INT UNSIGNED NOT NULL DEFAULT 1,
          incident_id      BIGINT UNSIGNED NULL,
          open_fp          VARCHAR(64) GENERATED ALWAYS AS (IF(state <> 'resolved', fingerprint, NULL)) STORED,
          PRIMARY KEY (id),
          UNIQUE KEY uq_alert_open (open_fp),
          KEY ix_alert_asset (asset_id, state),
          CONSTRAINT fk_alert_asset    FOREIGN KEY (asset_id)    REFERENCES assets (id),
          CONSTRAINT fk_alert_incident FOREIGN KEY (incident_id) REFERENCES incidents (id)
        ) {TAIL}""")

    # version column = optimistic locking (E21)
    op.execute(f"""
        CREATE TABLE work_orders (
          id                 BIGINT UNSIGNED NOT NULL AUTO_INCREMENT,
          asset_id           INT UNSIGNED NOT NULL,
          alert_id           BIGINT UNSIGNED NULL,
          incident_id        BIGINT UNSIGNED NULL,
          assignee_id        INT UNSIGNED NULL,
          state              ENUM('open','assigned','in_progress','closed') NOT NULL DEFAULT 'open',
          priority           ENUM('low','medium','high','critical') NOT NULL DEFAULT 'medium',
          title              VARCHAR(160) NOT NULL,
          recommended_skills JSON NULL,
          recommended_tools  JSON NULL,
          closure_code       ENUM('fixed','false_alarm','sensor_fault','not_reproduced') NULL,
          closure_notes      TEXT NULL,
          version            INT UNSIGNED NOT NULL DEFAULT 1,
          created_at         DATETIME(3) NOT NULL DEFAULT CURRENT_TIMESTAMP(3),
          closed_at          DATETIME(3) NULL,
          PRIMARY KEY (id),
          KEY ix_wo_asset_state (asset_id, state),
          KEY ix_wo_assignee (assignee_id, state),
          CONSTRAINT fk_wo_asset    FOREIGN KEY (asset_id)    REFERENCES assets (id),
          CONSTRAINT fk_wo_alert    FOREIGN KEY (alert_id)    REFERENCES alerts (id),
          CONSTRAINT fk_wo_incident FOREIGN KEY (incident_id) REFERENCES incidents (id),
          CONSTRAINT fk_wo_assignee FOREIGN KEY (assignee_id) REFERENCES users (id)
        ) {TAIL}""")

    op.execute(f"""
        CREATE TABLE maintenance_events (
          id            BIGINT UNSIGNED NOT NULL AUTO_INCREMENT,
          asset_id      INT UNSIGNED NOT NULL,
          work_order_id BIGINT UNSIGNED NULL,
          ts            DATETIME(3) NOT NULL,
          action        VARCHAR(255) NOT NULL,
          PRIMARY KEY (id),
          KEY ix_me_asset (asset_id, ts),
          CONSTRAINT fk_me_asset FOREIGN KEY (asset_id)      REFERENCES assets (id),
          CONSTRAINT fk_me_wo    FOREIGN KEY (work_order_id) REFERENCES work_orders (id)
        ) {TAIL}""")

    op.execute(f"""
        CREATE TABLE audit_log (
          id        BIGINT UNSIGNED NOT NULL AUTO_INCREMENT,
          actor_id  INT UNSIGNED NULL,
          entity    VARCHAR(40) NOT NULL,
          entity_id BIGINT UNSIGNED NOT NULL,
          action    VARCHAR(40) NOT NULL,
          diff      JSON NULL,
          ts        DATETIME(3) NOT NULL DEFAULT CURRENT_TIMESTAMP(3),
          PRIMARY KEY (id),
          KEY ix_audit_entity (entity, entity_id)
        ) {TAIL}""")


def downgrade() -> None:
    for t in ("audit_log", "maintenance_events", "work_orders", "alerts", "incidents"):
        op.execute(f"DROP TABLE IF EXISTS {t}")
