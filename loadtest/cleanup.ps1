# Remove what the load test (and anything else newer than the demo data) wrote. Run from the nectar-pulse folder.
# The demo data ends 2026-12-14 17:24 UTC; everything after 17:30 UTC on that day is test noise.
$sql = @"
DELETE FROM readings    WHERE ts     > '2026-12-14 17:30:00';
DELETE FROM readings_5m WHERE bucket > '2026-12-14 17:30:00';
DELETE FROM health_snapshots WHERE ts > '2026-12-14 17:30:00';
DELETE FROM audit_log WHERE entity = 'alert' AND entity_id IN (SELECT id FROM alerts WHERE kind = 'gateway' OR fingerprint LIKE '%-sensor-stale');
DELETE FROM alerts WHERE kind = 'gateway' OR fingerprint LIKE '%-sensor-stale';
"@
$sql | docker compose exec -T mysql sh -c 'mysql -uroot -p$MYSQL_ROOT_PASSWORD nectar'
docker compose exec -T redis redis-cli del lastseen:asset lastseen:series scoring:dirty scoring:backfill rollup:dirty alerts:track
docker compose exec -T redis redis-cli xlen readings.raw
Write-Host "cleanup done" -ForegroundColor Green