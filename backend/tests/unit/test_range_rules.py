from app.alerts import rules as R


def test_range_severity_needs_repeats_and_escalates():
    assert [R.range_severity(n) for n in (0, 1, 2, 4, 5, 9)] == [None, None, "warning", "warning", "critical", "critical"]


def test_range_windows_are_sane():
    assert R.RANGE_CLEAR_AFTER > R.RANGE_WINDOW      # it must stay open longer than the window that raised it