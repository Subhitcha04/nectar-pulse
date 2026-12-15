from app.worker.mysql_sink import rollup_sql


def test_rollup_only_aggregates_trusted_rows():
    # bad (out-of-range spike) and suspect (unit-mislabelled) rows must never reach readings_5m, or they poison baselines
    assert "r.quality = 'ok'" in rollup_sql(1)
