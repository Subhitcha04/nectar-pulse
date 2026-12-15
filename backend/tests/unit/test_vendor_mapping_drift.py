"""The vendor tag table exists twice: backend/seed/seed.py (what the API trusts) and simulator/config.yaml
(what the simulator sends). If they drift, ingest starts rejecting good data with UNKNOWN_TAG."""
from pathlib import Path

import pytest
import yaml

from seed.seed import VENDOR_MAPPINGS

ROOT = Path(__file__).resolve().parents[2]
CANDIDATES = [ROOT.parent / "simulator" / "config.yaml", Path("/simulator/config.yaml")]


def test_simulator_and_seed_mappings_agree():
    cfg_path = next((p for p in CANDIDATES if p.exists()), None)
    if cfg_path is None:
        pytest.skip("simulator/config.yaml not visible from here (mounted in docker compose, present in CI)")
    cfg = yaml.safe_load(cfg_path.read_text(encoding="utf-8"))
    sim = {(v, m[0]): (metric, m[1], m[2], m[3]) for v, mm in cfg["vendors"].items() for metric, m in mm.items()}
    seed = {(v, tag): (metric, unit, f, o) for v, tag, metric, unit, f, o in VENDOR_MAPPINGS}
    assert set(sim) == set(seed)
    for k, (metric, unit, f, o) in sim.items():
        smetric, sunit, sf, so = seed[k]
        assert (metric, unit) == (smetric, sunit), k
        assert f == pytest.approx(sf) and o == pytest.approx(so), k
