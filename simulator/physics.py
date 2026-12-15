"""Linked physics per asset type: occupancy + weather -> load -> power/temps/pressure, with degradation
and failure effects layered on top. Metrics move TOGETHER (a refrigerant leak lowers pressure AND raises
power AND raises supply temp), which is what makes a learned model more than a single threshold.

All noise is drawn up-front in a fixed order per asset, so output never depends on which window is sliced."""
import numpy as np

from .weather import TimeAxis

# Bearing wear multiplies the healthy vibration level: 1 + K*d. crossing 2.5x baseline a few hours before the warning point (median filter lag).
BEAR_K = 5.8


def cool_load(occ, amb):
    return np.clip(occ * (0.30 + 0.70 * (amb - 26.0) / 20.0), 0.0, 1.0)


def _event_mask(ax: TimeAxis, windows) -> np.ndarray:
    m = np.zeros(ax.n, dtype=bool)
    for a, b in windows:
        m |= (ax.tmin >= a) & (ax.tmin < b)
    return m


def _weekly_window(ax: TimeAxis, dow: int, start_min_of_day: int, minutes: int) -> np.ndarray:
    return (ax.dow == dow) & (ax.minute_of_day >= start_min_of_day) & (ax.minute_of_day < start_min_of_day + minutes)


def generator_run_mask(spec, ax: TimeAxis, seed: int) -> np.ndarray:
    """Standby most of the time: Sunday 11:00 test run (30 min) + a few random mains outages."""
    r = np.random.default_rng([seed, spec.seed_int, 2])
    mask = _weekly_window(ax, 6, 660, 30)
    n_out = max(1, int(round(ax.n / 1440 / 20)))
    starts = r.integers(ax.tmin[0], ax.tmin[-1], size=n_out)
    lens = r.integers(60, 240, size=n_out)
    return mask | _event_mask(ax, zip(starts, starts + lens))


def fire_pump_run_mask(spec, ax: TimeAxis, stop_test_after_min: int | None) -> np.ndarray:
    """Weekly Monday 10:00 test run for 30 min; optionally stops testing at some point (E18)."""
    m = _weekly_window(ax, 0, 600, 30)
    if stop_test_after_min is not None:
        m &= ax.tmin < stop_test_after_min
    return m


def simulate_asset(spec, ax: TimeAxis, amb, occ, shapes, down, inherit, cfg, ctx) -> dict[str, np.ndarray]:
    """Returns metric -> float64 array over the whole axis (1-min). `ctx` carries anchor_min and thefts."""
    n = ax.n
    seed = cfg["seed"]
    rng = np.random.default_rng([seed, spec.seed_int, 1])
    z = rng.normal(size=(10, n))
    u = rng.random(size=(2, n))
    up = ~down
    d_b, d_leak, d_clog, d_cav = shapes["bearing"], shapes["leak"], shapes["clog"], shapes["cavitation"]
    t = spec.atype
    out: dict[str, np.ndarray] = {}
    amb_dev = amb - 35.0

    def counter(run):
        return spec.rt_base + np.cumsum(run.astype(float)) / 60.0

    if t == "chiller":
        L = cool_load(occ, amb)
        run = (L > 0.15) & up
        out["power"] = np.where(
            run,
            spec.rated * (0.12 + 0.78 * L) * spec.pscale
            * (1 + 0.28 * d_leak + 0.15 * inherit + 0.05 * d_b) * (1 + 0.015 * z[0]),
            0.3 + 0.05 * np.abs(z[0]),
        )
        supply = np.where(
            run,
            6.4 + 0.04 * amb_dev + 0.6 * L + 3.5 * d_leak + 3.0 * inherit + 0.12 * z[1],
            17.5 + 0.05 * amb_dev + 0.5 * z[1],
        )
        out["supply_temp"] = supply
        out["return_temp"] = np.where(run, supply + 4.2 + 3.0 * L + 0.15 * z[2], supply + 0.5 + 0.1 * z[2])
        out["pressure"] = np.where(
            run,
            1250 + 7 * amb_dev + 260 * L - 520 * d_leak - 180 * inherit + 8 * z[3],
            650 + 3 * amb_dev + 4 * z[3],
        )
        out["vibration"] = np.where(
            run, (1.7 + 0.7 * L) * spec.vscale * (1 + BEAR_K * d_b) + 0.08 * z[4], 0.06 + 0.01 * np.abs(z[4])
        )
        out["runtime_hours"] = counter(run)
        out["ambient_temp"] = amb + spec.amb_off + 0.25 * z[5]

    elif t == "pump" and spec.fire_pump:
        stop = ctx["fire_pump_stop_min"].get(spec.ref)
        run = fire_pump_run_mask(spec, ax, stop) & up
        out["power"] = np.where(run, spec.rated * 0.85 * spec.pscale * (1 + 0.015 * z[0]), 0.15 + 0.02 * np.abs(z[0]))
        out["pressure"] = np.where(run, 700 + 6 * z[3], 25 + 2 * np.abs(z[3]))
        out["vibration"] = np.where(run, 1.4 * spec.vscale + 0.06 * z[4], 0.05 + 0.01 * np.abs(z[4]))
        out["runtime_hours"] = counter(run)
        out["load_pct"] = np.where(run, 85 + 1.5 * z[6], 0.0)

    elif t == "pump":
        L = cool_load(occ, amb)
        run = (L > 0.12) & up
        out["power"] = np.where(
            run,
            spec.rated * (0.18 + 0.72 * L) * spec.pscale * (1 + 0.25 * d_cav + 0.10 * d_b) * (1 + 0.015 * z[0]),
            0.15 + 0.02 * np.abs(z[0]),
        )
        out["pressure"] = np.where(
            run, 420 + 95 * L - 90 * d_cav - 40 * d_b + 3 * z[3] * (1 + 6 * d_cav), 15 + 2 * np.abs(z[3])
        )
        spike = (u[0] < (0.004 + 0.25 * d_cav)) * (3.0 + 2.0 * np.abs(z[6]))
        out["vibration"] = np.where(
            run,
            np.minimum((1.1 + 0.5 * L) * spec.vscale * (1 + BEAR_K * d_b) + 0.06 * z[4] + spike, 28.0),
            0.05 + 0.01 * np.abs(z[4]),
        )
        out["runtime_hours"] = counter(run)
        out["load_pct"] = np.clip(np.where(run, 30 + 70 * L + 1.0 * z[7], 0.0), 0, 115)

    elif t == "ahu":
        L = occ
        run = (occ > 0.25) & up
        out["supply_temp"] = np.where(
            run,
            12.5 + 1.6 * (1 - L) + 0.04 * amb_dev + 2.5 * inherit + 0.15 * z[1],
            24 + 0.2 * amb_dev + 0.3 * z[1],
        )
        out["delta_p"] = np.where(run, 240 + 55 * L + 700 * d_clog + 6 * z[2], 5 + 2 * np.abs(z[2]))
        out["power"] = np.where(
            run,
            spec.rated * (0.25 + 0.65 * L) * spec.pscale * (1 + 0.22 * d_clog) * (1 + 0.015 * z[0]),
            0.2 + 0.03 * np.abs(z[0]),
        )
        out["vibration"] = np.where(
            run, (0.9 + 0.35 * L) * spec.vscale * (1 + BEAR_K * d_b) + 0.05 * z[4], 0.05 + 0.01 * np.abs(z[4])
        )
        out["runtime_hours"] = counter(run)
        out["ambient_temp"] = amb + spec.amb_off + 0.25 * z[5]

    elif t == "generator":
        run = generator_run_mask(spec, ax, seed) & up
        mins = np.arange(n)
        L = np.clip(0.45 + 0.25 * np.sin(mins / 90.0) + 0.04 * z[7], 0.2, 0.9)
        out["power"] = np.where(run, spec.rated * L * spec.pscale * (1 + 0.01 * z[0]), 0.8)
        out["load_pct"] = np.where(run, L * 100 + 0.5 * z[6], 0.0)
        out["vibration"] = np.where(run, (3.2 + 1.5 * L) * (1 + BEAR_K * d_b) + 0.1 * z[4], 0.08 + 0.01 * np.abs(z[4]))
        out["coolant_temp"] = np.where(run, 74 + 14 * L + 0.5 * z[1], 38 + 0.4 * amb_dev + 0.3 * z[1])
        out["runtime_hours"] = counter(run)
        # fuel: burns only while running; refuelled every ~10 days; theft events drop it with the set off (E19)
        cons = np.cumsum(np.where(run, (3.0 + 8.0 * L) / 60.0, 0.0))
        theft = np.zeros(n)
        for t0, minutes, drop in ctx["thefts"].get(spec.ref, []):
            ramp = np.clip((ax.tmin - t0) / max(minutes, 1), 0.0, 1.0)
            theft += drop * ramp
        jit = int(np.random.default_rng([seed, spec.seed_int, 3]).integers(0, 14 * 1440))
        refuel_times = np.arange(ax.tmin[0] + jit, ax.tmin[-1], 10 * 1440)
        idx = np.clip(refuel_times - ax.tmin[0], 0, n - 1).astype(int)
        seg = np.searchsorted(refuel_times, ax.tmin, side="right") - 1   # -1 = before first refuel
        cons_at = np.concatenate([[0.0], cons[idx]])
        theft_at = np.concatenate([[0.0], theft[idx]])
        level = 92.0 - (cons - cons_at[seg + 1]) - (theft - theft_at[seg + 1]) + 0.03 * z[2]
        out["fuel_level"] = np.clip(level, 0.0, 100.0)

    elif t == "elevator":
        L = np.clip(occ * 0.85 + 0.03 * z[7], 0.0, 1.0)
        run = up
        out["power"] = np.where(run, spec.rated * (0.08 + 0.55 * L) * spec.pscale * (1 + 0.015 * z[0]), 0.1)
        out["motor_temp"] = np.where(run, 36 + 0.2 * amb_dev + 18 * L + 0.3 * z[1] + 22 * d_b, 30 + 0.2 * amb_dev)
        out["vibration"] = np.where(run, (0.7 + 0.3 * L) * spec.vscale * (1 + BEAR_K * d_b) + 0.04 * z[4], 0.04)
        out["runtime_hours"] = counter(run)
        out["load_pct"] = np.clip(np.where(run, L * 70 + 3 * z[6], 0.0), 0, 110)

    else:  # pragma: no cover
        raise ValueError(t)

    # physical floors (counts and pressures can't be negative); injected faults come later
    for k in ("power", "pressure", "vibration", "delta_p", "load_pct"):
        if k in out:
            out[k] = np.maximum(out[k], 0.0)
    return out
