from collections.abc import AsyncIterator

from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker, create_async_engine

from app.core.config import settings

# Every connection is forced to UTC. Without this, FROM_UNIXTIME()/UNIX_TIMESTAMP() (used for the
# 5-minute buckets) silently shift by the server's local zone.
UTC_INIT = "SET time_zone='+00:00'"

engine = create_async_engine(
    settings.async_database_url,
    pool_pre_ping=True,          # drop dead connections after a MySQL restart
    pool_size=10,
    max_overflow=10,
    connect_args={"init_command": UTC_INIT},
)

# expire_on_commit=False: after commit() the objects stay readable. With async, touching an expired
# attribute triggers a lazy load -> MissingGreenlet error.
SessionLocal = async_sessionmaker(engine, expire_on_commit=False)


async def get_session() -> AsyncIterator[AsyncSession]:
    """One session per request. Routes call `await session.commit()` themselves (explicit > magic).
    PITFALL: never share one AsyncSession across asyncio.gather() tasks."""
    async with SessionLocal() as session:
        yield session
