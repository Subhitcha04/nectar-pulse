import uuid

from sqlalchemy import text

from app.core.db import SessionLocal
from seed.seed import DEMO_USERS
from tests.helpers import login_headers

_creds = {u[3]: (u[0], u[1]) for u in DEMO_USERS}


def _body(ref, **kw):
    b = {"building_id": 1, "asset_ref": ref, "name": "Test chiller", "asset_type": "chiller", "make": "Acme",
         "model": "X1", "install_date": "2024-05-01", "location": "Roof plant room", "rated_power_kw": 120.5}
    b.update(kw)
    return b


async def _cleanup(*refs):
    async with SessionLocal() as s:
        for ref in refs:
            await s.execute(text("DELETE FROM audit_log WHERE entity='asset' AND entity_id IN (SELECT id FROM assets WHERE asset_ref=:r)"), {"r": ref})
        for ref in refs:       # children before parents
            await s.execute(text("UPDATE assets SET parent_asset_id=NULL WHERE asset_ref=:r"), {"r": ref})
        for ref in refs:
            await s.execute(text("DELETE FROM assets WHERE asset_ref=:r"), {"r": ref})
        await s.commit()


async def test_admin_creates_and_edits_asset_with_validation(client):
    admin = await login_headers(client, *_creds["admin"])
    ref = "T-" + uuid.uuid4().hex[:8]
    try:
        r = await client.post("/assets", json=_body(ref), headers=admin)
        assert r.status_code == 201, r.text
        aid = r.json()["id"]
        assert r.json()["status"] == "active" and r.json()["criticality"] == "normal"

        # duplicate asset_ref -> 409 from the unique index, standard error shape
        dup = await client.post("/assets", json=_body(ref), headers=admin)
        assert dup.status_code == 409 and dup.json()["error"]["code"] == "ASSET_REF_EXISTS"

        # validation: bad type, bad ref characters, unknown building, parent from another building
        assert (await client.post("/assets", json=_body(ref + "a", asset_type="boiler"), headers=admin)).status_code == 422
        assert (await client.post("/assets", json=_body("bad ref!"), headers=admin)).status_code == 422
        assert (await client.post("/assets", json=_body(ref + "b", building_id=9999), headers=admin)).status_code == 422
        other_building = (await client.get("/assets", params={"building_id": 2, "limit": 1}, headers=admin)).json()[0]["id"]
        bad_parent = await client.post("/assets", json=_body(ref + "c", parent_asset_id=other_building), headers=admin)
        assert bad_parent.status_code == 422

        # edit: partial update, audit row written
        up = await client.patch(f"/assets/{aid}", json={"location": "Basement", "status": "decommissioned"}, headers=admin)
        assert up.status_code == 200 and up.json()["location"] == "Basement" and up.json()["status"] == "decommissioned"
        assert up.json()["asset_ref"] == ref
        assert (await client.patch(f"/assets/{aid}", json={}, headers=admin)).status_code == 422
        assert (await client.patch(f"/assets/{aid}", json={"parent_asset_id": aid}, headers=admin)).status_code == 422
        assert (await client.patch("/assets/99999999", json={"name": "Nope"}, headers=admin)).status_code == 404
        async with SessionLocal() as s:
            n = (await s.execute(text("SELECT COUNT(*) FROM audit_log WHERE entity='asset' AND entity_id=:i"), {"i": aid})).scalar()
        assert n == 2
    finally:
        await _cleanup(ref)


async def test_parent_loop_is_refused(client):
    admin = await login_headers(client, *_creds["admin"])
    a, b = "T-" + uuid.uuid4().hex[:8], "T-" + uuid.uuid4().hex[:8]
    try:
        ra = await client.post("/assets", json=_body(a), headers=admin)
        rb = await client.post("/assets", json=_body(b, parent_asset_id=ra.json()["id"]), headers=admin)
        assert ra.status_code == 201 and rb.status_code == 201, (ra.text, rb.text)
        loop = await client.patch(f"/assets/{ra.json()['id']}", json={"parent_asset_id": rb.json()["id"]}, headers=admin)
        assert loop.status_code == 422                      # A -> B -> A would break incident grouping
    finally:
        await _cleanup(b, a)


async def test_only_admin_can_write_assets(client):
    ref = "T-" + uuid.uuid4().hex[:8]
    try:
        for role in ("manager", "technician"):
            h = await login_headers(client, *_creds[role])
            assert (await client.post("/assets", json=_body(ref), headers=h)).status_code == 403
            assert (await client.patch("/assets/1", json={"name": "Hacked"}, headers=h)).status_code == 403
        assert (await client.post("/assets", json=_body(ref))).status_code == 401
    finally:
        await _cleanup(ref)
