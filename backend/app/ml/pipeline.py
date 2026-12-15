"""Glue between raw per-asset frames and model inputs. Shared by training (train.py) and live scoring (S6c)."""
from dataclasses import dataclass

import pandas as pd

from app.ml import features as F


@dataclass
class AssetData:
    ref: str
    atype: str
    rated_kw: float
    df: pd.DataFrame            # 5-min buckets, trusted values only, columns = metric names
    ambient: pd.Series | None = None   # outside temperature of the asset's building (E11), same index


def building_ambient(assets: list[AssetData], building_of) -> dict[str, pd.Series]:
    """building key -> median of the ambient_temp sensors in that building (chillers and AHUs carry one)."""
    groups: dict[str, list[pd.Series]] = {}
    for a in assets:
        if "ambient_temp" in a.df:
            groups.setdefault(building_of(a.ref), []).append(a.df["ambient_temp"])
    return {k: pd.concat(v, axis=1).median(axis=1) for k, v in groups.items()}


def build_baselines(assets: list[AssetData], until: pd.Timestamp | None = None) -> dict[str, dict]:
    """ref -> {metric: (median, sigma, n, source)}. `until` limits the reference window (the time-holdout test uses
    it so the baseline never sees the test period). An asset's own run history wins; metrics it has too little
    of (standby generator, brand-new asset: E7) come from the median of its same-type peers, marked 'peer'."""
    own: dict[str, dict] = {}
    for a in assets:
        d = a.df if until is None else a.df[a.df.index < until]
        own[a.ref] = F.make_baseline(d, F.detect_mode(d["power"], a.rated_kw), a.ambient)
    by_type: dict[str, list[dict]] = {}
    for a in assets:
        by_type.setdefault(a.atype, []).append(own[a.ref])
    out = {}
    for a in assets:
        peer = F.peer_baseline(by_type[a.atype])
        merged = {m: (v, "peer") for m, v in peer.items()}
        merged.update({m: (v, "own") for m, v in own[a.ref].items()})
        out[a.ref] = merged
    return out


def build_features(assets: list[AssetData], baselines: dict[str, dict]) -> pd.DataFrame:
    parts = []
    for a in assets:
        base = {m: v[0] for m, v in baselines[a.ref].items()}
        mode = F.detect_mode(a.df["power"], a.rated_kw)
        ft = F.hourly_features(a.df, mode, base, a.atype, a.ambient)
        ft.insert(0, "ts", ft.index)
        ft.insert(0, "asset_ref", a.ref)
        parts.append(ft)
    return pd.concat(parts, ignore_index=True)
