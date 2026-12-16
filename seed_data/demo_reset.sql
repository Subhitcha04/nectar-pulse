-- Clears the tables that demo_state.sql.gz refills. Used by the quick demo load (see README, step 4).
SET FOREIGN_KEY_CHECKS=0;
DELETE FROM alerts;
DELETE FROM incidents;
DELETE FROM health_snapshots;
DELETE FROM baselines;
DELETE FROM asset_modes;
DELETE FROM model_versions;
SET FOREIGN_KEY_CHECKS=1;