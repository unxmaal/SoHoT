"""The store's shape: SCHEMA_VERSION, the vocabularies writers and readers share, the DDL."""
from __future__ import annotations

from harness import store


SCHEMA_VERSION = 112


#: Outcomes a proposal can reach. TERMINAL ones suppress re-proposal.
VERDICTS = ("measured", "declined", "broken", "queued", "ignored", "screened")


TERMINAL = ("measured", "declined", "broken", "ignored")


#: Outcomes that are not answers. One never replaces a TERMINAL state. #409.
WAYPOINTS = ("queued", "screened")


#: Where a name can be resolved. A proposal is `org/name` in both registries
#: and the two namespaces overlap, so the string alone cannot say which one
#: holds it: `openai/whisper-small` is a model, `openai/openai-python` a repo.
#: Issue #167. Empty means nothing recorded it, which is not the same as
#: neither -- an old row is unknown, and asking the wrong registry about it is
#: how 227 of 235 candidates 404ed.
GITHUB, HUGGINGFACE = "github", "huggingface"


REGISTRIES = (GITHUB, HUGGINGFACE)


#: What a proposal IS, as opposed to how it was sighted (`kind`). '' is unknown. #576.
MODEL, TOOL, TECHNIQUE = "model", "tool", "technique"


CATEGORIES = (MODEL, TOOL, TECHNIQUE)


#: WHICH TIER ANSWERED. Named here because these strings are a vocabulary
#: shared by writers and readers in different modules: the CLI writes
#: tier='inspect', judgeable() reads it back, and fetching.queued() filters on
#: it. Spelled as literals in three files, a rename in one would leave the
#: others silently returning nothing -- the same class as a list forked into
#: two configs. VERDICTS already had this treatment; the tiers did not.
INSPECT, JUDGE, SCREEN, MEASURE = "inspect", "judge", "screen", "measure"


#: The closing tier. A lane reads its adopted winner from here and falls
#: back to the typed constant when nothing has been adopted. See
#: harness/adopt.py.
ADOPT = "adopt"


TIERS = (INSPECT, JUDGE, SCREEN, MEASURE, ADOPT)


FETCH = "fetch"


#: Ladder order: an earlier tier never replaces a later tier's state. #409.
LADDER = {INSPECT: 0, JUDGE: 1, FETCH: 2, SCREEN: 3, MEASURE: 4, ADOPT: 5}


OWNER_PICKS_DDL = """
CREATE TABLE IF NOT EXISTS owner_picks (
    id          INTEGER PRIMARY KEY,
    -- The held verdict (failure_class awaiting_owner) this item decides. #2183.
    verdict_id  INTEGER NOT NULL,
    lane        TEXT NOT NULL,
    incumbent   TEXT NOT NULL,
    challenger  TEXT NOT NULL,
    spec        TEXT NOT NULL,
    proposal    TEXT NOT NULL DEFAULT '',
    run_id      INTEGER,
    -- waiting, adopted or declined (harness/owner_picks.py).
    state       TEXT NOT NULL DEFAULT 'waiting',
    -- JSON: each pair's two stored files, which side the challenger is on, and the owner's pick.
    pairs       TEXT NOT NULL DEFAULT '[]',
    -- JSON: the won verdict the picks adopt or decline.
    held        TEXT NOT NULL DEFAULT '{}',
    opened_at   REAL NOT NULL,
    decided_at  REAL
);
"""


_DDL = """
CREATE TABLE IF NOT EXISTS meta (key TEXT PRIMARY KEY, value TEXT);

CREATE TABLE IF NOT EXISTS proposals (
    id          INTEGER PRIMARY KEY,
    name        TEXT NOT NULL UNIQUE,
    kind        TEXT NOT NULL DEFAULT 'candidate',
    -- Which registry answers for this name. See REGISTRIES.
    registry    TEXT NOT NULL DEFAULT '',
    -- WHAT THE THING IS, as its registry describes it. A sighting's `why` is
    -- what one source said about it on one day; this is the card. The judge
    -- scores a description, and with only a name to read it floored six
    -- models with known opposite outcomes at the same number. Issue #175.
    description TEXT NOT NULL DEFAULT '',
    lane        TEXT NOT NULL DEFAULT '',
    resolved    TEXT NOT NULL DEFAULT '',
    first_seen  REAL NOT NULL,
    last_seen   REAL NOT NULL,
    -- Written only by decide(); see transition_refused(). #409.
    state       TEXT NOT NULL DEFAULT '',
    state_verdict_id INTEGER,
    -- Retests spent on a screen/measure rejection and when the next is due;
    -- NULL beside a rejection means none is left. #431.
    retest_count INTEGER NOT NULL DEFAULT 0,
    next_retest_at REAL,
    -- Bytes a download of this candidate costs, as inspect measured it; 0 is unmeasured. #413.
    size_bytes  INTEGER NOT NULL DEFAULT 0,
    -- Card facts, written by inspect from the registry's fields. #414.
    hf_task     TEXT NOT NULL DEFAULT '',
    library     TEXT NOT NULL DEFAULT '',
    card_tags   TEXT NOT NULL DEFAULT '[]',
    attaches_to TEXT NOT NULL DEFAULT '',
    runtime_needed TEXT NOT NULL DEFAULT '',
    -- card, tag or prose: what named the lane; '' is not recorded.
    lane_source TEXT NOT NULL DEFAULT '',
    -- 'card' read from the registry; 'description' recovered from the
    -- 300-character description by the schema 32 backfill; '' never read.
    card_read   TEXT NOT NULL DEFAULT '',
    -- One of CATEGORIES, or '' when nothing has said. #576.
    category    TEXT NOT NULL DEFAULT '',
    -- config.json's model_type, and the own modelling code its auto_map names. #567.
    model_type  TEXT NOT NULL DEFAULT '',
    remote_code TEXT NOT NULL DEFAULT ''
);

-- A card's base_model parents. The parent is rarely a proposal, so this is
-- not an edges row. kind: adapter, finetune, quantized, merge or ''. #414.
CREATE TABLE IF NOT EXISTS lineage (
    id          INTEGER PRIMARY KEY,
    proposal_id INTEGER NOT NULL REFERENCES proposals(id) ON DELETE CASCADE,
    parent      TEXT NOT NULL,
    kind        TEXT NOT NULL DEFAULT '',
    UNIQUE (proposal_id, parent, kind)
);

CREATE TABLE IF NOT EXISTS sightings (
    id          INTEGER PRIMARY KEY,
    proposal_id INTEGER NOT NULL REFERENCES proposals(id) ON DELETE CASCADE,
    source      TEXT NOT NULL,
    url         TEXT NOT NULL DEFAULT '',
    why         TEXT NOT NULL DEFAULT '',
    relevance   INTEGER NOT NULL DEFAULT 0,
    seen_at     REAL NOT NULL,
    -- The machine that recorded it, whose runtimes scored relevance; NULL is unknown. #450.
    machine_id  INTEGER REFERENCES machines(id),
    UNIQUE (proposal_id, source, url)
);

-- Proposal <-> spec <-> receipt key, written once by whoever resolves it. #407.
CREATE TABLE IF NOT EXISTS candidates (
    id          INTEGER PRIMARY KEY,
    -- NULL for a typed default or a command-line candidate.
    proposal_id INTEGER REFERENCES proposals(id) ON DELETE SET NULL,
    spec        TEXT NOT NULL UNIQUE,
    receipt_key TEXT NOT NULL,
    lane        TEXT NOT NULL DEFAULT '',
    created_at  REAL NOT NULL
);

CREATE TABLE IF NOT EXISTS verdicts (
    id          INTEGER PRIMARY KEY,
    -- NULL only for a verdict about a candidate no proposal names. #407.
    proposal_id INTEGER REFERENCES proposals(id) ON DELETE CASCADE,
    outcome     TEXT NOT NULL,
    tier        TEXT NOT NULL DEFAULT '',
    detail      TEXT NOT NULL DEFAULT '',
    run_path    TEXT NOT NULL DEFAULT '',
    score       REAL,
    rubric      TEXT NOT NULL DEFAULT '',
    judge       TEXT NOT NULL DEFAULT '',
    decided_at  REAL NOT NULL,
    -- WHERE IT WAS DECIDED. The store is shared across three machines and a
    -- refusal is routinely a fact about ONE of them: `needs-cuda` is true
    -- here and false on the box with the card. This lived in the detail
    -- string as the word `arm64`, which is an architecture rather than a
    -- machine and cannot tell the 4070 under Linux from the same 4070 under
    -- Windows -- two rigs this project's own comparable() already refuses to
    -- pool. Issue #266.
    machine_id  INTEGER REFERENCES machines(id),
    -- The size this verdict measured; proposals.size_bytes is what readers read. #266, #413.
    size_bytes  INTEGER NOT NULL DEFAULT 0,
    -- DAYS SINCE THE CANDIDATE'S UPSTREAM LAST COMMITTED, at decision time.
    -- Named `stale_days` first, which says nothing about WHOSE staleness and
    -- was read as the age of our own row -- this project is days old and the
    -- repos it refuses are years idle. The column exists to hold a number the
    -- tier only ever formatted: `last commit 2.9 years ago`. 0 means not
    -- measured. Issue #270.
    upstream_idle_days REAL NOT NULL DEFAULT 0,
    -- WHAT WOULD MAKE THIS WORTH ASKING AGAIN, in the machine's terms. A
    -- ceiling refusal expires when a bigger machine arrives, and until now
    -- nothing could find those rows: the reason was prose. Same shape as
    -- lanes.PARKED, which carries (why, until) for a lane and was the only
    -- place in the project that said out loud what it was waiting for.
    until       TEXT NOT NULL DEFAULT '',
    candidate_id INTEGER REFERENCES candidates(id),
    -- A named reopen: the state verdict it overrode, and which kind. #409.
    reopens     INTEGER REFERENCES verdicts(id),
    reopen_kind TEXT NOT NULL DEFAULT '',
    -- The stored run this verdict was read from. run_path is a download dir. #410.
    run_id      INTEGER REFERENCES runs(id),
    -- WHY, from reasons.REASONS, written by the tier that knows. #408.
    reason      TEXT NOT NULL DEFAULT '',
    -- reasons.UNDERPOWERED when the adopt gate could not have seen the effect. #479.
    failure_class TEXT NOT NULL DEFAULT '',
    -- The holdout assignment version and the power plan an adopt verdict used. #479.
    split_version TEXT NOT NULL DEFAULT '',
    power       TEXT NOT NULL DEFAULT '{}',
    -- A paired run's planned and observed wall seconds per case, so the projection has a control. #810, #813.
    planned_s_per_case  REAL,
    observed_s_per_case REAL,
    -- The memory ceiling, GiB, an inspect verdict was judged against. #880.
    ceiling_gb  REAL,
    -- The lane the verdict was decided in, set by its writer; readers select on it, never on detail. #1777.
    lane        TEXT NOT NULL DEFAULT '',
    -- The download budget, GiB, a fetch download or budget refusal was judged against; NULL when none was recorded. #1822.
    budget_gib  REAL,
    -- What the verdict records happening, set by its writer (a fetch's download, an inspect's finding, an adopt stop); readers select on it, never on detail. #1878, #1942.
    event       TEXT NOT NULL DEFAULT '',
    -- What sized an inspect verdict: a GGUF or other variant, ds4's resident bytes, or the listing's weights. #1942.
    sized_by    TEXT NOT NULL DEFAULT ''
);

-- A paired measurement paused at a time limit, resumed first by the next sweep. #813.
CREATE TABLE IF NOT EXISTS paused_runs (
    id          INTEGER PRIMARY KEY,
    lane        TEXT NOT NULL,
    incumbent   TEXT NOT NULL,
    challenger  TEXT NOT NULL,
    proposal    TEXT NOT NULL DEFAULT '',
    out         TEXT NOT NULL,
    -- json: what must be unchanged for a resume (holdout version, incumbent, reply budget, knobs).
    identity    TEXT NOT NULL DEFAULT '{}',
    -- json: the power plan the run started with, kept for every resume.
    plan        TEXT NOT NULL DEFAULT '{}',
    done        INTEGER NOT NULL DEFAULT 0,
    total       INTEGER NOT NULL DEFAULT 0,
    sweeps      INTEGER NOT NULL DEFAULT 0,
    -- json list of interim looks, one per pause.
    looks       TEXT NOT NULL DEFAULT '[]',
    -- paused, stale, done or defect (paused.MOVES); a resumed run stays paused until settled.
    state       TEXT NOT NULL DEFAULT 'paused',
    why         TEXT NOT NULL DEFAULT '',
    run_id      INTEGER REFERENCES runs(id),
    machine_id  INTEGER REFERENCES machines(id),
    paused_at   REAL NOT NULL
);

CREATE TABLE IF NOT EXISTS machines (
    id           INTEGER PRIMARY KEY,
    -- hw_model/OS family/arch (machine.fingerprint): never the hostname, never
    -- the interpreter's platform string, which split one machine in two. #415.
    fingerprint  TEXT NOT NULL UNIQUE,
    hw_model     TEXT NOT NULL DEFAULT '',
    os           TEXT NOT NULL DEFAULT '',
    arch         TEXT NOT NULL DEFAULT '',
    memory_gb    REAL NOT NULL DEFAULT 0,
    accelerator  TEXT NOT NULL DEFAULT '',
    -- CAPABILITY AT DECISION TIME, which is the half that makes a verdict
    -- re-askable. A machine that gains a runtime is a different machine for
    -- this purpose, so these are recorded rather than probed when read.
    runtimes     TEXT NOT NULL DEFAULT '',
    ceiling_gb   REAL NOT NULL DEFAULT 0,
    first_seen   REAL NOT NULL,
    last_seen    REAL NOT NULL,
    -- json package -> installed version, from machine.versions(). #415.
    versions     TEXT NOT NULL DEFAULT '{}'
);

-- One `lh memory ramp` result; the headroom guard reads these. #299, #415.
CREATE TABLE IF NOT EXISTS memory_limits (
    id           INTEGER PRIMARY KEY,
    machine_id   INTEGER NOT NULL REFERENCES machines(id),
    measured_at  REAL NOT NULL,
    margin_gb    REAL,
    last_normal_gb REAL,
    stopped      TEXT NOT NULL DEFAULT '',
    report       TEXT NOT NULL DEFAULT '{}'
);

-- A machines row folded into another when their fingerprints became one. #415.
CREATE TABLE IF NOT EXISTS machine_merges (
    id               INTEGER PRIMARY KEY,
    from_id          INTEGER NOT NULL,
    from_fingerprint TEXT NOT NULL,
    into_id          INTEGER NOT NULL REFERENCES machines(id),
    repointed        TEXT NOT NULL DEFAULT '{}',
    merged_at        REAL NOT NULL
);

-- The work queue: one row per job any caller added. AUTOINCREMENT so a
-- cancelled id is never handed out again. #418.
CREATE TABLE IF NOT EXISTS jobs (
    id           INTEGER PRIMARY KEY AUTOINCREMENT,
    title        TEXT NOT NULL DEFAULT '',
    -- command, image or video; MCP jobs name their artifact in output.
    kind         TEXT NOT NULL DEFAULT 'command',
    output       TEXT NOT NULL DEFAULT '',
    priority     INTEGER NOT NULL DEFAULT 0,
    argv         TEXT NOT NULL DEFAULT '[]',
    cwd          TEXT NOT NULL DEFAULT '',
    state        TEXT NOT NULL DEFAULT 'pending',
    created_at   REAL NOT NULL,
    started_at   REAL,
    finished_at  REAL,
    rc           INTEGER,
    log          TEXT NOT NULL DEFAULT '',
    note         TEXT NOT NULL DEFAULT '',
    -- cli, mcp or migration.
    requested_by TEXT NOT NULL DEFAULT '',
    machine_id   INTEGER REFERENCES machines(id),
    -- Epoch before which the worker leaves this job alone; NULL means as soon as it can. #900.
    not_before   REAL,
    -- 1 when not_before is the night start (--night), which a day clearance lifts. #1112.
    night_gate   INTEGER NOT NULL DEFAULT 0,
    -- 1 when the owner let this measurement job start through a benchmark hold. #1564.
    despite_hold INTEGER NOT NULL DEFAULT 0,
    -- The resource class the job declared (resources.CLASSES); '' is classified from its command. #1508.
    resource     TEXT NOT NULL DEFAULT '',
    -- Why the job holds its state (job_state reasons), written with state by every move. #1728.
    reason       TEXT NOT NULL DEFAULT ''
);

-- One technique proposal triaged once: into a method (a registered one, or a drafted template), or left wanted. #993.
CREATE TABLE IF NOT EXISTS technique_triage (
    id           INTEGER PRIMARY KEY,
    proposal_id  INTEGER NOT NULL UNIQUE REFERENCES proposals(id) ON DELETE CASCADE,
    -- prompt (a method), other (not a prompt transform) or refused (the draft would not run).
    outcome      TEXT NOT NULL,
    method       TEXT NOT NULL DEFAULT '',
    why          TEXT NOT NULL DEFAULT '',
    -- A drafted template's row as JSON, which methods.REGISTRY resolves by its name; '' otherwise.
    template     TEXT NOT NULL DEFAULT '',
    drafted_by   TEXT NOT NULL DEFAULT '',
    triaged_at   REAL NOT NULL,
    -- technique_triage.DRAFT_VERSION when drafted; an older row refused or naming a method unchecked is drafted again.
    draft_version INTEGER NOT NULL DEFAULT 0,
    -- Redrafts of a refused draft since draft_version last changed, each shown the refusal; capped by technique_triage.REPAIRS. #2508.
    repairs      INTEGER NOT NULL DEFAULT 0
);

-- A tooling repo the loop classified and trialed as an engine, or filed when it could not. #1475.
CREATE TABLE IF NOT EXISTS engine_trials (
    id            INTEGER PRIMARY KEY,
    proposal_id   INTEGER NOT NULL UNIQUE REFERENCES proposals(id) ON DELETE CASCADE,
    -- engine, runner, technique or unrelated, as the local model read the README.
    kind          TEXT NOT NULL,
    -- classified, installed, blocked, deferred or dropped.
    state         TEXT NOT NULL,
    why           TEXT NOT NULL DEFAULT '',
    interface     TEXT NOT NULL DEFAULT '',
    channel       TEXT NOT NULL DEFAULT '',
    package       TEXT NOT NULL DEFAULT '',
    version       TEXT NOT NULL DEFAULT '',
    serve         TEXT NOT NULL DEFAULT '',
    model_types   TEXT NOT NULL DEFAULT '',
    blocker       TEXT NOT NULL DEFAULT '',
    dir           TEXT NOT NULL DEFAULT '',
    issue         INTEGER,
    filed_at      REAL,
    classified_by TEXT NOT NULL DEFAULT '',
    classified_at REAL NOT NULL,
    updated_at    REAL NOT NULL
);

-- One waiting candidate screened on one trial engine. #1475.
CREATE TABLE IF NOT EXISTS engine_screens (
    id           INTEGER PRIMARY KEY,
    trial_id     INTEGER NOT NULL REFERENCES engine_trials(id) ON DELETE CASCADE,
    candidate    TEXT NOT NULL,
    lane         TEXT NOT NULL DEFAULT '',
    -- pass, fail or load_failed.
    verdict      TEXT NOT NULL,
    passed       INTEGER NOT NULL DEFAULT 0,
    total        INTEGER NOT NULL DEFAULT 0,
    detail       TEXT NOT NULL DEFAULT '',
    screened_at  REAL NOT NULL,
    UNIQUE (trial_id, candidate)
);

-- One newer release of a pinned runtime, from its proposal to its verdict. #1474.
CREATE TABLE IF NOT EXISTS runtime_trials (
    id           INTEGER PRIMARY KEY,
    runtime      TEXT NOT NULL,
    version      TEXT NOT NULL,
    pinned       TEXT NOT NULL DEFAULT '',
    channel      TEXT NOT NULL DEFAULT '',
    seen_at      REAL NOT NULL,
    -- proposed, blocked, unmeasured, kept, regressed or held.
    outcome      TEXT NOT NULL DEFAULT 'proposed',
    detail       TEXT NOT NULL DEFAULT '',
    lane         TEXT NOT NULL DEFAULT '',
    dir          TEXT NOT NULL DEFAULT '',
    evidence     TEXT NOT NULL DEFAULT '{}',
    decided_at   REAL,
    UNIQUE (runtime, version)
);

-- The owner's word that this machine may run jobs all day; the watchdog's day limits and the queue's night gate lift until `until`. #1112.
CREATE TABLE IF NOT EXISTS day_clearances (
    id           INTEGER PRIMARY KEY,
    machine_id   INTEGER REFERENCES machines(id),
    cleared_at   REAL NOT NULL,
    -- Who cleared it and why, as given to `soh day clear`.
    said         TEXT NOT NULL,
    until        REAL NOT NULL,
    revoked_at   REAL
);

-- The owner's hold on benchmarking: no sweep, reverify or measurement job starts while one is in force. #1564.
CREATE TABLE IF NOT EXISTS holds (
    id           INTEGER PRIMARY KEY,
    machine_id   INTEGER REFERENCES machines(id),
    kind         TEXT NOT NULL,
    held_at      REAL NOT NULL,
    -- Who held it and why, as given to `soh hold`.
    said         TEXT NOT NULL,
    -- NULL holds until released.
    until        REAL,
    released_at  REAL
);

-- One item's lease on a resource of this machine: a queued job's class, or a delegation's model. #1558.
CREATE TABLE IF NOT EXISTS leases (
    id           INTEGER PRIMARY KEY,
    machine_id   INTEGER REFERENCES machines(id),
    -- gpu, network, disk, cpu, deploy (resources.py) or serving.
    resource     TEXT NOT NULL,
    -- 'job 0241' or 'delegation decide'.
    item         TEXT NOT NULL,
    job_id       INTEGER REFERENCES jobs(id) ON DELETE SET NULL,
    pid          INTEGER,
    priority     INTEGER NOT NULL DEFAULT 0,
    -- What the item was admitted to load, GiB; NULL when unpriced.
    mem_gb       REAL,
    -- A delegation's waiting, serving or idle.
    state        TEXT NOT NULL DEFAULT '',
    detail       TEXT NOT NULL DEFAULT '',
    taken_at     REAL NOT NULL,
    beat_at      REAL NOT NULL,
    expires_at   REAL NOT NULL,
    released_at  REAL,
    -- The holder's process group and ps start time, so a reused pid is not the holder. #1772.
    pgid         INTEGER,
    started      TEXT NOT NULL DEFAULT ''
);

-- One deploy of a main commit through the work queue: built alongside, switched, verified or rolled back. #1506.
CREATE TABLE IF NOT EXISTS deploys (
    id           INTEGER PRIMARY KEY,
    sha          TEXT NOT NULL,
    job_id       INTEGER REFERENCES jobs(id),
    machine_id   INTEGER REFERENCES machines(id),
    release      TEXT NOT NULL DEFAULT '',
    previous     TEXT NOT NULL DEFAULT '',
    previous_sha TEXT NOT NULL DEFAULT '',
    -- The store's .backup taken before a migration; '' when none ran.
    backup       TEXT NOT NULL DEFAULT '',
    schema_from  INTEGER,
    schema_to    INTEGER,
    -- building, smoking, migrating, switching, then the outcome's stage.
    stage        TEXT NOT NULL DEFAULT '',
    started_at   REAL NOT NULL,
    finished_at  REAL,
    -- '' while it runs; deployed, rolled_back, failed or interrupted.
    outcome      TEXT NOT NULL DEFAULT '',
    rolled_back_from TEXT NOT NULL DEFAULT '',
    detail       TEXT NOT NULL DEFAULT ''
);

-- One eval run, written by evals.run; results.json is its export. #410.
CREATE TABLE IF NOT EXISTS runs (
    id           INTEGER PRIMARY KEY,
    -- Under the runs dir, relative to it; anywhere else, absolute.
    path         TEXT NOT NULL UNIQUE,
    lane         TEXT NOT NULL DEFAULT '',
    tier         TEXT NOT NULL DEFAULT 'measure',
    machine_id   INTEGER REFERENCES machines(id),
    -- When the receipt says it ran; NULL if it did not say. Never mtime.
    generated_at REAL,
    repeat_count INTEGER NOT NULL DEFAULT 1,
    cases_digest TEXT NOT NULL DEFAULT '',
    receipt      TEXT NOT NULL DEFAULT '{}',
    environment  TEXT NOT NULL DEFAULT '{}',
    specs        TEXT NOT NULL DEFAULT '{}',
    recorded_at  REAL NOT NULL,
    -- The queued job that ran evals.run, if one did. #418.
    job_id       INTEGER REFERENCES jobs(id) ON DELETE SET NULL,
    -- Which side of the holdout split ran (all, dev, holdout), and its version. #479.
    split        TEXT NOT NULL DEFAULT '',
    split_version TEXT NOT NULL DEFAULT ''
);

CREATE TABLE IF NOT EXISTS results (
    id           INTEGER PRIMARY KEY,
    run_id       INTEGER NOT NULL REFERENCES runs(id) ON DELETE CASCADE,
    seq          INTEGER NOT NULL,
    candidate_id INTEGER REFERENCES candidates(id),
    -- The receipt key the runner wrote.
    candidate    TEXT NOT NULL,
    case_id      TEXT NOT NULL,
    repeat_index INTEGER NOT NULL DEFAULT 1,
    passed       INTEGER NOT NULL,
    seconds      REAL NOT NULL DEFAULT 0,
    peak_kb      INTEGER NOT NULL DEFAULT 0,
    detail       TEXT NOT NULL DEFAULT '',
    metrics      TEXT NOT NULL DEFAULT '{}',
    warnings     TEXT NOT NULL DEFAULT '[]',
    -- The text a text runner returned; NULL when the runner made a file. #463.
    output       TEXT,
    -- The file written for the row under artifact_name; NULL if none. #463.
    artifact_path TEXT,
    -- Why it failed, set by the runner where it failed (reasons.py). #408.
    failure_class TEXT NOT NULL DEFAULT '',
    -- The harness limit it hit, as a `limit:` predicate body. #406.
    hit_limit    TEXT NOT NULL DEFAULT '',
    -- Request to first content / reasoning token; NULL where not streamed. #468.
    ttft_s       REAL,
    first_reasoning_s REAL,
    -- llama-server's own prompt processing time. #468.
    prefill_s    REAL,
    -- 1 for the first request after a load (no warm-up); NULL if the runner cannot say.
    cold         INTEGER,
    -- Each budget-ladder rung tried, as JSON; '[]' when the run had no ladder. #668.
    attempts     TEXT NOT NULL DEFAULT '[]'
);

-- What a lane serves from now: one row per adoption, never parsed from detail. #412.
CREATE TABLE IF NOT EXISTS adoptions (
    id           INTEGER PRIMARY KEY,
    lane         TEXT NOT NULL,
    candidate_id INTEGER NOT NULL REFERENCES candidates(id),
    incumbent_id INTEGER REFERENCES candidates(id),
    run_id       INTEGER REFERENCES runs(id),
    verdict_id   INTEGER UNIQUE REFERENCES verdicts(id),
    -- Where it was decided; a measured adoption serves only there. #412.
    machine_id   INTEGER REFERENCES machines(id),
    -- 'measured' by the paired gates, or 'by-hand' from a person's verdicts.
    how          TEXT NOT NULL,
    adopted_at   REAL NOT NULL,
    -- 1 when adopted with --all-machines; otherwise it serves machine_id only. #485.
    all_machines INTEGER NOT NULL DEFAULT 0,
    -- The person's answers a by-hand adoption rests on; NULL for measured. #485.
    votes        INTEGER,
    agreement    REAL,
    forced       INTEGER NOT NULL DEFAULT 0,
    -- json median_s/peak_gb against the incumbent's, on machine_id. #485.
    cost         TEXT NOT NULL DEFAULT '{}',
    -- The named move (adoption_state.KINDS), why it was made, and the lane's adoption it leaves (0: none). #1735.
    move         TEXT NOT NULL DEFAULT 'adopt',
    why          TEXT NOT NULL DEFAULT '',
    leaves       INTEGER NOT NULL DEFAULT 0
);

-- Each time the gateway's sohot-<lane> alias moved to a new adoption. #483.
CREATE TABLE IF NOT EXISTS gateway_switches (
    id           INTEGER PRIMARY KEY,
    lane         TEXT NOT NULL,
    old_spec     TEXT NOT NULL,
    new_spec     TEXT NOT NULL,
    -- 'idle' after a quiet window, or 'forced' at the max wait.
    how          TEXT NOT NULL,
    requested_at REAL NOT NULL,
    switched_at  REAL NOT NULL,
    -- Requests in flight at the restart; NULL when the gateway would not say.
    in_flight    INTEGER,
    -- 'switched' once the gateway serves the new alias, else 'failed' with its reason. #522.
    outcome      TEXT NOT NULL DEFAULT 'switched',
    reason       TEXT NOT NULL DEFAULT ''
);

-- One switch process: gateway_switch_state.STATES, written only by gateway_switch_state.claim/move. #1736.
CREATE TABLE IF NOT EXISTS gateway_switch_runs (
    id           INTEGER PRIMARY KEY,
    state        TEXT NOT NULL,
    reason       TEXT NOT NULL DEFAULT '',
    -- 1 while in flight, NULL once settled: UNIQUE lets one switch hold the slot.
    live         INTEGER UNIQUE,
    pid          INTEGER,
    pgid         INTEGER,
    started      TEXT NOT NULL DEFAULT '',
    requested_at REAL,
    updated_at   REAL NOT NULL,
    config       TEXT NOT NULL DEFAULT '',
    before       TEXT,
    target       TEXT,
    moved        TEXT NOT NULL DEFAULT '{}',
    detail       TEXT NOT NULL DEFAULT ''
);

-- One request through the gateway, with no prompt or completion text. #481.
CREATE TABLE IF NOT EXISTS gateway_requests (
    id                INTEGER PRIMARY KEY,
    at                REAL NOT NULL,
    -- The alias asked for, and the lane when it is sohot-<lane>.
    alias             TEXT NOT NULL DEFAULT '',
    lane              TEXT NOT NULL DEFAULT '',
    -- The upstream model LiteLLM called, and the adoption the alias served.
    served            TEXT NOT NULL DEFAULT '',
    spec              TEXT NOT NULL DEFAULT '',
    -- The key alias, else the user agent's first product token.
    client            TEXT NOT NULL DEFAULT '',
    call_type         TEXT NOT NULL DEFAULT '',
    stream            INTEGER NOT NULL DEFAULT 0,
    prompt_tokens     INTEGER,
    completion_tokens INTEGER,
    -- Streamed requests only; NULL is not measured.
    ttft_s            REAL,
    total_s           REAL,
    tool_calls        INTEGER NOT NULL DEFAULT 0,
    -- Calls whose arguments parse to an object and that name an offered tool.
    tool_calls_valid  INTEGER NOT NULL DEFAULT 0,
    finish_reason     TEXT NOT NULL DEFAULT '',
    -- '' on success.
    error_class       TEXT NOT NULL DEFAULT '',
    error_code        TEXT NOT NULL DEFAULT '',
    -- The caller's purpose:<x> request tag (work, eval, smoke, discover, watchdog). #825.
    purpose           TEXT NOT NULL DEFAULT 'unknown',
    -- LiteLLM's litellm_call_id, the key delegations joins on; '' before schema 69. #829.
    call_id           TEXT NOT NULL DEFAULT ''
);

-- One delegated subtask (local_complete, local_decide) and what became of its answer. #829.
CREATE TABLE IF NOT EXISTS delegations (
    -- LiteLLM's call id when the gateway answered (joins gateway_requests.call_id), else generated.
    call_id           TEXT PRIMARY KEY,
    -- 'gateway' or 'local': which of the two call_id is.
    id_source         TEXT NOT NULL DEFAULT 'local',
    at                REAL NOT NULL,
    lane              TEXT NOT NULL,
    spec              TEXT NOT NULL DEFAULT '',
    model             TEXT NOT NULL DEFAULT '',
    seconds           REAL,
    prompt_tokens     INTEGER,
    completion_tokens INTEGER,
    -- NULL until the caller says: used, edited or discarded.
    outcome           TEXT,
    why               TEXT NOT NULL DEFAULT '',
    outcome_at        REAL,
    -- The task's shape: prompt, spans, digest, ask or decide; '' before #2033.
    shape             TEXT NOT NULL DEFAULT ''
);

-- A delegation that found the machine held by another job: how long it waited for it to yield, and how it ended. #1556.
CREATE TABLE IF NOT EXISTS serve_waits (
    id                INTEGER PRIMARY KEY AUTOINCREMENT,
    at                REAL NOT NULL,
    lane              TEXT NOT NULL,
    holder            TEXT NOT NULL DEFAULT '',
    waited_s          REAL NOT NULL DEFAULT 0,
    -- 'answered', 'refused', or 'beside' (answered while a case ran: both timings contended).
    outcome           TEXT NOT NULL,
    -- The case the holder's eval was in when a refused delegation gave up; '' otherwise.
    in_flight         TEXT NOT NULL DEFAULT '',
    -- The answered delegation's call_id (joins delegations.call_id); '' when refused.
    call_id           TEXT NOT NULL DEFAULT '',
    -- 1 when the delegation had the eval's case in flight cut, a harness cut never charged to the model.
    cut               INTEGER NOT NULL DEFAULT 0
);

-- Text of a request, only while the usage_text setting is on, newest kept. #481.
CREATE TABLE IF NOT EXISTS gateway_samples (
    request_id  INTEGER PRIMARY KEY REFERENCES gateway_requests(id) ON DELETE CASCADE,
    prompt      TEXT NOT NULL DEFAULT '',
    completion  TEXT NOT NULL DEFAULT ''
);

-- One queued re-run of a lane's served model and what it found; never swaps a model. #480.
CREATE TABLE IF NOT EXISTS reverifications (
    id              INTEGER PRIMARY KEY,
    lane            TEXT NOT NULL,
    candidate_id    INTEGER REFERENCES candidates(id),
    spec            TEXT NOT NULL,
    -- The incumbent re-run beside it, '' when there is none.
    incumbent       TEXT NOT NULL DEFAULT '',
    -- JSON [[kind, why], ...]: versions, age or usage.
    triggers        TEXT NOT NULL DEFAULT '[]',
    job_id          INTEGER REFERENCES jobs(id) ON DELETE SET NULL,
    -- The last passing run it is compared against; NULL when it never passed here.
    baseline_run_id INTEGER REFERENCES runs(id),
    run_id          INTEGER REFERENCES runs(id),
    machine_id      INTEGER REFERENCES machines(id),
    queued_at       REAL NOT NULL,
    settled_at      REAL,
    -- '' until settled, then passed, failed, regressed or cancelled.
    outcome         TEXT NOT NULL DEFAULT '',
    -- From reasons.REASONS and reasons.CLASSES. #408.
    reason          TEXT NOT NULL DEFAULT '',
    failure_class   TEXT NOT NULL DEFAULT '',
    detail          TEXT NOT NULL DEFAULT ''
);

-- One sweep of a binding knob across its range on one lane, model and machine, and the value it chose. #636.
CREATE TABLE IF NOT EXISTS knob_sweeps (
    id           INTEGER PRIMARY KEY,
    knob         TEXT NOT NULL,
    lane         TEXT NOT NULL,
    spec         TEXT NOT NULL,
    candidate_id INTEGER REFERENCES candidates(id),
    machine_id   INTEGER REFERENCES machines(id),
    -- JSON [[value, job id], ...], one queued evals.run per value swept.
    jobs         TEXT NOT NULL DEFAULT '[]',
    -- JSON {limit, hits, of}: the binding count that queued it.
    trigger      TEXT NOT NULL DEFAULT '{}',
    queued_at    REAL NOT NULL,
    settled_at   REAL,
    -- '' until settled, then chosen, uninformative, unrun or cancelled.
    outcome      TEXT NOT NULL DEFAULT '',
    -- JSON value: the cheapest value statistically tied with the best.
    chosen       TEXT NOT NULL DEFAULT '',
    -- JSON {str(value): {passed, n, seconds, lost, gained, p, tied, best, run_id}}.
    cost         TEXT NOT NULL DEFAULT '{}',
    detail       TEXT NOT NULL DEFAULT ''
);

-- One act of the watchdog: the criterion that tripped, on what, the action, and what came of it. #814.
CREATE TABLE IF NOT EXISTS watchdog_actions (
    id          INTEGER PRIMARY KEY,
    at          REAL NOT NULL,
    machine_id  INTEGER REFERENCES machines(id),
    criterion   TEXT NOT NULL,
    -- A key stable across wakes: "job 0042", "eval pgid N", "model <stem>", "gateway".
    subject     TEXT NOT NULL,
    action      TEXT NOT NULL,
    escalated   INTEGER NOT NULL DEFAULT 0,
    dry_run     INTEGER NOT NULL DEFAULT 1,
    -- JSON: the measurements that tripped it, how the subject was identified, the fingerprint.
    evidence    TEXT NOT NULL DEFAULT '{}',
    -- The sentence for display; code decides on the columns below. #1778.
    outcome     TEXT NOT NULL DEFAULT '',
    -- watchdog.RESULTS: acted, held, refused, failed, unavailable or dry_run.
    result      TEXT NOT NULL DEFAULT '',
    -- 1 when this act put a notification on the desktop.
    notified    INTEGER NOT NULL DEFAULT 0,
    -- The queue job the subject is; its process group; its eval's run directory (watchdog.canon).
    job_id      INTEGER,
    pgid        INTEGER,
    run_dir     TEXT NOT NULL DEFAULT ''
);

-- One known-answer completion the watchdog sent a text lane, or why it sent none. #924.
CREATE TABLE IF NOT EXISTS lane_probes (
    id                INTEGER PRIMARY KEY,
    at                REAL NOT NULL,
    machine_id        INTEGER REFERENCES machines(id),
    lane              TEXT NOT NULL,
    spec              TEXT NOT NULL DEFAULT '',
    base              TEXT NOT NULL DEFAULT '',
    upstream          TEXT NOT NULL DEFAULT '',
    model             TEXT NOT NULL DEFAULT '',
    engine            TEXT NOT NULL DEFAULT '',
    -- up, down, slow or skipped.
    outcome           TEXT NOT NULL,
    reason            TEXT NOT NULL DEFAULT '',
    http_status       INTEGER,
    error             TEXT NOT NULL DEFAULT '',
    seconds           REAL,
    prompt_tokens     INTEGER,
    completion_tokens INTEGER
);

-- One day of `soh ledger`: Claude and local tokens, plan peaks and energy, so trends outlive transcripts. #826, #976.
CREATE TABLE IF NOT EXISTS ledger_days (
    day           TEXT PRIMARY KEY,
    recorded_at   REAL NOT NULL,
    energy_kwh    REAL,
    -- JSON: the day as `soh ledger --json` gives it.
    detail        TEXT NOT NULL DEFAULT '{}'
);

-- Claude Code's OTLP metrics, one row per data point. #868.
CREATE TABLE IF NOT EXISTS otel_metrics (
    id           INTEGER PRIMARY KEY,
    -- A retried export repeats the key and adds nothing.
    key          TEXT NOT NULL UNIQUE,
    series       TEXT NOT NULL DEFAULT '',
    received_at  REAL NOT NULL,
    at           REAL NOT NULL,
    session_id   TEXT NOT NULL DEFAULT '',
    name         TEXT NOT NULL,
    unit         TEXT NOT NULL DEFAULT '',
    temporality  TEXT NOT NULL DEFAULT '',
    value        REAL NOT NULL,
    type         TEXT NOT NULL DEFAULT '',
    model        TEXT NOT NULL DEFAULT '',
    query_source TEXT NOT NULL DEFAULT '',
    tool         TEXT NOT NULL DEFAULT '',
    attrs        TEXT NOT NULL DEFAULT '{}'
);

-- Claude Code's OTLP events (api_request, tool_result, ...), content attributes dropped. #868.
CREATE TABLE IF NOT EXISTS otel_events (
    id                    INTEGER PRIMARY KEY,
    key                   TEXT NOT NULL UNIQUE,
    received_at           REAL NOT NULL,
    at                    REAL NOT NULL,
    session_id            TEXT NOT NULL DEFAULT '',
    prompt_id             TEXT NOT NULL DEFAULT '',
    name                  TEXT NOT NULL,
    tool                  TEXT NOT NULL DEFAULT '',
    model                 TEXT NOT NULL DEFAULT '',
    query_source          TEXT NOT NULL DEFAULT '',
    success               INTEGER,
    duration_ms           REAL,
    input_tokens          REAL,
    output_tokens         REAL,
    cache_read_tokens     REAL,
    cache_creation_tokens REAL,
    -- The 5-minute and 1-hour shares of cache_creation_tokens, which the export carries undocumented.
    cache_creation_5m_tokens REAL,
    cache_creation_1h_tokens REAL,
    cost_usd              REAL,
    result_bytes          REAL,
    attrs                 TEXT NOT NULL DEFAULT '{}'
);

-- A limit that bound: what it cut and how much; knob is a registered knob or a backlog site. #1087.
CREATE TABLE IF NOT EXISTS limit_cuts (
    id          INTEGER PRIMARY KEY,
    at          REAL NOT NULL,
    machine_id  INTEGER REFERENCES machines(id),
    knob        TEXT NOT NULL,
    value       REAL,
    what        TEXT NOT NULL DEFAULT '',
    kept        INTEGER,
    -- NULL when the limit cannot know how much it left: a full LIMIT page.
    dropped     INTEGER
);

-- One request to a metered gateway alias and its price; never summed with gateway_requests. #1214.
CREATE TABLE IF NOT EXISTS api_spend (
    id                 INTEGER PRIMARY KEY,
    at                 REAL NOT NULL,
    alias              TEXT NOT NULL DEFAULT '',
    model              TEXT NOT NULL DEFAULT '',
    call_id            TEXT NOT NULL DEFAULT '',
    -- The request's job:, purpose: and run: tags, sorted and comma-joined.
    caller             TEXT NOT NULL DEFAULT '',
    client             TEXT NOT NULL DEFAULT '',
    prompt_tokens      INTEGER,
    completion_tokens  INTEGER,
    cache_read_tokens  INTEGER NOT NULL DEFAULT 0,
    cache_write_tokens INTEGER NOT NULL DEFAULT 0,
    -- NULL when neither LiteLLM nor the declared price could price it.
    cost_usd           REAL,
    -- 'litellm' (its response_cost) or 'tokens' (tokens times the declared price).
    cost_source        TEXT NOT NULL DEFAULT ''
);

-- Weights on disk, one row per fetched or found path on one machine. #411.
CREATE TABLE IF NOT EXISTS downloads (
    id           INTEGER PRIMARY KEY,
    proposal_id  INTEGER REFERENCES proposals(id) ON DELETE SET NULL,
    repo         TEXT NOT NULL DEFAULT '',
    -- hub: the models-- dir; gguf: the file in llama-server's models dir.
    kind         TEXT NOT NULL,
    path         TEXT NOT NULL,
    file         TEXT NOT NULL DEFAULT '',
    -- fetch, script, hub-link, scan, backfill, partial.
    origin       TEXT NOT NULL DEFAULT '',
    -- For a hub-link GGUF, the hub file it points at.
    source       TEXT NOT NULL DEFAULT '',
    bytes        INTEGER NOT NULL DEFAULT 0,
    files        INTEGER NOT NULL DEFAULT 0,
    -- Config or weights present when measured; a card alone is 0. #399.
    complete     INTEGER NOT NULL DEFAULT 0,
    -- Repos its own config names, as JSON. #196.
    requires     TEXT NOT NULL DEFAULT '[]',
    started_at   REAL,
    finished_at  REAL,
    removed_at   REAL,
    removed_by   TEXT NOT NULL DEFAULT '',
    removal_verdict_id INTEGER REFERENCES verdicts(id),
    machine_id   INTEGER REFERENCES machines(id),
    -- A gguf row's served context per slot; 0 is refused or not computed. #498.
    ctx          INTEGER NOT NULL DEFAULT 0,
    ctx_trained  INTEGER NOT NULL DEFAULT 0,
    kv_bytes_token INTEGER NOT NULL DEFAULT 0,
    ctx_slots    INTEGER NOT NULL DEFAULT 0,
    ctx_why      TEXT NOT NULL DEFAULT '',
    ctx_at       REAL,
    -- The KV cap and the co-resident MLX model the choice was made under. #498.
    kv_cap_bytes INTEGER NOT NULL DEFAULT 0,
    coresident_bytes INTEGER NOT NULL DEFAULT 0,
    -- download_state.STATES, written only by download_state.move; complete mirrors state = 'complete'. #1734.
    state        TEXT NOT NULL DEFAULT 'incomplete',
    reason       TEXT NOT NULL DEFAULT ''
);

CREATE TABLE IF NOT EXISTS edges (
    id          INTEGER PRIMARY KEY,
    src         INTEGER NOT NULL REFERENCES proposals(id) ON DELETE CASCADE,
    dst         INTEGER NOT NULL REFERENCES proposals(id) ON DELETE CASCADE,
    relation    TEXT NOT NULL,
    note        TEXT NOT NULL DEFAULT '',
    -- A crowd edge's neighbor score, as neighbors computed it; NULL elsewhere. #416.
    shared      INTEGER,
    crowd       INTEGER,
    score       REAL,
    UNIQUE (src, dst, relation)
);

-- One discovery source and when it was last read, written by feeds.read. #416.
CREATE TABLE IF NOT EXISTS sources (
    id              INTEGER PRIMARY KEY,
    name            TEXT NOT NULL UNIQUE,
    kind            TEXT NOT NULL DEFAULT '',
    url             TEXT NOT NULL DEFAULT '',
    enabled         INTEGER NOT NULL DEFAULT 1,
    -- Last successful read; NULL is never read.
    last_read_at    REAL,
    last_attempt_at REAL,
    -- 'ok' or 'failed', of the last attempt.
    last_status     TEXT NOT NULL DEFAULT '',
    last_error      TEXT NOT NULL DEFAULT '',
    -- Consecutive failed attempts since the last success.
    failures        INTEGER NOT NULL DEFAULT 0,
    -- Why no sweep reads this source; '' while it is live. #625.
    retired         TEXT NOT NULL DEFAULT ''
);

-- Names pulled out of prose and REJECTED. Without these there is no
-- denominator: every proposal in the store resolved to something real, so
-- "100% resolved" was arithmetic, not precision. Issue #49.
CREATE TABLE IF NOT EXISTS extractions (
    id          INTEGER PRIMARY KEY,
    name        TEXT NOT NULL,
    source      TEXT NOT NULL,
    reason      TEXT NOT NULL,
    at          REAL NOT NULL,
    UNIQUE (name, source, reason)
);

-- One benchmark a sweep found, with the facts that decide whether to use it. #491.
CREATE TABLE IF NOT EXISTS benchmarks (
    id          INTEGER PRIMARY KEY,
    -- hf:<org/name> or gh:<org/name>.
    name        TEXT NOT NULL,
    lane        TEXT NOT NULL,
    registry    TEXT NOT NULL DEFAULT '',
    url         TEXT NOT NULL DEFAULT '',
    license     TEXT NOT NULL DEFAULT '',
    -- '' open; 'auto' or 'manual' when the registry gates it.
    gated       TEXT NOT NULL DEFAULT '',
    created     TEXT NOT NULL DEFAULT '',
    updated     TEXT NOT NULL DEFAULT '',
    size        TEXT NOT NULL DEFAULT '',
    rows        INTEGER NOT NULL DEFAULT 0,
    task_format TEXT NOT NULL DEFAULT '',
    revision    TEXT NOT NULL DEFAULT '',
    likes       INTEGER NOT NULL DEFAULT 0,
    downloads   INTEGER NOT NULL DEFAULT 0,
    description TEXT NOT NULL DEFAULT '',
    first_seen  REAL NOT NULL,
    last_seen   REAL NOT NULL,
    UNIQUE (name, lane)
);

-- A candidate's training cutoff and the datasets its card says it trained on. #470.
CREATE TABLE IF NOT EXISTS candidate_training (
    id            INTEGER PRIMARY KEY,
    -- The registry repo the facts were read from.
    candidate     TEXT NOT NULL UNIQUE,
    -- The receipt key or gateway alias results carry for it.
    alias         TEXT NOT NULL DEFAULT '',
    -- The lane it is a candidate in; '' dates every lane.
    lane          TEXT NOT NULL DEFAULT '',
    -- YYYY-MM or YYYY-MM-DD; '' is unknown.
    cutoff        TEXT NOT NULL DEFAULT '',
    -- 'card' stated on the card, 'release' the registry's creation date.
    cutoff_source TEXT NOT NULL DEFAULT '',
    datasets      TEXT NOT NULL DEFAULT '[]',
    read_at       REAL NOT NULL
);

-- One prefix-completion probe of one case against one model. A miss is not absence. #470.
CREATE TABLE IF NOT EXISTS contamination_probes (
    id          INTEGER PRIMARY KEY,
    model       TEXT NOT NULL,
    lane        TEXT NOT NULL DEFAULT '',
    case_id     TEXT NOT NULL,
    family      TEXT NOT NULL DEFAULT '',
    -- 'hit', 'miss', 'skipped' or 'error'.
    outcome     TEXT NOT NULL,
    overlap     REAL,
    detail      TEXT NOT NULL DEFAULT '',
    at          REAL NOT NULL,
    -- The limit an 'error' probe hit, as a `limit:` predicate body. #700.
    hit_limit   TEXT NOT NULL DEFAULT ''
);

-- One answer from a person on the judge page. #417.
CREATE TABLE IF NOT EXISTS human_votes (
    id              INTEGER PRIMARY KEY,
    lane            TEXT NOT NULL,
    run             TEXT NOT NULL DEFAULT '',
    case_id         TEXT NOT NULL,
    left_candidate  TEXT NOT NULL,
    right_candidate TEXT NOT NULL,
    winner          TEXT NOT NULL DEFAULT '',
    shown_first     TEXT NOT NULL DEFAULT '',
    voter           TEXT NOT NULL DEFAULT '',
    machine_id      INTEGER REFERENCES machines(id),
    at              REAL NOT NULL
);

CREATE INDEX IF NOT EXISTS ix_human_votes_pair
    ON human_votes(lane, case_id, left_candidate, right_candidate);
CREATE INDEX IF NOT EXISTS ix_sight_prop ON sightings(proposal_id);
CREATE INDEX IF NOT EXISTS ix_verdict_prop ON verdicts(proposal_id);
CREATE INDEX IF NOT EXISTS ix_cand_prop ON candidates(proposal_id);
CREATE INDEX IF NOT EXISTS ix_cand_key ON candidates(receipt_key);
CREATE INDEX IF NOT EXISTS ix_runs_lane ON runs(lane, generated_at);
CREATE INDEX IF NOT EXISTS ix_results_run ON results(run_id);
CREATE INDEX IF NOT EXISTS ix_results_cand ON results(candidate_id);
CREATE INDEX IF NOT EXISTS ix_adoptions_lane ON adoptions(lane, adopted_at);
CREATE INDEX IF NOT EXISTS ix_edges_src ON edges(src);
CREATE INDEX IF NOT EXISTS ix_downloads_repo ON downloads(repo);
CREATE INDEX IF NOT EXISTS ix_downloads_path ON downloads(path);
CREATE INDEX IF NOT EXISTS ix_edges_dst ON edges(dst);
CREATE INDEX IF NOT EXISTS ix_jobs_state ON jobs(state, priority);
CREATE INDEX IF NOT EXISTS ix_probes_model ON contamination_probes(model, lane);
CREATE INDEX IF NOT EXISTS ix_limit_cuts_knob ON limit_cuts(knob, at);
CREATE INDEX IF NOT EXISTS ix_api_spend_at ON api_spend(at);
"""
_DDL += OWNER_PICKS_DDL


JOB_RUNS_DDL = """
CREATE TABLE IF NOT EXISTS job_runs (
    id          INTEGER PRIMARY KEY,
    job_id      INTEGER NOT NULL,
    started_at  REAL NOT NULL,
    -- NULL while the run is open: job_state.move closes it when the job leaves running. #2452.
    finished_at REAL
);
CREATE INDEX IF NOT EXISTS ix_job_runs_job ON job_runs(job_id);
"""
_DDL += JOB_RUNS_DDL


GIB = 1024 ** 3


def _columns(conn, table: str) -> set[str]:
    """Column names of one table, asked of whichever backend this is."""
    if store.dialect(conn) == store.POSTGRES:
        rows = conn.execute(
            "SELECT column_name FROM information_schema.columns "
            "WHERE table_schema = current_schema() AND table_name = ?", (table,))
        return {r["column_name"] for r in rows}
    return {r["name"] for r in conn.execute(f"PRAGMA table_info({table})")}
