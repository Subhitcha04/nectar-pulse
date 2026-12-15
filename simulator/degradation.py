"""Failure planning and degradation curves. Each failure mode has its own curve SHAPE, so a model
has to learn shapes, not one threshold."""
from dataclasses import dataclass

import numpy as np

MODES_BY_TYPE = {
    "chiller": ["bearing", "leak"],
    "pump": ["bearing", "cavitation"],
    "ahu": ["bearing", "clog"],
    "generator": ["bearing"],
    "elevator": ["bearing"],
}


def shape(mode: str, x: np.ndarray) -> np.ndarray:
    """x in [0,1] = progress from onset to failure -> degradation d in [0,1]."""
    if mode == "bearing":      # exponential: quiet for a long time, then accelerates
        return (np.exp(4 * x) - 1) / (np.exp(4) - 1)
    if mode == "leak":         # steady linear drift
        return x
    if mode == "clog":         # stair-steps (filter loading) on top of a slow ramp
        return 0.85 * np.floor(x * 8) / 8 + 0.15 * x
    if mode == "cavitation":   # starts gently, intermittent spikes grow with d
        return x ** 2
    raise ValueError(mode)


@dataclass
class Failure:
    asset: str
    mode: str
    onset_min: int
    warning_min: int
    failure_min: int
    down_until_min: int
    kind: str  # 'history' | 'demo'


def _make(asset, mode, failure_min, cfg, rng, kind) -> Failure:
    f = cfg["failures"]
    lead_h = rng.uniform(*f["warning_lead_hours"])
    xw = f["x_warning"][mode]
    onset_lead_min = int(lead_h * 60 / (1 - xw))
    return Failure(
        asset=asset, mode=mode, onset_min=failure_min - onset_lead_min,
        warning_min=failure_min - int(lead_h * 60), failure_min=failure_min,
        down_until_min=failure_min + int(f["down_hours"] * 60), kind=kind,
    )


def plan_failures(specs, anchor_min: int, cfg: dict) -> list[Failure]:
    f = cfg["failures"]
    rng = np.random.default_rng([cfg["seed"], 777])
    out: list[Failure] = []

    demo_assets = set()
    for d in cfg["demo_failures"]:
        demo_assets.add(d["asset"])
        out.append(_make(d["asset"], d["mode"], anchor_min + int(d["hours_from_anchor"] * 60), cfg, rng, "demo"))

    eligible = [s for s in specs if not s.fire_pump and s.ref not in demo_assets]
    n_fail = round(f["history_fraction"] * len(eligible))
    chosen = rng.permutation(len(eligible))[:n_fail]
    lo, hi = f["history_window_days"]
    for ci in chosen:
        s = eligible[ci]
        k = int(rng.choice([1, 2, 3][: f["max_per_asset"]], p=[0.5, 0.3, 0.2][: f["max_per_asset"]]))
        times: list[int] = []
        for _ in range(200):
            if len(times) == k:
                break
            t = anchor_min - int(rng.uniform(hi, lo) * 1440)
            if all(abs(t - u) >= f["min_gap_days"] * 1440 for u in times):
                times.append(t)
        for t in sorted(times):
            mode = str(rng.choice(MODES_BY_TYPE[s.atype]))
            out.append(_make(s.ref, mode, t, cfg, rng, "history"))
    return sorted(out, key=lambda x: (x.failure_min, x.asset))


def shapes_for(failures: list[Failure], ax) -> tuple[dict[str, np.ndarray], np.ndarray]:
    """Per-mode degradation arrays over the time axis, plus the 'down' mask (asset tripped, being repaired)."""
    n = ax.n
    out = {m: np.zeros(n) for m in ("bearing", "leak", "clog", "cavitation")}
    down = np.zeros(n, dtype=bool)
    t = ax.tmin
    for fl in failures:
        active = (t >= fl.onset_min) & (t < fl.failure_min)
        x = np.clip((t - fl.onset_min) / (fl.failure_min - fl.onset_min), 0, 1)
        out[fl.mode] = np.where(active, shape(fl.mode, x), out[fl.mode])
        down |= (t >= fl.failure_min) & (t < fl.down_until_min)
    return out, down
