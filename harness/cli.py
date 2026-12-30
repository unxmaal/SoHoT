"""SoHoT: generate media and talk to the machine, all locally.

    soh image "a red fox in snow" --width 768
    soh video "a fox running" --seconds 2
    soh svg   "a settings gear icon"
    soh web   "a landing page for a coffee roaster"
    soh code  "a python function that parses an ISO timestamp"
    soh extract --file build.log "how many tests failed?"
    soh say   "bonjour" --voice fr-male
    soh voices
    soh hear  --seconds 5

Every command is blocking, because on this hardware everything except video
finishes in around a second: images take about a minute, speech is sub-second.
Video is the exception and it streams its progress rather than going quiet for
forty minutes. There is deliberately no job dispatcher.

Exit status is 0 only when a usable artifact exists. "The command exited 0" is
not evidence: a broken diffusion pipeline emits a uniform grey square at the
right resolution with a clean exit status, so the output is checked before this
reports success.
"""
from __future__ import annotations

import argparse
import sys

from harness import adopt, audio, completion, env, power, proc, resources, throughput, vector  # noqa: F401
from harness.commands import adopt as adopt_cmd
from harness.commands import baseline as baseline_cmd
from harness.commands import api_spend as api_spend_cmd
from harness.commands import benchmarks as benchmarks_cmd
from harness.commands import blame as blame_cmd
from harness.commands import discover_why as discover_why_cmd
from harness.commands import cases as cases_cmd
from harness.commands import chaos as chaos_cmd
from harness.commands import common
from harness.commands import context as context_cmd
from harness.commands import kb_filter as kb_filter_cmd
from harness.commands import hold as hold_cmd
from harness.commands import decline as decline_cmd
from harness.commands import interactive as interactive_cmd
from harness.commands import degenerate as degenerate_cmd
from harness.commands import deploy as deploy_cmd
from harness.commands import floors as floors_cmd
from harness.commands import specs as specs_cmd
from harness.commands import staging as staging_cmd
from harness.commands import discover as discover_cmd
from harness.commands import loop_steps
from harness.commands import gate as gate_cmd
from harness.commands import gateway as gateway_cmd
from harness.commands import gauntlet as gauntlet_cmd
from harness.commands import jobs as jobs_cmd
from harness.commands import judge as judge_cmd
from harness.commands import lanes as lanes_cmd
from harness.commands import lane_feed as lane_feed_cmd
from harness.commands import craft as craft_cmd
from harness.commands import vision as vision_cmd
from harness.commands import coherence as coherence_cmd
from harness.commands import load_log as load_log_cmd
from harness.commands import gguf_aux as gguf_aux_cmd
from harness.commands import residency as residency_cmd
from harness.commands import measure as measure_cmd
from harness.commands import report as report_cmd
from harness.commands import repo_screen as repo_screen_cmd
from harness.commands import reverify as reverify_cmd
from harness.commands import screen as screen_cmd
from harness.commands import spans as spans_cmd
from harness.commands import store as store_cmd
from harness.commands import headless as headless_cmd
from harness.commands import knobs as knobs_cmd
from harness.commands import measure_order as measure_order_cmd
from harness.commands import weedout as weedout_cmd
from harness.commands import climb as climb_cmd
from harness.commands import availability as availability_cmd
from harness.commands import inventory as inventory_cmd
from harness.commands import ledger as ledger_cmd
from harness.commands import families as families_cmd
from harness.commands import funnel as funnel_cmd
from harness.commands import monitor as monitor_cmd
from harness.commands import morning as morning_cmd
from harness.commands import sweep_check as sweep_check_cmd
from harness.commands import runtimes as runtimes_cmd
from harness.commands import otel as otel_cmd
from harness.commands import route_trial as route_trial_cmd
from harness.commands import ask as ask_cmd
from harness.commands import digest as digest_cmd
from harness.commands import unverified as unverified_cmd
from harness.commands import usage as usage_cmd
from harness.commands import canary as canary_cmd
from harness.commands import review as review_cmd
from harness.commands import claude_news as claude_news_cmd
from harness.commands import delegated as delegated_cmd
from harness.commands import local as local_cmd
from harness.commands import scaffold as scaffold_cmd
from harness.commands import volume as volume_cmd
from harness.commands import atomic as atomic_cmd
from harness.commands import ci_times as ci_times_cmd
from harness.commands import burndown as burndown_cmd
from harness.commands import quarantine as quarantine_cmd
from harness.commands import relist as relist_cmd
from harness.commands import fix as fix_cmd
from harness.commands import tool_route as tool_route_cmd
from harness.commands import merge_gate as merge_gate_cmd
from harness.commands import worktrees as worktrees_cmd
from harness.commands import needs_you as needs_you_cmd
from harness.commands import unit_restart as unit_restart_cmd
from harness.commands import node_park as node_park_cmd
from harness.commands import pipeline_yield as pipeline_yield_cmd
from harness.commands import lane_gate as lane_gate_cmd
from harness.commands import owner_picks as owner_picks_cmd
from harness.commands import memtest as memtest_cmd
from harness.commands import lane_bottleneck as lane_bottleneck_cmd
from harness.commands import holdout_sources as holdout_sources_cmd
from harness.commands import code_anchor as code_anchor_cmd
from harness.commands import prior_replay as prior_replay_cmd
from harness.commands import demand as demand_cmd
from harness.commands import serving as serving_cmd
from harness.commands import drill as drill_cmd
from harness.commands import case_supply as case_supply_cmd
from harness.commands import serve_check as serve_check_cmd
from harness.commands import battery as battery_cmd

# What scripts, tests and other modules take from harness.cli, from where it now lives.
from harness.commands.common import say  # noqa: F401
from harness.commands.discover import (SOURCE_TIERS, _report_control, _report_feeds,
    _report_inspect, _report_neighbors, cmd_discover, resolve_registry)  # noqa: F401
from harness.commands.judge import _report_judge_store  # noqa: F401
from harness.commands.lanes import (_generate, _text_route, cmd_svg, lane_model)  # noqa: F401
from harness.commands.loop import (_loop_spend, _queueable, _reopen_retests,
    _spend_and_settle)  # noqa: F401
from harness.commands.measure import (NO_ROWS_FOR_CANDIDATE, _all_refused, _measure,
    _measure_and_adopt, _receipt_at, _summary_row, cmd_throughput, measurable)  # noqa: F401
from harness.commands.report import (_report_queue, retest_line)  # noqa: F401
from harness.commands.screen import (_judge_fits, _report_screen, _screen_plan,
    cmd_fetch)  # noqa: F401
from harness.commands.store import cmd_memory  # noqa: F401


DEFAULT_IMAGE_ENGINE = "mflux:flux2-klein-4b"
DEFAULT_VIDEO_ENGINE = "h3"
#: The music lane's incumbent. Turbo at 8 steps rather than the base model:
#: it is what was measured on this machine (issue #236) and the base model's
#: 32-100 steps have never been run here.
DEFAULT_MUSIC_ENGINE = "acestep:acestep-v15-turbo"

# Every evals/cases/{image,video}/*.yaml pins a resolution. The CLI did not, so
# it inherited whatever each engine defaults to -- 1024 for mflux -- and ran a
# different exam from the suite that chose its engine, which is how two correct
# measurements came to look like a regression (#157, #141, #142). Named rather
# than inlined so tests/test_cli_resolution.py can hold the two to each other.
DEFAULT_RESOLUTION = 512
# Per-lane defaults, set from the eval of 2026-09-06 rather than from a tier
# name. NO SINGLE MODEL WINS ALL FOUR LANES, so there is no one default to
# pick.
#
# EVERY NUMBER BELOW IS FROM ONE EXAM: an M2 Pro with 32 GB, mlx_lm.server
# behind the LiteLLM gateway, DEFAULT_TEMPERATURE 0.2, 2026-09-06. None of it
# has been re-run on a discrete card (#96), and a different temperature is a
# different exam (#90). The names are the gateway nicknames of the time, which
# gateway/config.yaml maps to model ids (#670). Re-derive with:
#   uv run python -m evals.run --modality <lane> --repeat 3 \
#     --candidates local-mid,local-large,q3-4b,q3-8b,q3-14b
#
#   lane     winner       runner-up            why
#   svg      local-large  q3-14b               7/9 both; 4.7s vs 10.0s
#   web      q3-4b        local-large          5/5 vs 3/5 at 21.5s vs 19.1s
#
# svg and web had ONE default until the web lane was widened from two cases to
# five. At two cases local-large and q3-4b both scored 6/6, the lane
# discriminated nothing, and speed decided. At five they separate cleanly and
# they separate the OTHER WAY from svg -- so a single default could only ever
# have been wrong for one of the two lanes.
#
# q3-14b scores marginally better ink on both and is NOT used, because it is a
# hybrid THINKING model: it answers "reply with exactly: OK" in 152 completion
# tokens against 2, and on a real SVG it spends the entire budget reasoning and
# returns null content. `lh svg` timed out twice at 180s on it. q3-8b is worse
# still: 0/9 on svg, every run a timeout. The eval's pass rate and median hid
# this, because an aggregate does not show you HOW the failures fail.
#   code     q3-4b        q3-8b                6/9 both; 2.9s vs 130s
#   extract  local-large  q3-14b               9/10 both; 0.79s vs 13.4s
#
# Qwen2.5-7B (local-large) KEEPS the extract lane on merit: same accuracy as
# Qwen3-14B at seventeen times the speed. Being a generation behind did not
# make it wrong for a job that is one short answer from a log.
#
# Qwen2.5-1.5B (local-mid) was the default for svg and web and scored 2/9 and
# 3/6. That was the single worst consequence of never having compared anything.
DEFAULT_SVG_MODEL = "mlx-community/Qwen2.5-7B-Instruct-4bit"
DEFAULT_WEB_MODEL = "mlx-community/Qwen3-4B-Instruct-2507-4bit"
DEFAULT_CODE_MODEL = "mlx-community/Qwen3-4B-Instruct-2507-4bit"
DEFAULT_EXTRACT_MODEL = "mlx-community/Qwen2.5-7B-Instruct-4bit"
# Best measured on the decide lane (#311), on llama-server, which enforces the lane's schema. #572.
DEFAULT_DECIDE_MODEL = "imajev-4b-Q8_0"
#: infovore claim extraction: Qwen2.5-7B on llama-server, which enforces the reply schema. #654.
DEFAULT_CLAIMS_MODEL = "Qwen2.5-7B-Instruct-Q4_K_M"
#: The agent lane starts on the code lane's typed default until it adopts. #474.
DEFAULT_AGENT_MODEL = DEFAULT_CODE_MODEL
DEFAULT_REPO_MODEL = DEFAULT_CODE_MODEL
#: The ocr lane starts on the reader the image lane's text check already trusts. #562.
DEFAULT_OCR_ENGINE = "osocr:auto"
#: The retrieval lane starts on BM25: no weights, and the bar a model must clear. #563.
DEFAULT_RETRIEVAL_ENGINE = "bm25"
#: The pii lane starts on patterns: no weights, and blind to every name. #564.
DEFAULT_PII_ENGINE = "pii-regex"

TEXT_MODEL_HELP = ("gateway alias, mlx repo id or llamacpp:<stem> "
                   "(default: the lane's adopted model, else {})")
GATEWAY_HELP = ("send the request here verbatim; by default the model's own "
                "server is chosen (gateway, mlx_lm.server or llama-server)")


def build_parser() -> argparse.ArgumentParser:
    ap = argparse.ArgumentParser(prog="soh", description=__doc__.split("\n")[0])
    ap.add_argument("--scratch-home", metavar="DIR", default=None,
                    help="run in scratch home DIR, writing nothing in this home but reaching its interactive "
                         "server, adopted models and gpu lock, as an eval's scratch home does #1867")
    ap.add_argument("--live-home", dest="use_live_home", action="store_true",
                    help="a verb that records a delegation writes the live home, from a checkout that is not the live "
                         "release too; by default it falls into this checkout's scratch home there #2603")
    sub = ap.add_subparsers(dest="command")

    def media(name, help_, engine_default, func):
        p = sub.add_parser(name, help=help_)
        p.add_argument("prompt")
        p.add_argument("-o", "--output")
        p.add_argument("-m", "--model", default=None,
                       help="engine spec, e.g. mflux:z-image-turbo,quantize=4 "
                            f"(default: the lane's adopted model, else {engine_default})")
        p.add_argument("--width", type=int, default=DEFAULT_RESOLUTION)
        p.add_argument("--height", type=int, default=DEFAULT_RESOLUTION)
        p.add_argument("--steps", type=int)
        p.add_argument("--seed", type=int)
        p.set_defaults(func=func)
        return p

    media("image", "generate an image", DEFAULT_IMAGE_ENGINE, lanes_cmd.cmd_image)
    v = media("video", "generate a video", DEFAULT_VIDEO_ENGINE, lanes_cmd.cmd_video)
    v.add_argument("--frames", type=int)
    v.add_argument("--seconds", type=int, help="duration at 24fps")

    for name, help_, func in (("svg", "generate an SVG", lanes_cmd.cmd_svg),
                              ("web", "generate a web page", lanes_cmd.cmd_web)):
        p = sub.add_parser(name, help=help_)
        p.add_argument("prompt")
        p.add_argument("-o", "--output")
        p.add_argument("-m", "--model", default=None,
                       help=TEXT_MODEL_HELP.format(DEFAULT_SVG_MODEL if name == "svg"
                                                   else DEFAULT_WEB_MODEL))
        p.add_argument("--gateway", default=None, help=GATEWAY_HELP)
        p.set_defaults(func=func)
        if name == "svg":
            # `llm` is still the default because it is seconds against a
            # minute, and for a two-shape icon it is sometimes enough. `trace`
            # is the one that draws the picture.
            p.add_argument("--method", choices=("llm", "trace", "icon"),
                           default="llm",
                           help="llm: a language model writes the paths. "
                                "trace: generate an image and vectorize it. "
                                "icon: the same, tuned for a small file")
            p.add_argument("--engine", default=None,
                           help="image engine used by --method trace (default: "
                                "the image lane's adopted model, else "
                                f"{DEFAULT_IMAGE_ENGINE})")
            p.add_argument("--width", type=int, default=512)
            p.add_argument("--height", type=int, default=512)
            p.add_argument("--seed", type=int)

    pr = sub.add_parser("prompt",
                        help="write a prompt for whatever engine this machine "
                             "runs in a lane")
    pr.add_argument("lane", choices=["image", "video"],
                    help="which generating lane the prompt is for")
    pr.add_argument("about", nargs="?", default="",
                    help="what the caller wants. Without it, print the guide")
    pr.add_argument("-m", "--model", default=None,
                    help="the model that writes the prompt (default: the "
                         "extract lane's adopted model, else "
                         f"{DEFAULT_EXTRACT_MODEL})")
    pr.add_argument("--gateway", default=None, help=GATEWAY_HELP)
    pr.add_argument("--quiet", action="store_true",
                    help="omit the engine and guide line from stderr")
    pr.set_defaults(func=lanes_cmd.cmd_prompt)

    c = sub.add_parser("code", help="generate code")
    c.add_argument("prompt")
    c.add_argument("-o", "--output", help="write to a file instead of stdout")
    c.add_argument("-m", "--model", default=None,
                   help=TEXT_MODEL_HELP.format(DEFAULT_CODE_MODEL))
    c.add_argument("--gateway", default=None, help=GATEWAY_HELP)
    c.set_defaults(func=lanes_cmd.cmd_code)

    x = sub.add_parser("extract",
                       help="answer a question about a file or piped input")
    x.add_argument("prompt", help="the question")
    x.add_argument("-f", "--file", help="the material; omit to read stdin")
    x.add_argument("-o", "--output", help="write to a file instead of stdout")
    x.add_argument("-m", "--model", default=None,
                   help=TEXT_MODEL_HELP.format(DEFAULT_EXTRACT_MODEL))
    x.add_argument("--gateway", default=None, help=GATEWAY_HELP)
    x.set_defaults(func=lanes_cmd.cmd_extract)

    dc = sub.add_parser("decide", help="answer a schema's fields, with a "
                        "probability per choice")
    dc.add_argument("prompt", nargs="?", help="the question")
    dc.add_argument("--schema",
                    help="a JSON file or inline JSON: {field: {type: enum|boolean, "
                         "description, choices}}")
    dc.add_argument("-f", "--file", help="the material; omit to read stdin")
    dc.add_argument("-m", "--model", default=None,
                    help=TEXT_MODEL_HELP.format(DEFAULT_DECIDE_MODEL))
    dc.add_argument("--gateway", default=None, help=GATEWAY_HELP)
    dc.add_argument("--batch", help="JSONL of {id, question, context, schema}; "
                    "answers each item, resumable. #683")
    dc.add_argument("--out", help="with --batch: the JSONL to append "
                    "{id, answers, probs, error} lines to")
    dc.add_argument("--concurrency", type=int, default=4,
                    help="with --batch: items in flight at once (default 4)")
    dc.set_defaults(func=lanes_cmd.cmd_decide)

    ls = sub.add_parser("label-score", help="score local labels against Claude's "
                        "checks and gold, with a confidence threshold per field. #683")
    ls.add_argument("--labels", required=True, help="the `soh decide --batch` output")
    ls.add_argument("--checks", help="JSONL of {id, answers} from Claude")
    ls.add_argument("--gold", help="JSON {id: {field: value}} or JSONL {id, answers}")
    ls.add_argument("--target", type=float, default=0.95,
                    help="local accuracy a suggested threshold must reach (default 0.95)")
    ls.set_defaults(func=lanes_cmd.cmd_label_score)

    lsel = sub.add_parser("label-select", help="write the fields Claude should "
                          "check blind: below threshold, plus every Nth item. #683")
    lsel.add_argument("--items", required=True, help="the `soh decide --batch` input")
    lsel.add_argument("--labels", required=True, help="the `soh decide --batch` output")
    lsel.add_argument("--out", required=True, help="JSONL of {id, question, context, schema}")
    lsel.add_argument("--threshold", type=float, default=0.9,
                      help="check a field whose confidence is below this (default 0.9)")
    lsel.add_argument("--thresholds", default="",
                      help='per-field overrides as inline JSON, e.g. {"q1": 0.8}')
    lsel.add_argument("--every", type=int, default=0,
                      help="also check every Nth item whole (default 0, none)")
    lsel.set_defaults(func=lanes_cmd.cmd_label_select)

    s = sub.add_parser("say", help="speak text aloud")
    s.add_argument("text", help="the text, or - to read stdin")
    s.add_argument("-o", "--output")
    s.add_argument("--voice", default=audio.DEFAULT_VOICE,
                   help="a cloned preset or a kokoro voice; see `soh voices`")
    s.add_argument("--speed", type=float, default=1.0)
    s.add_argument("-m", "--model", default=None,
                   help="tts model, overriding the voice's (a kokoro voice uses "
                        "the lane's adopted model, else "
                        f"{audio.default_tts_model()})")
    s.add_argument("--base-url", default=audio.DEFAULT_BASE_URL)
    s.add_argument("--no-play", dest="play", action="store_false", default=True)
    s.set_defaults(func=lanes_cmd.cmd_say)

    sub.add_parser("voices", help="list the voices that can be spoken"
                   ).set_defaults(func=lanes_cmd.cmd_voices)

    d = sub.add_parser("discover",
                       help="what this machine can do, and what has never "
                            "been measured")
    d.add_argument("--lane", help="only this modality")
    d.add_argument("--gap", action="store_true",
                   help="only what has never been run")
    d.add_argument("--external", action="store_true",
                   help="ask the registries what exists that this machine has "
                        "never measured (needs --lane)")
    # A step job queued by an older release still carries it; nothing reads it. #2020.
    d.add_argument("--budget-gib", type=float, default=None, dest="budget_gib", help=argparse.SUPPRESS)
    d.add_argument("--repeat", type=int, default=None,
                   help="with --loop --run, repetitions per case when "
                        "measuring a challenger against the incumbent; "
                        "default: what the power calculation needs (#479)")
    d.add_argument("--effect", type=float, default=None,
                   help="the smallest per-cell pass-rate gain worth adopting for")
    d.add_argument("--power-budget-min", type=float, default=power.BUDGET_MIN,
                   help="minutes one paired measure may take per sweep before it pauses and "
                        "resumes next sweep; a powered repeat over it runs the fallback repeat (#591, #813)")
    d.add_argument("--ceiling-h", type=float, default=power.SWEEP_CEILING_H,
                   help="hours a --loop may run from its start; a measurement running at it "
                        "pauses with its rows kept and resumes first next sweep (#806, #813)")
    d.add_argument("--loop", action="store_true",
                   help="every step from a sweep to an adopted winner. Says "
                        "what it would do; --run spends the disk and minutes")
    d.add_argument("--jobs", action="store_true",
                   help="with --loop --run, queue the sweep as work queue jobs, one per step, "
                        "each queuing the next with its own resource class (#1508)")
    d.add_argument("--step", default=None, choices=loop_steps.NAMES,
                   help="run one step of a queued sweep and queue the next (what --jobs queues)")
    d.add_argument("--cycle", default="",
                   help="with --step, the sweep the step belongs to")
    d.add_argument("--sweep", action="store_true",
                   help="read every source family, then report. What running "
                        "a discovery means: --feeds alone leaves the star "
                        "graph unread")
    d.add_argument("--benchmarks", action="store_true",
                   help="sweep the registries for benchmark sources per lane (#491)")
    d.add_argument("--quants", action="store_true",
                   help="follow bases too big or unloadable here, and the incumbents' "
                        "families and compared models, to quantized repos that fit (#882)")
    d.add_argument("--labs", action="store_true",
                   help="read each top lab's newest base model releases directly (#2287)")
    d.add_argument("--papers", action="store_true",
                   help="read HuggingFace daily papers; each is a technique for a lane (#576)")
    d.add_argument("--posts", action="store_true",
                   help="read the `techniques` feeds, practitioners' posts; each entry is a technique (#993)")
    d.add_argument("--ideas", action="store_true",
                   help="read arXiv cs.CL/cs.SE and the pinned runtimes' release notes; each new entry is a technique (#2510)")
    d.add_argument("--triage", action="store_true",
                   help="triage technique proposals into method crossings; --run drafts with the extract "
                        "lane's model, up to --top (#993)")
    d.add_argument("--feeds", action="store_true",
                   help="read the community aggregation feeds for candidates")
    d.add_argument("--sources", action="store_true",
                   help="list discovery sources, when each was last read, and "
                        "any new sources the feeds point at")
    d.add_argument("--judge", action="store_true",
                   help="with --feeds, score each proposal 1-10 with the "
                        "rubric before anything is run")
    d.add_argument("--control", action="store_true",
                   help="score items whose outcome is already known, and report "
                        "whether the rubric separates them. Run this before "
                        "trusting any score")
    d.add_argument("--shape", default="", choices=["", "described", "bare",
                                                   "carded"],
                   help="which known set the control scores. A tier must gate "
                        "on the shape of its own input: `described` is "
                        "hand-written project prose, `carded` is what a "
                        "registry says, `bare` is a name and nothing else")
    d.add_argument("--runs", type=int, default=3,
                   help="how many times to run the control. The judge samples "
                        "and nothing pins a seed, so one run is one draw")
    d.add_argument("--no-control", action="store_true",
                   help="with --judge --from-store, score without running the "
                        "control first. For a person watching the output, "
                        "never for a Job")
    d.add_argument("--gateway", default=completion.gateway_url(),
                   help="where the judge model is served. A pod reaches the "
                        "host's gateway, not its own localhost")
    d.add_argument("--neighbors", action="store_true",
                   help="repos concentrated in the crowd that builds what "
                        "this machine runs; add --control to check the metric "
                        "before trusting it")
    d.add_argument("--crowd", type=int, default=250,
                   help="with --neighbors, how many people to ask")
    d.add_argument("--budget", type=int, default=900,
                   help="with --neighbors, cap on GitHub API requests")
    d.add_argument("--top", type=int, default=None,
                   help="with --neighbors, how many to show (25); with --loop, a count that overrides "
                        "the sweep ceiling sizing the fetch, screen and measure (#1084)")
    d.add_argument("--inspect", action="store_true",
                   help="clone a candidate's source and say whether it can run "
                        "here, before anything is downloaded")
    d.add_argument("--repos", nargs="*", default=[],
                   help="with --inspect, specific repos instead of the crowd")
    d.add_argument("--try", nargs="+", default=[], dest="try_repos", metavar="REPO",
                   help="an owner request: put these HuggingFace models through inspect and the prefilter, tagged "
                        "owner-requested, ranked first for the fetch, screen and measure; --lane files them (#2291)")
    d.add_argument("--active-b", type=float, default=0.0, dest="active_b", help="with --try, billions of parameters active per token (an MoE's)")
    d.add_argument("--params-b", type=float, default=0.0, dest="params_b", help="with --try --active-b, billions of parameters in all")
    d.add_argument("--from-store", action="store_true",
                   help="with --inspect, take candidates the sweep already "
                        "found and nothing has answered, most-corroborated "
                        "first, instead of rebuilding the crowd. With --judge "
                        "and without --inspect, score what the source tier "
                        "queued and no judge has read")
    d.add_argument("--shard", default="", metavar="I/N",
                   help="with --inspect, take only this worker's slice of the "
                        "candidates. Kubernetes passes the index of an Indexed "
                        "Job; without it every worker does the same work")
    d.add_argument("--coverage", action="store_true",
                   help="of the things this machine runs, which a configured "
                        "source ever surfaced. Precision measures what is "
                        "caught; this measures reach")
    d.add_argument("--winners", action="store_true",
                   help="what the stored runs say won each lane, against the "
                        "defaults this CLI has typed in")
    d.add_argument("--screen", action="store_true",
                   help="screen the highest-ranked rows whose weights are on "
                        "disk, up to --limit, and record whether each ran at "
                        "all. Says what it would "
                        "do unless given --run, and NEVER downloads")
    d.add_argument("--run", action="store_true",
                   help="with --screen, actually run it")
    d.add_argument("--limit", type=int, default=1,
                   help="with --screen --run, how many to screen. One at a "
                        "time: a screen holds a model in memory")
    d.add_argument("--queue", action="store_true",
                   help="what a screen would teach us, best first, from what "
                        "the store already knows. Arithmetic, not a judge")
    d.add_argument("--recurrence", action="store_true",
                   help="what keeps coming back, from the discovery store")
    d.add_argument("--evidence", action="store_true",
                   help="verdicts whose run receipt is no longer on disk, so "
                        "nothing can re-judge them")
    d.add_argument("--requeue", action="store_true",
                   help="with --revisit, retract each one back to inspect")
    d.add_argument("--revisit", action="store_true",
                   help="candidates another machine refused whose reason no "
                        "longer applies here. A verdict is a fact about the "
                        "machine that made it")
    d.add_argument("--comments", type=int, default=0, metavar="N",
                   help="with --feeds, also read the replies on the N newest "
                        "posts per source. The comparative judgements live "
                        "there, not in the post")
    d.add_argument("--platform", action="store_true",
                   help="with --feeds, only what looks like it runs on "
                        "THIS machine")
    d.add_argument("--no-verify", action="store_true",
                   help="with --feeds, skip resolving prose names against the "
                        "registry. Faster, and QUIETER: every unresolved name "
                        "is dropped rather than offered")
    d.set_defaults(func=discover_cmd.cmd_discover)

    f = sub.add_parser("fetch",
                       help="list what the screen fetches as it starts each candidate; nothing is downloaded (#2015)")
    f.add_argument("--lane", default="", help="only this lane's candidates")
    f.set_defaults(func=screen_cmd.cmd_fetch)

    rep = sub.add_parser(
        "report",
        help="one self-contained HTML page showing where the harness stands")
    rep.add_argument("--out", default="",
                     help="where to write it (default: $LOCALHARNESS_HOME/report.html)")
    rep.add_argument("--export", action="store_true",
                     help="write this machine's report as privacy-checked JSON "
                          "(default: $LOCALHARNESS_HOME/reports/<machine>.json)")
    rep.add_argument("--publish", action="store_true",
                     help="publish that JSON to the reports branch and rebuild "
                          "the GitHub Pages site")
    rep.add_argument("--auto-publish", choices=["on", "off"], default="",
                     help="publish at the end of every discovery loop on this "
                          "machine; off until turned on")
    rep.set_defaults(func=report_cmd.cmd_report)
    rr = sub.add_parser("repo-report", help="repo-lane resolve rates, paired comparison and power over "
                        "stored runs, with the task as the unit of analysis (#923)")
    rr.add_argument("runs", nargs="*", type=int, metavar="RUN", help="one run with two candidates, or two runs; "
                    "the first run's candidate is the baseline")
    rr.add_argument("--arms", action="store_true", help="every arm of the runs against a baseline arm, per split "
                    "side, repeats as within-task replicates, with token cost (#995)")
    rr.add_argument("--plan", action="store_true", help="before a run: tasks x repeats each split side needs to "
                    "see --effect, from the runs' baseline rates when given (#995)")
    rr.add_argument("--baseline", default="", help="the baseline arm: a receipt key or a context spec "
                    "(default: the arm with no context)")
    rr.add_argument("--effect", type=float, default=0.2, help="per-task lift to plan for or report power at")
    rr.add_argument("--store", default="", help="the store to read, read-only (default: this home's discovery.db)")
    rr.add_argument("--cases", default="", help="the repo cases the task keys come from (default: evals/cases/repo)")
    rr.add_argument("--resamples", type=int, default=3000, help="task bootstrap resamples")
    rr.add_argument("--seed", type=int, default=1)
    rr.set_defaults(func=report_cmd.cmd_repo_report)
    ro = sub.add_parser("repo-route", help="score routing policies offline over stored repo runs: never/always "
                        "route, oracle, applicability-gate cascades, deterministic labels (#891)")
    ro.add_argument("--local", dest="local_run", type=int, required=True, metavar="RUN", help="the local patch-only run")
    ro.add_argument("--cloud", type=int, required=True, metavar="RUN", help="the cloud run")
    ro.add_argument("--agentic", type=int, default=0, metavar="RUN", help="the local agentic (repair) run")
    ro.add_argument("--store", default="", help="the store to read, read-only (default: this home's discovery.db)")
    ro.add_argument("--cases", default="", help="the repo cases prompts are read from (default: evals/cases/repo)")
    ro.set_defaults(func=report_cmd.cmd_repo_route)
    bl = sub.add_parser("baseline", help="each real workload as all local, all Claude and hybrid, from stored rows "
                        "and the shadow replay's summary: rates with intervals, GPU minutes, Claude tokens (#687)")
    bl.add_argument("--store", default="", help="the store to read, read-only (default: this home's discovery.db)")
    bl.add_argument("--summary", default="", help="the replay summary (default: evals/analysis/demand/replay.jsonl)")
    bl.add_argument("--replay", default="", metavar="DIR", help="read a replay working directory instead")
    bl.add_argument("--save", default="", metavar="PATH", help="write the --replay directory's numbers-only summary")
    bl.add_argument("--manifest", default="", help="the census manifest (default: evals/analysis/demand)")
    bl.add_argument("--strata", default="", help="the census strata (default: evals/analysis/demand)")
    bl.add_argument("--lane", action="append", default=[], help="a lane to read from the store (repeatable)")
    bl.add_argument("--gate", type=float, default=None, help="decide: confidence under which a field goes to Claude "
                    "(default: workload_baseline.DECIDE_GATE)")
    bl.add_argument("--candidate", default="adopted", help="the replay candidate the local arm reads")
    bl.add_argument("--bar", type=float, default=None, metavar="RATE", help="the owner's bar: keep or return per row")
    bl.set_defaults(func=baseline_cmd.cmd_baseline)
    rs = sub.add_parser("repo-screen", help="the repo exam's screening subset: pick prints it, anchors writes "
                        "its base/reference outcomes from two stored runs, verdict judges screen runs (#1176)")
    rs.add_argument("action", choices=("pick", "anchors", "verdict"))
    rs.add_argument("runs", nargs="*", type=int, metavar="RUN", help="anchors: base then reference run; "
                    "verdict: the candidate's screen runs, pooled")
    rs.add_argument("--base", type=int, default=0, help="verdict: the base run (default: the anchors' base run)")
    rs.add_argument("--outside-votes", type=int, default=0, help="verdict: independent third-party benchmarks "
                    "that rank the candidate above the base")
    rs.add_argument("--n", type=int, default=0, help="pick: draw this many cases instead of repo_screen_cases")
    rs.add_argument("--write", action="store_true", help="anchors: write the anchors file instead of printing it")
    rs.add_argument("--anchors", default="", help="the anchors file (default: evals/cases/repo/screen_anchors.json)")
    rs.add_argument("--store", default="", help="the store to read, read-only (default: this home's discovery.db)")
    rs.add_argument("--cases", default="", help="the repo cases (default: evals/cases/repo)")
    rs.set_defaults(func=repo_screen_cmd.cmd_repo_screen)

    rub = sub.add_parser(
        "rubric",
        help="label an eval set by hand and score local models on it. #286")
    rub.add_argument("action", choices=["label", "status", "run"])
    rub.add_argument("set", help="eval set directory, or a name under "
                                 "$LOCALHARNESS_HOME/evalsets")
    rub.add_argument("--candidates", default="",
                     help="with run, comma-separated gateway aliases")
    rub.add_argument("--gateway", default=completion.gateway_url())
    rub.add_argument("--port", type=int, default=8766)
    rub.add_argument("--repeat-rate", type=float, default=0.2)
    rub.add_argument("--no-browser", action="store_true")
    rub.set_defaults(func=judge_cmd.cmd_rubric)

    thr = sub.add_parser("throughput", help="requests per hour at several "
                         "in-flight levels against one text spec")
    thr.add_argument("--model", required=True)
    thr.add_argument("--texts",
                     help="JSONL file; each line's --field is one request")
    thr.add_argument("--claims", action="append",
                     help="claims export JSONL; each case is the request the claims lane sends (#665)")
    thr.add_argument("--code", choices=("holdout", "dev", "all"),
                     help="the code lane's cases on this side, sent and checked as the lane runs them (#682)")
    thr.add_argument("--field", default="text")
    thr.add_argument("--n", type=int, default=16)
    thr.add_argument("--levels", default=",".join(str(n) for n in throughput.default_levels()))
    thr.add_argument("--max-tokens", type=int, default=None,
                     help="reply budget; default the lane budget (completion.MAX_TOKENS, or the code/claims lane's)")
    thr.add_argument("--timeout", type=float, default=300.0, help="seconds one request may take")
    thr.add_argument("--gateway", default=completion.gateway_url())
    thr.add_argument("--serve", choices=("vllm-mlx", "vllm-metal"),
                     help="start this engine for a vllm: --model, sweep, then stop it")
    thr.add_argument("--server-pid", type=int,
                     help="sample this server's peak memory (with its children)")
    thr.set_defaults(func=measure_cmd.cmd_throughput)
    gw = sub.add_parser("gateway", help="the gateway's key (#482)")
    gw.add_argument("action", choices=("key",))
    gw.add_argument("--rotate", action="store_true",
                    help="replace the key; the gateway must restart")
    gw.set_defaults(func=gateway_cmd.cmd_gateway)
    use = sub.add_parser("usage", help="real use through the gateway: requests, "
                         "tokens, TTFT, errors and bad tool calls per alias")
    use.add_argument("--lane", default="", help="only sohot-<lane>")
    use.add_argument("--since", default="7d", help="window: 7d, 12h, 30m, 90s")
    use.add_argument("--text", choices=("on", "off"), default="",
                     help="keep bounded prompt and completion text samples (off by default; off deletes them)")
    use.add_argument("--samples", type=int, default=0, metavar="N",
                     help="print the newest N kept text samples with their requests")
    use.set_defaults(func=usage_cmd.cmd_usage)
    spend = sub.add_parser("api-spend", help="dollars the metered gateway aliases spent of the API credit, "
                           "what is left of the api_budget knob, and the top callers (#1214)")
    spend.add_argument("--start", default="", metavar="DAY",
                       help="count spending from this day, such as 2026-10-25 (recorded in the store)")
    spend.set_defaults(func=api_spend_cmd.cmd_api_spend)
    can = sub.add_parser("canary", help="planted candidates with known verdicts, run for real under an "
                         "isolated home; one receipt per run under the canary directory (#919)")
    can.add_argument("canary_cmd", nargs="?", choices=("run", "check", "spend", "queue"), default="run",
                     help="run (default) plants them; queue adds this week's canary as a dated job; check asks whether the adopt gate separates each "
                          "pair on this store's stored results; spend is the isolated home's own step")
    can.add_argument("--run", action="store_true", help="plant them; without it, list the plants and steps")
    can.add_argument("--plant", action="append", default=[], help="only this plant (repeatable)")
    can.add_argument("--lane", default="", help="spend: the lane")
    can.add_argument("--top", type=int, default=1, help="spend: candidates carried the whole way")
    can.set_defaults(func=canary_cmd.cmd_canary)
    rev = sub.add_parser("review", help="the weekly adversarial review: headless Claude Code finds defects, a "
                         "sandboxed reproduction and a refuter verify them, open and recent issues dedup (#1149)")
    rev.add_argument("review_cmd", nargs="?", choices=("run", "stats", "off", "on"), default="run",
                     help="run (default) reviews origin/main; stats is each dimension's precision; off and on "
                          "are the kill switch")
    rev.add_argument("--file", action="store_true",
                     help="file the verified findings, when LH_REVIEW_FILE=1 too; without both it is a dry run")
    rev.add_argument("--fixture", choices=("planted", "clean"), default="",
                     help="review a throwaway repo with a planted unbounded wait, or its fixed twin, as a dry run")
    rev.add_argument("--dimension", action="append", default=[], help="only this dimension (repeatable)")
    rev.add_argument("--wait-h", type=float, default=None,
                     help="how long to wait for the discovery loop to finish first")
    rev.set_defaults(func=review_cmd.cmd_review)
    cn = sub.add_parser("claude-news", help="Claude Code changelog entries newer than the last "
                        "version seen, relevant to this setup first (#866)")
    cn.add_argument("--since", default="", help="digest versions above this one instead of the recorded one")
    cn.add_argument("--changelog", default="", help="read this CHANGELOG.md instead of fetching it")
    cn.add_argument("--settings", default="", help="settings.json to compare (default ~/.claude/settings.json)")
    cn.add_argument("--no-record", action="store_true", help="leave the recorded last-seen version as it is")
    cn.add_argument("--notify", action="store_true",
                    help="desktop notification when any new entry is relevant")
    cn.set_defaults(func=claude_news_cmd.cmd_claude_news)
    ctx = sub.add_parser("context", help="tool-result tokens entering Claude's context, "
                         "per tool or day, from Claude Code transcripts (chars/4 estimate)")
    ctx.add_argument("--since", default=None, help="7d, 12h, or a date such as 2026-10-06 (default 7d; "
                     "every session with --mistakes)")
    ctx.add_argument("--until", default="", help="same forms as --since; default now")
    ctx.add_argument("--by", choices=("tool", "day", "category", "class"), default="tool",
                     help="class (with --carried): what the output was, Read by file kind and edited later (#1333)")
    ctx.add_argument("--source", choices=("transcripts", "otel"), default="transcripts",
                     help="transcripts (chars/4) or the OTel tool_result rows (bytes/4), #868")
    ctx.add_argument("--label", choices=("table", "local"), default="table",
                     help="--by category: the fixed table, or the decide lane for tools it does not name")
    ctx.add_argument("--main-only", action="store_true", help="leave out subagent transcripts")
    ctx.add_argument("--carried", action="store_true",
                     help="tokens each result is carried into later API calls, as a share of all input (#828)")
    ctx.add_argument("--referenced", action="store_true",
                     help="--by class: per KB search, hits shown and hits Claude referenced later (#1333)")
    ctx.add_argument("--mistakes", action="store_true",
                     help="KB mistakes after compaction and per context band vs messages, exact p-values (#1381)")
    ctx.add_argument("--repeats", action="store_true",
                     help="--mistakes: KB rows repeating a recorded class, known-bad Bash command rates per 1k "
                          "calls main vs subagent by week, and what was searched first (#1696)")
    ctx.add_argument("--kb", default="",
                     help="--mistakes: mcm-engine MCP URL or a file of its scroll_entries pages (default $SOH_MCM_URL)")
    ctx.add_argument("--root", default="",
                     help="transcript root (default $SOH_CLAUDE_PROJECTS or ~/.claude/projects)")
    ctx.set_defaults(func=context_cmd.cmd_context)
    kbf = sub.add_parser("kb-filter", help="--eval: does a local model keep the KB search hits sessions "
                         "referenced later, against a lexical and a position cut, on the newest week; --hook runs "
                         "the arm the report ships (#1334)")
    kbf_how = kbf.add_mutually_exclusive_group(required=True)
    kbf_how.add_argument("--eval", action="store_true", help="build the labelled set, score, report")
    kbf_how.add_argument("--hook", action="store_true", help="read a PostToolUse event on stdin and print the "
                         "filtered search result, by the arm and cuts in DIR's report")
    kbf_how.add_argument("--settings", action="store_true", help="print the settings.json block that runs --hook")
    kbf.add_argument("--dir", required=True, help="working directory: set.jsonl, <arm>.jsonl scores, report.json, "
                     "vocab.json")
    kbf.add_argument("--since", default="30d", help="transcripts from here build the labelled set")
    kbf.add_argument("--days", type=float, default=7.0, help="the newest DAYS of searches are held out")
    kbf.add_argument("--tune", type=int, default=300, help="earlier searches the decide threshold is tuned on")
    kbf.add_argument("--arms", default="decide,extract", help="model arms to score: decide, extract")
    kbf.add_argument("--no-model", action="store_true", help="report from the stored scores only")
    kbf.add_argument("--rebuild", action="store_true", help="rebuild set.jsonl from the transcripts")
    kbf.add_argument("--strict", action="store_true", help="gold counts a later '#n' only with its kind named "
                     "beside it ('RULE #12'); bare ids collide with issue numbers. set-strict.jsonl")
    kbf.add_argument("--root", default="", help="transcript root (default ~/.claude/projects)")
    kbf.add_argument("--min-hits", type=int, default=4, help="a search with fewer hits is shown whole")
    kbf.add_argument("--floor", type=int, default=2, help="hits kept at the least, whatever the model says")
    kbf.add_argument("--hit-chars", type=int, default=600, help="characters of each hit the model reads")
    kbf.add_argument("--need-chars", type=int, default=2000, help="characters of the caller's need, from its end")
    kbf.add_argument("--chunk", type=int, default=12, help="hits per decide call, one field per hit")
    kbf.add_argument("--reply", type=int, default=200, help="reply tokens of the extract arm")
    kbf.set_defaults(func=kb_filter_cmd.cmd_kb_filter)
    led = sub.add_parser("ledger", help="Claude Code tokens (ccusage), plan headroom, local use by purpose, "
                         "displaced tokens and energy, per day")
    led.add_argument("--since", default="7d", help="7d, 12h, or a date such as 2026-10-06")
    led.add_argument("--tariff", type=float, default=None,
                     help="USD per kWh (default: knob ledger_tariff)")
    led.add_argument("--record", action="store_true", help="upsert each day into ledger_days")
    led.add_argument("--day", action="append", default=[], metavar="DAY[..DAY]",
                     help="recount these days (repeatable, or a range); with --record rewrite the short ones (#1941)")
    led.add_argument("--compare", default="", metavar="DAY",
                     help="one day side by side: OTel events, OTel metrics, ccusage, transcripts (#868)")
    led.add_argument("--by", action="store_true",
                     help="counted cloud tokens by main or subagent, agent type and cache write cause, from the "
                          "transcripts (#2031)")
    led.add_argument("--top", type=int, default=10, metavar="N", help="with --by: the N largest streams (default 10)")
    led.add_argument("--until", default="", help="with --by: window end, same forms as --since (default now); "
                     "with --by a bare date is that local day's start")
    led.add_argument("--merged", action="store_true",
                     help="with --by: pull request rows only for merged ones, merged state from gh (#2031)")
    led.add_argument("--sample-power", action="store_true",
                     help="append one macmon reading to the power log and exit (the energy unit)")
    led.set_defaults(func=ledger_cmd.cmd_ledger)
    inv = sub.add_parser("inventory", help="read-only accounts of what the machine and the project spent")
    invsub = inv.add_subparsers(dest="inventory", required=True)
    itm = invsub.add_parser("time", help="the machine's hours by category, hours the owner was blocked, local work "
                            "and engineering effort by area; the store read with mode=ro (#1152)")
    itm.add_argument("--since", default="", help="window start: 14d, or a date (default: this machine's first day)")
    itm.add_argument("--no-effort", action="store_true", help="skip the GitHub effort account")
    itm.add_argument("--effort-from", default="", metavar="FILE",
                     help="read PRs and issues from this JSON ({prs, issues}) instead of gh")
    itm.add_argument("--hours", action="store_true", help="with --json, include every hour's row")
    itm.add_argument("--json", action="store_true", help="machine-readable result on stdout, including on failure")
    itm.set_defaults(func=inventory_cmd.cmd_time)
    iwt = invsub.add_parser("weight", help="each case, test, launchd unit, knob and check scored on its cost against "
                            "the work it has done: a ranked cut list for approval that removes nothing (#1148)")
    iwt.add_argument("--kind", action="append", choices=("cases", "tests", "units", "knobs", "checks", "agents"),
                     help="only this kind (repeatable; default: all)")
    iwt.add_argument("--since", default="", help="window start: 30d, or a date (default: this machine's first day)")
    iwt.add_argument("--min-models", type=int, default=None, metavar="N",
                     help="candidates a case needs before its discrimination is judged (knob weight_min_models)")
    iwt.add_argument("--slow-share", type=float, default=None, metavar="F",
                     help="slowest share a never-failed test must sit in to be flagged (knob weight_slow_share)")
    iwt.add_argument("--junit", default="", metavar="FILE",
                     help="test times from this JUnit XML (default: the last green main push run's artifact)")
    iwt.add_argument("--ci-cache", default="", metavar="DIR", help="keep each failed run's parsed log here")
    iwt.add_argument("--no-ci", action="store_true", help="skip CI failure history")
    iwt.add_argument("-n", type=int, default=15, help="flagged rows shown per kind")
    iwt.add_argument("--markdown", action="store_true", help="the cut list as markdown, for an issue comment")
    iwt.add_argument("--json", action="store_true", help="machine-readable result on stdout, including on failure")
    iwt.set_defaults(func=inventory_cmd.cmd_weight)
    mor = sub.add_parser("morning", help="last night in one report: sweep, watchdog, nightly CI, ledger row, "
                         "stale lanes and deploy; --notify only when something needs a person")
    mor.add_argument("--since", default="18h", help="window: 18h, or a date such as 2026-10-14T20:00")
    mor.add_argument("--notify", action="store_true",
                     help="desktop notification when something needs a person (the morning unit)")
    mor.add_argument("--no-model", action="store_true",
                     help="deterministic headline; do not ask the local model to condense it")
    mor.add_argument("--days", type=int, default=0, metavar="N",
                     help="instead, one line for each of the last N days, read from the store: comparisons "
                          "finished and jobs failed with a harness error")
    mor.set_defaults(func=morning_cmd.cmd_morning)
    mon = sub.add_parser("monitor", help="machine monitoring through monit: render or install its config, its "
                         "status, and the alert action monit runs (#1485)")
    mon.add_argument("action", choices=("render", "install", "status", "alert", "replay"))
    mon.add_argument("kind", nargs="?", default="", help="with alert: what monit saw (disk, disk-pause, volume, "
                     "volume-low, memory, service, gpu-refused, recovered)")
    mon.add_argument("--problems", action="store_true", help="with status: one line per problem, nothing when well")
    mon.add_argument("--days", type=float, default=7.0, help="with replay: how many days of monit.log and the alert log to run through the policy")
    mon.add_argument("--also", action="append", default=[], metavar="KIND:SERVICE=START[,END]",
                     help="with replay: an alert the logs do not hold, from START to END (local ISO times); repeatable")
    mon.set_defaults(func=monitor_cmd.cmd_monitor)
    swc = sub.add_parser("sweep-check", help="whether tonight's discovery sweep is running and progressing, "
                         "read from launchd and the loop heartbeat; --notify records a row and notifies on a change")
    swc.add_argument("--notify", action="store_true",
                     help="record the check for soh morning and notify when it is not healthy (the sweep-check unit)")
    swc.set_defaults(func=sweep_check_cmd.cmd_sweep_check)
    rtm = sub.add_parser("runtimes", help="newer releases of pinned runtimes (llama.cpp, mlx-lm, mlx-vlm, mlx-audio, "
                         "transformers, diffusers, mflux), their sandboxed trial installs and verdicts")
    rtm.add_argument("--watch", action="store_true", help="read each runtime's official channel and propose newer releases")
    rtm.add_argument("--trial", action="store_true",
                     help="also trial-install the next proposed release sandboxed and record its verdict")
    rtm.add_argument("--limit", type=int, default=20, help="recorded releases to list")
    rtm.set_defaults(func=runtimes_cmd.cmd_runtimes)
    fun = sub.add_parser("funnel", help="every proposal's stage, time in it, age since first seen, and why "
                         "it waits; read from a copy of the store")
    fun.add_argument("--since", default="", help="only proposals first seen since: 30d, or a date")
    fun.add_argument("--lane", default="", help="only this lane")
    fun.add_argument("--top", type=int, default=None,
                     help="what a sweep fetches and screens, as `--top` (default: what the sweep ceiling fits)")
    fun.add_argument("--head", type=int, default=10, help="how much of each lane's ranked head to list")
    fun.set_defaults(func=funnel_cmd.cmd_funnel)
    fam = sub.add_parser("families", help="each lineage root's paired record per lane, the lane's queue with and "
                         "without the family term, and tonight's measure plan with and without the diversity slot; "
                         "read from a copy of the store")
    fam.add_argument("--lane", default="code", help="the lane whose queue and plan to show (default code)")
    fam.add_argument("--head", type=int, default=20, help="how much of the lane's queue to list")
    fam.add_argument("--plan-lane", default="", help="the lane tonight's plan is scoped to, as `discover --lane` "
                     "(default: every lane, as the nightly sweep runs)")
    fam.add_argument("--nights", type=int, default=7, help="nights the measurements-per-night median reads")
    fam.add_argument("--losses", type=int, default=None, help="what-if family_losses_to_demote (default: knob)")
    fam.add_argument("--window-days", type=float, default=None, help="what-if diversity_family_window_days")
    fam.add_argument("--slots", type=int, default=None, help="what-if diversity_slots")
    fam.add_argument("--demotion", type=float, default=None, help="what-if family_demotion")
    fam.set_defaults(func=families_cmd.cmd_families)
    avl = sub.add_parser("availability", help="per text lane: the share of watchdog probes it answered, and each "
                         "outage with the bounds of its start and end")
    avl.add_argument("--days", type=float, default=7.0, help="window in days (default 7)")
    avl.set_defaults(func=availability_cmd.cmd_availability)
    headless_cmd.add_parser(sub)
    knobs_cmd.add_parser(sub)
    measure_order_cmd.add_parser(sub)
    weedout_cmd.add_parser(sub)
    lane_feed_cmd.add_parser(sub)
    craft_cmd.add_parser(sub)
    spans_cmd.add_parser(sub)
    vision_cmd.add_parser(sub)
    climb_cmd.add_parser(sub)
    otel_cmd.add_parser(sub)
    route_trial_cmd.add_parser(sub)
    ask_cmd.add_parser(sub)
    digest_cmd.add_parser(sub)
    unverified_cmd.add_parser(sub)
    local_cmd.add_parser(sub)
    scaffold_cmd.add_parser(sub)
    atomic_cmd.add_parser(sub)
    ci_times_cmd.add_parser(sub)
    burndown_cmd.add_parser(sub)
    quarantine_cmd.add_parser(sub)
    relist_cmd.add_parser(sub)
    fix_cmd.add_parser(sub)
    tool_route_cmd.add_parser(sub)
    merge_gate_cmd.add_parser(sub)
    worktrees_cmd.add_parser(sub)
    needs_you_cmd.add_parser(sub)
    unit_restart_cmd.add_parser(sub)
    node_park_cmd.add_parser(sub)
    pipeline_yield_cmd.add_parser(sub)
    lane_gate_cmd.add_parser(sub)
    owner_picks_cmd.add_parser(sub)
    memtest_cmd.add_parser(sub)
    lane_bottleneck_cmd.add_parser(sub)
    holdout_sources_cmd.add_parser(sub)
    code_anchor_cmd.add_parser(sub)
    prior_replay_cmd.add_parser(sub)
    demand_cmd.add_parser(sub)
    serving_cmd.add_parser(sub)
    drill_cmd.add_parser(sub)
    case_supply_cmd.add_parser(sub)
    serve_check_cmd.add_parser(sub)
    battery_cmd.add_parser(sub)
    dlg = sub.add_parser("delegated", help="record what became of a local_complete, local_decide or "
                         "`soh local` answer, show a call_id's rows (no outcome), or --report the rates per lane")
    dlg.add_argument("call_id", nargs="?", default="", help="the call_id the delegation returned")
    dlg.add_argument("outcome", nargs="?", default="", choices=("", "used", "edited", "discarded"))
    dlg.add_argument("said", nargs="?", default="", metavar="why", help="the same as --why")
    dlg.add_argument("--why", default="", help="what was wrong with it, or why it was kept")
    dlg.add_argument("--report", action="store_true",
                     help="per lane: calls, recorded rate, used/edited/discarded rates, closed kinds, median seconds")
    dlg.add_argument("--since", default="7d", help="report window: 7d, 12h, 30m, 90s")
    dlg.add_argument("--close", action="store_true", help="infer pending outcomes from the callers' Claude Code "
                     "transcripts, and record unknown past the expiry")
    dlg.add_argument("--expiry-h", type=float, default=None,
                     help="hours before a call with no evidence is unknown (default: knob delegation_expiry)")
    dlg.add_argument("--root", default="", help="transcripts root (default $SOH_CLAUDE_PROJECTS or ~/.claude/projects)")
    dlg.set_defaults(func=delegated_cmd.cmd_delegated)
    dsk = sub.add_parser("disk", help="what the weights cache holds, what it downloaded, what "
                         "uses it, and what is safe to delete")
    dsk.add_argument("--delete", choices=("rejected", "unknown"), default="",
                     help="remove this group, only what is safe to delete")
    dsk.add_argument("--yes", action="store_true",
                     help="do not ask; required with --json")
    dsk.add_argument("--record", action="store_true",
                     help="give every path with no download row a row, and "
                          "stamp rows whose path is gone as removed")
    dsk.add_argument("action", nargs="?", default="", choices=("", "speed"),
                     help="speed: uncached sequential read of a volume, stored (#612)")
    dsk.add_argument("path", nargs="?", default="",
                     help="with speed, a directory on the volume (default: the models volume)")
    dsk.add_argument("--mib", type=int, default=2560, help="with speed, how much to write and read")
    dsk.set_defaults(func=store_cmd.cmd_disk)
    vol = sub.add_parser("volume", help="stop and start everything that reads the "
                         "models volume, to swap its disk safely (#612)")
    vol.add_argument("action", choices=("stop", "start", "status"))
    vol.add_argument("--path", default="", help="the volume, or a path on it "
                     "(default: the volume holding HF_HOME)")
    vol.set_defaults(func=volume_cmd.cmd_volume)
    mem = sub.add_parser("memory", help="measure how much memory a run can "
                         "take before macOS starts pushing back")
    mem.add_argument("action", choices=("ramp", "show"))
    mem.add_argument("--step-gb", type=float, default=1.0)
    mem.add_argument("--settle", type=float, default=3.0,
                     help="seconds to wait after each step before sampling")
    mem.add_argument("--floor-pct", type=int, default=10,
                     help="stop if kern.memorystatus_level falls to this")
    mem.add_argument("--cap-gb", type=float, default=None,
                     help="never allocate more than this; default RAM - 4 GB")
    mem.set_defaults(func=store_cmd.cmd_memory)
    sto = sub.add_parser("store", help="dry-run: migrate a copy of a store "
                         "with this checkout and check it, before a deploy")
    sto.add_argument("action", choices=("dry-run", "migrate-to-postgres", "export-to-sqlite", "switch",
                                        "pg-up", "pg-down", "pg-status", "pg-roles", "pg-check", "pg-backup",
                                        "pg-restore"),
                     help="dry-run a migration; or the Postgres store (#1507): migrate-to-postgres copies the "
                          "SQLite store and verifies it, export-to-sqlite copies back into a new file, switch "
                          "points this home at one or the other, pg-* run its container; pg-check exits 1 when its "
                          "volume or container is gone, pg-backup writes the daily dump, pg-restore loads one (#1591)")
    sto.add_argument("path", nargs="?", default="",
                     help="the store to copy (default: this home's discovery.db); export-to-sqlite: the new file")
    sto.add_argument("--keep", action="store_true",
                     help="keep the migrated copy and say where")
    sto.add_argument("--dry-run", action="store_true",
                     help="migrate-to-postgres: snapshot and check, copy nothing; switch: say what it would do")
    sto.add_argument("--replace", action="store_true",
                     help="migrate-to-postgres: overwrite a Postgres store that already holds rows; "
                          "pg-restore: replace the store with the dump")
    sto.add_argument("--due", action="store_true",
                     help="pg-backup: dump only when no daily dump was made today")
    sto.add_argument("--keep-backups", type=int, default=None,
                     help="pg-backup: daily dumps to keep (default store_service.BACKUP_KEEP)")
    sto.add_argument("--snapshot", default="", help="migrate-to-postgres: where the .backup goes "
                     "(default: this home's backups/sqlite-to-postgres-<time>.db)")
    sto.add_argument("--to", choices=("postgres", "sqlite"), default="postgres", help="switch: which store")
    sto.set_defaults(func=store_cmd.cmd_store)
    bch = sub.add_parser("benchmarks", help="benchmark sources found per lane, their "
                         "contamination status, and what was imported (#491)")
    bch.add_argument("--lane", default="", help="only this lane")
    bch.add_argument("--sweep", action="store_true", help="read the registries now")
    bch.add_argument("--force", action="store_true", help="with --sweep, ignore the interval")
    bch.add_argument("--training", nargs="+", metavar="REPO[=ALIAS]",
                     help="read these candidates' cutoffs and declared datasets from their cards")
    bch.add_argument("--import", dest="import_source", default="", metavar="SOURCE",
                     help="import cases from a source with a converter, e.g. hf:CodeEval-Pro/mbpp-pro")
    bch.add_argument("--n", type=int, default=0, help="with --import, how many cases")
    bch.add_argument("--probe", nargs="+", metavar="MODEL",
                     help="prefix-completion contamination probe of the lane's cases (default decide)")
    bch.add_argument("--limit", type=int, default=0, help="with --probe, at most this many cases")
    bch.add_argument("--passages", action="store_true",
                     help="with --probe, probe the calibration passages (evals/contamination) instead of a lane (#727)")
    bch.add_argument("--calibrate", action="store_true",
                     help="derive contamination_hit from the stored calibration probes, read-only (#727)")
    bch.add_argument("--db", default="", help="with --calibrate, the store (default: this home's discovery.db)")
    bch.add_argument("--gateway", default=completion.gateway_url())
    bch.set_defaults(func=benchmarks_cmd.cmd_benchmarks)
    cas = sub.add_parser("cases", help="re-run a case importer, or its negative control (#603)")
    cas.add_argument("action", choices=("import", "control", "regrade", "labels"))
    cas.add_argument("source", help="an importer in evals/importers, e.g. leetcode; `control repo` validates "
                     "the repo cases test by test, `labels repo` reports their fairness labels (#920)")
    cas.add_argument("--out", default="", help="cases root (default: evals/cases)")
    cas.add_argument("--run", default="", help="regrade: a repo run directory whose stored diffs to grade again")
    cas.add_argument("--case", action="append", help="regrade: only this case id (repeatable)")
    cas.add_argument("--reextract", action="store_true",
                     help="regrade: the diff today's extract_diff takes from each stored reply, where it differs (#1131)")
    cas.add_argument("--packets", default="", help="with `labels repo`, write one labeller packet per case here")
    cas.set_defaults(func=cases_cmd.cmd_cases)
    aud = sub.add_parser("audit", help="check the live store and what the gateway serves, "
                         "read-only; run after every deploy and nightly. #492")
    aud.add_argument("path", nargs="?", default="",
                     help="the store to audit (default: this home's discovery.db)")
    aud.set_defaults(func=store_cmd.cmd_audit)
    bla = sub.add_parser("blame", help="sample terminal verdicts, print the codebook, or report the "
                         "labelled harness-fault share; read-only. #918")
    bla.add_argument("action", choices=("sample", "report", "codebook"))
    bla.add_argument("--seed", type=int, default=918)
    bla.add_argument("--db", default="", help="the store (default: this home's discovery.db)")
    bla.add_argument("--dir", default="", help="queue, key and label files (default: evals/blame)")
    bla.add_argument("--labels", default="", help="first labeller's file (default: <dir>/labels.csv)")
    bla.add_argument("--second", default="", help="second labeller's file (default: <dir>/labels-second.csv)")
    bla.add_argument("--since", default="", help="sample: only state verdicts decided after this UTC date "
                     "(YYYY-MM-DD or 'YYYY-MM-DD HH:MM'). #1293")
    bla.add_argument("--against", default="", help="report: an earlier audit's directory, printed beside this one")
    bla.set_defaults(func=blame_cmd.cmd_blame)
    dcl = sub.add_parser("decline", help="the owner declines a candidate by name: terminal, never retested, never "
                         "fetched or screened again, nor its runner bases. #1564")
    dcl.add_argument("repo", help="the proposal's name or resolved repo, e.g. szwagros/Lens-Turbo")
    dcl.add_argument("said", nargs="*", help='who declined it and why, e.g. "owner: not wanted"')
    dcl.set_defaults(func=decline_cmd.cmd_decline)
    prop = sub.add_parser("propose", help="file a technique a person names, for the next triage to read (#993)")
    prop.add_argument("url", help="the post, paper or page describing the technique")
    prop.add_argument("--title", default="", help="its title; without one the page is fetched for it")
    prop.add_argument("--note", default="", help="what the technique does, in a line")
    prop.set_defaults(func=discover_cmd.cmd_propose)
    why = sub.add_parser("discover-why", help="which sources sighted a repo and where the crowd tier lets it "
                         "fall out, from the GitHub cache and the store read-only. #764")
    why.add_argument("repo", help="owner/name")
    why.add_argument("--depths", default="1,2,3,5,10", help="star pages per crowd member to count at")
    why.add_argument("--budget", type=int, default=0,
                     help="live GitHub requests allowed for pages not cached (default 0: the cache only)")
    why.add_argument("--db", default="", help="the store (default: this home's discovery.db)")
    why.set_defaults(func=discover_why_cmd.cmd_discover_why)
    deg = sub.add_parser("degenerate", help="fit the looping-reply threshold on labelled rows, or re-decide "
                         "screens a max_tokens limit decided from their stored rows. #955")
    deg.add_argument("action", choices=("fit", "redecide"))
    deg.add_argument("--rows", default="", help="labelled rows (default: evals/degenerate/rows.jsonl)")
    deg.add_argument("--runs", default="", help="fit: also scan this runs dir; redecide: where run paths resolve")
    deg.add_argument("--db", default="", help="redecide: the store (default: this home's discovery.db)")
    deg.add_argument("--apply", action="store_true", help="redecide: write the changed verdicts")
    deg.set_defaults(func=degenerate_cmd.cmd_degenerate)
    flo = sub.add_parser("floors", help="each pass threshold against a known-good instrument's noise floor on "
                         "clean known inputs, from the store read-only; plant writes the clean ocr inputs. #730")
    flo.add_argument("action", nargs="?", choices=("derive", "plant"), default="derive")
    flo.add_argument("--store", default="", help="derive: the store (default: this home's discovery.db)")
    flo.add_argument("--share", type=float, default=None, help="derive: knob floor_pass_share for this run")
    flo.add_argument("--min-items", type=int, default=None, help="derive: knob floor_min_items for this run")
    flo.add_argument("--out", default="floors-planted", help="plant: where the clean ocr cases go")
    flo.set_defaults(func=floors_cmd.cmd_floors)
    stg = sub.add_parser("staging", help="the image lane's staging detector: drawn checker controls, a labelling "
                         "sheet from a night run, agreement with the labels, the paired night command. #1244")
    stg.add_argument("action", choices=("controls", "sheet", "agreement", "night"))
    stg.add_argument("path", nargs="?", default="", help="sheet: the run directory; agreement: the labelled sheet")
    stg.add_argument("--device", choices=("cpu", "mps", "both"), default="both", help="controls: where to detect")
    stg.add_argument("--out", default="staging-sheet.csv", help="sheet: the CSV to write")
    stg.add_argument("--n", type=int, default=30, help="sheet: images to label")
    stg.add_argument("--seed", type=int, default=0, help="sheet: the sampling seed")
    stg.set_defaults(func=staging_cmd.cmd_staging)
    llg = sub.add_parser("load-log", help="re-decide held llama.cpp load failures from the router's log, "
                         "keeping each child's lines in its run directory; read-only without --apply. #953")
    llg.add_argument("--db", default="", help="the store (default: this home's discovery.db)")
    llg.add_argument("--runs", default="", help="run directories by name (default: this home's runs)")
    llg.add_argument("--log", action="append", help="a router log to read (repeatable; default: this home's)")
    llg.add_argument("--apply", action="store_true", help="write the excerpts and the verdicts")
    llg.add_argument("--idle", action="store_true", help="print each model's cold-load seconds and what each "
                     "idle unload limit would cost it in loads and idle hours; read-only. #1157")
    llg.set_defaults(func=load_log_cmd.cmd_load_log)
    gax = sub.add_parser("gguf-aux", help="list the drafters, MTP heads, adapters and shards in the router's "
                         "GGUF dir; --apply moves them to a quarantine dir beside it and restarts the router, "
                         "never deletes. #1674")
    gax.add_argument("--apply", action="store_true", help="move them aside and restart the router")
    gax.set_defaults(func=gguf_aux_cmd.cmd_gguf_aux)
    rsim = sub.add_parser("residency-sim", help="replay the gateway's requests and the queue's jobs against LRU, "
                          "pinned+LRU, GreedyDual-Size and Belady at a memory budget; read-only. #1559")
    rsim.add_argument("--since", default="30d", help="window start: 30d, or a date")
    rsim.add_argument("--budget-gb", type=float, default=None, help="resident GB before swap risk "
                      "(default: this machine's memory)")
    rsim.add_argument("--pin", action="append", help="a model pinned+LRU never evicts (repeatable; "
                      "default: the decide, extract and code lanes' models)")
    rsim.add_argument("--no-jobs", action="store_true", help="leave out queued jobs' model holds")
    rsim.add_argument("--db", default="", help="the store (default: this home's discovery.db, read-only)")
    rsim.add_argument("--log", action="append", help="a router log to read load seconds from (repeatable)")
    rsim.set_defaults(func=residency_cmd.cmd_residency_sim)
    coh = sub.add_parser("coherence", help="re-decide terminal verdicts whose reason contradicts the outcome "
                         "or that nothing can reopen; read-only without --apply. #991")
    coh.add_argument("--db", default="", help="the store (default: this home's discovery.db)")
    coh.add_argument("--apply", action="store_true", help="write the re-decided verdicts")
    coh.set_defaults(func=coherence_cmd.cmd_coherence)
    wd = sub.add_parser("watchdog", help="judge every running SoHoT job against the watchdog's criteria "
                        "and act; a dry run unless LH_WATCHDOG_ACT=1 or --act. #814")
    wd.add_argument("--act", action="store_true", help="take the actions this once")
    wd.add_argument("--dry-run", action="store_true", help="only print and record what it would do")
    wd.set_defaults(func=_watchdog)
    jobs = sub.add_parser("jobs", help="the work queue: by priority then id, one GPU job at a time and "
                          "network, disk and cpu jobs beside it up to their capacity, while memory pressure is normal")
    jobs.add_argument("action", choices=("add", "list", "pause", "resume",
                                         "cancel", "priority", "retry", "cancel-parked"))
    jobs.add_argument("rest", nargs=argparse.REMAINDER,
                      help="add: -- <command...>; cancel, retry: <id>")
    jobs.add_argument("--title", default="")
    jobs.add_argument("--reason", default="",
                      help="pause: why, required; the flag records it with who paused, and alerts name both. #2064")
    jobs.add_argument("--priority", type=int, default=0,
                      help="higher runs first; ties run in the order added")
    jobs.add_argument("--cwd", default="",
                      help="add: run here instead of the deploy checkout. #645")
    jobs.add_argument("--not-before", default="", metavar="WHEN",
                      help="add: start no earlier than the next local HH:MM, or a local YYYY-MM-DD[T]HH:MM[:SS]. #900, #1297")
    jobs.add_argument("--resource", default="", choices=("", *resources.CLASSES),
                      help="add: the resource class the job needs (gpu, network, disk, cpu); one gpu job runs at a "
                           "time, the others beside it up to their capacity. Default: from the command. #1508")
    jobs.add_argument("--despite-hold", action="store_true",
                      help="add: may start while benchmarks are held (soh hold). #1564")
    jobs.add_argument("--night", action="store_true",
                      help="add: ignored since #1509; GPU jobs wait for the contention gate (soh gate), not the night")
    jobs.set_defaults(func=jobs_cmd.cmd_jobs, show_help=jobs.print_help)
    hld = sub.add_parser("hold", help="the owner's hold, by scope: benchmarks (no sweep, reverify or measurement "
                         "job starts) or gpu (no batch GPU job or deploy starts); serving still runs. #1564, #1509")
    hld.add_argument("action", nargs="?", default="status", choices=("benchmarks", "gpu", "release", "status", "let"))
    hld.add_argument("said", nargs="*", help='benchmarks|gpu: who holds it and why, e.g. "owner: the #1558 rebuild"; '
                     "release: the scope, needed when both are held; let: a job id")
    hld.add_argument("--until", default="", metavar="WHEN",
                     help="benchmarks|gpu: end the hold at the next local HH:MM or at YYYY-MM-DD[T]HH:MM")
    hld.set_defaults(func=hold_cmd.cmd_hold)
    pin = sub.add_parser("interactive", help="the pinned interactive server: its plan, health, and warm decide and "
                         "extract p95 against the 10 s target, with pressure at every call. #1561")
    pin.add_argument("action", nargs="?", default="plan", choices=("plan", "health", "probe"))
    pin.add_argument("-n", type=int, default=interactive_cmd.PROBES, help="probe: timed calls per lane")
    pin.set_defaults(func=interactive_cmd.cmd_interactive)
    gat = sub.add_parser("gate", help="the contention gate GPU jobs and deploys wait for; the owner's hold on "
                         "them is soh hold gpu. #1509")
    gat.add_argument("action", nargs="?", default="status", choices=("status", "hold", "release"))
    gat.add_argument("said", nargs="*", help="hold|release: folded into soh hold gpu")
    gat.add_argument("--until", default="", metavar="WHEN", help="folded into soh hold gpu --until")
    gat.set_defaults(func=gate_cmd.cmd_gate)
    dep = sub.add_parser("deploy", help="deploys as queue jobs: each green main commit built alongside, switched, "
                         "verified or rolled back, behind the contention gate. #1506, #1509")
    dep.add_argument("action", nargs="?", default="status",
                     choices=("status", "poll", "now", "pause", "resume", "run", "migrate", "nodes", "repair", "serving-update"),
                     help="now [SHA] queues origin/main (or SHA) at once; nodes deploys each node behind this "
                          "machine's sha, failed ones too; repair [ID] lists or does the repair of a deploy left "
                          "store_ahead; serving-update moves the split serving home to the release this home serves; "
                          "run and migrate are the job's own steps")
    dep.add_argument("sha", nargs="?", default="")
    dep.add_argument("--with-serving", action="store_true",
                     help="with now or run: this deploy alone updates the split serving home straight after its switch, "
                          "so a migrating release the serving release cannot read yet may deploy. #2553")
    dep.set_defaults(func=deploy_cmd.cmd_deploy)
    spc = sub.add_parser("specs", help="per capability in openspec/: scenarios, bound to a test, untested; "
                         "non-zero when a spec names a missing test or a module has no capability. #1363")
    spc.add_argument("--untested", action="store_true", help="also list each untested scenario")
    spc.set_defaults(func=specs_cmd.cmd_specs)
    jud = sub.add_parser(
        "judge",
        help="decide a human-judged lane by looking and listening. Issue #273")
    # THE RUN DIRECTORY IS REQUIRED, never a newest receipt. That helper
    # says so itself: "NOT FOR DECIDING ANYTHING. Reporting only", because
    # newest means sorts-highest-by-name and one badly named directory wins
    # forever (#222). A human verdict decides something.
    jud.add_argument("run", help="the run directory whose artifacts to compare")
    jud.add_argument("--lane", default="",
                     help="the lane being judged (default: read from the "
                          "receipt)")
    jud.add_argument("--port", type=int, default=8765)
    jud.add_argument("--no-browser", action="store_true")
    jud.add_argument("--all-machines", action="store_true",
                     help="serve the winner on every machine it fits, not only "
                          "this one (#485)")
    jud.add_argument("--force", action="store_true",
                     help="adopt on fewer than --min-votes answers, recorded "
                          "as forced")
    jud.add_argument("--min-votes", type=int, default=adopt.MIN_VOTES,
                     help="answers a by-hand adoption needs without --force")
    jud.set_defaults(func=judge_cmd.cmd_judge)
    vot = sub.add_parser("votes", help="human A/B verdicts beside the lane checker's order of the same "
                         "artifacts, read-only. #92")
    vot.add_argument("--lane", default="", help="one lane (default: every lane with votes)")
    vot.add_argument("--store", default="", help="the store (default: this home's discovery.db)")
    vot.set_defaults(func=judge_cmd.cmd_votes)
    ado = sub.add_parser(
        "adopt",
        help="measure a challenger against a lane's incumbent and adopt it "
             "on a significant win. Issue #464")
    ado.add_argument("--lane", default="")
    ado.add_argument("--challenger", default="",
                     help="a spec or gateway model id, e.g. mlx-community/Qwen3-30B-A3B-Instruct-2507-4bit")
    ado.add_argument("--power", action="store_true",
                     help="print, per lane, the repeat and holdout size needed to "
                          "reach power 0.8, and the projected wall time (#591)")
    ado.add_argument("--table", action="store_true",
                     help="with --power: one row per lane, holdout against the cases its effect needs (#603)")
    ado.add_argument("--from-measurement", action="store_true",
                     help="with --lane: a typed incumbent that passed none of its stored cases gives way to the "
                          "best measured local candidate on the current exam, if it wins the paired gate (#1110)")
    ado.add_argument("--dry-run", action="store_true", help="print the plan and argv; run and record nothing (#1548)")
    ado.add_argument("--confirm", type=int, default=None, metavar="VERDICT",
                     help="run a held holdout win's dev confirmation and adopt or decline it; the adopt step "
                          "queues this behind the contention gate (#725, #1509)")
    ado.add_argument("--follower-exam", type=int, default=None, metavar="VERDICT",
                     help="with --lane: sit that follower lane's holdout for a code win held on it, then adopt or decline "
                          "the win; the adopt step queues this behind the contention gate (#2472)")
    ado.add_argument("--confirm-cleanup", action="store_true",
                     help="list the paused confirm jobs that piled up (#2201); with --apply cancel them, logged, and queue one "
                          "for each verdict still held with none live")
    ado.add_argument("--apply", action="store_true", help="with --confirm-cleanup: do it")
    ado.add_argument("--receipt", action="append", default=[],
                     help="with --power, read the incumbent's draws from this "
                          "results.json instead of the store (repeatable)")
    ado.add_argument("--power-budget-min", type=float, default=power.BUDGET_MIN,
                     help="minutes one paired measure may take (#591)")
    ado.add_argument("--repeat", type=int, default=None,
                     help="default: the smallest repeat with enough power to "
                          "detect --effect on the holdout, capped (#479)")
    ado.add_argument("--effect", type=float, default=None,
                     help="the smallest per-cell pass-rate gain worth adopting for")
    ado.add_argument("--unscreened", action="store_true",
                     help="repo lane: measure a challenger whose repo screen has not survived, or has not run (#1353)")
    ado.add_argument("--serving", action="store_true",
                     help="print what every lane serves on every machine and the named state that says so (#1735)")
    ado.add_argument("--withdraw", default="", metavar="WHY",
                     help="with --lane: withdraw the lane's adoption on this machine, saying why; its configured "
                          "default serves (#1735)")
    ado.add_argument("--all-machines", action="store_true", help="with --withdraw: withdraw it on every machine")
    ado.set_defaults(func=adopt_cmd.cmd_adopt)

    rpl = sub.add_parser(
        "reuse-replay",
        help="replay a paused paired run with the incumbent's draws taken from earlier runs that "
             "match its identity, read-only; exit 1 when the verdict moves, 0 when both walks reach the same verdict or none (#1094)")
    rpl.add_argument("run", type=int, help="the stored run id")
    rpl.add_argument("--store", default="", help="a copy of the store to read instead of the live one")
    rpl.set_defaults(func=measure_cmd.cmd_reuse_replay)

    ver = sub.add_parser(
        "verify",
        help="run each lane's OWN default, to find out whether the lane works")
    ver.add_argument("--lane", default="", help="only this lane")
    ver.add_argument("--run", action="store_true",
                     help="actually run; without it, only says what it would")
    ver.add_argument("--all", action="store_true",
                     help="every lane, not only the unverified and stale ones")
    ver.set_defaults(func=measure_cmd.cmd_verify)
    rev = sub.add_parser(
        "reverify",
        help="queue a re-run of each wanted lane's served model when its runtime "
             "moved, it aged, or real use regressed; flag what failed")
    rev.add_argument("--lane", default="", help="only this lane")
    rev.add_argument("--dry-run", action="store_true",
                     help="say what would be queued and settled; write nothing")
    rev.add_argument("--days", type=float, default=None,
                     help="with --lane: days without a passing run before it is due "
                          "(default 7)")
    rev.add_argument("--retry-incumbent", action="store_true",
                     help="queue the re-run of a lane whose incumbent is marked down even before its flagged spacing is due")
    rev.set_defaults(func=reverify_cmd.cmd_reverify)

    sens = sub.add_parser(
        "sensitivity",
        help="does a constant change anything? Issue #98")
    sens.add_argument("names", nargs="*",
                      help="probes to run (default: all). "
                           "`--list` names them")
    sens.add_argument("--list", action="store_true",
                      help="name the probes and the constants nothing covers")
    sens.add_argument("--sweeps", action="store_true",
                      help="binding knobs, the sweeps that would be queued, and the decisions so far; "
                           "writes nothing (the loop queues them) (#636)")
    sens.add_argument("--inventory", action="store_true",
                      help="gating constants the knob registry covers and the ones it does not (#636)")
    sens.set_defaults(func=lanes_cmd.cmd_sensitivity)

    gnt = sub.add_parser("gauntlet", help="closed defects with no class, and the "
                         "review questions a diff raises. Issue #492")
    gnt.add_argument("action", choices=("audit", "review"))
    gnt.add_argument("range", nargs="?", default="",
                     help="review: the git range to read (default: origin/main...HEAD)")
    gnt.add_argument("--ref", default="",
                     help="audit: the history whose commits are read (default: origin/main)")
    gnt.add_argument("--offline", action="store_true",
                     help="audit: the committed defect snapshot, no gh")
    gnt.set_defaults(func=gauntlet_cmd.cmd_gauntlet)
    cha = sub.add_parser("chaos", help="break things on purpose on a scratch home and "
                         "check the harness recovers; never scheduled")
    cha.add_argument("--yes-break-things", action="store_true",
                     help="required: kills a scratch server, fills a scratch disk, "
                          "drops the HF client's network")
    cha.add_argument("--only", action="append", default=[],
                     help="run only this scenario (repeatable)")
    cha.set_defaults(func=chaos_cmd.cmd_chaos)

    h = sub.add_parser("hear", help="transcribe a clip, or record and transcribe")
    h.add_argument("file", nargs="?", help="an existing audio file")
    h.add_argument("-o", "--output", help="where to save a new recording")
    h.add_argument("--seconds", type=float, default=5.0)
    h.add_argument("-m", "--model", default=None,
                   help="stt model (default: the lane's adopted model, else "
                        f"{audio.default_stt_model()})")
    h.add_argument("--base-url", default=audio.DEFAULT_BASE_URL)
    h.add_argument("--worst", choices=("stt", "tts"), default="",
                   help="list the stored clips with the highest WER, to listen to (#94)")
    h.add_argument("--suspect", action="store_true",
                   help="stt clips whose ears agree with each other against the reference, to listen to (#94)")
    h.add_argument("-n", type=int, default=10, help="with --worst or --suspect, how many clips")
    h.add_argument("--rates", action="store_true",
                   help="seconds per word over stored tts clips, against the runaway ceiling (#91)")
    h.add_argument("--cases", default="", help="cases root (default: evals/cases)")
    h.add_argument("--store", default="", help="the store (default: this home's discovery.db)")
    h.set_defaults(func=lanes_cmd.cmd_hear)

    # On EVERY verb. A flag that only some subcommands accept is worse than no
    # flag: the caller cannot rely on it without first knowing which.
    for parser in sub.choices.values():
        parser.add_argument("--json", action="store_true",
                            help="machine-readable result on stdout, including "
                                 "on failure")
    return ap


def _watchdog(a) -> int:
    from harness import watchdog
    return watchdog.run(a)


#: The purpose a verb's gateway requests carry, unless an enclosing process already set one. #825.
VERB_PURPOSE = {
    **dict.fromkeys(("image", "video", "svg", "web", "prompt", "code", "extract", "decide",
                     "label-score", "label-select", "say", "hear", "local", "digest"), "work"),
    **dict.fromkeys(("discover", "fetch"), "discover"),
    **dict.fromkeys(("rubric", "throughput", "judge", "adopt", "verify", "reverify",
                     "sensitivity", "gauntlet", "chaos", "route-trial"), "eval"),
    "watchdog": "watchdog",
    "morning": "watchdog",
    "sweep-check": "watchdog",
    "monitor": "watchdog",
    "deploy": "watchdog",
    "runtimes": "discover",
    "availability": "watchdog",
}


#: Verbs that write a delegation row or a spool file; off the live release they take a scratch home. #2603
RECORDS_DELEGATION = frozenset({"digest", "delegated", "local", "tool-route", "fix"})


def _records(a) -> bool:
    """Does this invocation write a delegation: not a read (--report, a call id alone), --install, or --ab's own eval home."""
    verb = getattr(a, "command", "")
    if verb == "delegated":
        return bool(getattr(a, "close", False) or (a.call_id and a.outcome))
    if verb == "tool-route":
        return bool(a.hook)
    if verb == "digest":
        return not a.ab
    return verb in RECORDS_DELEGATION


def _scratch_by_default(a) -> None:
    """A verb in RECORDS_DELEGATION run from a checkout that is not the live release leaves the live home alone. #2603"""
    from harness import paths
    if not _records(a):
        return
    got = paths.scratch_unless_live(bool(getattr(a, "use_live_home", False) or getattr(a, "live_home", False)))
    if got is not None:
        print(f"soh: this checkout is not the live release, so `{a.command}` uses scratch home {got}; "
              f"`soh --live-home {a.command}` writes the live home", file=sys.stderr)


def main(argv: list[str] | None = None) -> int:
    ap = build_parser()
    a = ap.parse_args(argv)
    if getattr(a, "scratch_home", None):
        from pathlib import Path
        from harness import paths
        try:
            paths.scratch_home(Path(a.scratch_home))
        except (paths.LiveHomeRefused, paths.NoMachineHome) as exc:
            return common.err(str(exc))
    else:
        _scratch_by_default(a)
    common._JSON = bool(getattr(a, "json", False))
    common._VERB = getattr(a, "command", "") or ""
    from harness import purpose
    if not purpose.current() and VERB_PURPOSE.get(common._VERB):
        purpose.set_process(VERB_PURPOSE[common._VERB])
    # Before anything spawns mflux or h3. Installed on PATH this runs with
    # nothing sourced, and an unset HF_HOME sends huggingface_hub to
    # ~/.cache/huggingface to re-download weights that are already on the
    # volume. Silently, and onto the disk this machine has least of.
    env.guard()
    if not getattr(a, "func", None):
        ap.print_help(sys.stderr)
        return 2
    from harness import exclusive, store_ahead
    from harness.memory_store.migrations import NewerStore
    try:
        return a.func(a)
    except exclusive.StoreDown as exc:
        return store_ahead.said(common._VERB, exc) if store_ahead.newer(exc) else common.err(str(exc))
    except NewerStore as exc:
        return store_ahead.said(common._VERB, exc)


if __name__ == "__main__":
    raise SystemExit(main())
