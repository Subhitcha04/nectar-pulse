import asyncio
import csv
import io
import time
from collections import Counter
from typing import Any, Literal

from fastapi import APIRouter, Depends, Request
from pydantic import BaseModel, Field
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.db import get_session
from app.core.deps import building_scope, require_role
from app.core.errors import AppError
from app.ingest import service
from app.ingest.normalizer import MALFORMED_ROW, NON_NUMERIC, Reject, normalize
from app.ingest.refdata import RefData, get_refdata
from app.models.user import User

router = APIRouter(prefix="/ingest", tags=["ingest"])

MAX_API_BATCH = 5000
MAX_CSV_BYTES = 50 * 1024 * 1024
CSV_REQUIRED = ("asset_ref", "raw_tag", "ts", "value")


class ReadingsIn(BaseModel):
    source: Literal["api"] = "api"
    # list[Any], not list[Reading]: one malformed row must be rejected on its own, not 422 the whole batch
    readings: list[Any] = Field(min_length=1)


class IngestResult(BaseModel):
    batch_id: int
    accepted: int
    rejected: int
    unit_overrides: int = 0
    reasons: dict[str, int]
    errors: list[dict]


def _finish(batch_id, accepted, rejected_n, reasons, errors) -> IngestResult:
    return IngestResult(
        batch_id=batch_id, accepted=len(accepted), rejected=rejected_n,
        unit_overrides=sum(1 for a in accepted if a[4]), reasons=dict(reasons), errors=errors,
    )


@router.post("/readings", response_model=IngestResult, status_code=202)
async def ingest_readings(
    body: ReadingsIn,
    user: User = Depends(require_role("admin", "manager")),
    scope: list[int] | None = Depends(building_scope),
    session: AsyncSession = Depends(get_session),
):
    if len(body.readings) > MAX_API_BATCH:
        raise AppError(413, "PAYLOAD_TOO_LARGE", f"At most {MAX_API_BATCH} readings per request")
    ref = await get_refdata(session)
    now_ms = int(time.time() * 1000)
    scope_set = None if scope is None else set(scope)

    accepted: list[tuple] = []
    reasons: Counter = Counter()
    errors: list[dict] = []
    dlq: list[tuple[str, dict, str]] = []
    rejected_n = 0
    for i, row in enumerate(body.readings):
        res = normalize(row, ref, now_ms, scope_set)
        if isinstance(res, Reject):
            rejected_n += 1
            reasons[res.reason] += 1
            if len(errors) < service.MAX_ERRORS_IN_RESPONSE:
                errors.append({"index": i, "reason": res.reason, "detail": res.detail})
            if len(dlq) < service.MAX_DLQ_PER_BATCH:
                dlq.append((f"api:{i}", row if isinstance(row, dict) else {"raw": str(row)[:500]},
                            f"{res.reason}: {res.detail}"))
        else:
            accepted.append(res)

    batch_id = await service.open_batch(session, "api", user.id)
    await service.enqueue(accepted, batch_id)            # raises 503 -> nothing is committed
    await service.close_batch(session, batch_id, len(accepted), rejected_n, reasons, errors, dlq)
    await session.commit()
    return _finish(batch_id, accepted, rejected_n, reasons, errors)


def _parse_csv(text: str, ref: RefData, now_ms: int, scope: set[int] | None):
    """CPU-bound, so it runs in a worker thread (keeps the event loop free for other requests)."""
    reader = csv.reader(io.StringIO(text))
    try:
        header = [h.strip().lower() for h in next(reader)]
    except StopIteration:
        raise AppError(422, "CSV_EMPTY", "The file is empty")
    missing = [c for c in CSV_REQUIRED if c not in header]
    if missing:
        raise AppError(422, "CSV_BAD_HEADER", "Missing required columns", {"missing": missing, "found": header})
    ix = {c: header.index(c) for c in header}
    accepted: list[tuple] = []
    reasons: Counter = Counter()
    errors: list[dict] = []
    dlq: list[tuple[str, dict, str]] = []
    rejected_n = 0

    def reject(line, reason, detail, row):
        nonlocal rejected_n
        rejected_n += 1
        reasons[reason] += 1
        if len(errors) < service.MAX_ERRORS_IN_RESPONSE:
            errors.append({"line": line, "reason": reason, "detail": detail})
        if len(dlq) < service.MAX_DLQ_PER_BATCH:
            dlq.append((f"csv:{line}", {"line": line, "row": row}, f"{reason}: {detail}"))

    for row in reader:
        line = reader.line_num
        if not row or not any(c.strip() for c in row):
            continue                                       # blank line: ignore silently
        if len(row) != len(header):                        # E4: truncated / extra-comma row
            reject(line, MALFORMED_ROW, f"expected {len(header)} columns, got {len(row)}", row[:12])
            continue
        raw_val = row[ix["value"]].strip()
        try:
            val: Any = float(raw_val)
        except ValueError:                                 # E4: 'N/A', '', 'null', '12,5'
            reject(line, NON_NUMERIC, f"value {raw_val[:30]!r} is not a number", row[:12])
            continue
        d = {
            "asset_ref": row[ix["asset_ref"]].strip(),
            "vendor": row[ix["vendor"]].strip() if "vendor" in ix else "generic",
            "raw_tag": row[ix["raw_tag"]].strip(),
            "unit": row[ix["unit"]].strip() if "unit" in ix else None,
            "ts": row[ix["ts"]],
            "value": val,
        }
        res = normalize(d, ref, now_ms, scope)
        if isinstance(res, Reject):
            reject(line, res.reason, res.detail, row[:12])
        else:
            accepted.append(res)
    return accepted, rejected_n, reasons, errors, dlq


@router.post("/csv", response_model=IngestResult, status_code=202)
async def ingest_csv(
    request: Request,
    user: User = Depends(require_role("admin", "manager")),
    scope: list[int] | None = Depends(building_scope),
    session: AsyncSession = Depends(get_session),
):
    """Raw CSV in the request body (Content-Type: text/csv); the UI sends the chosen File as the body.
    Columns: asset_ref, raw_tag, ts, value (required); vendor, unit (optional)."""
    clen = request.headers.get("content-length")
    if clen and clen.isdigit() and int(clen) > MAX_CSV_BYTES:
        raise AppError(413, "PAYLOAD_TOO_LARGE", "CSV larger than 50 MB: split it")
    data = await request.body()
    if len(data) > MAX_CSV_BYTES:
        raise AppError(413, "PAYLOAD_TOO_LARGE", "CSV larger than 50 MB: split it")
    try:
        text = data.decode("utf-8-sig")                    # utf-8-sig strips the BOM Excel adds
    except UnicodeDecodeError:
        raise AppError(422, "CSV_ENCODING", "File must be UTF-8")

    ref = await get_refdata(session)
    now_ms = int(time.time() * 1000)
    scope_set = None if scope is None else set(scope)
    accepted, rejected_n, reasons, errors, dlq = await asyncio.to_thread(_parse_csv, text, ref, now_ms, scope_set)

    batch_id = await service.open_batch(session, "csv", user.id)
    await service.enqueue(accepted, batch_id, max_wait_s=60.0)
    await service.close_batch(session, batch_id, len(accepted), rejected_n, reasons, errors, dlq)
    await session.commit()
    return _finish(batch_id, accepted, rejected_n, reasons, errors)
