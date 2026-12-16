"""Alert engine: de-duplicated alerts in MySQL, incident grouping, and the two periodic sweeps.

  on_result(...)     called by the scoring service after every live scoring (never for backfilled data, E8)
  alerts_loop(stop)  every 60 s: stale assets + gateway outages (E1); every hour: standby readiness + fuel

DESIGN
  * One OPEN alert per fingerprint is enforced by the DATABASE (alerts.uq_alert_open), not by an if-check, so two workers
    racing on the same asset cannot create duplicates (E10). The loser catches the IntegrityError and updates instead.
  * Severity only ratchets UP while an alert is open; it is cleared by resolving, not by a milder reading.
  * Acknowledged alerts keep absorbing new occurrences (state is never touched by an update): nobody is paged twice.
  * Pending windows use DATA time (the snapshot's ts), so replaying history behaves like live.
  * Incidents: the asset chain is pump -> chiller -> AHU (a failing pump cascades, E12). Open alerts on one chain share
    an incident whose root is the most upstream alerted asset.
"""
import asyncio
import json
import logging
import time
from datetime import datetime, timedelta, timezone

from sqlalchemy import bindparam, text
from sqlalchemy.exc import IntegrityError

from app.alerts import rules as R
from app.core.db import SessionLocal
from app.core.redis_client import redis_client

log = logging.getLogger("alerts")
TRACK_KEY = "alerts:track"                 # HASH fingerprint -> {"bad": iso, "good": iso}
STALE_MAX_AGE_MIN = 120                    # a NEW stale/gateway alert must start within 2 h of the silence (we sweep every minute); older = old data
INCIDENT_KINDS = ("health", "out_of_range", "sensor")
SEV_SQL = "ELT(GREATEST(FIELD(severity,'info','warning','critical'), FIELD(:sev,'info','warning','critical')), 'info','warning','critical')"


def _naive(ts) -> datetime:
    ts = ts.to_pydatetime() if hasattr(ts, "to_pydatetime") else ts
    return ts.astimezone(timezone.utc).replace(tzinfo=None) if ts.tzinfo else ts


async def _audit(session, entity_id: int, action: str, diff: dict, actor_id: int | None = None) -> None:
    await session.execute(text("INSERT INTO audit_log (actor_id, entity, entity_id, action, diff) VALUES (:u, 'alert', :i, :a, :d)"),
                          {"u": actor_id, "i": entity_id, "a": action, "d": json.dumps(diff)})


async def raise_alert(session, asset_id: int, fp: str, kind: str, severity: str, message: str,
                      first_seen: datetime, ts: datetime) -> tuple[int, bool]:
    """Open the alert for `fp`, or add an occurrence to the one that is already open. Returns (alert_id, created)."""
    upd = text(f"UPDATE alerts SET last_seen = GREATEST(last_seen, :ts), occurrence_count = occurrence_count + 1, "
               f"severity = {SEV_SQL}, message = :msg WHERE fingerprint = :fp AND state <> 'resolved'")
    params = {"ts": ts, "sev": severity, "msg": message[:255], "fp": fp}
    res = await session.execute(upd, params)
    created = False
    if res.rowcount == 0:
        try:
            async with session.begin_nested():
                await session.execute(text(
                    "INSERT INTO alerts (asset_id, fingerprint, kind, severity, message, first_seen, last_seen) "
                    "VALUES (:a, :fp, :k, :sev, :msg, :fs, :ts)"),
                    {"a": asset_id, "fp": fp, "k": kind, "sev": severity, "msg": message[:255], "fs": first_seen, "ts": ts})
            created = True
        except IntegrityError:                      # another worker opened it between our UPDATE and INSERT
            await session.execute(upd, params)
    aid = (await session.execute(text("SELECT id FROM alerts WHERE fingerprint = :fp AND state <> 'resolved'"), {"fp": fp})).scalar_one()
    if created:
        await _audit(session, aid, "open", {"fingerprint": fp, "severity": severity, "message": message})
        if kind in INCIDENT_KINDS:
            await link_incident(session, aid, asset_id)
    return aid, created


async def resolve_alert(session, fp: str, note: str = "auto") -> int:
    rows = (await session.execute(text("SELECT id FROM alerts WHERE fingerprint = :fp AND state <> 'resolved'"), {"fp": fp})).all()
    for r in rows:
        await session.execute(text("UPDATE alerts SET state = 'resolved' WHERE id = :i"), {"i": r.id})
        await _audit(session, r.id, "resolve", {"by": note})
    return len(rows)


# ----------------------------------------------------------------------------- incidents
async def _chain(session, asset_id: int) -> dict[int, int]:
    """asset id -> depth (0 = most upstream) for every asset in the same pump->chiller->AHU tree."""
    rows = (await session.execute(text("SELECT id, parent_asset_id FROM assets"))).all()
    parent = {r.id: r.parent_asset_id for r in rows}
    root = asset_id
    while parent.get(root):
        root = parent[root]
    depth = {root: 0}
    changed = True
    while changed:
        changed = False
        for i, p in parent.items():
            if p in depth and i not in depth:
                depth[i] = depth[p] + 1
                changed = True
    return depth


async def link_incident(session, alert_id: int, asset_id: int) -> int | None:
    depth = await _chain(session, asset_id)
    ids = list(depth)
    q = text("SELECT id, asset_id, incident_id, message FROM alerts WHERE state <> 'resolved' AND asset_id IN :ids "
             "AND kind IN ('health', 'out_of_range', 'sensor')").bindparams(bindparam("ids", expanding=True))
    rows = (await session.execute(q, {"ids": ids})).all()
    if len(rows) < 2:
        return None                                  # a lone alert needs no incident
    inc = min((r.incident_id for r in rows if r.incident_id), default=None)
    root_row = min(rows, key=lambda r: (depth[r.asset_id], r.id))
    cause = f"{root_row.message}"[:255]
    if inc is None:
        inc = (await session.execute(text("INSERT INTO incidents (root_asset_id, suspected_cause) VALUES (:r, :c)"),
                                     {"r": root_row.asset_id, "c": cause})).lastrowid
    else:
        await session.execute(text("UPDATE incidents SET root_asset_id = :r, suspected_cause = :c WHERE id = :i"),
                              {"r": root_row.asset_id, "c": cause, "i": inc})
    await session.execute(text("UPDATE alerts SET incident_id = :i WHERE id IN :ids AND (incident_id IS NULL OR incident_id <> :i)")
                          .bindparams(bindparam("ids", expanding=True)),
                          {"i": inc, "ids": [r.id for r in rows]})
    return inc


# ----------------------------------------------------------------------------- health + sensor alerts
async def _track_get(fp: str) -> R.Track:
    raw = await redis_client.hget(TRACK_KEY, fp)
    if not raw:
        return R.Track()
    d = json.loads(raw)
    return R.Track(datetime.fromisoformat(d["bad"]) if d.get("bad") else None,
                   datetime.fromisoformat(d["good"]) if d.get("good") else None)


async def _track_set(fp: str, t: R.Track) -> None:
    if t.bad_since is None and t.good_since is None:
        await redis_client.hdel(TRACK_KEY, fp)
    else:
        await redis_client.hset(TRACK_KEY, fp, json.dumps({"bad": t.bad_since and t.bad_since.isoformat(),
                                                           "good": t.good_since and t.good_since.isoformat()}))


async def on_result(session, asset_id: int, ref: str, r, backfill: bool = False) -> None:
    """r = app.ml.scoring.Result. Backfilled data (older than 15 min when it arrived) is scored but NEVER alerts (E8)."""
    if backfill:
        return
    ts = _naive(r.ts)
    fp = f"{asset_id}-health-model"
    step = R.health_step(await _track_get(fp), ts, r.score, r.state)
    await _track_set(fp, step.track)
    if step.action == "raise":
        top = (r.top_factors.get("factors") or [{}])[0].get("factor")
        msg = f"{ref} health {r.score:.0f}/100 ({r.band}), p(fail 72h)={r.p_fail:.2f}" + (f", driver: {top}" if top else "")
        if r.rul_hours:
            msg += f", est. {r.rul_hours:.0f} h to failure"
        await raise_alert(session, asset_id, fp, "health", step.severity, msg, step.track.bad_since or ts, ts)
    elif step.action == "resolve":
        await resolve_alert(session, fp, "recovered")
        await _track_set(fp, R.Track())

    stuck = list(r.top_factors.get("stuck_sensors") or [])
    for m in stuck:
        await raise_alert(session, asset_id, f"{asset_id}-sensor-{m}", "sensor", "warning",
                          f"{ref}: {m} sensor stuck (constant while running)", ts, ts)
    if r.state == "sensor_fault":
        await raise_alert(session, asset_id, f"{asset_id}-sensor-power", "sensor", "warning",
                          f"{ref}: no power signal, cannot tell whether it is running", ts, ts)
    open_sensor = (await session.execute(text(
        "SELECT fingerprint FROM alerts WHERE asset_id = :a AND kind = 'sensor' AND state <> 'resolved' "
        "AND fingerprint NOT LIKE '%-stale'"), {"a": asset_id})).scalars().all()
    still = {f"{asset_id}-sensor-{m}" for m in stuck} | ({f"{asset_id}-sensor-power"} if r.state == "sensor_fault" else set())
    for f in open_sensor:
        if f not in still:
            await resolve_alert(session, f, "recovered")


# ----------------------------------------------------------------------------- sweeps
async def stale_sweep(now_ms: float | None = None) -> dict:
    now_ms = now_ms or time.time() * 1000
    seen = await redis_client.zrange("lastseen:asset", 0, -1, withscores=True)
    out = {"stale": 0, "gateway": 0, "resolved": 0}
    async with SessionLocal() as s:
        rows = (await s.execute(text("SELECT id, asset_ref, building_id FROM assets"))).all()
        info = {r.id: r for r in rows}
        by_b: dict[int, list[tuple[int, float]]] = {}
        for member, score in seen:
            a = info.get(int(member))
            if a:
                by_b.setdefault(a.building_id, []).append((a.id, (now_ms - score) / 60000.0))
        open_stale = set((await s.execute(text(
            "SELECT fingerprint FROM alerts WHERE state <> 'resolved' AND fingerprint LIKE '%-sensor-stale'"))).scalars().all())
        open_gw = set((await s.execute(text(
            "SELECT fingerprint FROM alerts WHERE state <> 'resolved' AND kind = 'gateway'"))).scalars().all())
        for b, items_all in by_b.items():
            items = [x for x in items_all if x[1] <= STALE_MAX_AGE_MIN or f"b{b}-gateway" in open_gw]   # old silence = old data, unless we already track it
            stale = [(i, age) for i, age in items if R.stale_severity(age)]
            gw_fp = f"b{b}-gateway"
            if R.is_gateway_outage(len(stale), len(items)):
                first = min(i for i, _ in items)
                oldest = max(age for _, age in stale)
                await raise_alert(s, first, gw_fp, "gateway", "critical",
                                  f"{len(stale)} of {len(items)} live assets in building {b} silent (oldest {oldest:.0f} min): "
                                  f"likely gateway/network fault", datetime.utcnow(), datetime.utcnow())
                out["gateway"] += 1
                for i, _ in stale:                    # the gateway alert explains them: no per-asset alert storm
                    if f"{i}-sensor-stale" in open_stale:
                        out["resolved"] += await resolve_alert(s, f"{i}-sensor-stale", "covered by gateway alert")
                continue
            if gw_fp in open_gw:
                out["resolved"] += await resolve_alert(s, gw_fp, "data flowing again")
            for i, age in items_all:
                fp, sev = f"{i}-sensor-stale", R.stale_severity(age)
                if sev and (age <= STALE_MAX_AGE_MIN or fp in open_stale):
                    await raise_alert(s, i, fp, "sensor", sev, f"{info[i].asset_ref}: no data for {age:.0f} min",
                                      datetime.utcnow() - timedelta(minutes=age), datetime.utcnow())
                    out["stale"] += 1
                elif not sev and fp in open_stale:
                    out["resolved"] += await resolve_alert(s, fp, "data flowing again")
        await s.commit()
    return out


RANGE_KEY = "range:bad"        # ZSET written by the worker sink: "asset:metric:ts_ms:value" -> ts_ms (FRESH impossible readings only)


async def range_sweep(now_ms: float | None = None) -> dict:
    """E3 as an alert: a reading outside the asset type's physically possible range (negative temperature on a running
    chiller, 250 degC supply water) is stored as quality 'bad' and kept out of the score; here it ALSO tells a human the
    sensor is lying. 2 impossible readings in 15 min = warning, 5 = critical. One alert per asset+metric (fingerprint),
    so repeats are grouped, never duplicated (E10). It clears after 30 quiet minutes. Backfilled data never gets here (E8)."""
    now_ms = now_ms or time.time() * 1000
    out = {"raised": 0, "resolved": 0}
    raw = await redis_client.zrangebyscore(RANGE_KEY, now_ms - R.RANGE_CLEAR_AFTER.total_seconds() * 1000, "+inf", withscores=True)
    recent_cut = now_ms - R.RANGE_WINDOW.total_seconds() * 1000
    groups: dict[tuple[int, int], list[tuple[float, float]]] = {}
    for member, score in raw:
        a, m, _ts, v = member.split(":", 3)
        groups.setdefault((int(a), int(m)), []).append((float(score), float(v)))
    now = datetime.utcfromtimestamp(now_ms / 1000)
    async with SessionLocal() as s:
        info = {r.id: r for r in (await s.execute(text("SELECT id, asset_ref, asset_type FROM assets"))).all()}
        mets = {r.id: r for r in (await s.execute(text("SELECT id, name, canonical_unit FROM metrics"))).all()}
        rng = {(r.asset_type, r.metric_id): (r.valid_min, r.valid_max) for r in (await s.execute(
            text("SELECT asset_type, metric_id, valid_min, valid_max FROM asset_type_profiles"))).all()}
        open_fps = set((await s.execute(text(
            "SELECT fingerprint FROM alerts WHERE state <> 'resolved' AND fingerprint LIKE '%-range-%'"))).scalars().all())
        active = set()
        for (a, m), pts in groups.items():
            asset, met = info.get(a), mets.get(m)
            if not asset or not met:
                continue
            fp = f"{a}-range-{m}"
            active.add(fp)                                    # impossible readings seen in the last 30 min: keep it open
            recent = [p for p in pts if p[0] >= recent_cut]
            sev = R.range_severity(len(recent))
            if not sev:
                continue
            lo, hi = rng.get((asset.asset_type, m), (0, 0))
            last_v = max(recent, key=lambda p: p[0])[1]
            msg = (f"{asset.asset_ref}: {met.name} read {last_v:g} {met.canonical_unit}, outside the possible range "
                   f"{lo:g} to {hi:g} ({len(recent)} impossible readings in 15 min): the sensor is probably faulty")
            first = datetime.utcfromtimestamp(min(p[0] for p in recent) / 1000)
            await raise_alert(s, a, fp, "out_of_range", sev, msg, first, now)
            out["raised"] += 1
        for fp in open_fps - active:
            out["resolved"] += await resolve_alert(s, fp, "no impossible readings for 30 min")
        await s.commit()
    return out


async def readiness_sweep() -> dict:
    """Standby generators: no run for READINESS_DAYS (in data time) = the weekly test was missed (E7). And fuel level."""
    out = {"readiness": 0, "fuel": 0}
    async with SessionLocal() as s:
        mets = dict((await s.execute(text("SELECT name, id FROM metrics"))).all())
        gens = (await s.execute(text("SELECT id, asset_ref, rated_power_kw FROM assets WHERE asset_type = 'generator'"))).all()
        for g in gens:
            ref_ts = (await s.execute(text("SELECT MAX(bucket) FROM readings_5m WHERE asset_id = :a AND metric_id = :m"),
                                      {"a": g.id, "m": mets["power"]})).scalar()
            if ref_ts is None:
                continue
            last_run = (await s.execute(text("SELECT MAX(bucket) FROM readings_5m WHERE asset_id = :a AND metric_id = :m "
                                             "AND v_sum / n >= :th"), {"a": g.id, "m": mets["power"], "th": 0.04 * float(g.rated_power_kw)})).scalar()
            fp = f"{g.id}-readiness-test"
            idle_days = (ref_ts - last_run).total_seconds() / 86400 if last_run else 999.0
            if idle_days > R.READINESS_DAYS:
                await raise_alert(s, g.id, fp, "readiness", "warning",
                                  f"{g.asset_ref}: standby generator has not run for {idle_days:.0f} days (weekly test missed)",
                                  datetime.utcnow(), datetime.utcnow())
                out["readiness"] += 1
            else:
                await resolve_alert(s, fp, "test run seen")
            fuel = (await s.execute(text("SELECT v_sum / n FROM readings_5m WHERE asset_id = :a AND metric_id = :m "
                                         "ORDER BY bucket DESC LIMIT 1"), {"a": g.id, "m": mets["fuel_level"]})).scalar()
            ffp = f"{g.id}-fuel-level"
            if fuel is not None:
                sev = R.fuel_severity(float(fuel))
                if sev:
                    await raise_alert(s, g.id, ffp, "fuel", sev, f"{g.asset_ref}: fuel at {float(fuel):.0f}%",
                                      datetime.utcnow(), datetime.utcnow())
                    out["fuel"] += 1
                elif float(fuel) >= R.FUEL_CLEAR:
                    await resolve_alert(s, ffp, "refuelled")
        await s.commit()
    return out


async def alerts_loop(stop: asyncio.Event) -> None:
    log.info("alerts loop started (stale/gateway every 60 s, readiness/fuel every hour)")
    last_hourly = 0.0
    while not stop.is_set():
        try:
            rr = await range_sweep()
            if any(rr.values()):
                log.info("range sweep: %s", rr)
            r = await stale_sweep()
            if any(r.values()):
                log.info("stale sweep: %s", r)
            if time.time() - last_hourly > 3600:
                last_hourly = time.time()
                log.info("readiness sweep: %s", await readiness_sweep())
        except Exception:
            log.exception("alerts sweep failed")
        try:
            await asyncio.wait_for(stop.wait(), timeout=60)
        except asyncio.TimeoutError:
            pass


async def replay(hours: int) -> dict:
    """CLI: re-run the health alert rules over stored snapshots in data-time order (demo/verification; no wall clock)."""
    from types import SimpleNamespace
    n = {"snapshots": 0}
    async with SessionLocal() as s:
        mx = (await s.execute(text("SELECT MAX(ts) FROM health_snapshots"))).scalar()
        rows = (await s.execute(text(
            "SELECT h.asset_id, a.asset_ref, h.ts, h.state, h.band, h.score, h.p_fail, h.rul_hours, h.top_factors "
            "FROM health_snapshots h JOIN assets a ON a.id = h.asset_id WHERE h.ts >= :t ORDER BY h.ts, h.asset_id"),
            {"t": mx - timedelta(hours=hours)})).all()
        for r in rows:
            tf = r.top_factors if isinstance(r.top_factors, dict) else json.loads(r.top_factors or "{}")
            res = SimpleNamespace(ts=r.ts, state=r.state, band=r.band, score=r.score, p_fail=r.p_fail or 0.0,
                                  rul_hours=r.rul_hours, top_factors=tf)
            await on_result(s, r.asset_id, r.asset_ref, res)
            n["snapshots"] += 1
        await s.commit()
    return n


if __name__ == "__main__":
    import sys
    logging.basicConfig(level=logging.INFO)
    if sys.argv[1:2] == ["replay"]:
        print(asyncio.run(replay(int(sys.argv[2]) if len(sys.argv) > 2 else 72)))
    elif sys.argv[1:2] == ["sweep"]:
        async def both():
            return await stale_sweep(), await readiness_sweep()
        print(asyncio.run(both()))