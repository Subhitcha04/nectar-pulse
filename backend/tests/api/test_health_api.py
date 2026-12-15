import json
import random

from sqlalchemy import text

from app.core.db import SessionLocal
from seed.seed import DEMO_USERS
from tests.helpers import login_headers

_creds = {u[3]: (u[0], u[1]) for u in DEMO_USERS}


async def _asset(building_ids: str) -> int:
    async with SessionLocal() as s:
        return (await s.execute(text(f"SELECT id FROM assets WHERE building_id IN ({building_ids}) ORDER BY id LIMIT 1"))).scalar_one()


async def _snap(asset_id, ts, score, band, state="scored"):
    async with SessionLocal() as s:
        await s.execute(text("INSERT INTO health_snapshots (asset_id, ts, score, band, state, p_fail, rul_hours, confidence, top_factors, model_version) "
                             "VALUES (:a, :ts, :sc, :b, :st, 0.1, NULL, 0.9, :tf, NULL)"),
                        {"a": asset_id, "ts": ts, "sc": score, "b": band, "st": state,
                         "tf": json.dumps({"factors": [{"factor": "vibration", "method": "shap"}], "notes": []})})
        await s.commit()


async def _clean(asset_ids, year):
    async with SessionLocal() as s:
        await s.execute(text("DELETE FROM health_snapshots WHERE ts >= :t AND asset_id IN :ids".replace(":ids", "(" + ",".join(map(str, asset_ids)) + ")")),
                        {"t": f"{year}-01-01"})
        await s.commit()


async def test_health_is_scoped_and_not_exercised_keeps_last_score(client):
    year = random.randint(2040, 2090)                        # a year no other test or real data uses
    mine, other = await _asset("1,2,3"), await _asset("5,6")
    try:
        await _snap(mine, f"{year}-01-01 10:00:00", 91.0, "good")
        await _snap(mine, f"{year}-01-01 12:00:00", None, "unknown", "not_exercised")
        await _snap(other, f"{year}-01-01 12:00:00", 12.0, "critical")
        mgr = await login_headers(client, *_creds["manager"])
        r = await client.get(f"/assets/{mine}/health", headers=mgr)
        assert r.status_code == 200, r.text
        b = r.json()
        assert b["latest"]["state"] == "not_exercised" and b["latest"]["score"] is None
        assert b["last_scored"]["score"] == 91.0                       # the UI greys this one out, never a made-up 100
        assert b["latest"]["ts"].endswith("Z") or "+00:00" in b["latest"]["ts"]
        assert (await client.get(f"/assets/{other}/health", headers=mgr)).status_code == 404       # out of scope: no hint it exists
        h = await client.get(f"/assets/{mine}/health/history?hours=24", headers=mgr)
        assert [p["state"] for p in h.json()] == ["scored", "not_exercised"]
        adm = await login_headers(client, *_creds["admin"])
        s = await client.get("/health/summary", headers=adm)
        ids = {a["asset_id"]: a for a in s.json()["assets"]}
        assert ids[other]["band"] == "critical" and ids[mine]["band"] == "unknown"
        sm = await client.get("/health/summary", headers=mgr)
        assert other not in {a["asset_id"] for a in sm.json()["assets"]}
        assert sm.json()["counts"]["unknown"] >= 1
    finally:
        await _clean([mine, other], year)


async def test_health_requires_auth_and_unknown_asset_is_404(client):
    assert (await client.get("/assets/1/health")).status_code == 401
    adm = await login_headers(client, *_creds["admin"])
    assert (await client.get("/assets/99999999/health", headers=adm)).status_code == 404
