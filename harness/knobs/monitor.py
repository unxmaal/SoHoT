"""Knobs of the machine monitor monit runs: the Data volume floors, its cycle, and how long a fault holds (#1485)."""
from harness.knobs.base import _k

M = "harness/monitor.py"
FILL = ("KB sohot-2026-10-31-hang-disk-full / sohot-1485-disk-measurements-2026-11-01: on 10-31 the Data volume fell "
        "about 2 GiB per 8 min to 6.9 GiB free and the machine hung; the reboot released about 90 GiB")

KNOBS = [
    _k("alert_hold", ["harness/alert_policy.py:HOLD_S"], [1800, 3600, 7200], unit="s",
       note="seconds an outage of SoHoT's work must last before Discord hears of it; owner, 2026-12-04: 'more than an hour or so' (#2310)"),
    _k("alert_remind", ["harness/alert_policy.py:REMIND_S"], [21600, 43200, 86400], unit="s",
       note="seconds between reminders while a posted outage lasts; 86400 is one post a day per outage, where 21600 made the screen lockout alone 26 posts in a week (#2310)"),
    _k("disk_purgeable_floor", ["harness/disk_capacity.py:PURGEABLE_FLOOR_GIB"], [5, 10, 20], unit="GiB",
       note="df free GiB under which macOS purgeable space is not counted toward a disk floor; a 26 GiB scratch write left 4.2 GiB free with the purge not run, so 10 keeps a margin over it (#2575)"),
    _k("monitor_cycle", [f"{M}:CYCLE_S"], [60, 120, 300, 600], unit="s",
       note="seconds between monit's checks; every 'for N cycles' below is its seconds over this (owner, 2026-11-01)"),
    _k("monitor_disk_alert", [f"{M}:DISK_ALERT_GIB"], [25, 50, 100, 150], unit="GiB",
       note="free GiB on the system Data volume below which monit alerts: about 3 h at the 10-31 fill rate (#1485). "
            + FILL),
    _k("monitor_disk_client_floor", ["harness/monitor.py:DISK_CLIENT_FLOOR_GIB"], [2, 5, 10], unit="GiB",
       note="free GiB under which a disk pause refuses a client's image or video job, which writes a few MB, instead of letting it start; above it the job runs under the pause (#2494)"),
    _k("monitor_disk_pause", [f"{M}:DISK_PAUSE_GIB"], [10, 25, 40], unit="GiB",
       note="free GiB at which the queue and running evals pause before monit alerts: about 100 min at the 10-31 "
            "fill rate (#1485). " + FILL),
    _k("monitor_disk_resume", ["harness/monitor.py:DISK_RESUME_GIB"], [5, 8, 15, 25], unit="GiB",
       note="free GiB above monitor_disk_pause the Data volume must reach before a disk pause lifts itself; 8 resumes at 33 GiB, under the 50 GiB alert, so one sweep's worth of room does not flap the queue while a disk that hovers at 25-34 GiB no longer holds batch work for hours (#2494); 2026-11-15 a disk pause held 3.5 days after the disk recovered to 85% (#2066)"),
    _k("monitor_du_timeout", [f"{M}:DU_TIMEOUT_S"], [10, 30, 60, 120], unit="s",
       note="seconds the du of the known growers may take on a disk alert; a du of runs alone took over 3 min on "
            "11-01, so a cut grower reads 'not measured' (KB sohot-1485-disk-measurements-2026-11-01)"),
    _k("monitor_memory_calm", [f"{M}:MEMORY_CALM_S"], [1800, 3600, 7200], unit="s",
       note="seconds memory pressure stays normal before monit ends an episode with one recovered alert; monit.log "
            "11-02..11-12 had normal stretches of 5, 5, 30 and 35 min between warn runs, which 3600 joins into "
            "one episode (#1870)"),
    _k("monitor_memory_warn", [f"{M}:MEMORY_WARN_S"], [300, 600, 1200, 1800], unit="s",
       note="seconds memory pressure holds at warn or worse before monit alerts; on 10-31 the watchdog logged 21 "
            "one-wake warn streaks and 8 of two or more before the hang (KB sohot-1482-2026-10-31-hang-evidence)"),
    _k("monitor_service_down", [f"{M}:SERVICE_DOWN_S"], [300, 600, 1200], unit="s",
       note="seconds a service port stays closed before monit alerts; launchd restarts it meanwhile, so one closed "
            "check is a restart (owner, 2026-11-01; unmeasured)"),
]

NOT_GATING = {
    "harness/alert_policy.py:SAME_EVENT_S": "how close an alert-log row and a monit.log exec line must be to count as one event in the replay; the replay posts nothing (#2310)",
    "harness/alert_policy.py:MAX_PASSES": "the most passes one replay runs, a bound no real log window reaches; the replay posts nothing (#2312)",
    "harness/alert_policy.py:replay(lead_s)": "the cycles monit waited before a service alert, which the replay backs the start up by; the replay posts nothing (#2310)",
    "harness/status_probe.py:INITIALIZE[id]": "the JSON-RPC request number of monit's MCP initialize probe; the server echoes it and nothing branches on it (#2313)",
    "harness/status_probe.py:STATUS_PROBE_S": "how long monit's probe waits for the status page; a slow page is the failure it reports, and the check alerts only after SERVICE_DOWN_S (#2310)",
    "harness/monitor.py:environ(MONIT_SINCE)": "when a fault began, as the caller knows it; it dates a post and the hold's start, and nothing waits on it (#2310)",
    f"{M}:POST_TIMEOUT_S": "how long the Discord webhook post may take; a timeout is reported in the alert line (#1485)",
    f"{M}:CLI_TIMEOUT_S": "how long monit -t, monit summary, launchctl or the notifier may take; a hang only (#1485)",
    f"{M}:POST_CHARS": "Discord's message length limit; presentation only (#1485)",
    f"{M}:UNLOAD_WAIT_S": "how long install waits for the old monit to leave launchd; past it install fails loudly (#1521)",
    f"{M}:START_WAIT_S": "how long install waits for launchd to list the new monit's pid; past it install fails (#1521)",
    f"{M}:BOOTSTRAP_TRIES": "bootstraps install tries before it says monit is not loaded; a failure is loud (#1521)",
    f"{M}:POLL_S": "the pause between launchctl polls; a pace only (#1521)",
    "harness/monitor.py:NEEDS_YOU_TIMEOUT_S": "monit's bound on one Needs-you pass; a pass cut short is retried next cycle and no verdict reads it (#2134)",
    "harness/alert_policy.py:DIGEST_HOUR": "the local hour after which the day's digest line posts; a presentation time, nothing waits on it (#2310)",
    "harness/alert_policy.py:TEXT_CHARS": "characters of an alert's text kept in a post; presentation only (#2310)",
    "harness/alert_policy.py:DIGEST_KEEP": "held alerts the policy state keeps for the digest; a day's worth, the digest line counts them (#2310)",
    "harness/disk_capacity.py:GIB": "bytes per GiB, a unit (#2575)",
    "harness/disk_capacity.py:REUSE_S": "seconds a purgeable-space reading is reused, so a loop does not start swift per row; it paces a read (#2575)",
    "harness/disk_capacity.py:SWIFT_TIMEOUT_S": "seconds the swift read may take; a timeout leaves df's reading alone, it halts nothing (#2575)",
}

NEVER_CUTS = {
    "harness/alert_policy.py:REMIND_S": "paces the reminders of a posted outage; every reminder is posted when due, so it discards no post (#2310)",
    f"{M}:CYCLE_S": "how often monit checks; a pace, it cuts no work (#1485)",
}
