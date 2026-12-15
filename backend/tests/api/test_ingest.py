from datetime import datetime, timedelta, timezone

from sqlalchemy import text

from app.core.db import SessionLocal
from app.core.redis_client import STREAM_RAW, redis_client
from app.ingest import service
from seed.seed import DEMO_USERS
from tests.helpers import login_headers

_creds = {u[3]: (u[0], u[1]) for u in DEMO_USERS}


async def _h(client, role):
    return await login_headers(client, *_creds[role])


def _ts(seconds_ago=60):
    return (datetime.now(timezone.utc) - timedelta(seconds=seconds_ago)).strftime("%Y-%m-%dT%H:%M:%SZ")


def _r(asset="CH-B1-01", tag="supply_temp", value=7.0, ts=None, vendor="generic", unit="degC"):
    return {"asset_ref": asset, "vendor": vendor, "raw_tag": tag, "unit": unit, "ts": ts or _ts(), "value": value}


async def _scalar(sql):
    async with SessionLocal() as s:
        return (await s.execute(text(sql))).scalar_one()


async def test_requires_auth_and_role(client):
    body = {"readings": [_r()]}
    assert (await client.post("/ingest/readings", json=body)).status_code == 401
    r = await client.post("/ingest/readings", json=body, headers=await _h(client, "technician"))
    assert r.status_code == 403 and r.json()["error"]["code"] == "FORBIDDEN"


async def test_mixed_batch_is_split_not_failed(client):
    before = await redis_client.xlen(STREAM_RAW)
    batch = {"source": "api", "readings": [
        _r(ts=_ts(300)), _r(ts=_ts(240)), _r(ts=_ts(180)),
        _r(value="N/A"),                                              # NON_NUMERIC
        _r(asset="CH-NOPE"),                                          # UNKNOWN_ASSET
        _r(ts=(datetime.now(timezone.utc) + timedelta(hours=2)).isoformat()),  # E17 future
    ]}
    r = await client.post("/ingest/readings", json=batch, headers=await _h(client, "admin"))
    assert r.status_code == 202, r.text
    j = r.json()
    assert j["accepted"] == 3 and j["rejected"] == 3
    assert j["reasons"] == {"NON_NUMERIC": 1, "UNKNOWN_ASSET": 1, "FUTURE_TIMESTAMP": 1}
    assert await redis_client.xlen(STREAM_RAW) - before == 3          # only good rows reach the queue
    assert await _scalar(f"SELECT accepted FROM ingest_batches WHERE id={j['batch_id']}") == 3
    assert await _scalar("SELECT COUNT(*) FROM dead_letters WHERE reason LIKE 'FUTURE_TIMESTAMP%'") >= 1


async def test_manager_scope_is_per_row(client):
    # manager is scoped to buildings 1-3; PU-B4-02 is in building 4
    batch = {"readings": [_r("PU-B4-02", "pressure", 400.0, unit="kPa"), _r("PU-B1-02", "pressure", 400.0, unit="kPa")]}
    r = await client.post("/ingest/readings", json=batch, headers=await _h(client, "manager"))
    assert r.status_code == 202
    j = r.json()
    assert j["accepted"] == 1 and j["reasons"] == {"UNKNOWN_ASSET": 1}


async def test_E5_declared_unit_override_reaches_the_stream_converted(client):
    row = _r("CH-B5-02", "SUPPLY_TEMP_K", 44.6, vendor="beta", unit="degF")   # degF sent on a Kelvin tag
    r = await client.post("/ingest/readings", json={"readings": [row]}, headers=await _h(client, "admin"))
    j = r.json()
    assert j["accepted"] == 1 and j["unit_overrides"] == 1
    last = (await redis_client.xrevrange(STREAM_RAW, count=1))[0][1]
    assert abs(float(last["v"]) - 7.0) < 1e-6 and last["f"] == "U"


async def test_payload_limits(client):
    h = await _h(client, "admin")
    r = await client.post("/ingest/readings", json={"readings": [{}] * 5001}, headers=h)
    assert r.status_code == 413 and r.json()["error"]["code"] == "PAYLOAD_TOO_LARGE"
    r = await client.post("/ingest/readings", json={"readings": []}, headers=h)
    assert r.status_code == 422 and r.json()["error"]["code"] == "VALIDATION_ERROR"


async def test_E4_csv_bad_rows_reported_with_line_numbers(client):
    h = await _h(client, "admin")
    h["Content-Type"] = "text/csv"
    t = _ts(120)
    csv = (
        "asset_ref,vendor,raw_tag,unit,ts,value\n"
        f"CH-B1-01,generic,supply_temp,degC,{t},7.1\n"      # line 2 ok
        f"CH-B1-01,generic,supply_temp,degC,{t},N/A\n"      # line 3 non numeric
        "\n"                                                # blank: ignored
        f"CH-B1-01,generic,supply_temp,degC,{t}\n"          # line 5 truncated
        f"GHOST-01,generic,supply_temp,degC,{t},7.0\n"      # line 6 unknown asset
    )
    r = await client.post("/ingest/csv", content=csv.encode(), headers=h)
    assert r.status_code == 202, r.text
    j = r.json()
    assert j["accepted"] == 1 and j["rejected"] == 3
    assert [(e["line"], e["reason"]) for e in j["errors"]] == [
        (3, "NON_NUMERIC"), (5, "MALFORMED_ROW"), (6, "UNKNOWN_ASSET")]


async def test_csv_header_and_encoding_errors(client):
    h = await _h(client, "admin")
    r = await client.post("/ingest/csv", content=b"asset_ref,ts\nCH-B1-01,2026-01-01\n", headers=h)
    assert r.status_code == 422 and r.json()["error"]["code"] == "CSV_BAD_HEADER"
    assert set(r.json()["error"]["details"]["missing"]) == {"raw_tag", "value"}
    r = await client.post("/ingest/csv", content=b"\xff\xfe\x00bad", headers=h)
    assert r.status_code == 422 and r.json()["error"]["code"] == "CSV_ENCODING"


async def test_E8_backpressure_returns_503_and_commits_nothing(client, monkeypatch):
    monkeypatch.setattr(service, "MAX_STREAM_BACKLOG", -1)        # queue "always full"
    batches = await _scalar("SELECT COUNT(*) FROM ingest_batches")
    r = await client.post("/ingest/readings", json={"readings": [_r()]}, headers=await _h(client, "admin"))
    assert r.status_code == 503 and r.json()["error"]["code"] == "QUEUE_FULL"
    assert await _scalar("SELECT COUNT(*) FROM ingest_batches") == batches
