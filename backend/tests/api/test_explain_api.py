from datetime import datetime

from sqlalchemy import bindparam, text

from app.alerts import engine
from app.core.db import SessionLocal
from seed.seed import DEMO_USERS
from tests.helpers import login_headers

_creds = {u[3]: (u[0], u[1]) for u in DEMO_USERS}


async def test_explanation_endpoint_template_and_scope(client, monkeypatch):
    monkeypatch.delenv("GEMINI_API_KEY", raising=False)
    async with SessionLocal() as s:
        mine = (await s.execute(text("SELECT id FROM assets WHERE building_id = 1 AND asset_type = 'pump' ORDER BY id LIMIT 1"))).scalar_one()
        other = (await s.execute(text("SELECT id FROM assets WHERE building_id = 6 ORDER BY id LIMIT 1"))).scalar_one()
        now = datetime.utcnow()
        a1, _ = await engine.raise_alert(s, mine, f"{mine}-health-model", "health", "warning", "pump drifting", now, now)
        a2, _ = await engine.raise_alert(s, other, f"{other}-health-model", "health", "warning", "other drifting", now, now)
        await s.commit()
    try:
        mgr = await login_headers(client, *_creds["manager"])
        r = await client.get(f"/alerts/{a1}/explanation", headers=mgr)
        assert r.status_code == 200 and r.json()["source"] == "template" and r.json()["actions"] and r.json()["skills"]
        assert (await client.get(f"/alerts/{a2}/explanation", headers=mgr)).status_code == 404
    finally:
        async with SessionLocal() as s:
            await s.execute(text("DELETE FROM audit_log WHERE entity='alert'"))
            await s.execute(text("DELETE FROM alerts WHERE asset_id IN :i").bindparams(bindparam("i", expanding=True)), {"i": [mine, other]})
            await s.commit()