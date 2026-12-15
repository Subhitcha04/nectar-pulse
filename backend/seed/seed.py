"""Idempotent demo seed: `python -m seed.seed` (safe to run repeatedly).

Creates 2 communities, 6 buildings, 60 assets (2 of them life-critical fire pumps), metric lookup,
per-asset-type plausible ranges, vendor tag mappings, and 3 demo users.
"""
from datetime import date

from sqlalchemy import create_engine, select
from sqlalchemy.orm import Session

from app.core.config import settings
from app.core.db import UTC_INIT
from app.core.security import hash_password_sync
from app.models.asset import Asset, AssetTypeProfile, ChannelMapping, Metric
from app.models.org import Building, Community
from app.models.user import User, user_buildings

DEMO_USERS = [
    # email, password, name, role, building index range (0-based, None = all)
    ("admin@nectardemo.com", "Admin#12345", "Demo Admin", "admin", None),
    ("manager@nectardemo.com", "Manager#12345", "Demo Maintenance Manager", "manager", [0, 1, 2]),
    ("tech@nectardemo.com", "Tech#12345", "Demo Technician", "technician", [0, 1, 2]),
]

COMMUNITIES = {"Downtown Community": ["Tower A", "Tower B", "Tower C"],
               "Marina Community": ["Marina 1", "Marina 2", "Marina 3"]}

# id order is fixed: readings stores metric_id, so never renumber
METRICS = [
    (1, "supply_temp", "degC"), (2, "return_temp", "degC"), (3, "coolant_temp", "degC"),
    (4, "ambient_temp", "degC"), (5, "motor_temp", "degC"), (6, "vibration", "mm/s"),
    (7, "pressure", "kPa"), (8, "delta_p", "Pa"), (9, "power", "kW"),
    (10, "runtime_hours", "h"), (11, "fuel_level", "%"), (12, "load_pct", "%"),
]
M = {name: id_ for id_, name, _ in METRICS}

# metric -> (valid_min, valid_max). Anything outside = physically impossible = quality 'bad' (E3)
PROFILES = {
    "chiller": {"supply_temp": (2, 20), "return_temp": (5, 30), "pressure": (100, 2500),
                "power": (0, 500), "vibration": (0, 30), "runtime_hours": (0, 1e6), "ambient_temp": (-5, 60)},
    "pump": {"pressure": (0, 1600), "power": (0, 60), "vibration": (0, 30),
             "runtime_hours": (0, 1e6), "load_pct": (0, 120)},
    "ahu": {"supply_temp": (5, 40), "delta_p": (0, 1500), "power": (0, 30), "vibration": (0, 30),
            "runtime_hours": (0, 1e6), "ambient_temp": (-5, 60)},
    "generator": {"power": (0, 700), "fuel_level": (0, 100), "load_pct": (0, 120), "vibration": (0, 30),
                  "runtime_hours": (0, 1e6), "coolant_temp": (10, 120)},
    "elevator": {"motor_temp": (0, 120), "vibration": (0, 30), "power": (0, 40),
                 "runtime_hours": (0, 1e6), "load_pct": (0, 120)},
}

# (vendor, raw_tag, metric, unit_in, factor, offset). canonical = raw * factor + offset  (E5)
VENDOR_MAPPINGS = [
    ("acme", "CHW_SUP_F", "supply_temp", "degF", 5 / 9, -160 / 9),
    ("acme", "CHW_RET_F", "return_temp", "degF", 5 / 9, -160 / 9),
    ("acme", "AMB_F", "ambient_temp", "degF", 5 / 9, -160 / 9),
    ("acme", "VIB_IPS", "vibration", "in/s", 25.4, 0),
    ("acme", "PRESS_PSI", "pressure", "psi", 6.89476, 0),
    ("acme", "PWR_HP", "power", "hp", 0.7457, 0),
    ("beta", "SUPPLY_TEMP_K", "supply_temp", "K", 1, -273.15),
    ("beta", "VIB_MMS", "vibration", "mm/s", 1, 0),
]

MAKES = {
    "chiller": [("Carrier", "30XA"), ("Trane", "RTAF"), ("York", "YVAA")],
    "pump": [("Grundfos", "NK"), ("Armstrong", "4300")],
    "ahu": [("Daikin", "D-AHU"), ("Trox", "TKM")],
    "generator": [("Cummins", "C500"), ("Perkins", "P400")],
    "elevator": [("Otis", "Gen2"), ("Kone", "MonoSpace")],
}
RATED_KW = {"chiller": 350.0, "pump": 30.0, "ahu": 15.0, "generator": 500.0, "elevator": 20.0}
PREFIX = {"chiller": "CH", "pump": "PU", "ahu": "AH", "generator": "GN", "elevator": "EL"}


def _get_or_create(session: Session, model, defaults: dict | None = None, **keys):
    obj = session.execute(select(model).filter_by(**keys)).scalar_one_or_none()
    if obj is None:
        obj = model(**keys, **(defaults or {}))
        session.add(obj)
        session.flush()
    return obj


def run() -> None:
    engine = create_engine(settings.sync_database_url, connect_args={"init_command": UTC_INIT})
    with Session(engine) as s:
        for id_, name, unit in METRICS:
            _get_or_create(s, Metric, {"canonical_unit": unit}, id=id_, name=name)

        for atype, prof in PROFILES.items():
            for metric, (lo, hi) in prof.items():
                _get_or_create(
                    s, AssetTypeProfile,
                    {"valid_min": lo, "valid_max": hi, "expected_interval_s": 60,
                     "is_counter": metric == "runtime_hours"},
                    asset_type=atype, metric_id=M[metric],
                )

        # generic vendor: raw tag == canonical metric name, no conversion
        for id_, name, unit in METRICS:
            _get_or_create(s, ChannelMapping, {"metric_id": id_, "unit_in": unit, "factor": 1.0,
                                               "offset_val": 0.0}, vendor="generic", raw_tag=name)
        for vendor, tag, metric, unit, factor, offset in VENDOR_MAPPINGS:
            _get_or_create(s, ChannelMapping, {"metric_id": M[metric], "unit_in": unit,
                                               "factor": factor, "offset_val": offset},
                           vendor=vendor, raw_tag=tag)

        buildings: list[Building] = []
        for cname, bnames in COMMUNITIES.items():
            comm = _get_or_create(s, Community, name=cname)
            for bname in bnames:
                buildings.append(_get_or_create(s, Building, {"timezone": "Asia/Dubai"},
                                                community_id=comm.id, name=bname))

        # 10 assets per building. Create upstream assets first so parent ids exist:
        # pump -> chiller -> AHU  (a failing pump cascades to its chiller and AHU: E12)
        for bi, b in enumerate(buildings, start=1):
            made: dict[str, list[Asset]] = {}
            for atype in ("pump", "chiller", "ahu", "generator", "elevator"):
                made[atype] = []
                for n in (1, 2):
                    make, model = MAKES[atype][(bi + n) % len(MAKES[atype])]
                    parent = None
                    if atype == "chiller":
                        parent = made["pump"][n - 1].id
                    elif atype == "ahu":
                        parent = made["chiller"][n - 1].id
                    fire_pump = atype == "pump" and n == 1 and bi in (1, 4)
                    ref = f"{PREFIX[atype]}-B{bi}-{n:02d}"
                    a = _get_or_create(
                        s, Asset,
                        {"building_id": b.id, "parent_asset_id": parent,
                         "name": f"{'Fire pump' if fire_pump else atype.title()} {n} ({b.name})",
                         "asset_type": atype, "make": make, "model": model,
                         "install_date": date(2018 + (bi + n) % 5, 1 + (bi * n) % 12, 15),
                         "location": f"{b.name}, {'roof' if atype in ('chiller', 'ahu') else 'basement'}",
                         "criticality": "life_critical" if fire_pump else "normal",
                         "rated_power_kw": RATED_KW[atype]},
                        asset_ref=ref,
                    )
                    made[atype].append(a)

        for email, password, name, role, bidx in DEMO_USERS:
            user = s.execute(select(User).where(User.email == email)).scalar_one_or_none()
            if user is None:
                user = User(email=email, password_hash=hash_password_sync(password),
                            full_name=name, role=role)
                s.add(user)
                s.flush()
            if bidx is not None:
                existing = set(s.execute(select(user_buildings.c.building_id)
                                         .where(user_buildings.c.user_id == user.id)).scalars())
                for i in bidx:
                    if buildings[i].id not in existing:
                        s.execute(user_buildings.insert().values(user_id=user.id,
                                                                 building_id=buildings[i].id))
        s.commit()
    print("seed complete")


if __name__ == "__main__":
    run()
