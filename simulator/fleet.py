"""The fleet: the same 60 assets that backend/seed/seed.py creates (same asset_ref naming rule)."""
import zlib
from dataclasses import dataclass

import numpy as np

# order matters only for readability; refs follow seed.py: {PREFIX}-B{building}-{n:02d}
TYPES = ("pump", "chiller", "ahu", "generator", "elevator")
PREFIX = {"chiller": "CH", "pump": "PU", "ahu": "AH", "generator": "GN", "elevator": "EL"}
RATED_KW = {"chiller": 350.0, "pump": 30.0, "ahu": 15.0, "generator": 500.0, "elevator": 20.0}

METRICS_BY_TYPE = {
    "chiller": ["supply_temp", "return_temp", "pressure", "power", "vibration", "runtime_hours", "ambient_temp"],
    "pump": ["pressure", "power", "vibration", "runtime_hours", "load_pct"],
    "ahu": ["supply_temp", "delta_p", "power", "vibration", "runtime_hours", "ambient_temp"],
    "generator": ["power", "fuel_level", "load_pct", "vibration", "runtime_hours", "coolant_temp"],
    "elevator": ["motor_temp", "vibration", "power", "runtime_hours", "load_pct"],
}
UNITS = {
    "supply_temp": "degC", "return_temp": "degC", "coolant_temp": "degC", "ambient_temp": "degC",
    "motor_temp": "degC", "vibration": "mm/s", "pressure": "kPa", "delta_p": "Pa", "power": "kW",
    "runtime_hours": "h", "fuel_level": "%", "load_pct": "%",
}
COUNTERS = {"runtime_hours"}  # monotonic; never spiked


@dataclass(frozen=True)
class AssetSpec:
    ref: str
    atype: str
    building: int          # 1..6
    idx: int               # 1 or 2 within the building
    fire_pump: bool
    rated: float
    seed_int: int          # stable per-asset integer, independent of fleet order
    pscale: float          # asset-to-asset personality: power / vibration / ambient offset / counter start
    vscale: float
    amb_off: float
    rt_base: float

    @property
    def metrics(self) -> list[str]:
        return METRICS_BY_TYPE[self.atype]


def build_fleet(seed: int) -> list[AssetSpec]:
    specs = []
    for b in range(1, 7):
        for atype in TYPES:
            for n in (1, 2):
                ref = f"{PREFIX[atype]}-B{b}-{n:02d}"
                si = zlib.crc32(ref.encode())
                r = np.random.default_rng([seed, si, 0])
                specs.append(AssetSpec(
                    ref=ref, atype=atype, building=b, idx=n,
                    fire_pump=(atype == "pump" and n == 1 and b in (1, 4)),
                    rated=RATED_KW[atype], seed_int=si,
                    pscale=float(r.normal(1.0, 0.04)), vscale=float(r.normal(1.0, 0.06)),
                    amb_off=float(r.uniform(-0.8, 0.8)), rt_base=float(r.uniform(4000, 40000)),
                ))
    return specs
