"""A sink receives a batch of (stream_id, fields) and either returns (all handled) or raises.
Raise PermanentError for a message that can never succeed, anything else is retried.
NullSink parses + counts (plumbing/throughput tests); MySQLSink is the real one (WORKER_SINK=mysql)."""
from typing import Protocol

from app.worker.messages import parse_message


class Sink(Protocol):
    async def write(self, msgs: list[tuple[str, dict]]) -> None: ...


class NullSink:
    def __init__(self) -> None:
        self.count = 0

    async def write(self, msgs: list[tuple[str, dict]]) -> None:
        for _id, fields in msgs:
            parse_message(fields)       # validates the format; raises PermanentError if malformed
        self.count += len(msgs)


def build_sink(name: str) -> Sink:
    if name == "null":
        return NullSink()
    if name == "mysql":
        from app.worker.mysql_sink import MySQLSink    # lazy: the null worker needs no DB engine
        return MySQLSink()
    raise SystemExit(f"unknown WORKER_SINK {name!r}")
