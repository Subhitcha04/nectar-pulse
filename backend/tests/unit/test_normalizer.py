import math
from datetime import datetime, timezone

import pytest

from app.ingest.normalizer import Reject, normalize, parse_ts_ms
from app.ingest.refdata import AssetInfo, Mapping, RefData

NOW = int(datetime(2026, 12, 14, 12, 0, tzinfo=timezone.utc).timestamp() * 1000)
TS = "2026-12-14T11:59:00Z"
DEGF_TO_C = (5 / 9, -160 / 9)

REF = RefData(
    assets={
        "CH-B1-01": AssetInfo(1, 1, "chiller"),
        "CH-B4-01": AssetInfo(2, 4, "chiller"),
        "CH-B5-02": AssetInfo(3, 5, "chiller"),
        "GN-B1-01": AssetInfo(4, 1, "generator"),
    },
    mappings={
        ("generic", "supply_temp"): Mapping(1, "degC", 1.0, 0.0),
        ("generic", "fuel_level"): Mapping(11, "%", 1.0, 0.0),
        ("acme", "CHW_SUP_F"): Mapping(1, "degF", *DEGF_TO_C),
        ("acme", "PRESS_PSI"): Mapping(7, "psi", 6.89476, 0.0),
        ("beta", "SUPPLY_TEMP_K"): Mapping(1, "K", 1.0, -273.15),
    },
    metric_unit={1: "degC", 7: "kPa", 11: "%"},
    valid_pairs={("chiller", 1), ("chiller", 7), ("generator", 11)},
)


def row(**kw):
    d = {"asset_ref": "CH-B1-01", "vendor": "generic", "raw_tag": "supply_temp", "unit": "degC", "ts": TS, "value": 7.0}
    d.update(kw)
    return d


def test_generic_passthrough():
    assert normalize(row(), REF, NOW, None) == (1, 1, NOW - 60_000, 7.0, "")


def test_registered_vendor_conversion_degF():
    a = normalize(row(asset_ref="CH-B4-01", vendor="acme", raw_tag="CHW_SUP_F", unit="degF", value=44.6), REF, NOW, None)
    assert a[1] == 1 and a[3] == pytest.approx(7.0) and a[4] == ""


def test_registered_vendor_conversion_psi():
    a = normalize(row(asset_ref="CH-B4-01", vendor="acme", raw_tag="PRESS_PSI", unit="psi", value=100.0), REF, NOW, None)
    assert a[3] == pytest.approx(689.476)


def test_unit_omitted_uses_registered_unit():
    a = normalize(row(vendor="beta", raw_tag="SUPPLY_TEMP_K", unit=None, value=280.15, asset_ref="CH-B5-02"), REF, NOW, None)
    assert a[3] == pytest.approx(7.0) and a[4] == ""


def test_E5_declared_degF_on_kelvin_tag_is_converted_by_declared_unit():
    # CH-B5-02 sends 44.6 labelled degF on a tag registered as K. Registered path would give -228 degC.
    a = normalize(row(asset_ref="CH-B5-02", vendor="beta", raw_tag="SUPPLY_TEMP_K", unit="degF", value=44.6), REF, NOW, None)
    assert a[3] == pytest.approx(7.0) and a[4] == "U"


def test_declared_canonical_unit_on_vendor_tag():
    a = normalize(row(asset_ref="CH-B4-01", vendor="acme", raw_tag="CHW_SUP_F", unit="degC", value=7.0), REF, NOW, None)
    assert a[3] == 7.0 and a[4] == "U"


def test_unconvertible_unit_rejected():
    r = normalize(row(unit="furlong"), REF, NOW, None)
    assert isinstance(r, Reject) and r.reason == "UNIT_MISMATCH"


def test_impossible_value_is_accepted_not_rejected_E3():
    a = normalize(row(value=-4.0), REF, NOW, None)
    assert not isinstance(a, Reject) and a[3] == -4.0   # the worker marks it quality='bad'


@pytest.mark.parametrize("v", [None, "12.5", True, [1], math.nan, math.inf, -math.inf])
def test_non_numeric_values(v):
    r = normalize(row(value=v), REF, NOW, None)
    assert isinstance(r, Reject) and r.reason == "NON_NUMERIC"


def test_unknown_asset_and_unknown_tag_and_wrong_metric():
    assert normalize(row(asset_ref="NOPE"), REF, NOW, None).reason == "UNKNOWN_ASSET"
    assert normalize(row(raw_tag="mystery"), REF, NOW, None).reason == "UNKNOWN_TAG"
    # fuel_level exists as a tag, but a chiller has no fuel
    assert normalize(row(raw_tag="fuel_level", unit="%"), REF, NOW, None).reason == "METRIC_NOT_FOR_ASSET_TYPE"


def test_building_scope_hides_existence():
    assert normalize(row(asset_ref="CH-B4-01"), REF, NOW, {1, 2, 3}).reason == "UNKNOWN_ASSET"
    assert not isinstance(normalize(row(asset_ref="CH-B1-01"), REF, NOW, {1, 2, 3}), Reject)


def test_timestamps():
    assert normalize(row(ts="2026-12-14T12:04:00Z"), REF, NOW, None)[2] == NOW + 240_000       # +4 min ok
    assert normalize(row(ts="2026-12-14T12:06:00Z"), REF, NOW, None).reason == "FUTURE_TIMESTAMP"   # E17
    assert normalize(row(ts="2026-11-01T00:00:00Z"), REF, NOW, None).reason == "TOO_OLD"
    assert normalize(row(ts="yesterday"), REF, NOW, None).reason == "BAD_TIMESTAMP"
    assert normalize(row(ts=None), REF, NOW, None).reason == "BAD_TIMESTAMP"


def test_ts_zone_handling():
    assert parse_ts_ms("2026-12-14T17:29:00+05:30") == parse_ts_ms("2026-12-14T11:59:00Z")
    assert parse_ts_ms("2026-12-14T11:59:00") == parse_ts_ms("2026-12-14T11:59:00Z")   # naive = UTC


def test_malformed_rows():
    assert normalize("junk", REF, NOW, None).reason == "MALFORMED_ROW"
    assert normalize(row(asset_ref=""), REF, NOW, None).reason == "MALFORMED_ROW"
    assert normalize(row(raw_tag=5), REF, NOW, None).reason == "MALFORMED_ROW"
