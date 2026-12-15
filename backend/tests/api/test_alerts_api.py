import random
from datetime import datetime

from sqlalchemy import bindparam, text

from app.alerts import engine
from app.core.db import SessionLocal
from seed.seed import DEMO_USERS
from tests.helpers import login_headers

_creds = {u[3]: (u[0], u[1]) for u in DEMO_USERS}


async def _ids(sql):
    async with SessionLocal() as s:
        return (await s.execute(text(sql))).scalars().all()


async def _clean(ids):
    async with SessionLocal() as s:
        await s.execute(text("DELETE FROM audit_log WHERE entity='alert'"))
        await s.execute(text("DELETE FROM alerts WHERE asset_id IN :i").bindparams(bindparam("i", expanding=True)), {"i": ids})
        await s.execute(text("DELETE FROM incidents WHERE root_asset_id IN :i").bindparams(bindparam("i", expanding=True)), {"i": ids})
        await s.commit()


async def test_dedup_severity_ratchet_incident_scope_and_transitions(client):
    # a pump -> chiller -> ahu chain in a building the manager can see, and an asset in building 6 they cannot
    chain = (await _ids("SELECT CONCAT(p.id,',',c.id,',',a.id) FROM assets c JOIN assets p ON p.id=c.parent_asset_id "
                        "JOIN assets a ON a.parent_asset_id=c.id WHERE c.building_id IN (1,2,3) ORDER BY c.id LIMIT 1"))[0]
    pump, chiller, ahu = map(int, chain.split(","))
    other = (await _ids("SELECT id FROM assets WHERE building_id = 6 ORDER BY id LIMIT 1"))[0]
    ids = [pump, chiller, ahu, other]
    await _clean(ids)
    now = datetime.utcnow()
    try:
        async with SessionLocal() as s:
            a1, c1 = await engine.raise_alert(s, chiller, f"{chiller}-health-model", "health", "warning", "chiller degrading", now, now)
            a2, c2 = await engine.raise_alert(s, chiller, f"{chiller}-health-model", "health", "critical", "chiller failing", now, now)
            a3, c3 = await engine.raise_alert(s, chiller, f"{chiller}-health-model", "health", "warning", "milder again", now, now)
            assert (c1, c2, c3) == (True, False, False) and a1 == a2 == a3                      # E10: one open alert per fingerprint
            await engine.raise_alert(s, ahu, f"{ahu}-health-model", "health", "warning", "ahu drifting", now, now)
            await engine.raise_alert(s, pump, f"{pump}-health-model", "health", "critical", "pump cavitation", now, now)   # arrives LAST
            await engine.raise_alert(s, other, f"{other}-health-model", "health", "warning", "elsewhere", now, now)
            await s.commit()
        mgr = await login_headers(client, *_creds["manager"])
        rows = (await client.get("/alerts?state=active&limit=500", headers=mgr)).json()
        mine = [r for r in rows if r["asset_id"] in (pump, chiller, ahu)]
        assert len(mine) == 3 and all(r["asset_id"] != other for r in rows)                        # scope filter
        ch = next(r for r in mine if r["asset_id"] == chiller)
        assert ch["severity"] == "critical" and ch["occurrence_count"] == 3                       # ratchets up, never down
        assert len({r["incident_id"] for r in mine}) == 1 and mine[0]["incident_id"]              # E12: one incident for the cascade
        inc = (await client.get(f"/incidents/{mine[0]['incident_id']}", headers=mgr)).json()
        assert inc["root_asset_id"] == pump and "pump cavitation" in inc["suspected_cause"]        # root = most upstream, even though it alerted last
        assert (await client.get(f"/alerts/{(await _ids(f'SELECT id FROM alerts WHERE asset_id={other}'))[0]}", headers=mgr)).status_code == 404

        tech = await login_headers(client, *_creds["technician"])
        assert (await client.post(f"/alerts/{ch['id']}/resolve", headers=tech)).status_code == 403
        r = await client.post(f"/alerts/{ch['id']}/acknowledge", headers=tech, json={"note": "on it"})
        assert r.status_code == 200 and r.json()["state"] == "acknowledged"
        assert (await client.post(f"/alerts/{ch['id']}/acknowledge", headers=tech)).status_code == 409   # double click
        async with SessionLocal() as s:                                                                  # ack'd alert still absorbs occurrences
            await engine.raise_alert(s, chiller, f"{chiller}-health-model", "health", "critical", "still failing", now, now)
            await s.commit()
        assert (await client.get(f"/alerts/{ch['id']}", headers=mgr)).json()["state"] == "acknowledged"
        r = await client.post(f"/alerts/{ch['id']}/resolve", headers=mgr)
        assert r.status_code == 200 and r.json()["state"] == "resolved"
        assert (await _ids("SELECT COUNT(*) FROM audit_log WHERE entity='alert' AND action IN ('acknowledged','resolved')"))[0] == 2
        async with SessionLocal() as s:                                                                  # after resolve a NEW alert may open
            _, created = await engine.raise_alert(s, chiller, f"{chiller}-health-model", "health", "warning", "again", now, now)
            await s.commit()
        assert created
    finally:
        await _clean(ids)