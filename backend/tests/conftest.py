import os
import re
from pathlib import Path

# MUST happen before any `app` import: settings are read once at import time.
# Tests always use the separate nectar_test database, never the demo data.
os.environ["MYSQL_DATABASE"] = "nectar_test"
os.environ.setdefault("JWT_SECRET", "test-secret-test-secret-test-secret")
os.environ.setdefault("MYSQL_PASSWORD", "change-me")
# Redis db 15 for tests, so test readings never land in the dev stream (db 0) that the real worker consumes.
_url = re.sub(r"/\d+$", "", os.environ.get("REDIS_URL", "redis://127.0.0.1:6379/0"))
os.environ["REDIS_URL"] = _url + "/15"

import pytest  # noqa: E402
from alembic import command  # noqa: E402
from alembic.config import Config  # noqa: E402
from httpx import ASGITransport, AsyncClient  # noqa: E402

ROOT = Path(__file__).resolve().parent.parent


@pytest.fixture(scope="session", autouse=True)
def _database():
    """Migrate the test DB to head and seed it once per test session (both are idempotent)."""
    cfg = Config(str(ROOT / "alembic.ini"))
    cfg.set_main_option("script_location", str(ROOT / "alembic"))
    command.upgrade(cfg, "head")
    from seed.seed import run

    run()
    import redis

    redis.from_url(os.environ["REDIS_URL"]).flushdb()   # clean queue for the session (db 15 only)


@pytest.fixture
async def client():
    from app.main import app

    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as c:
        yield c
