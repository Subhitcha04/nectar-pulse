-- Runs once, on first start of an empty data volume (use `make reset` to re-run).
-- Test database for `make test`, so tests never touch demo data.
CREATE DATABASE IF NOT EXISTS nectar_test CHARACTER SET utf8mb4;
GRANT ALL PRIVILEGES ON nectar_test.* TO 'nectar'@'%';
-- FILE is needed for LOAD DATA INFILE (bulk seed of simulator history, S5)
GRANT FILE ON *.* TO 'nectar'@'%';
FLUSH PRIVILEGES;
