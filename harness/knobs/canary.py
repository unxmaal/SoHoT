"""Knobs of `soh canary` and its weekly queue job (#919, #2438)."""
from harness.knobs.base import _k

C = "harness/canary.py"

KNOBS = [
    _k("canary_hour", [f"{C}:HOUR"], [3, 4, 5],
       note="local hour the weekly canary queue job falls due on its weekday, after the night's sweep (#919, #2438)"),
    _k("canary_stale_days", [f"{C}:STALE_DAYS"], [8, 15],
       note="days without a canary receipt after which soh morning says the canary is stale (#919)"),
    _k("canary_weekday", [f"{C}:WEEKDAY"], [5, 6],
       note="local weekday (Monday 0, Saturday 5, Sunday 6) the weekly canary queue job falls due (#919, #2438)"),
]

NOT_GATING = {
    f"{C}:next_due->timedelta(days)": "one calendar week: the next due time after this week's slot is next week's (#2438)",
    f"{C}:PLANT_DEADLINE_S": "the GPU lock's declared deadline per plant, which a watchdog reads; gates no verdict (#919)",
}

NEVER_CUTS = {
    f"{C}:HOUR": "the hour the weekly canary starts; a schedule cuts no work (#1087)",
    f"{C}:WEEKDAY": "the day the weekly canary starts; a schedule cuts no work (#1087)",
}
