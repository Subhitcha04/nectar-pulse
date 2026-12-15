"""org, users, assets, metric lookup, channel mappings

Revision ID: 0001
Revises:
"""
from alembic import op

revision = "0001"
down_revision = None
branch_labels = None
depends_on = None

TAIL = "ENGINE=InnoDB DEFAULT CHARSET=utf8mb4"


def upgrade() -> None:
    op.execute(f"""
        CREATE TABLE communities (
          id   INT UNSIGNED NOT NULL AUTO_INCREMENT,
          name VARCHAR(120) NOT NULL,
          PRIMARY KEY (id),
          UNIQUE KEY uq_communities_name (name)
        ) {TAIL}""")

    op.execute(f"""
        CREATE TABLE buildings (
          id           INT UNSIGNED NOT NULL AUTO_INCREMENT,
          community_id INT UNSIGNED NOT NULL,
          name         VARCHAR(120) NOT NULL,
          timezone     VARCHAR(40)  NOT NULL DEFAULT 'Asia/Dubai',
          PRIMARY KEY (id),
          UNIQUE KEY uq_buildings_name (community_id, name),
          CONSTRAINT fk_buildings_community FOREIGN KEY (community_id) REFERENCES communities (id)
        ) {TAIL}""")

    op.execute(f"""
        CREATE TABLE users (
          id            INT UNSIGNED NOT NULL AUTO_INCREMENT,
          email         VARCHAR(255) NOT NULL,
          password_hash VARCHAR(100) NOT NULL,
          full_name     VARCHAR(120) NOT NULL,
          role          ENUM('admin','manager','technician') NOT NULL DEFAULT 'technician',
          is_active     TINYINT(1)   NOT NULL DEFAULT 1,
          created_at    DATETIME(3)  NOT NULL DEFAULT CURRENT_TIMESTAMP(3),
          PRIMARY KEY (id),
          UNIQUE KEY uq_users_email (email)
        ) {TAIL}""")

    op.execute(f"""
        CREATE TABLE user_buildings (
          user_id     INT UNSIGNED NOT NULL,
          building_id INT UNSIGNED NOT NULL,
          PRIMARY KEY (user_id, building_id),
          CONSTRAINT fk_ub_user     FOREIGN KEY (user_id)     REFERENCES users (id)     ON DELETE CASCADE,
          CONSTRAINT fk_ub_building FOREIGN KEY (building_id) REFERENCES buildings (id) ON DELETE CASCADE
        ) {TAIL}""")

    # metrics is a lookup so the huge readings table stores a 2-byte id, not a string
    op.execute(f"""
        CREATE TABLE metrics (
          id             SMALLINT UNSIGNED NOT NULL,
          name           VARCHAR(40) NOT NULL,
          canonical_unit VARCHAR(20) NOT NULL,
          PRIMARY KEY (id),
          UNIQUE KEY uq_metrics_name (name)
        ) {TAIL}""")

    op.execute(f"""
        CREATE TABLE assets (
          id              INT UNSIGNED NOT NULL AUTO_INCREMENT,
          building_id     INT UNSIGNED NOT NULL,
          parent_asset_id INT UNSIGNED NULL COMMENT 'upstream asset whose failure cascades to this one',
          asset_ref       VARCHAR(64)  NOT NULL COMMENT 'external id used by simulator/CSV/MQTT',
          name            VARCHAR(120) NOT NULL,
          asset_type      ENUM('chiller','pump','ahu','generator','elevator') NOT NULL,
          make            VARCHAR(60)  NOT NULL,
          model           VARCHAR(60)  NOT NULL,
          install_date    DATE NOT NULL,
          location        VARCHAR(120) NOT NULL,
          criticality     ENUM('normal','life_critical') NOT NULL DEFAULT 'normal',
          status          ENUM('active','decommissioned') NOT NULL DEFAULT 'active',
          rated_power_kw  DOUBLE NULL,
          PRIMARY KEY (id),
          UNIQUE KEY uq_assets_ref (asset_ref),
          KEY ix_assets_building (building_id),
          KEY ix_assets_peer (asset_type, make),
          CONSTRAINT fk_assets_building FOREIGN KEY (building_id)     REFERENCES buildings (id),
          CONSTRAINT fk_assets_parent   FOREIGN KEY (parent_asset_id) REFERENCES assets (id) ON DELETE SET NULL
        ) {TAIL}""")

    # which metrics an asset type reports, and what is physically plausible (drives E3 range checks)
    op.execute(f"""
        CREATE TABLE asset_type_profiles (
          asset_type          ENUM('chiller','pump','ahu','generator','elevator') NOT NULL,
          metric_id           SMALLINT UNSIGNED NOT NULL,
          valid_min           DOUBLE NOT NULL,
          valid_max           DOUBLE NOT NULL,
          expected_interval_s INT NOT NULL DEFAULT 60,
          is_counter          TINYINT(1) NOT NULL DEFAULT 0,
          PRIMARY KEY (asset_type, metric_id),
          CONSTRAINT fk_atp_metric FOREIGN KEY (metric_id) REFERENCES metrics (id)
        ) {TAIL}""")

    # vendor tag -> canonical metric; canonical = raw * factor + offset_val  (E5)
    op.execute(f"""
        CREATE TABLE channel_mappings (
          id         INT UNSIGNED NOT NULL AUTO_INCREMENT,
          vendor     VARCHAR(40) NOT NULL,
          raw_tag    VARCHAR(80) NOT NULL,
          metric_id  SMALLINT UNSIGNED NOT NULL,
          unit_in    VARCHAR(20) NOT NULL,
          factor     DOUBLE NOT NULL DEFAULT 1,
          offset_val DOUBLE NOT NULL DEFAULT 0,
          PRIMARY KEY (id),
          UNIQUE KEY uq_mapping (vendor, raw_tag),
          CONSTRAINT fk_cm_metric FOREIGN KEY (metric_id) REFERENCES metrics (id)
        ) {TAIL}""")


def downgrade() -> None:
    for t in ("channel_mappings", "asset_type_profiles", "assets", "metrics",
              "user_buildings", "users", "buildings", "communities"):
        op.execute(f"DROP TABLE IF EXISTS {t}")
