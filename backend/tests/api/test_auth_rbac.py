import uuid

from sqlalchemy import text

from app.core.db import SessionLocal
from seed.seed import DEMO_USERS
from tests.helpers import login_headers

_creds = {u[3]: (u[0], u[1]) for u in DEMO_USERS}  # role -> (email, password)


async def _login(client, role: str) -> dict:
    return await login_headers(client, *_creds[role])


async def test_healthz(client):
    r = await client.get("/healthz")
    assert r.status_code == 200
    assert r.json() == {"db": "ok", "redis": "ok"}


async def test_session_time_zone_is_utc():
    async with SessionLocal() as s:
        tz = (await s.execute(text("SELECT @@session.time_zone"))).scalar_one()
    assert tz == "+00:00"


async def test_signup_login_me(client):
    email = f"{uuid.uuid4().hex[:10]}@nectardemo.com"
    r = await client.post("/auth/signup", json={"email": email, "password": "Pass#word1", "full_name": "New Person"})
    assert r.status_code == 201
    assert r.json()["role"] == "technician"  # public signup can never choose a role
    headers = await login_headers(client, email, "Pass#word1")
    me = await client.get("/auth/me", headers=headers)
    assert me.status_code == 200 and me.json()["building_ids"] == []


async def test_duplicate_signup_409(client):
    body = {"email": f"{uuid.uuid4().hex[:10]}@nectardemo.com", "password": "Pass#word1", "full_name": "Dup"}
    assert (await client.post("/auth/signup", json=body)).status_code == 201
    r = await client.post("/auth/signup", json=body)
    assert r.status_code == 409 and r.json()["error"]["code"] == "EMAIL_EXISTS"


async def test_wrong_password_401(client):
    r = await client.post("/auth/login", json={"email": _creds["admin"][0], "password": "nope-nope"})
    assert r.status_code == 401 and r.json()["error"]["code"] == "INVALID_CREDENTIALS"


async def test_validation_error_uses_standard_shape(client):
    r = await client.post("/auth/signup", json={"email": "not-an-email", "password": "x"})
    assert r.status_code == 422
    err = r.json()["error"]
    assert err["code"] == "VALIDATION_ERROR"
    fields = {d["field"] for d in err["details"]}
    assert {"email", "password", "full_name"} <= fields


async def test_missing_token_401(client):
    r = await client.get("/assets")
    assert r.status_code == 401 and r.json()["error"]["code"] == "UNAUTHENTICATED"


async def test_refresh_token_rejected_as_access_token(client):
    r = await client.post("/auth/login", json={"email": _creds["admin"][0], "password": _creds["admin"][1]})
    refresh = r.json()["refresh_token"]
    r = await client.get("/auth/me", headers={"Authorization": f"Bearer {refresh}"})
    assert r.status_code == 401


async def test_technician_cannot_list_users(client):
    r = await client.get("/users", headers=await _login(client, "technician"))
    assert r.status_code == 403 and r.json()["error"]["code"] == "FORBIDDEN"


async def test_admin_can_list_users(client):
    r = await client.get("/users", headers=await _login(client, "admin"))
    assert r.status_code == 200
    assert {"admin@nectardemo.com", "tech@nectardemo.com"} <= {u["email"] for u in r.json()}


async def test_seed_has_60_assets_and_2_fire_pumps(client):
    admin = await _login(client, "admin")
    assets = []
    for offset in (0, 50):
        r = await client.get("/assets", params={"limit": 50, "offset": offset}, headers=admin)
        assets += r.json()
    assert len(assets) == 60
    assert sum(a["criticality"] == "life_critical" for a in assets) == 2


async def test_technician_only_sees_assigned_buildings(client):
    admin, tech = await _login(client, "admin"), await _login(client, "technician")
    all_b = {b["id"] for b in (await client.get("/buildings", headers=admin)).json()}
    my_b = {b["id"] for b in (await client.get("/buildings", headers=tech)).json()}
    assert len(all_b) == 6 and len(my_b) == 3
    other = sorted(all_b - my_b)[0]

    # an asset in a building outside the scope: 404 (not 403), and absent from list queries
    other_asset = (await client.get("/assets", params={"building_id": other}, headers=admin)).json()[0]
    r = await client.get(f"/assets/{other_asset['id']}", headers=tech)
    assert r.status_code == 404
    r = await client.get("/assets", params={"building_id": other}, headers=tech)
    assert r.status_code == 200 and r.json() == []

    mine = (await client.get("/assets", params={"limit": 200}, headers=tech)).json()
    assert len(mine) == 30 and {a["building_id"] for a in mine} <= my_b
