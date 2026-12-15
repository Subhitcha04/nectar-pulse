"""Nectar Pulse simulator CLI.

  python -m simulator.run backfill --end 2026-12-14T10:00 --days 7
  python -m simulator.run train    --end 2026-12-14T10:00 --days 90
  python -m simulator.run live     --api http://localhost:8000 [--outage-burst 10] [--dry-run]

Run from the repo root. Same seed + same --end  =>  byte-identical output files."""
import argparse
import hashlib
import json
import sys
import time
from collections import defaultdict
from pathlib import Path

import numpy as np
import pandas as pd
import yaml

from .degradation import plan_failures, shapes_for
from .faults import apply_injections, emit_series, gateway_outages, theft_events
from .fleet import UNITS, build_fleet
from .physics import simulate_asset
from .weather import TimeAxis, ambient, occupancy

HERE = Path(__file__).parent
OUT = HERE / "out"
STATE = OUT / "state.json"


# ---------------------------------------------------------------- core model
def load_cfg(path=None):
    return yaml.safe_load(open(path or HERE / "config.yaml", encoding="utf-8"))


def parse_end(s: str | None) -> int:
    """--end -> anchor in minutes since epoch (UTC), floored to the minute. Default: now."""
    if s is None:
        return int(time.time() // 60)
    return int(pd.Timestamp(s, tz="UTC").value // 60_000_000_000) if "Z" not in s and "+" not in s \
        else int(pd.Timestamp(s).tz_convert("UTC").value // 60_000_000_000)


class World:
    """Everything deterministic about one (seed, anchor): fleet, failures, and per-asset 1-minute arrays."""

    def __init__(self, cfg, anchor_min):
        self.cfg, self.anchor = cfg, anchor_min
        self.specs = build_fleet(cfg["seed"])
        self.ax = TimeAxis(anchor_min - cfg["epoch_days"] * 1440, anchor_min + cfg["horizon_days"] * 1440)
        self.amb = ambient(self.ax, cfg["seed"])
        self.occ = occupancy(self.ax)
        self.failures = plan_failures(self.specs, anchor_min, cfg)
        self.ctx = {
            "thefts": theft_events(cfg, self.ax, anchor_min),
            "fire_pump_stop_min": {},
        }
        fp = cfg.get("fire_pump_stops_testing")
        if fp:
            self.ctx["fire_pump_stop_min"][fp["asset"]] = anchor_min - int(fp["hours_before_anchor"] * 60)
        self.outages = gateway_outages(cfg, anchor_min)
        self._by_ref = {s.ref: s for s in self.specs}
        self._shape_cache = {}

    def _shapes(self, ref):
        if ref not in self._shape_cache:
            fl = [f for f in self.failures if f.asset == ref]
            self._shape_cache[ref] = shapes_for(fl, self.ax)
        return self._shape_cache[ref]

    def _inherit(self, spec):
        """E12: a failing pump drags its chiller (0.5) and AHU (0.3) with it. Same building, same index."""
        if spec.atype not in ("chiller", "ahu"):
            return 0.0
        pump = self._by_ref[f"PU-B{spec.building}-{spec.idx:02d}"]
        sh, _ = self._shapes(pump.ref)
        d = np.maximum(sh["cavitation"], sh["bearing"])
        return d * (0.5 if spec.atype == "chiller" else 0.3)

    def asset_arrays(self, spec):
        sh, down = self._shapes(spec.ref)
        arrays = simulate_asset(spec, self.ax, self.amb, self.occ, sh, down, self._inherit(spec), self.cfg, self.ctx)
        mislabels = apply_injections(spec, arrays, self.ax, self.anchor, self.cfg)
        return arrays, mislabels


# ------------------------------------------------------------ raw-tag mapping
def raw_view(cfg, spec, metric, canon):
    """canonical value -> (vendor, raw_tag, unit, raw_value) exactly as that building's gateway would send it."""
    vendor = cfg["vendor_by_building"][spec.building]
    m = cfg["vendors"].get(vendor, {}).get(metric)
    if m is None:
        return "generic", metric, UNITS[metric], canon
    tag, unit, factor, offset = m
    return vendor, tag, unit, (canon - offset) / factor


def series_rows(world, spec, metric, arrays, mislabels, t_from, t_to, step, slot, stats, cfg):
    """Emitted rows for one series in [t_from, t_to). Returns dict of numpy arrays or None."""
    ax = world.ax
    sel = (ax.tmin >= t_from) & (ax.tmin < t_to) & (ax.tmin % step == 0)
    if not sel.any():
        return None
    t = ax.tmin[sel]
    canon = arrays[metric][sel]
    t, canon = emit_series(spec, metric, t, canon, cfg, slot, world.outages, stats)
    if len(t) == 0:
        return None
    vendor, tag, unit, raw = raw_view(cfg, spec, metric, canon)
    units = np.full(len(t), unit, dtype=object)
    for m, t0, t1 in mislabels:           # E5: sensor sends degF but the tag is registered as degC / K
        if m == metric:
            w = (t >= t0) & (t < t1)
            if w.any():
                raw = raw.copy()
                raw[w] = canon[w] * 9 / 5 + 32
                units[w] = "degF"
                stats["mislabel_rows"] += int(w.sum())
    return {"asset_ref": spec.ref, "vendor": vendor, "raw_tag": tag, "t": t, "value": raw, "unit": units}


def collect(world, t_from, t_to, step, slot=0, cfg=None):
    cfg = cfg or world.cfg
    stats = defaultdict(int)
    parts = []
    for spec in world.specs:
        arrays, mis = world.asset_arrays(spec)
        for mi, metric in enumerate(spec.metrics):
            r = series_rows(world, spec, metric, arrays, mis, t_from, t_to, step, slot + mi, stats, cfg)
            if r is not None:
                parts.append(r)
    return parts, stats


def to_frame(parts):
    """Interleave series by (running max of) arrival time, so the file looks like a real feed."""
    n = sum(len(p["t"]) for p in parts)
    sid = np.empty(n, dtype=np.int32)
    t = np.empty(n, dtype=np.int64)
    v = np.empty(n)
    ucode = np.empty(n, dtype=np.int16)
    arr = np.empty(n, dtype=np.int64)
    units = {}
    series = []
    i = 0
    for k, p in enumerate(parts):
        m = len(p["t"])
        series.append((p["asset_ref"], p["vendor"], p["raw_tag"]))
        sid[i:i + m] = k
        t[i:i + m] = p["t"]
        v[i:i + m] = p["value"]
        ucode[i:i + m] = [units.setdefault(u, len(units)) for u in p["unit"]]
        arr[i:i + m] = np.maximum.accumulate(p["t"])
        i += m
    order = np.argsort(arr, kind="stable")
    sid, t, v, ucode = sid[order], t[order], v[order], ucode[order]
    ulist = list(units)
    s_asset = pd.Categorical.from_codes(sid, categories=[s[0] for s in series]) if False else None
    asset_cat = pd.Index([s[0] for s in series])
    df = pd.DataFrame({
        "asset_ref": pd.Categorical(asset_cat.take(sid)),
        "vendor": pd.Categorical(pd.Index([s[1] for s in series]).take(sid)),
        "raw_tag": pd.Categorical(pd.Index([s[2] for s in series]).take(sid)),
        "unit": pd.Categorical.from_codes(ucode, categories=ulist),
        "ts": t.astype("datetime64[m]").astype("datetime64[s]"),
        "value": np.round(v, 4),
    })
    return df


def write_ground_truth(world, path):
    rows = []
    for f in world.failures:
        ts = lambda m: str(np.datetime64(int(m), "m").astype("datetime64[s]")) + "Z"
        rows.append((f.asset, f.mode, ts(f.onset_min), ts(f.warning_min), ts(f.failure_min), ts(f.down_until_min), f.kind))
    pd.DataFrame(rows, columns=["asset_ref", "mode", "onset_ts", "warning_ts", "failure_ts", "down_until_ts", "kind"]) \
        .to_csv(path, index=False, lineterminator="\n")


def sha(path):
    h = hashlib.sha256()
    with open(path, "rb") as fh:
        for b in iter(lambda: fh.read(1 << 20), b""):
            h.update(b)
    return h.hexdigest()


def iso(m):
    return str(np.datetime64(int(m), "m").astype("datetime64[s]")) + "Z"


# ------------------------------------------------------------------- commands
def cmd_file(args, kind):
    cfg = load_cfg(args.config)
    if args.seed is not None:
        cfg["seed"] = args.seed
    anchor = parse_end(args.end)
    OUT.mkdir(exist_ok=True)
    t0 = time.time()
    world = World(cfg, anchor)
    step = 1 if kind == "backfill" else 5
    parts, stats = collect(world, anchor - args.days * 1440, anchor, step)
    df = to_frame(parts)
    if kind == "backfill":
        out = Path(args.out or OUT / "backfill.csv")
        df["ts"] = df["ts"].astype("datetime64[s]").astype(str) + "Z"
        df.to_csv(out, index=False, lineterminator="\n")
    else:
        out = Path(args.out or OUT / "train.parquet")
        df.to_parquet(out, index=False)
    write_ground_truth(world, OUT / "ground_truth.csv")
    json.dump({"seed": cfg["seed"], "anchor_min": anchor, "anchor_iso": iso(anchor), "config": args.config},
              open(STATE, "w"))
    json.dump(dict(stats), open(OUT / f"stats_{kind}.json", "w"), indent=1)
    print(f"{kind}: {len(df):,} rows -> {out}  anchor={iso(anchor)}  ({time.time() - t0:.1f}s)")
    print(f"sha256 {sha(out)}")
    print("fault stats", dict(stats))


def cmd_live(args):
    import httpx

    cfg = load_cfg(args.config)
    if args.seed is not None:
        cfg["seed"] = args.seed
    if args.end:
        anchor = parse_end(args.end)
    elif STATE.exists():
        st = json.load(open(STATE))
        cfg["seed"], anchor = st["seed"], st["anchor_min"]
    else:
        sys.exit("no state file: run backfill first (or pass --end and --seed)")
    world = World(cfg, anchor)
    live_cfg = dict(cfg, faults=dict(cfg["faults"], dropout_series_share=0.0))
    arrays = {s.ref: world.asset_arrays(s) for s in world.specs}
    last_end = int(args.from_min) if args.from_min else anchor      # next minute still to send
    burst_at = None
    if args.outage_burst:
        burst_at = (time.time() + args.outage_burst * 60, args.outage_burst)   # E8: go silent then dump a backlog
    client = None if args.dry_run else httpx.Client(base_url=args.api, timeout=30)
    token = None
    batch_no = 0
    print(f"live from {iso(last_end)}; api={args.api} dry_run={args.dry_run}")

    def login():
        r = client.post("/auth/login", json={"email": args.email, "password": args.password})
        r.raise_for_status()
        return r.json()["access_token"]

    sent = 0
    silent_until = None
    while True:
        now_min = int(time.time() // 60)
        if now_min >= world.ax.tmin[-1]:
            print("end of simulated horizon"); break
        if burst_at and time.time() >= burst_at[0] and silent_until is None:
            silent_until = time.time() + 120
            print(">> gateway silent for 2 min, then backlog dump (E8)")
        if silent_until and time.time() < silent_until:
            time.sleep(args.poll); continue
        silent_until = None
        t_to = now_min + 1
        if t_to > last_end:
            batch_no += 1
            stats = defaultdict(int)
            rows = []
            for spec in world.specs:
                arr, mis = arrays[spec.ref]
                for mi, metric in enumerate(spec.metrics):
                    r = series_rows(world, spec, metric, arr, mis, last_end, t_to, 1, 1000 + batch_no * 20 + mi, stats, live_cfg)
                    if r is None:
                        continue
                    for tt, vv, uu in zip(r["t"], r["value"], r["unit"]):
                        rows.append({"asset_ref": r["asset_ref"], "vendor": r["vendor"], "raw_tag": r["raw_tag"],
                                     "unit": uu, "ts": iso(tt), "value": round(float(vv), 4)})
            last_end = t_to
            if rows:
                if args.future_fault and batch_no % 15 == 0:                 # E17: a gateway with a wrong clock
                    rows.append({**rows[0], "ts": iso(now_min + 120)})
                for i in range(0, len(rows), args.batch_size):
                    chunk = rows[i:i + args.batch_size]
                    payload = {"source": "api", "readings": chunk}
                    if args.dry_run:
                        print(f"[dry] {len(chunk)} readings, first={chunk[0]}")
                        continue
                    for attempt in (1, 2):
                        r = client.post(args.ingest_path, json=payload, headers={"Authorization": f"Bearer {token}"} if token else {})
                        if r.status_code == 401 and attempt == 1:
                            token = login(); continue
                        break
                    sent += len(chunk)
                    print(f"{iso(t_to - 1)} sent {len(chunk)} readings -> {r.status_code} (total {sent})")
        time.sleep(args.poll)


def main():
    ap = argparse.ArgumentParser(prog="python -m simulator.run")
    ap.add_argument("cmd", choices=["backfill", "train", "live"])
    ap.add_argument("--config"); ap.add_argument("--seed", type=int)
    ap.add_argument("--end", help="anchor, e.g. 2026-12-14T10:00 (UTC). Default: now. Pass it for reproducible output.")
    ap.add_argument("--days", type=int); ap.add_argument("--out")
    ap.add_argument("--api", default="http://localhost:8000")
    ap.add_argument("--ingest-path", default="/ingest/readings")
    ap.add_argument("--email", default="admin@nectardemo.com"); ap.add_argument("--password", default="Admin#12345")
    ap.add_argument("--batch-size", type=int, default=2000); ap.add_argument("--poll", type=float, default=10.0)
    ap.add_argument("--from-min", help="resume live from this minute (epoch minutes)")
    ap.add_argument("--outage-burst", type=float, help="minutes from now at which the gateway goes silent (E8)")
    ap.add_argument("--future-fault", action="store_true", help="occasionally send a future timestamp (E17)")
    ap.add_argument("--dry-run", action="store_true")
    a = ap.parse_args()
    if a.cmd == "live":
        cmd_live(a)
    else:
        a.days = a.days or (7 if a.cmd == "backfill" else 90)
        cmd_file(a, a.cmd)


if __name__ == "__main__":
    main()
