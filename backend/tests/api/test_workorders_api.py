import asyncio
from datetime import datetime

from sqlalchemy import bindparam, text

from app.alerts import engine
from app.core.db import SessionLocal
from seed.seed import DEMO_USERS
from tests.helpers import login_headers

_creds = {u[3]: (u[0], u[1]) for u in DEMO_USERS}


async def _q(sql, **p):
    async with SessionLocal() as s:
        return (await s.execute(text(sql), p)).scalars().all()


async def _clean(asset_ids):
    async with SessionLocal() as s:
        b = bindparam("i", expanding=True)
        await s.execute(text("DELETE FROM maintenance_events WHERE asset_id IN :i").bindparams(b), {"i": asset_ids})
        await s.execute(text("DELETE FROM audit_log WHERE entity IN ('work_order','alert')"))
        await s.execute(text("DELETE FROM work_orders WHERE asset_id IN :i").bindparams(bindparam("i", expanding=True)), {"i": asset_ids})
        await s.execute(text("DELETE FROM alerts WHERE asset_id IN :i").bindparams(bindparam("i", expanding=True)), {"i": asset_ids})
        await s.commit()


async def test_lifecycle_locking_and_permissions(client):
    asset = (await _q("SELECT id FROM assets WHERE building_id = 1 AND criticality = 'life_critical' LIMIT 1"))[0]
    other = (await _q("SELECT id FROM assets WHERE building_id = 6 ORDER BY id LIMIT 1"))[0]
    tech_id = (await _q("SELECT id FROM users WHERE email = 'tech@nectardemo.com'"))[0]
    await _clean([asset, other])
    now = datetime.utcnow()
    try:
        async with SessionLocal() as s:
            alert_id, _ = await engine.raise_alert(s, asset, f"{asset}-health-model", "health", "warning", "fire pump vibration high", now, now)
            await s.commit()
        mgr, tech = await login_headers(client, *_creds["manager"]), await login_headers(client, *_creds["technician"])

        r = await client.post("/work-orders", json={"alert_id": alert_id}, headers=tech)
        assert r.status_code == 403                                                          # technicians cannot create
        r = await client.post("/work-orders", json={"alert_id": alert_id}, headers=mgr)
        wo = r.json()
        assert r.status_code == 201 and wo["priority"] == "high" and wo["version"] == 1       # warning on a fire pump escalates
        assert wo["recommended_skills"] and wo["state"] == "open"
        r2 = await client.post("/work-orders", json={"alert_id": alert_id}, headers=mgr)
        assert r2.status_code == 409 and r2.json()["error"]["details"]["work_order_id"] == wo["id"]
        assert (await _q("SELECT state FROM alerts WHERE id = :i", i=alert_id))[0] == "acknowledged"
        assert (await client.post("/work-orders", json={"asset_id": other}, headers=mgr)).status_code == 404   # out of scope

        # E21: two managers read version 1; the first assign wins, the second gets a 409 with the current state
        wid = wo["id"]
        a1, a2 = await asyncio.gather(client.post(f"/work-orders/{wid}/assign", json={"assignee_id": tech_id, "version": 1}, headers=mgr),
                                      client.post(f"/work-orders/{wid}/assign", json={"assignee_id": tech_id, "version": 1}, headers=mgr))
        codes = sorted([a1.status_code, a2.status_code])
        assert codes == [200, 409], codes
        loser = a1 if a1.status_code == 409 else a2
        assert loser.json()["error"]["code"] == "VERSION_CONFLICT" and loser.json()["error"]["details"]["current_version"] == 2
        assert (await client.get(f"/work-orders/{wid}", headers=mgr)).json()["version"] == 2     # bumped exactly once

        assert (await client.post(f"/work-orders/{wid}/close", json={"version": 2, "closure_code": "fixed"}, headers=tech)).json()["error"]["code"] == "NOTES_REQUIRED"
        assert (await client.post(f"/work-orders/{wid}/start", json={"version": 1}, headers=tech)).status_code == 409   # stale version
        r = await client.post(f"/work-orders/{wid}/start", json={"version": 2}, headers=tech)
        assert r.status_code == 200 and r.json()["state"] == "in_progress" and r.json()["version"] == 3
        r = await client.post(f"/work-orders/{wid}/close", json={"version": 3, "closure_code": "fixed", "closure_notes": "Realigned coupling, replaced bearing"}, headers=tech)
        assert r.status_code == 200 and r.json()["state"] == "closed" and r.json()["closed_at"]
        assert (await _q("SELECT state FROM alerts WHERE id = :i", i=alert_id))[0] == "resolved"           # alert follows the work order
        assert (await client.post(f"/work-orders/{wid}/start", json={"version": 4}, headers=tech)).json()["error"]["code"] == "INVALID_TRANSITION"

        d = (await client.get(f"/work-orders/{wid}", headers=mgr)).json()
        assert [a["action"] for a in d["audit"]] == ["create", "assign", "start", "close"] and len(d["events"]) == 4
        hist = (await client.get(f"/assets/{asset}/maintenance", headers=mgr)).json()
        assert len(hist) == 4 and (await client.get(f"/assets/{other}/maintenance", headers=mgr)).status_code == 404
        assert (await client.get("/work-orders?mine=true&state=active", headers=tech)).json() == []         # closed -> not active
    finally:
        await _clean([asset, other])