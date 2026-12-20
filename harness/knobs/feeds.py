"""Knobs of the feeds and registries the discover sweep reads (#704)."""
from harness.knobs.base import _k

KNOBS = [
    _k("feed_unreachable_retries", ["harness/feeds.py:UNREACHABLE_RETRIES"], [0, 1, 2, 4],
       note="retries for a feed host that did not answer at all; a 429 gets feeds.RETRIES (#704)"),
    _k("idea_sources_max_new", ["harness/idea_sources.py:MAX_NEW"], [4, 8, 16],
       note="new ideas one source records per read; the rest wait for the next read (#2510)"),
    _k("papers_description_chars", ["harness/papers.py:DESCRIPTION_CHARS", "harness/posts.py:DESCRIPTION_CHARS"], [300, 600, 1500],
       note="characters of a paper's title and abstract kept as its description, which lanes.technique_route reads (#576, #631)"),
    _k("ratelimit_attempts", ["harness/ratelimit.py:ATTEMPTS"], [2, 3, 5, 8],
       note="GETs an upstream answering 429 gets before the caller defers the rest of its batch (#630, #1085)"),
    _k("template_max_samples", ["harness/methods.py:MAX_SAMPLES"], [4, 8, 16],
       note="replies one template step may draw for a later step to read, as self-consistency does (#1476)"),
    _k("triage_draft_tokens", ["harness/technique_triage.py:DRAFT_TOKENS"], [800, 1500, 3000],
       note="reply budget of one triage draft, a JSON template of a few steps (#993)"),
    _k("triage_per_run", ["harness/technique_triage.py:PER_RUN"], [0, 12, 40, 80, 160],
       note="drafts one technique triage makes a night: about 530 triageable techniques drain in a week at 80, "
            "and a warm draft measured 0.5-0.9 s on 2026-10-31, a canary a few calls more (#993, #1476)"),
    _k("triage_repairs", ["harness/technique_triage.py:REPAIRS"], [0, 1, 2, 4],
       note="repairs a refused technique draft gets, the drafter shown the refusal; 0 leaves a refusal final (#2508)"),
]

NOT_GATING = {
    "harness/technique_triage.py:DRAFT_VERSION": "the generation of the draft prompt and checks, bumped by a code change that "
                                                 "makes older refusals worth drafting again; not a choice (#2508)",
    **{f"harness/methods.py:SAMPLING_RANGES[{k}]": "the range a server accepts for that sampling knob, "
                                                    "not a choice this harness makes"
       for k in ("temperature", "top_p", "min_p", "typical_p", "top_k", "repetition_penalty",
                 "presence_penalty", "frequency_penalty")},
    "harness/technique_triage.py:DRAIN_NIGHTS": "the week triage_per_run is sized for; the report only says "
                                                "when the backlog will take longer",
    "harness/idea_sources.py:MIN_GAP_S": "paces requests to one host; a slower pace delays a read and changes no outcome (#2510)",
    "harness/idea_sources.py:CACHE_TTL_S": "how long a cached listing is reused; a stale one is read again, never dropped (#2510)",
}
