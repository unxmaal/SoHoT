"""Knobs of how big a weight, download or repo may be (#751)."""
from harness.knobs.base import _k
from harness.knobs.base import GIB, MACHINE, _k

KNOBS = [
    _k("adapter_floor", ["harness/screen.py:ADAPTER_FLOOR_BYTES"], [1 * GIB, 2 * GIB, 4 * GIB, 8 * GIB],
       note="loose weights under this, named a LoRA or adapter by a tag, are an attachment (#949)"),
    _k("clone_kb_cap", ["harness/inspect.py:CLONE_KB_CAP"], [10_000, 50_000, 250_000, 1_000_000],
       probe="clone_kb_cap", note="KB of weight files in a shallow clone above which a repo is weights in git (#991)"),
    _k("dead_days", ["harness/inspect.py:UPSTREAM_DEAD_DAYS"], [180, 365, 730, 1095, 3650], probe="dead_days",
       note="when a repo counts as abandoned"),
    _k("disk_floor", ["harness/fetching.py:FLOOR_MARGIN"], [0, 10 * GIB, 30 * GIB, 80 * GIB],
       note="room a download must leave above the deploy floor HF_MIN_FREE_GB; one that would go under it waits (#1085, #2011)"),
    _k("download_cap", ["harness/fetching.py:MAX_DOWNLOAD"],
       [20 * GIB, 40 * GIB, 60 * GIB, 120 * GIB], limit="download_gib", unit="GiB", scale=GIB,
       note="the largest download one fetch may take"),
    _k("egress_day", ["harness/egress.py:DAY_CAP_BYTES"], [75 * GIB, 150 * GIB, 300 * GIB, 600 * GIB], limit="egress_day_gib",
       unit="GiB", scale=GIB, note="the most any 24 h window may download from Hugging Face; a candidate over it waits (#2245)"),
    _k("memory_ceiling", ["harness/inspect.py:MEMORY_CEILING", "harness/inspect.py:MEMORY_CEILING_RAM_GB"],
       [8 * GIB, 16 * GIB, 22 * GIB, 32 * GIB, 96 * GIB], limit="ceiling_gb", unit="GiB", predicate=MACHINE,
       scale=GIB, probe="memory_ceiling",
       note="the largest weight this machine can hold; measured on 32 GB and scaled by RAM (#96)"),
    _k("mirror_day", ["harness/egress.py:MIRROR_DAY_CAP_BYTES"], [150 * GIB, 300 * GIB, 600 * GIB], limit="mirror_day_gib",
       unit="GiB", scale=GIB, note="the most any 24 h window may download from the ModelScope mirror, counted apart from Hugging Face (#2483)"),
    _k("quants_tries", ["harness/quants.py:TRIES"], [2, 4, 8],
       note="quantized descendants inspected per too-big or unloadable base before giving up; each is one registry call (#882)"),
    _k("refetch_window", ["harness/refetch.py:REFETCH_WINDOW_S"], [43200.0, 86400.0, 172800.0], unit="s",
       note="how long a repo's last download holds a refetch with no verdict between (#2161)"),
    _k("size_limit", ["harness/inspect.py:SIZE_LIMIT"], [2, 4, 12, 24, 64], probe="size_limit",
       note="how many named weights get sized per repo"),
    _k("size_refreshes", ["harness/inspect.py:SIZE_REFRESHES"], [5, 10, 30],
       note="stale cached HF sizes one process asks for again, so an expiry never asks the rate-limited "
            "registry for every entry in one sweep (#1936)"),
    _k("size_ttl", ["harness/inspect.py:SIZE_TTL_DAYS"], [7, 30, 90], unit="days",
       note="days a cached HF size stands before inspect asks the registry again; hf-sizes.json held 129 "
            "entries with no time on 2026-11-14 (#1936)"),
]

NOT_GATING = {
    "harness/egress.py:ledger(days)": "how many days of downloads a report lists; it drops and refuses nothing (#2483)",
    "harness/mirror.py:TIMEOUT_S": "seconds one mirror request waits; a timeout falls back to Hugging Face and drops no candidate (#2483)",
    "harness/egress.py:ALERT_AT": "the fill at which a Needs-you line is raised; it raises a line and refuses no download (#2245)",
    "harness/egress.py:DAY_S": "the 24 h the day cap counts over, as the issue names it; the cap egress_day is the knob (#2245)",
    "harness/inspect.py:Fit.ceiling": "the ceiling decide() judged against, recorded on the verdict; its default 0 means none (#880)",
    "harness/torch_device.py:MAX_HEADER": "refuses a safetensors header past 64 MiB as unreadable; no dtype choice or run gates on it (#1013)",
    "harness/variants.py:LORA_FRACTION": "tells an add-on file from a checkpoint in one listing; no size, run or machine gates on it (#947)",
    "harness/memory_store/revisit.py:STALE_CEILING_GB":"absorbs rounding of one machine's probed ceiling; a real ceiling change is GiBs (#880)",
}

NEVER_CUTS = {
    "harness/inspect.py:Fit.upstream_idle_days": "a measured age recorded on the verdict; 0 means unmeasured (#1087)",
    "harness/inspect.py:SIZE_TTL_DAYS": "how old a cached size may grow before it is asked again; it drops nothing, "
                                        "and the asking it starts is capped and cut as size_refreshes (#1936)",
}
