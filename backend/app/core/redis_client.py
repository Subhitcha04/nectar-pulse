import redis.asyncio as aioredis

from app.core.config import settings

# Named redis_client.py (not redis.py) so nobody ever shadows the real `redis` package.
STREAM_RAW = "readings.raw"
STREAM_DLQ = "readings.dlq"
GROUP_INGEST = "ingest"
DIRTY_SET = "scoring:dirty"        # assets that received new data (S4 adds, S6 pops)
BACKFILL_SET = "scoring:backfill"  # assets whose new data is old (>15 min): score it, but don't alert (E8)

redis_client = aioredis.from_url(settings.redis_url, decode_responses=True)
