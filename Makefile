.PHONY: up dev down seed test logs reset

up:
	docker compose up -d --build

# bind-mount + auto-reload for development
dev:
	docker compose -f docker-compose.yml -f docker-compose.dev.yml up -d --build

down:
	docker compose down

# idempotent: safe to run many times
seed:
	docker compose exec api python -m seed.seed

# runs against the separate nectar_test database (created by docker/mysql/init.sql)
test:
	docker compose exec api pytest -q

logs:
	docker compose logs -f api

# wipes the database volume (also re-runs docker/mysql/init.sql)
reset:
	docker compose down -v
