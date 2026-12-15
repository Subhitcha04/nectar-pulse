from fastapi import FastAPI
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import JSONResponse
from sqlalchemy import text

from app.api.v1 import alerts, assets, auth, buildings, explain, health, ingest, staff, users, workorders
from app.core.config import settings
from app.core.db import engine
from app.core.errors import register_error_handlers
from app.core.redis_client import redis_client


def create_app() -> FastAPI:
    app = FastAPI(title="Nectar Pulse API", version="0.1.0")
    app.add_middleware(
        CORSMiddleware,
        allow_origins=[o.strip() for o in settings.cors_origins.split(",") if o.strip()],
        allow_methods=["*"],
        allow_headers=["*"],
    )
    register_error_handlers(app)

    for r in (auth.router, users.router, buildings.router, assets.router, health.router, alerts.router, workorders.router, explain.router, staff.router, ingest.router):
        app.include_router(r)

    @app.get("/healthz", tags=["ops"])
    async def healthz():
        status = {"db": "ok", "redis": "ok"}
        try:
            async with engine.connect() as conn:
                await conn.execute(text("SELECT 1"))
        except Exception:
            status["db"] = "down"
        try:
            await redis_client.ping()
        except Exception:
            status["redis"] = "down"
        healthy = all(v == "ok" for v in status.values())
        return JSONResponse(status, status_code=200 if healthy else 503)

    return app


app = create_app()
