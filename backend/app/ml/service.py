"""Scoring service: new data in Redis (scoring:dirty / scoring:backfill) -> a health snapshot in MySQL.

  worker:   scoring_loop(stop) runs inside `python -m app.worker.main` (sink=mysql); SPOP makes several workers safe
  CLI:      python -m app.ml.service backfill --days 14 --step-h 6 [--asset PU-B2-02]   history for charts, then latest
            python -m app.ml.service latest [--asset ...]                                one fresh snapshot per asset

PITFALLS
  * Everything the model needs comes from `readings_5m` (v_sum / n), never from raw readings: history has n=1, live n~5.
  * SPOP removes the asset id BEFORE scoring. If scoring fails the id is gone until the next reading arrives; acceptable
    here because the next reading is one minute away. (A rollup that must not lose work uses the inflight pattern instead.)
  * Heavy work (pandas, SHAP) runs in a thread so the event loop keeps serving the API/consumer.
  * The model and the baselines come from the ACTIVE model_versions row and are reloaded when that row changes.
"""
import argparse
import asyncio
import json
import logging
import os
import time
from pathlib import Path

import joblib
import numpy as np
import pandas as pd
from sqlalchemy import bindparam, text

from app.core.db import SessionLocal
from app.core.redis_client import BACKFILL_SET, DIRTY_SET, redis_client
from app.alerts import engine as alerts
from app.ml import assess as A
from app.ml import features as F
from app.ml import scoring as S

log = logging.getLogger("scoring")
INTERVAL_S = float(os.environ.get("SCORING_INTERVAL_S", "30"))
BATCH = int(os.environ.get("SCORING_BATCH", "200"))
WINDOW_DAYS = 5
MIN_GAP = pd.Timedelta(minutes=15)       # do not write a new snapshot more often than this unless something changed
MODELS_ROOT = Path(os.environ.get("MODELS_ROOT", "."))


class Ref:
    """Static reference data (assets, metrics): loaded once per process."""
    assets: dict[int, dict] = {}
    by_ref: dict[str, int] = {}
    metrics: dict[str, int] = {}

    @classmethod
    async def load(cls, session) -> None:
        if cls.assets:
            return
        rows = (await session.execute(text("SELECT id, asset_ref, asset_type, rated_power_kw, building_id FROM assets"))).all()
        cls.assets = {r.id: {"id": r.id, "ref": r.asset_ref, "type": r.asset_type, "rated": float(r.rated_power_kw or 0) or None,
                             "building": r.building_id} for r in rows}
        cls.by_ref = {a["ref"]: i for i, a in cls.assets.items()}
        cls.metrics = dict((await session.execute(text("SELECT name, id FROM metrics"))).all())


class ModelStore:
    def __init__(self):
        self.version, self.bundle, self.baselines, self.checked = None, None, None, 0.0

    async def get(self, session):
        if self.version is not None and time.time() - self.checked < 60:
            return self
        row = (await session.execute(text("SELECT id, artifact_path FROM model_versions WHERE is_active = 1 ORDER BY id DESC LIMIT 1"))).first()
        self.checked = time.time()
        if row is None:
            return None
        if row.id != self.version:
            payload = await asyncio.to_thread(joblib.load, MODELS_ROOT / row.artifact_path)
            self.bundle, self.baselines, self.version = payload["bundle"], payload["baselines"], row.id
            log.info("loaded model version %s (%s)", row.id, row.artifact_path)
        return self


async def _wide(session, asset_ids: list[int], metric_ids: list[int], start, end) -> pd.DataFrame:
    q = text("SELECT asset_id, metric_id, bucket, v_sum / n AS v FROM readings_5m "
             "WHERE asset_id IN :a AND metric_id IN :m AND bucket >= :s AND bucket <= :e") \
        .bindparams(bindparam("a", expanding=True), bindparam("m", expanding=True))
    rows = (await session.execute(q, {"a": asset_ids, "m": metric_ids, "s": start, "e": end})).all()
    return pd.DataFrame(rows, columns=["asset_id", "metric_id", "bucket", "v"]) if rows else pd.DataFrame(
        columns=["asset_id", "metric_id", "bucket", "v"])


async def load_window(session, a: dict, days: float):
    """(df, ambient, runtime) for one asset: the last `days` days up to its newest bucket, or None if it has no data."""
    pm = Ref.metrics["power"]
    end = (await session.execute(text("SELECT MAX(bucket) FROM readings_5m WHERE asset_id = :a AND metric_id = :m"),
                                 {"a": a["id"], "m": pm})).scalar()
    if end is None:
        return None
    start = end - pd.Timedelta(days=days)
    names = [m for m in F.ML_METRICS if m in Ref.metrics] + ["runtime_hours"]
    ids = {Ref.metrics[m]: m for m in names if m in Ref.metrics}
    long = await _wide(session, [a["id"]], list(ids), start, end)
    if long.empty:
        return None
    long["metric"] = long["metric_id"].map(ids)
    wide = long.pivot(index="bucket", columns="metric", values="v").astype(float)
    wide.index = pd.DatetimeIndex(wide.index)
    wide = wide.sort_index()
    wide = wide.reindex(pd.date_range(start.replace(second=0, microsecond=0), end, freq="5min"))
    runtime = wide.pop("runtime_hours") if "runtime_hours" in wide else None
    mates = [i for i, x in Ref.assets.items() if x["building"] == a["building"] and x["type"] in ("chiller", "ahu")]
    amb = pd.Series(np.nan, index=wide.index)
    if mates and "ambient_temp" in Ref.metrics:
        al = await _wide(session, mates, [Ref.metrics["ambient_temp"]], start, end)
        if not al.empty:
            al["bucket"] = pd.DatetimeIndex(al["bucket"])
            amb = al.groupby("bucket")["v"].median().astype(float).reindex(wide.index)
    return wide, amb, runtime


def _json(x) -> str:
    def clean(v):
        if isinstance(v, dict):
            return {k: clean(i) for k, i in v.items()}
        if isinstance(v, (list, tuple)):
            return [clean(i) for i in v]
        if isinstance(v, (float, np.floating)):
            return None if not np.isfinite(v) else float(v)
        if isinstance(v, np.integer):
            return int(v)
        return v
    return json.dumps(clean(x))


def _row(asset_id, r, version) -> dict:
    return {"a": asset_id, "ts": r.ts.to_pydatetime().replace(tzinfo=None), "score": None if r.score is None else float(r.score),
            "band": r.band, "state": r.state, "p": None if r.p_fail is None else float(r.p_fail),
            "rul": None if r.rul_hours is None else float(r.rul_hours), "conf": float(r.confidence),
            "tf": _json(r.top_factors), "v": version}


INSERT = ("INSERT INTO health_snapshots (asset_id, ts, score, band, state, p_fail, rul_hours, confidence, top_factors, model_version) "
          "VALUES (:a, :ts, :score, :band, :state, :p, :rul, :conf, :tf, :v)")


async def _save_live(session, asset_id: int, r, version) -> bool:
    last = (await session.execute(text("SELECT ts, band, state FROM health_snapshots WHERE asset_id = :a ORDER BY ts DESC LIMIT 1"),
                                  {"a": asset_id})).first()
    ts = r.ts.to_pydatetime().replace(tzinfo=None)
    if last is not None:
        if last.ts >= ts:
            return False
        if (pd.Timestamp(ts) - pd.Timestamp(last.ts)) < MIN_GAP and last.band == r.band and last.state == r.state:
            return False
    await session.execute(text(INSERT), _row(asset_id, r, version))
    return True


async def _save_mode(session, asset_id: int, df: pd.DataFrame, rated: float) -> None:
    mode = F.detect_mode(df["power"], rated).iloc[-1] if "power" in df else "unknown"
    if mode not in ("off", "idle", "run"):
        return
    last = (await session.execute(text("SELECT `mode` FROM asset_modes WHERE asset_id = :a ORDER BY ts DESC LIMIT 1"), {"a": asset_id})).scalar()
    if last != mode:
        await session.execute(text("INSERT IGNORE INTO asset_modes (asset_id, ts, `mode`) VALUES (:a, :ts, :m)"),
                              {"a": asset_id, "ts": df.index[-1].to_pydatetime(), "m": mode})


async def score_asset(store: ModelStore, asset_id: int, backfill: bool = True) -> str | None:
    """Score one asset's newest hour and store it. Returns the state written (or None).
    backfill=True (CLI, or data that arrived late, E8): score and store, but never raise alerts."""
    async with SessionLocal() as s:
        await Ref.load(s)
        ms = await store.get(s)
        a = Ref.assets.get(asset_id)
        if ms is None or a is None or a["ref"] not in ms.baselines:
            return None
        win = await load_window(s, a, WINDOW_DAYS)
        if win is None:
            return None
        df, amb, rt = win
        rated = a["rated"] or 1.0
        res = await asyncio.to_thread(A.assess, a["ref"], a["type"], rated, df, amb, ms.baselines[a["ref"]], ms.bundle, runtime=rt)
        if not res:
            return None
        wrote = await _save_live(s, asset_id, res[0], ms.version)
        await _save_mode(s, asset_id, df, rated)
        try:
            async with s.begin_nested():                       # a failing alert rule must never lose the snapshot
                await alerts.on_result(s, asset_id, a["ref"], res[0], backfill=backfill)
        except Exception:
            log.exception("alert evaluation failed for %s", a["ref"])
        await s.commit()
        return res[0].state if wrote else None


async def run_once(store: ModelStore) -> int:
    live = set(await redis_client.spop(DIRTY_SET, BATCH) or [])
    late = set(await redis_client.spop(BACKFILL_SET, BATCH) or []) - live      # any fresh data makes it a live asset
    done = 0
    for aid in sorted(live | late, key=int):
        try:
            if await score_asset(store, int(aid), backfill=aid in late):
                done += 1
        except Exception:
            log.exception("scoring failed for asset %s", aid)
    return done


async def scoring_loop(stop: asyncio.Event) -> None:
    store = ModelStore()
    log.info("scoring loop started (every %.0f s)", INTERVAL_S)
    while not stop.is_set():
        try:
            n = await run_once(store)
            if n:
                log.info("scored %d assets", n)
        except Exception:
            log.exception("scoring cycle failed")
        try:
            await asyncio.wait_for(stop.wait(), timeout=INTERVAL_S)
        except asyncio.TimeoutError:
            pass


async def backfill(days: int, step_h: int, only: str | None) -> None:
    store = ModelStore()
    async with SessionLocal() as s:
        await Ref.load(s)
        ms = await store.get(s)
    if ms is None:
        raise SystemExit("no active model_versions row: run `python -m app.ml.train` first")
    total = 0
    for aid, a in sorted(Ref.assets.items()):
        if only and a["ref"] != only:
            continue
        async with SessionLocal() as s:
            win = await load_window(s, a, days + 4)
            if win is None or a["ref"] not in ms.baselines:
                continue
            df, amb, rt = win
            since = df.index[-1] - pd.Timedelta(days=days)
            res = await asyncio.to_thread(A.assess, a["ref"], a["type"], a["rated"] or 1.0, df, amb, ms.baselines[a["ref"]],
                                          ms.bundle, since=since, step_h=step_h)
            await s.execute(text("DELETE FROM health_snapshots WHERE asset_id = :a AND ts >= :t"),
                            {"a": aid, "t": since.to_pydatetime()})
            if res:
                await s.execute(text(INSERT), [_row(aid, r, ms.version) for r in res])
            await s.commit()
            total += len(res)
        await score_asset(store, aid)                       # the newest hour, with SHAP factors
    print(f"history snapshots written: {total}")


async def latest(only: str | None) -> None:
    store = ModelStore()
    n = 0
    async with SessionLocal() as s:
        await Ref.load(s)
    for aid, a in sorted(Ref.assets.items()):
        if only and a["ref"] != only:
            continue
        n += bool(await score_asset(store, aid))
    print(f"snapshots written: {n}")


def main() -> None:
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(name)s: %(message)s")
    ap = argparse.ArgumentParser()
    sub = ap.add_subparsers(dest="cmd", required=True)
    b = sub.add_parser("backfill")
    b.add_argument("--days", type=int, default=14)
    b.add_argument("--step-h", type=int, default=6)
    b.add_argument("--asset")
    l = sub.add_parser("latest")
    l.add_argument("--asset")
    a = ap.parse_args()
    if a.cmd == "backfill":
        asyncio.run(backfill(a.days, a.step_h, a.asset))
    else:
        asyncio.run(latest(a.asset))


if __name__ == "__main__":
    main()