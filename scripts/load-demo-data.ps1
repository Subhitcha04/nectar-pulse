# Loads the demo dataset and trains the model. Run from anywhere; it moves to the repo root.
# Prerequisite: `docker compose up -d --build` and `docker compose exec api python -m seed.seed` already done.
# Takes a while (the 90-day history is about 9 million rows).
$ErrorActionPreference = 'Stop'
Set-Location (Split-Path $PSScriptRoot)

# Native commands do not throw on failure in PowerShell; this makes every step stop the script if it fails.
function Run { $exe, $rest = $args; & $exe @rest; if ($LASTEXITCODE -ne 0) { throw "Step failed: $($args -join ' ')" } }

if (-not (Test-Path '.venv-sim')) { Run python -m venv .venv-sim }
$py = Join-Path $PWD '.venv-sim\Scripts\python.exe'

Write-Host '1/6 generating 90 days of simulated history' -ForegroundColor Cyan
Run $py -m pip install -q -r simulator/requirements.txt
Run $py -m simulator.run train --end 2026-12-14T10:00 --days 90

Write-Host '2/6 bulk-loading into MySQL' -ForegroundColor Cyan
Run $py -m simulator.to_mysql --parquet simulator/out/train.parquet --out seed_data
Run docker compose exec api python -m app.maintenance.partitions ensure --from 2026-09-15
Run docker compose exec -T mysql sh -c 'mysql -uroot -p$MYSQL_ROOT_PASSWORD nectar < /var/lib/mysql-files/load_history.sql'

Write-Host '3/6 training the model' -ForegroundColor Cyan
New-Item -ItemType Directory -Force backend/models | Out-Null
Run docker compose run --rm --no-deps -v "${PWD}\simulator\out:/data:ro" -v "${PWD}\backend\models:/app/models" api python -m app.ml.train --truth /data/ground_truth.csv

Write-Host '4/6 rebuilding api and worker (the model file is baked into the image)' -ForegroundColor Cyan
Run docker compose up -d --build api worker

Write-Host '5/6 writing 14 days of score history' -ForegroundColor Cyan
Run docker compose exec api python -m app.ml.service backfill --days 14 --step-h 6

Write-Host '6/6 replaying alerts' -ForegroundColor Cyan
Run docker compose exec api python -m app.alerts.engine replay 72

Write-Host 'Done. Open http://localhost:5173' -ForegroundColor Green