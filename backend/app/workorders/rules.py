"""Pure work-order rules (no DB): state machine, priority, default skills/tools.  S9 replaces the skills text with LLM output."""
TRANSITIONS = {            # state -> {action: new_state}
    "open": {"assign": "assigned", "close": "closed"},
    "assigned": {"assign": "assigned", "start": "in_progress", "close": "closed"},     # reassigning keeps it 'assigned'
    "in_progress": {"assign": "in_progress", "close": "closed"},
    "closed": {},                                                                        # terminal: reopen = a NEW work order
}
CLOSURE_CODES = ("fixed", "false_alarm", "sensor_fault", "not_reproduced")
MIN_NOTES = 10             # 'fixed' must say what was done


def next_state(state: str, action: str) -> str | None:
    return TRANSITIONS.get(state, {}).get(action)


def priority_for(severity: str, criticality: str) -> str:
    """info->low, warning->medium, critical->high; a life-critical asset (fire pump) goes one level up."""
    level = {"info": 0, "warning": 1, "critical": 2}[severity] + (1 if criticality == "life_critical" else 0)
    return ("low", "medium", "high", "critical")[min(level, 3)]


SKILLS = {
    "chiller": (["HVAC refrigeration technician", "vibration analysis"], ["manifold gauges", "vibration analyser", "leak detector"]),
    "pump": (["mechanical fitter", "vibration analysis"], ["laser alignment kit", "vibration analyser", "torque wrench"]),
    "ahu": (["HVAC technician", "electrical (VFD)"], ["multimeter", "differential pressure gauge", "belt tension gauge"]),
    "generator": (["generator technician", "electrical (LV)"], ["load bank", "battery tester", "fuel dipstick"]),
    "elevator": (["licensed elevator mechanic"], ["lockout/tagout kit", "megger", "guide-rail gauge"]),
}


def defaults_for(asset_type: str) -> tuple[list[str], list[str]]:
    return SKILLS.get(asset_type, (["general maintenance technician"], ["basic toolkit"]))