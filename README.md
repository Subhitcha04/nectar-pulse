# Nectar Pulse

**AI asset-health prediction for building equipment: a health engine that does not trust its sensors.**

Nectar Pulse ingests messy sensor data from chillers, pumps, air handlers, generators and elevators, works out whether each
asset is healthy, predicts failures up to 72 hours ahead, raises de-duplicated alerts, and drives repair work orders through to
closure. It was built for the NectarIT Software Engineer Internship assessment (project 4, "AI Asset Health Prediction").

- [The problem and what it does](#1-the-problem-and-what-it-does)
- [Tech stack and why](#2-tech-stack-and-why-it-was-chosen)
- [Architecture](#3-architecture)
- [Database (ER diagram)](#4-database-er-diagram)
- [Setup](#5-setup-steps) - [Environment variables](#6-environment-variables) - [Demo logins](#7-demo-login-for-each-role)
- [API documentation](#8-api-documentation)
- [Business rules and edge cases](#9-business-rules-and-edge-cases-enforced-on-the-server)
- [AI implementation](#10-ai-implementation) - [Testing](#11-testing) - [Load test](#12-load-test)
- [Assumptions](#13-assumptions) - [Known limitations](#14-known-limitations) - [Project layout](#15-project-layout)

---

## 1. The problem and what it does

A building operator has hundreds of machines and thousands of sensors. In practice the data is untrustworthy: sensors flatline,
report in the wrong unit, drop out for hours, or reset their counters, and a heat wave makes every chiller look sick. A naive
"threshold alert" system either floods people with false alarms or stays silent until something breaks.

Nectar Pulse answers three questions for a technician or manager: **which assets need attention, why, and what should I do about it.**

### Features

| Area | What it does |
|---|---|
| **Ingest** | JSON API and CSV upload. Maps vendor tags to metrics, converts units (degF, psi, bar, hp, ...), validates every row, and sends bad rows to a dead-letter table with a reason. One bad row never fails a batch. |
| **Health scoring** | Per-asset baselines (by run mode, hour of week, ambient temperature) plus a trained model. Output: a 0-100 health score, a band (good / watch / critical), the probability of failure within 72 h, estimated hours to failure, a confidence value, and the top factors behind the score. |
| **Honest states** | An asset that is not running (standby generator) or whose sensors cannot be trusted is shown as "not rated", never as a made-up score. |
| **Alerts and incidents** | One open alert per problem (enforced by the database). Severity only escalates. Warning and critical levels need the condition to persist, and clear with hysteresis, so a score hovering at a threshold cannot flap. Related alerts on a pump -> chiller -> air-handler chain are grouped into one incident. |
| **Work orders** | open -> assigned -> in progress -> closed, with optimistic locking so two people cannot silently overwrite each other. Priority comes from alert severity and asset criticality. Closing records a code and notes and resolves the alert. |
| **AI explanations** | For every alert: a plain-language summary, the likely cause, what to check, and the skills and tools needed. Written by Gemini when a key is configured, checked against the model's own evidence, and always falls back to a rule-based template. |
| **Dashboard (React)** | A "Start here" card that says what to do first, equipment grouped by health, a trend chart per asset, upcoming predicted failures, open work orders and problems. Written in plain language for non-technical staff, responsive, with loading, empty and error states. |
| **Asset register and CSV upload** | An admin can add and edit assets (API). Admins and managers can upload a readings CSV from the **Upload data** page and see how many rows were accepted and why others were set aside. |
| **Roles** | Admin, manager and technician, with building-level scoping enforced in SQL. |

---

## Screenshots

![Home: equipment grouped by urgency, with a "Start here" card](docs/home.png)

*Home: equipment grouped by urgency, with a "Start here" card*

![Problems: grouped alerts with plain-language "What to check"](docs/problems.png)

*Problems: grouped alerts with plain-language "What to check"*

![Equipment: every asset with its health score and status](docs/equipment.png)

*Equipment: every asset with its health score and status*

![Equipment detail: health trend with gaps where data was untrustworthy, and why the score is low](docs/asset.png)

*Equipment detail: health trend with gaps where data was untrustworthy, and why the score is low*

![Jobs: the repair work order flow](docs/jobs.png)

*Jobs: the repair work order flow*

---

## 2. Tech stack and why it was chosen

| Layer | Choice | Why |
|---|---|---|
| API | **FastAPI (async)** + Pydantic | Input validation and OpenAPI docs come from the same type hints. Async keeps ingest and dashboards responsive while the worker is busy. |
| Database | **MySQL 8.4** | Mature and well understood, and fully capable here. Daily `PARTITION BY RANGE` on raw readings gives cheap retention and fast time-range scans. Generated columns and unique indexes enforce "one open alert per problem" in the database, not just in code. |
| Queue | **Redis Streams** with consumer groups | At-least-once delivery, recovery of unacknowledged messages, a dead-letter stream after 5 attempts. Writes are idempotent, so redelivery is harmless. Redis also holds short-lived state (last-seen times, dirty sets, LLM cache and rate limit). |
| ML | **scikit-learn** (HistGradientBoosting) + **SHAP** | Strong on tabular data without a GPU, fast to train, and SHAP gives a per-prediction "why" for the explanation. |
| LLM | **Google Gemini (free tier)** with a template fallback | No paid key needed. The product works fully with no key at all. |
| Frontend | **React 18 + Vite**, hand-drawn SVG chart | No chart library to install or break. Plain CSS, no framework. |
| Packaging | **Docker Compose** | One command starts MySQL, Redis, API, worker and web. |
| Tests / CI | **pytest**, GitHub Actions | Backend tests run against a real MySQL and Redis. CI also builds the frontend. |

---

## 3. Architecture

```mermaid
flowchart LR
    subgraph Sources
        GW["Gateways / simulator"]
        CSV["CSV upload"]
    end

    GW -->|"POST /ingest/readings"| API
    CSV -->|"POST /ingest/csv"| API

    subgraph API["FastAPI (api)"]
        NORM["Normalise: tag map, unit convert, validate"]
        REST["REST API: auth, health, alerts, work orders, explain"]
    end

    NORM -->|"good rows"| RS[("Redis Stream readings.raw")]
    NORM -->|"bad rows"| DLQ[("dead_letters")]

    subgraph WORKER["Worker (worker)"]
        CONS["Stream consumer (group, retries, DLQ)"]
        ROLL["5-minute rollup"]
        SCORE["Scoring loop: baselines + features + model + rules"]
        ALERT["Alert engine and stale / gateway sweeps"]
    end

    RS --> CONS --> DB[("MySQL 8.4")]
    CONS --> ROLL --> DB
    ROLL --> SCORE
    SCORE -->|"health_snapshots"| DB
    SCORE --> ALERT -->|"alerts, incidents"| DB

    DB --> REST
    REST --> LLM["Gemini (optional) or rule template"]
    REST --> UI["React UI (nginx)"]
    UI -->|"/api"| REST
```

**How a reading becomes an action.** A reading arrives on the API, is normalised and queued. The worker writes it to a daily
partition and marks the asset "dirty". The scoring loop turns recent data into features, applies baselines, the model and the rule
layer, and stores a health snapshot. The alert engine compares snapshots to its thresholds and opens, escalates or resolves an
alert. A manager turns an alert into a work order, assigns it, and a technician works and closes it. Every state change is
written to an audit log.

Why a separate worker: scoring and rollups are CPU and database heavy. Keeping them out of the request path means a burst of
ingest never slows the dashboard, and the API stays stateless so it can be scaled.

---

## 4. Database (ER diagram)

```mermaid
erDiagram
    COMMUNITIES ||--o{ BUILDINGS : has
    BUILDINGS ||--o{ ASSETS : contains
    ASSETS ||--o{ ASSETS : "parent (failure cascades)"
    USERS }o--o{ BUILDINGS : "user_buildings (scope)"
    METRICS ||--o{ CHANNEL_MAPPINGS : "vendor tag maps to"
    METRICS ||--o{ ASSET_TYPE_PROFILES : "valid for type"
    ASSETS ||--o{ READINGS : produces
    METRICS ||--o{ READINGS : measures
    ASSETS ||--o{ READINGS_5M : "rolled up"
    ASSETS ||--o{ ASSET_MODES : "run / idle / off"
    ASSETS ||--o{ BASELINES : "per metric and mode"
    ASSETS ||--o{ HEALTH_SNAPSHOTS : scored
    MODEL_VERSIONS ||--o{ HEALTH_SNAPSHOTS : "scored by"
    ASSETS ||--o{ ALERTS : raises
    INCIDENTS ||--o{ ALERTS : groups
    ASSETS ||--o{ INCIDENTS : "root cause"
    ALERTS ||--o| WORK_ORDERS : "leads to"
    INCIDENTS ||--o{ WORK_ORDERS : groups
    USERS ||--o{ WORK_ORDERS : "assigned to"
    ASSETS ||--o{ WORK_ORDERS : "repaired by"
    WORK_ORDERS ||--o{ MAINTENANCE_EVENTS : records
    ASSETS ||--o{ MAINTENANCE_EVENTS : history
    USERS ||--o{ AUDIT_LOG : acts
    INGEST_BATCHES ||--o{ READINGS : "ingest_id"

    USERS {
        int id PK
        string email UK
        string password_hash
        enum role "admin, manager, technician"
        bool is_active
    }
    ASSETS {
        int id PK
        int building_id FK
        int parent_asset_id FK
        string asset_ref UK
        enum asset_type
        enum criticality "normal, life_critical"
        enum status
    }
    READINGS {
        int asset_id PK
        int metric_id PK
        datetime ts PK "daily partitions"
        double value
        enum quality "ok, suspect, bad"
    }
    HEALTH_SNAPSHOTS {
        bigint id PK
        int asset_id FK
        datetime ts
        double score "NULL = not rated"
        enum band "good, watch, critical, unknown"
        enum state "scored, not_exercised, sensor_fault"
        double p_fail
        double rul_hours
        double confidence
        json top_factors
    }
    ALERTS {
        bigint id PK
        int asset_id FK
        string fingerprint
        enum kind
        enum state "open, acknowledged, resolved"
        enum severity "info, warning, critical"
        int occurrence_count
        string open_fp UK "NULL once resolved"
    }
    WORK_ORDERS {
        bigint id PK
        int asset_id FK
        bigint alert_id FK
        int assignee_id FK
        enum state "open, assigned, in_progress, closed"
        enum priority "low, medium, high, critical"
        int version "optimistic lock"
        enum closure_code
    }
```

Notes on the design:

- **Raw readings** are partitioned by day and keyed `(asset_id, metric_id, ts)`. Re-delivery of a message is a no-op (first write wins).
- **`readings_5m`** is rebuilt from raw rows for the affected buckets, never incremented, so a crashed worker cannot double count. It only
  aggregates rows with `quality = 'ok'`, so suspect and bad readings never feed health scores.
- **`alerts.open_fp`** is a generated column that equals the fingerprint while an alert is open and is `NULL` once resolved. A UNIQUE index
  on it means the database itself refuses a second open alert for the same problem, even if two workers race. MySQL allows many NULLs in a
  unique index, so resolved history is unaffected.
- **`work_orders.version`** is the optimistic lock (see section 9).
- **`health_snapshots.score` is nullable** on purpose: "we cannot tell" is stored as `NULL` with band `unknown`, never as 100.
- Foreign keys everywhere a relationship exists; `ON DELETE CASCADE` only for pure join rows (`user_buildings`).
- Schema changes are Alembic migrations (`backend/alembic/versions`, 0001 to 0005). The API container runs `alembic upgrade head` on start.

---

## 5. Setup steps

### Prerequisites

- **Docker Desktop** (or Docker Engine + the Compose plugin), with about 4 GB of memory available.
- **Python 3.11 or newer** is only needed to run the simulator for the full demo dataset (step 4). Tests and the UI need nothing but Docker.
- Tested on Windows with Docker Desktop and PowerShell. On macOS/Linux the commands are the same except paths (`/` instead of `\`), `cp` instead of `copy`, and `$(pwd)` instead of `${PWD}`.

### 1. Clone and configure

```powershell
git clone https://github.com/Subhitcha04/nectar-pulse.git nectar-pulse
cd nectar-pulse
copy .env.example .env        # macOS/Linux: cp .env.example .env
```

Open `.env` and set `MYSQL_ROOT_PASSWORD`, `MYSQL_PASSWORD` and `JWT_SECRET` (a long random string). `GEMINI_API_KEY` is optional.
Keep `MYSQL_USER=nectar`: the init script grants that exact user access to the test database. See [section 6](#6-environment-variables).

### 2. Start everything

```powershell
docker compose up -d --build
```

This starts MySQL, Redis, the API (which runs the migrations), the worker, and the web UI. Wait about 30 seconds the first time, then check:

```powershell
docker compose ps                         # all services should be "running" / "healthy"
curl.exe http://localhost:8000/healthz    # {"status":"ok"} style response
```

### 3. Create the reference data and demo users

```powershell
docker compose exec api python -m seed.seed
```

Creates the community, buildings, 60 assets, metrics, vendor tag mappings and the three demo users. It is idempotent: running it twice is safe.

You can already sign in at **http://localhost:5173** (API docs at **http://localhost:8000/docs**). Without data the pages show their empty states.

### 4. Load the demo state (about 1 minute)

The repository ships a small saved state: the trained model (about 1 MB, `backend/models/`) and a compressed SQL dump
(`seed_data/demo_state.sql.gz`) with the baselines, 3,420 health snapshots over 14 days, and the alerts for the 60 simulated assets.
Raw sensor history is not needed to browse the app. Run both commands from the repository root (same on Windows, macOS and Linux):

```powershell
docker compose exec -T api python -m seed.seed
docker compose exec -T mysql sh -c 'MYSQL_PWD=$MYSQL_ROOT_PASSWORD mysql -uroot nectar < /var/lib/mysql-files/demo_reset.sql && gunzip -c /var/lib/mysql-files/demo_state.sql.gz | MYSQL_PWD=$MYSQL_ROOT_PASSWORD mysql -uroot nectar'
```

(The first command is idempotent and creates the reference data and demo users. The second is safe to repeat: it clears and refills
only the scoring and alert tables.) Reload http://localhost:5173 and sign in. The dump was made with `mysqldump --no-create-info
--complete-insert nectar model_versions baselines asset_modes health_snapshots incidents alerts`.

### 4b. Optional: rebuild the full dataset from scratch (takes a while: about 9 million rows)

The repository does not contain the generated dataset (about 250 MB); it ships only the trained model from the last full run. This step regenerates the data and retrains the model. The simulator is deterministic, so
the same command always produces the same data. Run these from the repository root, in order:

```powershell
# 4a. generate 90 days of physics-based history with injected failures, faults and outages
python -m venv .venv-sim
.\.venv-sim\Scripts\python.exe -m pip install -r simulator/requirements.txt      # macOS/Linux: .venv-sim/bin/python
.\.venv-sim\Scripts\python.exe -m simulator.run train --end 2026-12-14T10:00 --days 90

# 4b. bulk-load it into MySQL (LOAD DATA INFILE; also builds the 5-minute rollup)
.\.venv-sim\Scripts\python.exe -m simulator.to_mysql --parquet simulator/out/train.parquet --out seed_data
docker compose exec api python -m app.maintenance.partitions ensure --from 2026-09-15
docker compose exec -T mysql sh -c 'mysql -uroot -p$MYSQL_ROOT_PASSWORD nectar < /var/lib/mysql-files/load_history.sql'

# 4c. train and register the model (prints cross-validation and hold-out metrics)
New-Item -ItemType Directory -Force backend\models | Out-Null     # macOS/Linux: mkdir -p backend/models
docker compose run --rm --no-deps -v "${PWD}\simulator\out:/data:ro" -v "${PWD}\backend\models:/app/models" api python -m app.ml.train --truth /data/ground_truth.csv

# 4d. the model file is baked into the images, so rebuild, then write 14 days of score history and replay alerts
docker compose up -d --build api worker
docker compose exec api python -m app.ml.service backfill --days 14 --step-h 6
docker compose exec api python -m app.alerts.engine replay 72
```

A PowerShell script that runs all of the above is in `scripts/load-demo-data.ps1`.

Refresh the UI. The dataset ends on 2026-12-14, so the Home page shows data as "checked N days ago", and the system raises stale-sensor
notes for it: that is expected for a static demo (see [limitations](#14-known-limitations)). Expected result: a few assets in
critical or watch (for example `EL-B3-02` and `PU-B2-02`), most running fine, and standby generators shown as "on standby".

### 5. Run the tests

```powershell
docker compose run --rm --no-deps api python -m pytest -q
```

One command, runs against a separate `nectar_test` database (created by `docker/mysql/init.sql`), does not touch demo data. Expected:
all tests pass.

### Other useful commands

| Task | Command |
|---|---|
| Follow logs | `docker compose logs -f api worker` |
| Stop | `docker compose down` |
| Wipe everything (database volume too) | `docker compose down -v` |
| Dev mode with auto-reload | `docker compose -f docker-compose.yml -f docker-compose.dev.yml up -d --build` |
| Frontend only, hot reload | `cd frontend; npm ci; npm run dev` (proxies `/api` to localhost:8000) |

---

## 6. Environment variables

Defined in `.env` (copy from `.env.example`). Nothing secret is committed; `.env` is git-ignored.

| Variable | Required | Default | Purpose |
|---|---|---|---|
| `MYSQL_ROOT_PASSWORD` | yes | - | MySQL root password (container init and the demo-data load). |
| `MYSQL_DATABASE` | yes | `nectar` | Application database name. |
| `MYSQL_USER` | yes | `nectar` | Application user. Leave as `nectar` (the init script grants it the test database). |
| `MYSQL_PASSWORD` | yes | - | Application user password. No default on purpose. |
| `MYSQL_HOST` | no | `127.0.0.1` | Database host. Docker Compose overrides it to `mysql` inside the network. |
| `MYSQL_PORT` | no | `3306` | Database port. |
| `REDIS_URL` | no | `redis://127.0.0.1:6379/0` | Redis connection. Compose overrides it to `redis://redis:6379/0`. |
| `JWT_SECRET` | yes | - | Signing key for tokens. Use a long random string (`python -c "import secrets; print(secrets.token_urlsafe(48))"`). |
| `JWT_ALGORITHM` | no | `HS256` | Token signing algorithm. |
| `ACCESS_TOKEN_MINUTES` | no | `15` | Access-token lifetime. |
| `REFRESH_TOKEN_DAYS` | no | `7` | Refresh-token lifetime. |
| `CORS_ORIGINS` | no | `http://localhost:5173` | Comma-separated browser origins allowed to call the API. |
| `GEMINI_API_KEY` | no | empty | Enables LLM-written explanations. Empty means the rule-based template is used. Free keys: https://aistudio.google.com/apikey |
| `GEMINI_MODEL` | no | `gemini-2.0-flash` | Gemini model name. |
| `LLM_RPM` | no | `10` | Maximum Gemini calls per minute (the free tier allows about 15). |

---

## 7. Demo login for each role

Created by `python -m seed.seed`. Open http://localhost:5173.

| Role | Email | Password | Can do |
|---|---|---|---|
| **Admin** | `admin@nectardemo.com` | `Admin#12345` | Everything, across all buildings: manage users and their building access, ingest data, resolve alerts, create, assign and close work orders. |
| **Manager** | `manager@nectardemo.com` | `Manager#12345` | Buildings 1 to 3. View health and alerts, ingest readings, acknowledge and resolve alerts, create and assign work orders, close any work order, list staff, request recommendations. |
| **Technician** | `tech@nectardemo.com` | `Tech#12345` | Buildings 1 to 3. View health and alerts, acknowledge alerts, see "Your jobs", and start or close only the work orders assigned to them. |

Public sign-up (`POST /auth/signup`) always creates a technician with **no buildings**, so a new account sees nothing until an admin
assigns buildings. A role can never be chosen by the person signing up.

Things to try:
1. As **manager**: open Problems, tap one, read "What to check", press *Create a repair job*, then in Jobs give it to the technician.
2. As **technician**: open Home, see the job under "Your jobs", *Start the job*, then *Finish the job* with a note.
3. As **admin**: create a user and assign buildings with the API (`POST /users`, `PUT /users/{id}/buildings`).
4. Open the same job in two browser windows and assign it in both: the second gets a clear "someone else changed this" message.

---

## 8. API documentation

Interactive docs (Swagger UI with request/response schemas): **http://localhost:8000/docs**. This section is the human-readable summary.

**Base URL** `http://localhost:8000` (the web UI proxies it at `/api`). **Auth** `Authorization: Bearer <access_token>`. Access tokens live
15 minutes; renew with the refresh token.

**Error format.** Every error has the same shape:

```json
{ "error": { "code": "VERSION_CONFLICT", "message": "Work order was changed by someone else", "details": { "current_version": 3, "current_state": "assigned" } } }
```

| Status | Typical codes |
|---|---|
| 401 | `UNAUTHENTICATED`, `INVALID_CREDENTIALS`, `INVALID_TOKEN` |
| 403 | `FORBIDDEN` (role not allowed) |
| 404 | `NOT_FOUND` (also returned for something outside your buildings, so existence is not leaked) |
| 409 | `EMAIL_EXISTS`, `VERSION_CONFLICT`, `invalid_transition`, `WORK_ORDER_EXISTS` |
| 413 | `PAYLOAD_TOO_LARGE` |
| 422 | `VALIDATION_ERROR` (with a per-field `details` list), `UNKNOWN_BUILDING`, `CSV_ENCODING` |
| 500 | `INTERNAL_ERROR` (logged, nothing internal is leaked) |

Roles below: **A** admin, **M** manager, **T** technician. "Scoped" means results are limited to the caller's buildings.

### Auth and users

| Method and path | Roles | Description |
|---|---|---|
| `POST /auth/signup` | public | `{email, password (8-64), full_name}`. Creates a technician with no buildings. |
| `POST /auth/login` | public | `{email, password}` returns `{access_token, refresh_token}`. Same error for unknown email and wrong password, same response time. |
| `POST /auth/refresh` | public | `{refresh_token}` returns new tokens. A refresh token cannot be used as an access token. |
| `GET /auth/me` | any | The signed-in user. |
| `GET /users` | A | List users. |
| `POST /users` | A | Create a user with a role and buildings. |
| `PUT /users/{id}/buildings` | A | Replace a user's building access. |
| `GET /buildings` | any | Buildings visible to the caller. |

### Assets and health

| Method and path | Roles | Description |
|---|---|---|
| `GET /assets` | any, scoped | Query `building_id`, `asset_type`, `limit` (1-200), `offset`. |
| `GET /assets/{id}` | any, scoped | One asset. |
| `POST /assets` | A | Register an asset: `building_id, asset_ref, name, asset_type, make, model, install_date, location` (+ optional `criticality, rated_power_kw, parent_asset_id`). `201`; a duplicate `asset_ref` is `409 ASSET_REF_EXISTS`; a parent must be in the same building and must not create a loop. Written to the audit log. |
| `PATCH /assets/{id}` | A | Change `name, make, model, location, criticality, status, rated_power_kw, parent_asset_id`. `asset_ref` and `asset_type` are fixed after creation because the simulator, CSV files and vendor mappings use them. |
| `GET /health/summary` | any, scoped | Latest snapshot per asset, worst first, plus counts per band. Query `building_id`. Includes `score`, `band`, `state`, `confidence`, `p_fail`, `rul_hours`. |
| `GET /assets/{id}/health` | any, scoped | Latest snapshot, the last real score if the latest could not be scored, and data freshness (`stale`, `age_minutes`). |
| `GET /assets/{id}/health/history` | any, scoped | Score history. Query `hours` (default 168, max 1440), `limit`. Unscored periods are `score: null` so charts show gaps. |
| `GET /assets/{id}/maintenance` | any, scoped | Maintenance events. Query `limit`. |
| `GET /model` | any | The active model version and its evaluation metrics. |

### Alerts and incidents

| Method and path | Roles | Description |
|---|---|---|
| `GET /alerts` | any, scoped | Query `state` (`open`, `acknowledged`, `resolved`, or `active` = open + acknowledged), `severity`, `kind`, `building_id`, `asset_id`, `limit` (1-500). |
| `GET /alerts/{id}` | any, scoped | One alert. |
| `POST /alerts/{id}/acknowledge` | A, M, T | open -> acknowledged. Audited. |
| `POST /alerts/{id}/resolve` | A, M | Resolve. Audited. |
| `GET /alerts/{id}/explanation` | any, scoped | Summary, likely cause, checks, skills and tools. Query `llm=true` to allow Gemini. `source` says `llm` or `template`. |
| `GET /incidents`, `GET /incidents/{id}` | any, scoped | Alerts grouped by a shared cause, with the root asset. |

An invalid transition (for example resolving an already resolved alert) returns `409 invalid_transition`.

### Work orders

| Method and path | Roles | Description |
|---|---|---|
| `POST /work-orders` | A, M | Create from an alert: `{alert_id}`. Priority is derived from severity and asset criticality. Acknowledges the alert. `409 WORK_ORDER_EXISTS` if one is already open for it. |
| `GET /work-orders` | any, scoped | Query `state` (also `active`), `mine=true`, `assignee_id`, `asset_id`, `limit` (1-500). |
| `GET /work-orders/{id}` | any, scoped | Detail with its event timeline and audit entries. |
| `POST /work-orders/{id}/assign` | A, M | `{assignee_id, version}`. |
| `POST /work-orders/{id}/start` | A, M, assignee | `{version}`. assigned -> in progress. |
| `POST /work-orders/{id}/close` | A, M, assignee | `{closure_code, closure_notes, version}`. Codes: `fixed`, `false_alarm`, `sensor_fault`, `not_reproduced`. `fixed` needs notes of at least 10 characters. |
| `POST /work-orders/{id}/recommendations` | A, M | Skills and tools for this job (LLM or template). Audited. |
| `GET /staff` | A, M | Assignable staff. Query `building_id`. |

Every mutating call carries the `version` the client last saw. If someone else changed the order first, the response is
`409 VERSION_CONFLICT` with the current state, and nothing is overwritten.

### Ingest

| Method and path | Roles | Description |
|---|---|---|
| `POST /ingest/readings` | A, M | `{source: "api", readings: [{asset_ref, raw_tag, ts, value, vendor?, unit?}]}`, up to 5,000 rows. Returns `202` with `{batch_id, accepted, rejected, unit_overrides, reasons, errors}`. |
| `POST /ingest/csv` | A, M | Raw CSV body (`Content-Type: text/csv`, up to 50 MB, UTF-8). Columns `asset_ref, raw_tag, ts, value` and optional `vendor, unit`. Same response. |

Rows are accepted or rejected **individually**. Reject reasons: `MALFORMED_ROW`, `UNKNOWN_ASSET`, `UNKNOWN_TAG`,
`METRIC_NOT_FOR_ASSET_TYPE`, `BAD_TIMESTAMP`, `FUTURE_TIMESTAMP` (more than 5 minutes ahead), `TOO_OLD` (more than 14 days),
`NON_NUMERIC` (NaN, infinity, booleans), `UNIT_MISMATCH`. Managers can only ingest for their own buildings; an out-of-scope asset
is reported as `UNKNOWN_ASSET`.

### Example

```powershell
# sign in (curl.exe on Windows needs the escaped quotes)
curl.exe -s -X POST http://localhost:8000/auth/login -H "Content-Type: application/json" -d '{\"email\":\"manager@nectardemo.com\",\"password\":\"Manager#12345\"}'

# use the token
curl.exe -s http://localhost:8000/health/summary -H "Authorization: Bearer <access_token>"
curl.exe -s "http://localhost:8000/alerts?state=active" -H "Authorization: Bearer <access_token>"
```

---

## 9. Business rules and edge cases (enforced on the server)

All of these are enforced in the API, worker and database, not only in the UI. "E-numbers" refer to the edge-case list in the project brief.

| Rule | How it is handled |
|---|---|
| **Flatlined / stuck sensor** (E1, E2) | Detected and excluded from scoring; the snapshot notes it. If too little trustworthy data is left the asset becomes `sensor_fault`, not a guess. |
| **Bad and suspect readings** (E3, E5) | Stored with `quality` flags. The 5-minute rollup uses `quality = 'ok'` only. A row declaring a different unit than the tag (degF on a degC tag) is converted and flagged. |
| **Impossible readings** (E3) | A value outside the asset type's physical range (a negative temperature on a running chiller) is stored as `quality = 'bad'`, kept out of scoring, and raises one grouped `out_of_range` alert per asset and metric: 2 readings in 15 minutes is a warning, 5 is critical, and it clears after 30 quiet minutes. A single glitch pages nobody. Backfilled data never alerts. |
| **Standby equipment that has not run** (E7) | State `not_exercised`, score `NULL`. Judged by readiness (8 days without a test run) and fuel level (warning under 20 percent, critical under 10, clears at 25) instead of health. |
| **Backfilled / late data** (E8) | Scored, but never raises alerts (older than 15 minutes on arrival). Old data cannot page anyone. |
| **Duplicate delivery** | Redelivered stream messages are idempotent (`ON DUPLICATE KEY` no-op). Unprocessable messages go to a dead-letter stream after 5 attempts. |
| **Duplicate alerts** (E10) | One open alert per fingerprint, enforced by a UNIQUE index on a generated column. Races are caught on the IntegrityError and counted as an occurrence. Severity only escalates while open; acknowledged alerts keep absorbing occurrences. |
| **Heat wave is not a fault** (E11) | Baselines include an ambient-temperature slope and hour-of-week profile. |
| **Cascading failures** (E12) | Open alerts on one pump -> chiller -> air-handler chain become one incident, rooted at the most upstream asset. |
| **Counter resets** (E16) | A runtime counter that goes backwards is noted, not read as negative run time. |
| **Alert flapping** | Warning needs a score under 70 for 30 minutes, critical under 40 for 15 minutes. Resolve needs 30 minutes at 75 or above. A score hovering at 70 does not flap. |
| **Stale sensors and gateway outage** | 15 minutes silent is a warning, 60 minutes critical. If 3 or more assets (and at least half of a building's live assets) go silent at once, one gateway alert is raised and the per-asset alerts are suppressed. Old data does not raise a fake outage. |
| **Novel faults the model never saw** (E23) | A rule layer (robust z-scores sustained over 6 h and 24 h) runs next to the model: `p = max(p_model, p_rule)`, with the rule probability capped at 0.8. |
| **Work-order concurrency** (E21) | Optimistic locking: `UPDATE ... WHERE id = ? AND version = ?`. The loser gets `409 VERSION_CONFLICT` with the current state. A test fires two simultaneous assigns and requires exactly one 200 and one 409. |
| **Work-order state machine** | open -> assigned -> in progress -> closed. Closed is final. Illegal transitions return 409. |
| **Closing rules** | `fixed` needs notes of at least 10 characters. Closing resolves the linked alert, except `not_reproduced`, which leaves it acknowledged. Creating a work order acknowledges its alert. |
| **Who may act** | Technicians may only start or close work orders assigned to them. Resolving alerts and creating or assigning work orders are admin/manager only. |
| **Building scope** | Enforced in SQL. Out-of-scope reads return 404, so a technician cannot discover that another building's asset exists. Roles are read from the database, not the token, so a demotion takes effect immediately. |
| **Input validation** | Pydantic on every body and query (lengths, ranges, enums, email). Validation errors list each bad field. Per-row validation on ingest. |
| **Auth hardening** | bcrypt in a worker thread (does not block the event loop), a dummy hash for unknown emails (no user enumeration by timing), short-lived access tokens, a `type` claim so a refresh token cannot be used as an access token. |
| **Secrets** | None in code. Configuration comes from the environment; the Gemini key is sent in a header, never in a URL, so it cannot leak into logs. |
| **Audit trail** | Alert and work-order state changes, and recommendation requests, are written to `audit_log` with the actor and the diff. |

---

## 10. AI implementation

The AI solves a concrete problem: telling operators which assets will fail soon and what to do about it, from data they cannot trust.

**Prediction (trained model).**
- Features come from per-asset baselines (by run mode and hour of week, with an ambient slope; a peer baseline for assets with little history).
- A HistGradientBoosting classifier predicts failure within 72 hours; a regressor estimates remaining hours. SHAP provides the top factors.
- Evaluation avoids leakage by holding out whole assets (leave-asset-out cross validation) plus a time hold-out:

| Metric | Result |
|---|---|
| Leave-asset-out CV ROC-AUC | 0.989 |
| Leave-asset-out CV PR-AUC | 0.872 |
| Remaining-useful-life error (MAE) | 17.6 hours |
| Strong failure events caught | 8 of 8, median 71 h before failure |
| False-alarm rate | 0.0007 |
| Time hold-out ROC-AUC | 0.999 (4 of 6 events detected; the 2 missed are standby generators with almost no run hours, reported as not rated) |

These numbers are on simulated data with injected failures (there is no public labelled dataset for this exact fleet), so they show the
pipeline works end to end, not real-world accuracy. The simulator's answer key is used only to build training labels, never at scoring time.

**Explanations (LLM, optional).**
- Gemini receives only the model's factors and numbers for that alert, and must say which factors it used.
- **Grounding guard:** if the answer cites a factor we did not provide, it is rejected and the template is used. Facts (score, probability, hours) are stamped in by our code, not written by the model.
- **Fails gracefully:** no key, no network, rate limit, timeout, bad JSON or a failed guard all end in a deterministic rule-based template, so the feature always works. The response says which path produced it (`source: llm` or `template`).
- Answers are cached for 6 hours and limited to 10 calls a minute, so refreshing a page never burns the free quota.

---

## 11. Testing

```powershell
docker compose run --rm --no-deps api python -m pytest -q
```

Unit tests cover the core business logic (normaliser and unit conversion, alert state machine, work-order rules and priority, LLM
grounding guard and fallback, security helpers, vendor-mapping drift) and API tests exercise real flows against MySQL and Redis (auth and
role access, ingest, the MySQL sink and worker consumer, alerts, work orders including a two-writer race, explanations). The
frontend build runs in CI. GitHub Actions (`.github/workflows/ci.yml`) runs the backend tests with MySQL 8.4 and Redis services, and builds the frontend.

---

## 12. Load test

Locust, 90-second runs, everything on one laptop under Docker Desktop (load generator, API, worker, MySQL and Redis share the same CPU).
Run it with `pip install locust` then `locust -f loadtest/locustfile.py --headless -u 60 -r 10 -t 90s --host http://localhost:8000`, and
clean up afterwards with `.\loadtest\cleanup.ps1`.

| Metric | 20 users | 60 users | Target |
|---|---|---|---|
| Read endpoints p95 | 160-360 ms | 640-1300 ms | under 300 ms |
| Ingest 500-row batch p95 | 260 ms | 950 ms | under 1000 ms |
| Ingest throughput | about 2,700 readings/s | about 3,800 readings/s | over 1,000 |
| Failures | 0 % | 0 % | 0 % |
| Stream backlog 30 s after the run | 44,500 | 222,000 | 0 within 60 s |

Honest reading: ingest and error targets are met. Read latency is only roughly met at light load and missed at 60 users. The backlog target is
missed: the API accepts about 3,800 readings/s but the worker drains about 1,200 to 1,700/s, so a sustained burst queues up (nothing is lost; it
drained to zero afterwards). During the runs the worker sat near 100 percent CPU and MySQL at 110 to 140 percent while the API stayed under 100 percent,
so the limit is the worker's MySQL write rate, not the API. A real deployment would put MySQL and the worker on separate hosts and batch or parallelise the worker inserts.

---

## 13. Assumptions

- **Data is simulated.** No real building feed was available, so a physics-based simulator produces the fleet (60 assets, 6 buildings) with injected failures, sensor faults and gateway outages. It is deterministic: same seed and `--end` give identical files.
- **One organisation (community).** Multi-tenant isolation beyond building scope is out of scope.
- **Time is UTC** end to end (the database and every connection are forced to UTC). The UI shows the browser's local time.
- **Vendor tags** are mapped through a `channel_mappings` table seeded for a few vendors. A new vendor needs a new mapping, not code.
- **Failure horizon is 72 hours**, and health bands are good at 70 or above, watch from 40 to 69, critical under 40. These were chosen so a 30 percent failure risk is already "watch".
- **Standby generators** are judged by a weekly test run and fuel level, not by a learned model (too few run hours to learn from).
- **Recommendations** for skills and tools are per asset type (template) or LLM-written; they are not learned from past work orders.
- **Roles** are fixed (admin, manager, technician). A manager and technician see the buildings an admin assigns them.
- **Alerts do not create work orders by themselves.** A manager turns an alert into a work order with one click, so a person approves every dispatch. This avoids a flood of orders from a noisy sensor.
- **Gemini free tier** is the only external service, and it is optional.

---

## 14. Known limitations

- **Static demo data.** The dataset ends on 2026-12-14, so assets show as stale as real time passes. New stale or gateway alerts only start when the silence is within 2 hours, so old data does not raise a fake outage. A live replay of the demo failures (`python -m simulator.run live`) exists but is not wired into the dashboard.
- **Alert kind not implemented:** `energy`. Health, out-of-range, sensor (stale, stuck), gateway, readiness and fuel alerts are implemented.
- **One model, trained offline.** Retraining needs `app.ml.train` and an image rebuild (the model file is baked into the image). There is no scheduled retraining or drift monitoring.
- **Simulated accuracy.** The reported metrics are on synthetic data and will not transfer unchanged to a real fleet. One asset (`CH-B2-02`) sits at "watch" with no injected failure behind it; this is a visible false positive.
- **Worker throughput.** The worker writes about 1,200 to 1,700 readings/s on a laptop, below the API's ingest rate (see load test). Scale with `docker compose up -d --scale worker=3` and move MySQL off the same host.
- **No refresh-token revocation list.** Logging out clears the browser's tokens; a stolen refresh token stays valid until it expires (7 days).
- **No rate limiting on login.** Passwords are hashed with bcrypt and error responses do not reveal which emails exist, but repeated guessing is not throttled.
- **Frontend is JavaScript without automated UI tests.** It is checked by the CI build and by manual walkthroughs.
- **Tested on Docker Desktop for Windows.** Linux and macOS should behave the same but were not run.

---

## 15. Project layout

```
backend/
  app/
    api/v1/        routers: auth, users, buildings, assets, ingest, health, alerts, workorders, explain, staff
    core/          config, db engine, auth deps (roles, building scope), error handlers
    ingest/        normaliser, reference data, queue service
    worker/        stream consumer, rollup, loops (scoring, alerts)
    ml/            features, baselines, model, training, scoring service, SHAP factors
    alerts/        pure rules (state machine) and the engine
    workorders/    state machine and priority rules
    llm/           grounded explanations, template fallback
    models/, schemas/   SQLAlchemy models and Pydantic schemas
  alembic/versions/  migrations 0001-0005
  seed/            reference data and demo users
  tests/           unit/ and api/
frontend/          React + Vite app (nginx image for production)
simulator/         deterministic fleet simulator and MySQL bulk loader
loadtest/          Locust file and cleanup script
scripts/           load-demo-data.ps1
docker/            MySQL init script
docker-compose.yml, docker-compose.dev.yml, .env.example, .github/workflows/ci.yml
```