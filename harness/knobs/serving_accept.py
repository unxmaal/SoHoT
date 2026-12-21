"""Knobs of serving accept (#2532)."""

KNOBS = []

NOT_GATING = {
    "harness/serving_accept.py:BASELINE_S": "the acceptance definition (an hour of green rows plus one poll), not a limit a run can trade against anything (#2532)",
    "harness/serving_accept.py:PROBE_EVERY_S": "the simulated probe's cadence in the offline run; no live probe reads it (#2532)",
    "harness/serving_accept.py:START": "the simulated clock's origin in the offline run; no live path reads it (#2532)",
    "harness/serving_accept.py:THINK_TOKENS": "the fake gateway's reply size below which a thinking-on request spends it all on reasoning; no live path reads it (#2564)",
    "harness/serving_accept.py:live_homes->run(timeout)": "bounds the read-only units listing; a timeout raises and the check fails, it never passes a home (#2532)",
    "harness/serving_accept.py:live_nodes->run(timeout)": "bounds the read-only nodes listing; a timeout raises and the check fails, it never passes a home (#2549)",
    "harness/serving_accept.py:live_routes->run(timeout)": "bounds the read-only route listing; a timeout raises and the check fails, it never passes a home (#2552)",
}
