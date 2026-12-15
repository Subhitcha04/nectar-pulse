"""health_snapshots: allow 'not scored' snapshots (standby asset not exercised, sensor fault)

Revision ID: 0005
Revises: 0004
"""
from alembic import op

revision = "0005"
down_revision = "0004"
branch_labels = None
depends_on = None


def upgrade() -> None:
    # score NULL + band 'unknown' = "we cannot tell". Never a made-up 100 for an asset that has not run (E7/E23).
    op.execute("ALTER TABLE health_snapshots "
               "MODIFY score DOUBLE NULL, "
               "MODIFY band ENUM('good','watch','critical','unknown') NOT NULL, "
               "ADD COLUMN state ENUM('scored','not_exercised','sensor_fault') NOT NULL DEFAULT 'scored' AFTER band")


def downgrade() -> None:
    op.execute("DELETE FROM health_snapshots WHERE score IS NULL")
    op.execute("ALTER TABLE health_snapshots DROP COLUMN state, "
               "MODIFY score DOUBLE NOT NULL, MODIFY band ENUM('good','watch','critical') NOT NULL")
