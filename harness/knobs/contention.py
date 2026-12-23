"""Knobs of the contention gate GPU jobs and deploys wait for, in place of the night rule (#1509)."""
from harness.knobs.base import _k

KNOBS = [
    _k("agree_low_available_gb", ["harness/agree.py:LOW_AVAILABLE_GB"], [3, 6, 12], unit="GiB",
       note="GiB of free, inactive, speculative and purgeable memory under which a memory-pressure reading past normal is agreed to; above it the gate stays open and alerts; the model reserve is 6 GiB (#2577, KB #335)"),
    _k("contention_idle", ["harness/contention.py:IDLE_S"], [300.0, 600.0, 900.0, 1800.0], unit="s",
       note="seconds the served lanes must go with no client request (purpose work or unknown) before a GPU job or "
            "deploy starts; a client served since a batch GPU job started pauses it. Store 2026-11-07, 14 d: 2090 "
            "client requests, gaps p50 0.7 s, p99 182 s; at 600 s they form 14 bursts and hold GPU work 0.34 h/day "
            "(0.25 at 300 s, 0.61 at 1800 s) (#1509)"),
    _k("deploy_pause_realert", ["harness/contention.py:PAUSE_REALERT_S"], [21600.0, 43200.0, 86400.0], unit="s",
       note="seconds between alerts while a queue pause keeps a pending deploy waiting, after the first "
            "deploy_wait_alert; 2026-11-15 one alert, then three days of silence behind an owner pause (#2064)"),
    _k("deploy_pause_stale", ["harness/contention.py:PAUSE_STALE_S"], [43200.0, 86400.0, 172800.0], unit="s",
       note="seconds an owner's queue pause may block a pending deploy before the alert says deploys are "
            "blocked by that pause and names who took it and why (#2064)"),
    _k("deploy_pressure_wait", ["harness/contention.py:DEPLOY_PRESSURE_S"], [0.0, 900.0, 1800.0, 3600.0], unit="s",
       note="seconds a deploy waits on memory pressure past normal, counted from its first superseded job, before "
            "it starts anyway; a deploy loads no model, it restarts the servers, and smoke's cold loads are what a "
            "short wait spares; 0 (2322: nothing to wait for once batch work is stopped) starts at once. 2026-11-09: a tts server's 43 GB held pressure at warn and deploy job 1620 waited 15 h "
            "(#1672)"),
    _k("deploy_wait_alert", ["harness/contention.py:DEPLOY_ALERT_S"], [3600.0, 10800.0, 21600.0], unit="s",
       note="seconds a pending deploy waits, counted from its first superseded job, before one alert through "
            "scripts/monit-alert.sh names why; a deploy pause or a running sweep (its own budget) does not alert (#1672)"),
    _k("loop_yield_wait", ["harness/contention.py:LOOP_YIELD_S"], [300.0, 900.0, 1800.0], unit="s",
       note="seconds a due deploy waits for the discover loop to reach a checkpoint and yield, counted from when it was asked, "
            "before the reinstall stops the loop as before; the loop and its evals pause after their case, so a checkpoint is "
            "minutes away (#1675, #2322)"),
    _k("serving_yield", ["harness/contention.py:SERVING_YIELD_S"], [60, 120, 300], unit="s",
       note="seconds a queued job a client waits on (an MCP image or video) lets a running batch measurement finish its case before the worker stops it to resume after; 2026-12-06 the probe's image job waited 895 s behind one eval case of about 327 s per call (#2339)"),
]

NOT_GATING = {
    "harness/agree.py:REALERT_S": "seconds between alerts for one gate whose readings disagree; it gates no outcome (#2577)",
}
