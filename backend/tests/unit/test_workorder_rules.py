from app.workorders import rules as R


def test_state_machine():
    assert R.next_state("open", "assign") == "assigned" and R.next_state("assigned", "start") == "in_progress"
    assert R.next_state("in_progress", "close") == "closed"
    assert R.next_state("open", "start") is None                     # cannot start before it is assigned
    assert R.next_state("closed", "assign") is None and R.next_state("closed", "close") is None   # terminal
    assert R.next_state("in_progress", "assign") == "in_progress"    # reassigning does not roll the state back


def test_priority_escalates_for_life_critical_and_caps():
    assert R.priority_for("warning", "normal") == "medium" and R.priority_for("critical", "normal") == "high"
    assert R.priority_for("warning", "life_critical") == "high" and R.priority_for("critical", "life_critical") == "critical"
    assert R.priority_for("info", "normal") == "low"


def test_defaults_cover_every_type_and_unknown_falls_back():
    for t in ("chiller", "pump", "ahu", "generator", "elevator"):
        s, tl = R.defaults_for(t)
        assert s and tl
    assert R.defaults_for("boiler")[0] == ["general maintenance technician"]