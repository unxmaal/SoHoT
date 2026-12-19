"""Knobs of case supply (#2482)."""
from harness.knobs.base import _k

KNOBS = [
    _k("case_supply_fail_floor", ["harness/case_supply.py:FAIL_FLOOR"], [0.05, 0.1, 0.2],
       note="incumbent fail rate under which a generator family takes no supply while another family fails more (#1892, #2482)"),
    _k("case_supply_margin", ["harness/case_supply.py:SUPPLY_MARGIN"], [0.0, 0.05, 0.1],
       note="power above lane_gate_power each lane is topped up to; a lane under it gets cases written (#2482)"),
    _k("case_supply_max_batches", ["harness/case_supply.py:MAX_BATCHES"], [4, 8, 16], unit="seeds",
       note="seeds one supply run draws from before it stops short of its count (#2482)"),
    _k("case_supply_min_draws", ["harness/case_supply.py:MIN_DRAWS"], [5, 10, 20], unit="draws",
       note="incumbent draws a generator family needs before its own fail rate decides its share of the supply; fewer take the lane mean (#2482)"),
    _k("case_supply_min_gap", ["harness/case_supply.py:MIN_GAP_S"], [600.0, 1800.0, 7200.0], unit="s",
       note="seconds one lane's supply run holds off another, so a close seen twice in a sweep supplies once (#2482)"),
    _k("case_supply_per_run_max", ["harness/case_supply.py:PER_RUN_MAX"], [500, 1500, 3000], unit="cases",
       note="most cases one supply run writes to one lane; the rest wait for the next run (#2482)"),
]

NEVER_CUTS = {
    "harness/case_supply.py:SUPPLY_MARGIN": "sets the power a lane is topped up to; the cases it adds are the work, none is refused by it",
    "harness/case_supply.py:MIN_DRAWS": "picks which fail rate speaks for a family; every family still takes its share of the supply",
}
