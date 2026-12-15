"""Injected data faults. Two layers:
 1. value-level one-offs on the 1-minute arrays (apply_injections): negative temp, flatline, meter reset
 2. row-level noise on what is actually emitted (emit_series): missing, spikes, dropouts, duplicates,
    out-of-order, gateway outage.
Rates come from config.yaml; every random draw is seeded per series, so output is reproducible."""
import numpy as np

from .fleet import COUNTERS


def _window(ax, anchor_min, at_hours, minutes):
    t0 = anchor_min + int(at_hours * 60)
    return t0, t0 + int(minutes)


def apply_injections(spec, arrays, ax, anchor_min, cfg):
    """In place. Returns the list of unit-mislabel windows [(metric, t0, t1)] for the emitter."""
    mislabels = []
    for inj in cfg["injections"]:
        if inj.get("asset") != spec.ref:
            continue
        kind = inj["kind"]
        if kind == "fuel_theft":
            continue  # handled in physics (it must interact with the refuel logic)
        m = inj["metric"]
        if m not in arrays:
            continue
        if kind == "negative_temp":
            t0, t1 = _window(ax, anchor_min, inj["at_hours"], inj["minutes"])
            sel = (ax.tmin >= t0) & (ax.tmin < t1)
            arrays[m][sel] = inj["value"]
        elif kind == "flatline":
            t0, t1 = _window(ax, anchor_min, inj["at_hours"], inj["minutes"])
            sel = (ax.tmin >= t0) & (ax.tmin < t1)
            if sel.any():
                arrays[m][sel] = arrays[m][np.argmax(sel)]
        elif kind == "meter_reset":
            t0 = anchor_min + int(inj["at_hours"] * 60)
            sel = ax.tmin >= t0
            if sel.any():
                arrays[m][sel] -= arrays[m][np.argmax(sel)] - 0.05  # counter restarts near zero
        elif kind == "unit_mislabel":
            mislabels.append((m, *_window(ax, anchor_min, inj["at_hours"], inj["minutes"])))
    return mislabels


def theft_events(cfg, ax, anchor_min):
    out = {}
    for inj in cfg["injections"]:
        if inj["kind"] == "fuel_theft":
            t0 = anchor_min + int(inj["at_hours"] * 60)
            out.setdefault(inj["asset"], []).append((t0, inj["minutes"], inj["drop_pct"]))
    return out


def gateway_outages(cfg, anchor_min):
    return [
        (inj["building"], *_window(None, anchor_min, inj["at_hours"], inj["minutes"]))
        for inj in cfg["injections"]
        if inj["kind"] == "gateway_outage"
    ]


def emit_series(spec, metric, tmin, values, cfg, seed_slot, outages, stats):
    """Row-level faults on one series. tmin/values are the already-sliced emitted samples.
    Returns (order, tmin_out, values_out): arrays in the ORDER rows should be written (not time-sorted)."""
    f = cfg["faults"]
    rng = np.random.default_rng([cfg["seed"], spec.seed_int, 100 + seed_slot])
    n = len(tmin)
    keep = np.ones(n, dtype=bool)

    for b, t0, t1 in outages:                      # whole gateway silent (E2)
        if b == spec.building:
            gone = (tmin >= t0) & (tmin < t1)
            stats["gateway_rows"] += int(gone.sum())
            keep &= ~gone

    miss = rng.random(n) < f["missing_rate"]       # i.i.d. loss
    stats["missing_rows"] += int((miss & keep).sum())
    stats["candidate_rows"] += int(keep.sum())
    keep &= ~miss

    if rng.random() < f["dropout_series_share"] and n > 10:   # one sensor dead for a while
        lo, hi = f["dropout_minutes"]
        length = int(rng.integers(lo, hi))
        start = int(rng.integers(tmin[0], max(tmin[0] + 1, tmin[-1] - length)))
        gone = (tmin >= start) & (tmin < start + length)
        stats["dropout_rows"] += int((gone & keep).sum())
        keep &= ~gone

    values = values.copy()
    if metric not in COUNTERS:                      # spikes
        stats["spike_candidates"] += int(keep.sum())
        sp = (rng.random(n) < f["spike_rate"]) & keep
        mult = rng.uniform(*f["spike_multiplier"], size=n)
        values[sp] = values[sp] * mult[sp] + (mult[sp] - 1) * 0.1
        stats["spike_rows"] += int(sp.sum())
    else:
        rng.random(n); rng.uniform(size=n)          # keep the stream aligned

    idx = np.nonzero(keep)[0]
    m = len(idx)
    stats["kept_rows"] += m
    key = idx.astype(float)
    ooo = rng.random(m) < f["out_of_order_rate"]    # arrive late
    key[ooo] += rng.integers(5, 60, size=m)[ooo]
    stats["ooo_rows"] += int(ooo.sum())
    dup = rng.random(m) < f["duplicate_rate"]       # redelivered later
    dup_idx = idx[dup]
    dup_key = dup_idx + rng.integers(1, 30, size=len(dup_idx)).astype(float)
    stats["dup_rows"] += int(dup.sum())
    stats["emitted_rows"] += m + len(dup_idx)

    all_idx = np.concatenate([idx, dup_idx])
    all_key = np.concatenate([key, dup_key])
    order = np.argsort(all_key, kind="stable")
    sel = all_idx[order]
    return tmin[sel], values[sel]
