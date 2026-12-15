"""python -m app.worker.main   (docker compose service `worker`; scale with `--scale worker=3`)
Workers never run migrations (only the api service does). With the mysql sink the worker also runs two
background loops: the debounced 5-minute rollup, the health scoring loop, and the hourly partition maintenance (add future days,
drop expired ones; a MySQL named lock keeps several workers from running the DDL together)."""
import asyncio
import logging
import os
import signal
import socket

from app.core.redis_client import GROUP_INGEST, STREAM_DLQ, STREAM_RAW, redis_client
from app.worker.consumer import StreamConsumer
from app.worker.sinks import build_sink


async def main() -> None:
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(name)s: %(message)s")
    sink_name = os.environ.get("WORKER_SINK", "null")
    name = f"{socket.gethostname()}-{os.getpid()}"
    consumer = StreamConsumer(
        redis_client, STREAM_RAW, GROUP_INGEST, name, build_sink(sink_name), STREAM_DLQ,
        batch=int(os.environ.get("WORKER_BATCH", "1000")),
        min_idle_ms=int(os.environ.get("WORKER_RETRY_IDLE_MS", "5000")),
        max_attempts=int(os.environ.get("WORKER_MAX_ATTEMPTS", "5")),
    )
    stop = asyncio.Event()
    loop = asyncio.get_running_loop()
    for sig in (signal.SIGTERM, signal.SIGINT):     # docker stop -> finish the current batch, then exit
        loop.add_signal_handler(sig, stop.set)
    logging.getLogger("worker").info("consumer %s started, sink=%s", name, sink_name)
    sink = consumer.sink
    background = []
    if hasattr(sink, "rollup_loop"):
        background.append(asyncio.create_task(sink.rollup_loop(stop)))
    if sink_name == "mysql":
        from app.maintenance.partitions import maintenance_loop     # lazy: the null worker needs no DB engine
        background.append(asyncio.create_task(maintenance_loop(stop)))
        if os.environ.get("SCORING_ENABLED", "1") != "0":
            from app.ml.service import scoring_loop                     # lazy: pulls in pandas/sklearn/shap only where needed
            background.append(asyncio.create_task(scoring_loop(stop)))
        from app.alerts.engine import alerts_loop                       # stale/gateway every minute, readiness/fuel hourly
        background.append(asyncio.create_task(alerts_loop(stop)))
    await consumer.run(stop)
    if background:
        await asyncio.gather(*background)           # each loop notices `stop`; the rollup does one last flush
    await redis_client.aclose()


if __name__ == "__main__":
    asyncio.run(main())