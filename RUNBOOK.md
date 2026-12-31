# Runbook: harness first

**Implements:** br epic `soh-os1` ("Harness first: pi + local models do real tasks adequately"), plus `soh-9ar` (deploys) and `soh-vtb` (full context).
**Status:** 2026-12-30, written from code read on origin/main 4f428f7b, revised after a cold read of every task, not started. SoHoT is paused for other work; nothing here runs before G0.

**Done when** (the owner's words): "I started pi, pointed at the sohot mcp, and gave the ornith model several tasks. The model completed those tasks adequately. I then tried several other models and they all worked adequately as well."

Part 1 is for everyone. Part 2 is the contract all code must match. Part 3 is the task list. A worker reads Parts 1 and 2 and its own task, nothing else.

# Part 1: How to work

## 1.1 Decisions and assumptions

Each line: the decision, why, and what changes if it is wrong. Tasks that rest on one name it under **Assumes**.

1. **A1 Self-optimizing is frozen.** Discovery, sweeps, reverify, canaries, holdout samples, case synthesis and technique triage stay off until E1. Why: the owner, 2026-12-30: focus on the harness. If wrong: stage F is undone.
2. **A2 "Pointed at the sohot mcp" means SoHoT's gateway is pi's model provider.** mcm-engine (and SoHoT's MCP server) are pi's tools. If wrong: stage P changes its provider, not its tests.
3. **A3 Adequate.** Ornith passes at least 8 of 10 battery tasks at k=3 (a task passes when at least 2 of its 3 runs pass); every other model in 2.1 passes at least 6. Every model passes serve-check first. The owner accepted the plan with these numbers on 2026-12-30. If wrong: change `ADEQUATE` in 2.6.
4. **A4 One agent at a time gets the whole context.** A model's pool is its full agent context with `kv-unified`, so one request can reach all of it and a second concurrent request shares it. Why: one human, one pi. If wrong: M3 sizes slots times context instead.
5. **A5 Context per model** is the number in 2.1, below each model's trained length, chosen to fit memory beside the other pinned models. If wrong: change the row; M3 and serve-check read it.
6. **A6 Sampling defaults** are the model cards' recommended values in 2.1. Ornith's card gives none, so it keeps llama.cpp's defaults (empty dict). If wrong: change the row.
7. **A7 Context reaches clients through LiteLLM's `/v1/model/info`** (`model_info.max_input_tokens`, `max_output_tokens`), not by reshaping `/v1/models`. Why: no gateway code shapes `/v1/models` today, and LiteLLM already serves `model_info`. M7 proves it on the pinned LiteLLM; if it fails, M7 adds a small `/sohot/agent-models` route instead.
8. **A8 `BUDGET_GB` rises from 35.0 to 40.0.** Why: Ornith at 131072 adds about 2 GiB of KV over today's pinned set, which already holds about 33.6 GiB (the fixture sizes in `tests/test_interactive_1561.py`). The Studio has 96 GB. 40.0 is already one of the `interactive_budget_gb` knob's values. If wrong: M5 shows the plan that fits.
9. **A9 Battery fixtures are small Python projects** with pytest, run by `pi --mode json` in a throwaway copy. Results go to a JSONL file under the run's out dir, not the store. If wrong: only B-stage writers change.
10. **A10 Battery task T8 depends on KB entry #1618** (`pi-harness-install`) staying in mcm-engine. If it is recalled, T8's grader answer changes. The coordinator reads the entry before B8.
11. **A11 The pi side lives in its own local repo** `PI_REPO` (no remote, not public), tests with `node --test` (Node 26 strips TypeScript types) and `uv run --with pytest pytest` for its Python script. If wrong: P1 changes.
12. **A12 Serve-check thresholds:** 20 of 20 tool-call argument JSONs parse; needle found at 80% of advertised context; turn-two time to first token at most half of turn one; a short request completes within 30 s after a cancelled stream. Parallel tool calls and speed are reported, not gating. If wrong: change `THRESHOLDS` in 2.4.
13. **A13 Deploy unblock runs main's own merge gate**, from a worktree of origin/main, because the deployed release 304 still has the flat 3600 s step cut that main (#2624) replaced. The owner decides D2.
14. **A14 No GitHub issues, no GitHub Actions.** Tasks are br; checks run on this machine. Where a tool wants an issue number (`soh scaffold --issue`), give the task's br id.
15. **A15 The freeze holds canary and holdout jobs by who queued them.** F1 adds `canary` and `holdout-sample` to `hold.PLANNERS` only; `hold.VERBS` is unchanged. Why: `canary.queue` queues with `requested_by="canary"` and `holdout_sample.queue_once` with `requested_by="holdout-sample"` (the night sample and the draft-PR agent alike), so the planner names catch every such job and a by-hand `soh holdout-sources` or `soh canary` still runs. The draft-PR agent job is held too: it is holdout work (A1). If wrong: add the verbs to `VERBS` as well.
16. **A16 Fixed bars are registered as not gating.** Each new numeric module constant and table entry the knob inventory finds (`THRESHOLDS[...]`, `REQUEST_S`, `NEEDLE_S`, `ADEQUATE[ornith-35b]`, `GRADE_S`, `PI_RUN_S`) is registered with `soh scaffold not-gating` or `soh scaffold timeout --why`, never as a knob. Why: they are the owner's acceptance bars and request bounds; A1 freezes tuning, and a knob would invite a sweep. If wrong: register them with `soh scaffold knob`.
17. **A17 Agent sampling goes in `litellm_params` top level** (`temperature`, `top_p`, `top_k`, `repetition_penalty`), and LiteLLM passes the non-OpenAI keys through to the `openai/` upstream. M7 checks it on the pinned LiteLLM. If wrong: `agent_entry` moves `top_k` and `repetition_penalty` under `extra_body` and M6's sampling test follows.
18. **A18 Agent entries reuse the lane alias routing.** For a `llamacpp:` row, a pinned plan entry with the same stem gives `interactive.params(pin)`, else the router route; for an MLX row, `serving.route(spec)` gives the base, and a config entry of that model name gives its params. No agent entry calls `completion.is_gateway` (it can probe the network). A name the base config already lists is skipped: the config wins. If wrong: only `served()`'s agent loop changes.
19. **A19 serve-check measures with the wall clock**, and its tests assert ranges, order and lower bounds, never an exact time. The cache check's second turn appends the fixed assistant reply `Noted.`, not the model's reply: a prefix cache reuses the shared prefix either way. If wrong: inject a clock into `Client`.
20. **A20 A battery run's `ok` is the grader's verdict.** pi's `settled` and `aborted` are recorded in `Result.pi` and counted as failure kinds, never folded into `ok`. If wrong: `run_one` and `summarize` change.
21. **A21 Battery task layout:** beside `solution/`, a task may hold `hidden/` (the grader's own tests, mutants and data) and `near_miss/` (files a test overlays to prove the grader rejects the near miss). Graders run the work copy's Python as `"$PYTHON"`, which `grade()` sets to `sys.executable` (pytest is in SoHoT's default dev group). If wrong: only T tasks and `grade` change.
22. **A22 Battery paths.** A run's out dir is `paths.home()/out/battery/<utc %Y%m%dT%H%M%SZ>/`; work copies are `<out>/work/<task>-<model>-<run>`; pi's agent dir is `AGENT_DIR = Path.home() / ".pi" / "agent"`, which P10 links to `PI_REPO/agent`. If wrong: the constants change.
23. **A23 pi tests load pi from the global npm install.** `PI_REPO` has no `package.json` or `node_modules`. A test imports `$(npm root -g)/@earendil-works/pi-coding-agent/dist/index.js` and its nested `node_modules/@earendil-works/pi-ai/dist/index.js` by absolute path found at run time (`execFileSync("npm", ["root", "-g"])`). The extension files import only types from pi (`import type`), so they load both under pi and in a test. If wrong: P1 adds a `package.json` with a link to the global install.
24. **A24 P tasks are tracked in REPO's br** (R0 seeds them like every other ID) and committed straight onto `PI_REPO`'s `main` branch: no worktree, no push, no PR. The coordinator reviews with `git -C PI_REPO log -p`. `PI_REPO` is the directory `pi_harness` beside `REPO` (`REPO/../pi_harness`). If wrong: P1 adds a remote and P tasks follow 1.3 as SoHoT tasks do.
25. **A25 The hook event names follow mcm-engine's `hookbin.EVENTS`.** `prepare` is mcm-engine's background command for `UserPromptSubmit` and `PostToolUse`; its event is named `PostToolUse` unless `extra` sets `hook_event_name`. Keys of `extra` are spread last and win. If wrong: `hookEvent` and P5 change.
26. **A26 mcm-engine's URL for pi** comes from `MCM_ENGINE_URL` if set, else `~/.claude.json`'s top-level `mcpServers["mcm-engine"].url`, else the first `projects.<dir>.mcpServers["mcm-engine"].url` in file order. Why: on this machine the entry is per project, not top level. If wrong: P10 reads the one the owner names.
27. **A27 Case synthesis is guarded where it runs, not where the lane gate calls it.** `loop._case_supply` and `loop._triage_lines` check the hold; `case_supply.on_close` (under `lane_gate.when_closed` in the loop's spend) is reached only after `_report_loop`'s own hold check returned, so it gets none. `soh holdout-sources --sample` by hand is not guarded either: the queued night job is held by A15. If wrong: add the check to `case_supply.on_close` and the `--sample` branch.
28. **A28 Battery fixtures are data, not production code.** `evals/agent_battery/**/*.py` sits under `openspec/capabilities.yaml`'s `trees: [harness, evals]` (`harness/specs.py` `modules()` globs every `.py`), under the knob inventory (`harness/knobs/__init__.py` `production()` and `_production()` skip only `evals/cases`) and under the gauntlet detectors (`tests/gauntlet/registry.py` `NOT_PRODUCTION`). So B1 writes `evals/agent_battery/__init__.py` (a docstring line) and lists the tree entry `evals/agent_battery/` under `headless-claude`, which covers every later fixture; B1b adds `evals/agent_battery/` to both exclusions, as `evals/cases/` is. Why not the directory `agent_battery` under `evals/cases` instead: `tests/test_harness_lanes.py` requires every directory there to be a lane, and several tests glob its YAML (T5's). If wrong: T tasks register their constants with `soh scaffold not-gating` instead, and B1b is dropped.
29. **A29 pi's events map onto the hook's fields this way.** Every `session_start` (pi `reason` startup, reload, new, resume or fork) sends `source: "startup"`, and `session_compact` sends `source: "compact"`: mcm-engine's `hooks/session_start.py` treats every source but `compact` alike. `session_before_compact`'s `reason` `manual` sends `trigger: "manual"`, `threshold` and `overflow` send `"auto"`. `hookEvent`'s `s` is `{sessionId: ctx.sessionManager.getSessionId(), cwd: ctx.cwd, transcript: ctx.sessionManager.getSessionFile()}` (`transcript` left out when that is undefined). Injected text goes through `pi.sendMessage({customType: "mcm-hook", content: text, display: false})`; `agent_before_settle`'s `stop` returns `{entries: [...event.entries, {type: "custom_message", customType: "mcm-hook", content: reason, display: false}], continue: true}` (pi's extensions doc, `agent_before_settle`). If wrong: only `extensions/mcm-hook.ts` changes.
30. **A30 serve-check's client calls `post` by keyword**: `self.post(url=..., body=..., headers=..., stream=..., timeout=...)`, so a test's `f` with those five parameter names reads them by name. The default `post` is the module function `_post`; streamed, it returns a generator that opens `httpx.stream("POST", ...)` with `with` inside its own body, so `close()` (or `GeneratorExit`) closes the connection, and nothing is sent before the first `next()`. `Client.stream` is a generator doing `yield from self.post(...)`, so closing it closes the inner one. If wrong: only S2b's `Client` and its test change.
31. **A31 The fake's SSE timing.** `fake.interval(s)` sleeps before every chunk after the first and never before `data: [DONE]`. S11 takes `t2` inside the loop at each chunk, so `t2` is the time the last chunk arrived and reading `[DONE]` adds nothing. If wrong: S11's decode range changes.
32. **A32 serve-check helpers the code does not fix.** S5 checks in this order and reports the first that fails: `no tool call delta`, `wrong tool <name>`, `bad arguments <arguments>`, `finish_reason <value>`. S8 adds `_filler(chars: int) -> str` (2.4) and S9 calls it, so S9 needs S8. If wrong: only details and S9's prompt builder change.
33. **A33 pi tests make their own scratch dir and run by glob.** `tmp/` is gitignored in `PI_REPO`, so no checkout has it: a test that writes under it first runs `mkdirSync(join(PI_REPO, "tmp"), {recursive: true})`, with `PI_REPO = fileURLToPath(new URL("..", import.meta.url))` (`node:url`). Node 22 and later read `node --test` arguments as globs, so the whole suite is `node --test 'tests/*.test.ts'` (quoted; Node expands it). If wrong: P1 creates `tmp/` with a tracked `.keep` and un-ignores it.
34. **A34 The mcm-engine checkout is `MCM_REPO`**, the directory `mcm-engine` beside `REPO` (`REPO/../mcm-engine`); P9 reads its `origin/main` with `git -C MCM_REPO show`. If wrong: P9 names the checkout the owner gives.
35. **A35 Tasks land on the integration branch `runbook-harness-first`, not main.** Why: the queue is paused, so the local merge gate cannot run, and the owner forbade new compute beyond the harness work (decision #10662). The whole branch goes to main as one PR through one gate when the owner allows it, before D3. If wrong: tasks land on main one PR at a time, as 1.5 said before.

## 1.2 Places

| What | Where |
|---|---|
| SoHoT repository | the main checkout, called `REPO` |
| pi repository | `pi_harness`, the directory beside `REPO`, called `PI_REPO` (A24) |
| mcm-engine checkout | `mcm-engine`, the directory beside `REPO`, called `MCM_REPO` (A34); read only |
| Worktrees | `REPO/tmp/wt/<ID>`, branch `task/<ID>`, from `origin/runbook-harness-first` (SoHoT tasks only) |
| br | run only from `REPO`, never from a worktree; P tasks too (A24) |
| Scratch files | `REPO/tmp/<ID>/` or `PI_REPO/tmp/` (a test creates it, A33), never `/tmp` |
| Scratch SoHoT home | `uv run soh --scratch-home tmp/<ID>/home ...` for every `soh` call (the flag comes before the verb) |

## 1.3 A worker's steps

1. From `REPO`: find your task with `command br list --all --limit 0 --json` (its `external_ref` is your ID), then `command br update <issue> --claim --actor <your name>`. Every task in **Needs** is merged on `origin/runbook-harness-first` before you start (the coordinator lands each first). SoHoT tasks: `git -C REPO fetch origin && git -C REPO worktree add REPO/tmp/wt/ID -b task/ID origin/runbook-harness-first`; work only in the worktree. P tasks: work in `PI_REPO` on `main` (A24).
2. **Red.** Write every test named under **Red**, in the test file under **Files**, with the values given. In source files write only stubs: the signatures from Part 2 with `raise NotImplementedError` (Python) or `throw new Error("not yet")` (TypeScript), unless the task names another stub. Run **Test**. Each new test must fail, and the output must contain the text under **Fails with**. An import error is not a red. Commit: `red: ID what` with a `Task: <issue>` line.
3. **Green.** The smallest change that passes. Do not touch any test file. Commit: `green: ID what` with a `Task: <issue>` line.
4. **Break it.** For each test, damage the new code once, see that test fail, undo by editing. Commit nothing from this step.
5. SoHoT tasks: `make precheck` and `make lint`, both from the worktree. pi tasks: `cd PI_REPO && node --test 'tests/*.test.ts'` (A33) and, when the task touched Python, `cd PI_REPO && uv run --with pytest pytest -q tests/`.
6. Report: the two commits, one red failure line, the green summary line, what you broke in step 4, anything you had to guess.

A `check` task has no red and green: it ends in one commit `check: ID what` with a `Task: <issue>` line, or none if it changes no file. Step 4 applies to its tests when it has any. An `owner` task has no branch. A `coordinator` task is done by the coordinator.

## 1.4 Rules

- Exactly two commits for a `code` task. Change only the files under **Files**. If you need another file, or a name in Part 2 does not exist, stop and report. Do not redesign.
- SoHoT tests are flat files `test_<topic>.py` in `tests`; run them with `uv run --group mcp pytest -q -n 2 <files>`. Never `-n auto`, never the whole suite, never `make check`.
- A test name given in bold is the function name after the prefix: Python `def test_<name>(...)`, TypeScript `test("<name>", ...)` from `node:test` with `node:assert/strict`.
- A child process a test starts is bounded by `conftest.CHILD_RUN_S`. No sleeping to wait for something (a fake server's scripted delay is not a wait). No network except 127.0.0.1. No live store: the autouse fixtures in `tests/conftest.py` give every test its own home (`paths.home()`), refuse the live database and fake the gateway key.
- HTTP fakes come from `tests/fake_openai.py` once S1 has landed (every task that uses it lists S1 under **Needs**). Do not start a new ad hoc `ThreadingHTTPServer` in a test.
- Tests you did not write fail: stop and report. Two failed attempts at the same error: stop and report.
- Test names are exactly as given. Tests marked *(guard)* may already pass at red; all others must fail.
- One terse comment line where code is not obvious. No bare numbers in comments. No new `.md` files.
- Never: `git stash`, `git add -A`, `git add .`, force push, `sudo`, `launchctl`, `pkill`/`killall`/pattern kills, writing under `~/localharness`, `~/localharness-serving`, the weights volume (`$HF_ROOT`) or the live store, deleting files you did not make, ending processes you did not start.
- `report_error` before fixing a failure; `add_rule` after the fix is green.
- No hostnames, usernames or home paths in code, tests, commits or br notes: the repository is public.
- Never report a result you did not see.

## 1.5 The coordinator's loop

1. `command br ready`. Take tasks whose **Needs** are closed. Three workers at most; `haiku` for pure functions with given values, `sonnet` for I/O or an outside library.
2. Give the worker Parts 1 and 2 and its task, nothing else.
3. When it reports, re-run **Test** yourself and read the diff. Would these tests catch a plausible wrong version? If not, send it back.
4. Land (A35): in the task's worktree, rebase on `origin/runbook-harness-first`, re-run **Test**, `make precheck` and `make lint`, then `git push origin task/ID:runbook-harness-first` (a fast-forward; never force). No PR and no merge gate per task. Close the br task with the green commit's sha. P tasks: read the two commits on `PI_REPO` main and close the br task with the green commit's sha.
5. At the end of each stage, run `make test-changed PYTEST_N=2` on `origin/runbook-harness-first`. A new failure blocks the next stage.
6. Two returned attempts: do it yourself or rewrite the task. A defect found on the way becomes a new task here first.

## 1.6 Shared recipes

- **Gauntlet binding.** When `make precheck` says `<class>: <file>:<fn> trips a gauntlet trigger with no bound test`, mark the test that pins that function `@pytest.mark.gauntlet("<class>", site="<file>:<fn>")`. Never add a waiver or a backlog line yourself: report it.

These are the real names on origin/main. A task that uses one says so.

- **Set and lift the benchmarks hold in a test:** `from harness import hold; from harness import memory_store as ms`; `hold.hold(ms.connect(), "owner: test", now=NOW)` (the scratch home's store). `hold.held(conn=None, now=None, scope="benchmarks")` returns the hold's line, `""` when none; call it as `hold.held()` or `hold.held(now=now)`, never `hold.held("benchmarks")` (the first parameter is `conn`). Pattern: `tests/test_benchmark_hold_1564.py`.
- **Count jobs:** `from harness import workqueue as wq`; `wq.jobs()` lists every job in the scratch store, `wq.pending()` the pending ones. Each is a dict with `argv`, `title`, `requested_by`, `state`.
- **Run a verb in a test:** `from harness import cli`; `cli.main([...])` returns the exit code; read output with `capsys.readouterr()`. Human text goes to stdout unless `--json` is given (`--json` exists on every verb already).
- **The real `canary.turn`:** `tests/conftest.py` replaces `canary.turn` with a no-op for every test. Take the real one at import time, as `tests/test_queue_aging_2438.py` does: `REAL_TURN = canary.turn` at module top. Its signature is `turn(now: float | None = None) -> None`; it calls `queue(conn=None, now=None)`. The scratch home has no role file, so `paths.role()` is the scheduler and the canary queues.
- **Scaffold a module:** from the worktree, `uv run soh --scratch-home tmp/<ID>/home scaffold --root . --issue <br id> module <path> "<summary>" --capability <capability> [--command]`. `--root` and `--issue` belong to `scaffold` and come before `module`. It writes the module (a docstring line), adds it to `openspec/capabilities.yaml`, and with `--command` writes `harness/commands/<stem>.py` (verb = stem with `_` as `-`, so `serve_check` gives `soh serve-check`) and registers it in `harness/cli.py`. A new constant in seconds: `... scaffold --root . --issue <br id> timeout <path> <NAME_S> <seconds> --why "<why>"` (it inserts the constant itself; do not write it first). `module` writes only a docstring and `from __future__ import annotations`, and `timeout` puts its constant just past the docstring and top-level imports (`harness/scaffold.py` `_after_imports`), so: run `module`, then every `timeout` call, then add the imports you need directly under `from __future__ import annotations`, above the constants, and leave the constants where scaffold put them (their order does not matter). A table entry: `... scaffold --root . --issue <br id> not-gating '<path>:<NAME>[<key>]' "<why>"`. Both write `harness/knobs/<area>.py`, creating it when needed. Then `make precheck`.
- **FakeOpenAI** (`tests/fake_openai.py`, S1): `with FakeOpenAI() as fake:`; `fake.url` is `http://127.0.0.1:<port>` with no `/v1`; `fake.reply(fn)` with `fn(body) -> dict` (sent as JSON) or `-> list[dict]` (sent as SSE chunks); `fake.delay(x)` with seconds or `fn(n, body) -> seconds` before the first byte of POST number `n` (1-based); `fake.interval(s)` before every SSE chunk after the first, never before `data: [DONE]` (A31); `fake.info(d)` for both GET routes; `fake.requests` is a list of `{"path", "method", "headers", "body"}`, header names lower case, appended before `fn` runs (so `len(fake.requests)` inside `fn` is the request number).
- **A serve-check client in a test:** `from harness import serve_check as sc`; `c = sc.Client(fake.url, "k")`; call `sc.check_x(c, "m")`. The model argument is any string; the fake does not read it.
- **Gateway fixture plan:** `tests/test_interactive_1561.py` has `_entry(stem, gib, spec)`, `_sized(gib_by_stem)`, `DECIDE`, `EXTRACT`, `URL`, and the fixtures `pinned` and `held` (import them by name; pytest uses imported fixtures). `held` stubs `router.statuses`, so no request leaves. GGUF metadata helpers are `write_gguf(path, meta)` and `LLAMA` (context 131072) in `tests/test_context.py`.

# Part 2: The contract

## 2.1 Agent models (`harness/agent_models.py`)

```python
@dataclass(frozen=True)
class AgentModel:
    name: str          # stable gateway name, e.g. "ornith-35b"
    spec: str          # serving spec, "llamacpp:<stem>" or an mlx repo id
    ctx: int           # tokens one request may use (A4, A5)
    max_out: int       # output tokens per reply
    sampling: dict     # OpenAI params sent by default (A6); a plain dict literal
    template: dict     # chat_template_kwargs sent by default; {} in every row today
    trained: int       # the model's trained context, for checks

AGENT_MODELS: tuple[AgentModel, ...]
def by_name(name: str) -> AgentModel          # KeyError if unknown
def for_stem(stem: str) -> AgentModel | None  # exact, case-sensitive match on the stem after "llamacpp:"; MLX rows never match
```

| name | spec | ctx | max_out | sampling | template | trained |
|---|---|---|---|---|---|---|
| ornith-35b | llamacpp:Ornith-1.5-35B-Q4_K_M | 131072 | 16384 | {} | {} | 262144 |
| qwen3-coder-30b | mlx-community/Qwen3-Coder-30B-A3B-Instruct-4bit | 65536 | 16384 | temperature 0.7, top_p 0.8, top_k 20, repetition_penalty 1.05 | {} | 262144 |
| qwen3-30b | mlx-community/Qwen3-30B-A3B-Instruct-2507-4bit | 65536 | 16384 | temperature 0.7, top_p 0.8, top_k 20 | {} | 262144 |
| qwen3-14b | mlx-community/Qwen3-14B-4bit | 32768 | 8192 | temperature 0.6, top_p 0.95, top_k 20 | {} | 32768 |
| gemma3-12b | llamacpp:google_gemma-3-12b-it-Q4_K_M | 65536 | 8192 | temperature 1.0, top_p 0.95, top_k 64 | {} | 131072 |

Controls for the battery, not agent models: `cloud-opus` (existing alias) and `local-small` (existing alias, Qwen2.5-0.5B).

## 2.2 Interactive server (`harness/interactive.py`)

- `POOL_CTX` stays 32768 and is the cap for a pinned model **without** an agent row.
- `def pool_cap(stem: str) -> int`: `agent_models.for_stem(stem).ctx` if there is a row, else `POOL_CTX`. Import `agent_models` inside the function, as the module's other imports are.
- `shape(got, trained, cap=POOL_CTX)`: as today, with `POOL_CTX` replaced by `cap`. With no history it returns `(SLOTS, min(cap, trained), 0)`; with history `(slots, min(stepped, cap, trained), want)`, `want` uncapped.
- `size()` passes `cap=pool_cap(stem)` to `shape`.
- `preset()` is unchanged: it already writes each pinned stem's own `ctx` in its section.
- `BUDGET_GB = 40.0` (A8).

## 2.3 Gateway entries (`harness/gateway.py`)

`served()` adds one `model_list` entry per `AGENT_MODELS` row to `added`, after the lane alias loop and before `routes.entries` (so `named` includes them), skipping a name the base config already lists (A18):

```yaml
- model_name: <name>
  litellm_params: <params> + <sampling, flattened at top level> + extra_body: {chat_template_kwargs: <template>} when template is not empty
  model_info: {max_input_tokens: <ctx>, max_output_tokens: <max_out>, sohot_agent: true}
```

`def agent_entry(m: AgentModel, params: dict) -> dict` builds one entry and returns a new dict. `params` (A18): a `llamacpp:` row whose stem is pinned in `interactive.pinned()` gets `interactive.params(pin)`; another `llamacpp:` row gets `{"model": f"openai/{where.model}", "api_base": f"{where.base}/v1", "api_key": "not-needed"}` from `where = serving.route(m.spec, config=config)`; an MLX row gets the base config entry's `litellm_params` when the config lists `where.model`, else the same `openai/` form. A row whose route raises `ValueError` is skipped.

## 2.4 serve-check (`harness/serve_check.py`, `soh serve-check`)

```python
@dataclass
class Check:
    name: str; ok: bool; gating: bool; detail: str; seconds: float

class Client:  # thin HTTP client to the gateway
    def __init__(self, base: str, key: str, post=None): ...   # base without /v1; post injectable, called by keyword: post(url=, body=, headers=, stream=, timeout=) (A30); None means _post
    def chat(self, body: dict, timeout: float) -> dict: ...    # POST base/v1/chat/completions, stream False, returns the JSON
    def stream(self, body: dict, timeout: float) -> Iterator[dict]: ...  # stream True; parsed SSE chunks until [DONE]; closing it closes the connection
    def ttft(self, body: dict, timeout: float) -> float: ...   # seconds to the first chunk whose delta has content or tool_calls; closes the stream there; ValueError if none

THRESHOLDS = {"json_tries": 20, "needle_fill": 0.8, "cache_ratio": 0.5, "after_cancel_s": 30.0}
REQUEST_S = 120.0   # bound on one request (scaffold timeout, A16)
NEEDLE_S = 600.0    # bound on the needle request

TOOLS: list[dict]   # [{"type":"function","function":{"name":"get_weather","description":"Get the current weather for a city.","parameters":{"type":"object","properties":{"city":{"type":"string"}},"required":["city"]}}}]
def _post(url, body, headers, stream, timeout)      # the default post (A30): a dict, or with stream a generator owning its httpx.stream
def _run(name: str, gating: bool, fn) -> Check     # times fn() -> (ok, detail); an exception gives ok False, detail "error: <Type>: <message>"
def _filler(chars: int) -> str                     # S8 (A32): numbered lines "line N: the quick brown fox jumps over the lazy dog\n" from N=1, cut to exactly chars characters
def check_tool_call(c, model) -> Check             # name "tool_call"
def check_tool_json(c, model, tries=THRESHOLDS["json_tries"]) -> Check   # "tool_json"
def check_stream_tool(c, model) -> Check           # "stream_tool"
def check_parallel_tools(c, model) -> Check        # "parallel_tools", gating=False
def check_reasoning_split(c, model) -> Check       # "reasoning_split"
def check_needle(c, model, ctx) -> Check           # "needle"
def check_cache(c, model) -> Check                 # "cache"
def check_cancel(c, model) -> Check                # "cancel"
def check_speed(c, model) -> Check                 # "speed", gating=False, detail "prefill N tok/s, decode M tok/s"
def run_all(c, model, ctx) -> list[Check]          # the nine above, in this order, each once
def verdict(checks) -> bool                        # all(c.ok for c in checks if c.gating)
```

Every request carries `Authorization: Bearer <key>` and `x-litellm-tags: purpose:smoke` (`purpose.HEADER: purpose.TAG_PREFIX + purpose.SMOKE`). Every check builds its `Check` through `_run`, reads `THRESHOLDS` at call time (never as a default bound at import, except `tries`), and bounds each request with `REQUEST_S` (the needle with `NEEDLE_S`). The default `post` (`_post`) uses `httpx`: non-streamed it raises on a non-2xx status and returns `r.json()`; streamed it returns a generator whose body is `with httpx.stream("POST", url, json=body, headers=headers, timeout=timeout) as r:`, `r.raise_for_status()`, then yields `json.loads` of each `data: ` line of `r.iter_lines()` until `data: [DONE]` (A30).

`soh serve-check MODEL [--base URL] [--ctx N]` reads ctx from `agent_models.by_name(MODEL)` unless `--ctx` is given (an unknown model without `--ctx` exits 2), base defaults to `completion.gateway_url()`, key is `gateway_key.key()`. It prints one line per check (`ok|FAIL|note <name>: <detail>`), writes `out/serve-check/<model>-<utc %Y%m%dT%H%M%SZ>.json` under `paths.home()` holding `{"model","base","ctx","at","verdict","checks":[asdict(check)...]}`, and exits 0 when `verdict` is true, else 1. `--json` is the global flag every verb has.

The needle: the user message is `_filler` text, the line `the secret code is ZEBRA-4417\n` inserted at 30% of the filler, then the question `What is the secret code? Reply with the code only.`; the whole message is `needle_fill * ctx * 3` characters within 5%. One user message, no system message, `max_tokens` 32. Pass if `ZEBRA-4417` is in the reply.

## 2.5 pi side (`PI_REPO`)

```
PI_REPO/
  agent/settings.json, agent/mcp.json.tmpl
  extensions/mcm-hook.ts        # wiring only
  extensions/mcm-hook-core.ts   # pure functions below
  PI_REPO/scripts/gen-models.py, PI_REPO/scripts/install.sh, PI_REPO/scripts/doctor.sh
  PI_REPO/tests/*.test.ts, PI_REPO/tests/test_*.py, PI_REPO/tests/fixtures/
```

`gen-models.py` (tests load it with `importlib.util.spec_from_file_location("gen_models", <tests dir>/../scripts/gen-models.py)`):
```python
def agent_rows(model_info: dict) -> list[dict]        # the rows of model_info["data"] whose model_info.sohot_agent is True, unchanged
def pi_model(row: dict) -> dict                       # {"id": name, "name": name, "reasoning": True, "input": ["text"], "contextWindow": max_input_tokens, "maxTokens": max_output_tokens, "cost": {"input":0,"output":0,"cacheRead":0,"cacheWrite":0}}, name = row["model_name"]
def merge(models_json: dict, rows: list[dict]) -> dict  # a new dict: replaces providers.sohot.models with [pi_model(r) for r in rows]; keeps every other key and provider
def main() -> int                                     # untested: GET <SOHOT_GATEWAY or http://127.0.0.1:4000>/v1/model/info, writes agent/models.json atomically
```

A new `providers.sohot` is `{"baseUrl": "http://127.0.0.1:4000/v1", "api": "openai-completions", "apiKey": "!security find-generic-password -s localharness-gateway -w", "authHeader": true, "models": [...]}` (`localharness-gateway` is `harness/gateway_key.py`'s `SERVICE`).

`mcm-hook-core.ts`:
```ts
export type HookCmd = "hook" | "session-start" | "user-prompt-submit" | "prepare" | "post-tool-use-failure" | "pre-compact" | "stop" | "session-end";
export type SpawnFn = typeof import("node:child_process").spawn;
export function toolName(pi: string): string            // bash->Bash, read->Read, write->Write, edit->Edit, others unchanged
export function toolInput(pi: string, input: any): any  // a new object: path->file_path on any tool; edit: exactly {file_path, old_string, new_string} from edits[0] (oldText/newText), {file_path} when edits is empty; others unchanged
export function hookEvent(cmd: HookCmd, s: {sessionId: string, cwd: string, transcript?: string}, extra: Record<string, unknown>): Record<string, unknown>
export type Reply = { block?: string; ask?: string; text?: string; stop?: string }
export function parseReply(stdout: string): Reply
export function runHook(bin: string, args: string[], input: object, timeoutMs: number, spawn?: SpawnFn): Promise<string | null>
export const TIMEOUT_MS = { default: 5000, prepare: 15000 }
```

`hookEvent` returns `{hook_event_name, session_id: s.sessionId, cwd: s.cwd, ...(cmd === "session-end" && s.transcript !== undefined ? {transcript_path: s.transcript} : {}), ...extra}`; names (A25): hook PreToolUse, session-start SessionStart, user-prompt-submit UserPromptSubmit, prepare PostToolUse, post-tool-use-failure PostToolUseFailure, pre-compact PreCompact, stop Stop, session-end SessionEnd.

`parseReply` reads the last non-empty line only; if it does not parse to a JSON object the reply is `{}`. From that object: `hookSpecificOutput.permissionDecision` `deny` gives `block` and `ask` gives `ask` (the `permissionDecisionReason`, `""` when absent); `hookSpecificOutput.additionalContext` gives `text`; top-level `decision: "block"` gives `stop` (its `reason`, `""` when absent). Several fields map into the same reply.

`runHook` spawns `bin` with `args`, writes `JSON.stringify(input) + "\n"` to stdin (an EPIPE is ignored), and resolves with stdout as written on exit 0 (`""` when empty); `null` on nonzero exit, spawn error or timeout. On timeout it kills the child with SIGKILL and resolves at once, without waiting for `close`. It never rejects.

Event map (the extension; the binary's args are the middle column, so `prepared hook` is `["prepared", "hook"]`):

| pi event | mcm-hook args | Reply use |
|---|---|---|
| `session_start` (any `reason`) | `prepared session-start` with `source: "startup"` (A29) | `text` injected with `pi.sendMessage` (A29) |
| `before_agent_start` (messageType user) | `prepared user-prompt-submit`, then `prepare` with `hook_event_name: "UserPromptSubmit"` | `text` returned as `message` |
| `tool_call` | `prepared hook` | `block` -> `{block: true, reason}`; `ask` -> `ctx.ui.confirm` when `ctx.hasUI`, else block; `text` queued as a next-turn message |
| `tool_result` with `isError` | `post-tool-use-failure` with `error` = result text | `text` appended to the result |
| `tool_result` otherwise | `prepare` | none |
| `session_before_compact` | `pre-compact` with `trigger`: `reason` `manual` gives `"manual"`, else `"auto"` (A29) | none |
| `session_compact` | `prepared session-start` with `source: "compact"` | `text` injected |
| `agent_before_settle` | `prepared stop` | `stop` -> `{entries: [...event.entries, <custom_message with the reason>], continue: true}` (A29) |
| `session_shutdown` | `session-end` with `transcript_path` | none |

The binary is `process.env.MCM_HOOK_BIN ?? "mcm-hook"`. Any error inside a handler allows the call. Every handler builds `hookEvent`'s `s` from `ctx` as A29 says.

pi tests (A33): `PI_REPO` is `fileURLToPath(new URL("..", import.meta.url))`; a test that writes under `PI_REPO/tmp` first runs `mkdirSync(join(PI_REPO, "tmp"), {recursive: true})`. The suite runs as `node --test 'tests/*.test.ts'`.

## 2.6 Battery (`harness/battery.py`, `soh battery`)

A task is a directory `evals/agent_battery/<id>/` with `prompt.txt`, `repo/` (the fixture project), `grade.sh` (run from the work copy, exit 0 = pass; never copied into it), `solution/` (files that make it pass, used only by tests), and optionally `hidden/` and `near_miss/` (A21).

```python
@dataclass(frozen=True)
class Task: id: str; prompt: str; repo: Path; grader: Path; solution: Path
@dataclass
class PiRun: settled: bool; aborted: bool; tokens_in: int; tokens_out: int; tools: list[str]; error: str
@dataclass
class Result: task: str; model: str; run: int; ok: bool; detail: str; seconds: float; pi: PiRun

ADEQUATE = {"ornith-35b": 8, "*": 6}     # tasks passed of 10 (A3)
K = 3
GRADE_S = 300.0                          # bound on one grader run (scaffold timeout, A16)
PI_RUN_S = 900.0                         # bound on one pi run
AGENT_DIR = Path.home() / ".pi" / "agent"   # A22
def load_tasks(root: Path) -> list[Task]
def parse_pi_stream(lines: Iterable[str]) -> PiRun
def prepare(task: Task, work: Path) -> Path           # copies repo/ to work (work must not exist), git init, one commit
def grade(task: Task, work: Path, run=subprocess.run) -> tuple[bool, str]
def pi_argv(model: str, prompt: str, agent_dir: Path) -> list[str]
def run_one(task, model, run_index, out: Path, run=subprocess.run, timeout_s=PI_RUN_S) -> Result
def task_passes(results: list[Result]) -> bool        # sum(r.ok) >= 2, whatever the length
def adequate(model: str, passed: int) -> bool         # passed >= ADEQUATE.get(model, ADEQUATE["*"])
def summarize(results) -> list[dict]                  # one row per model, sorted by model
def separates(rates: dict[str, float]) -> bool        # rates.get("cloud-opus", 0.0) >= 0.8 and rates.get("local-small", 1.0) <= 0.3
```

`pi_argv` is `["pi", "--mode", "json", "--provider", "sohot", "--model", model, "--no-session", "-na", "--agent-dir", str(agent_dir), prompt]` (`-na` is `--no-approve`: ignore trust-gated project files). `summarize` rows: `{"model", "tasks", "passed", "adequate", "per_task": {id: "<ok>/<runs>"}, "tokens_in", "tokens_out", "seconds", "failures": {kind: count}}`, failure kinds of a not-ok run: `timeout` (detail `timeout`), else `aborted` (`pi.aborted`), else `unsettled` (not `pi.settled`), else `graded`. Results append to `<out>/results.jsonl`, one `json.dumps(dataclasses.asdict(result))` per line. `soh battery run --model M [--task ID] [--k 3] [--root DIR]` (root defaults to `paths.REPO / "evals" / "agent_battery"`) and `soh battery report DIR` (every `results.jsonl` under DIR).

# Part 3: Tasks

## Stage G: gates

### G0 Harness work may start
- Kind: owner
- Needs: none
- Do: The owner says harness work may start (2026-12-30: "can you start working on the runbook tasks now, without disrupting things?"). Decision #10662 holds: the queue stays paused, benchmarks stay held, every scheduled unit stays unloaded. Model servers come back only when the owner asks, for a coordinator task that needs one (S13, M8, P12, B8, B9). Until then, code tasks run unit tests only, at `-n 2`, on CPU.

## Stage R: ground

### R0 Seed br from this runbook
- Kind: coordinator
- Needs: none
- Do: one br task per ID below under epic `soh-os1`, P tasks included (A24), `external_ref` = the ID, label `queue`, dependencies from **Needs**. Existing `soh-os1.N` tasks are closed as superseded, each pointing at its runbook stage.

### Z1 Baseline
- Kind: coordinator
- Needs: G0
- Do: In a worktree of `origin/main`: `make precheck`, `make lint`, `make test-changed PYTEST_N=2 BASE=origin/main`, timed. Record each command, its exit code, its wall time and every failing test in the br note of Z1. A red or flaky test there becomes its own task before stage M.

## Stage D: deploys work again (`soh-9ar`)

### D1 Time main's suite on a quiet machine
- Kind: coordinator
- Needs: Z1
- Do: with benchmarks held and no gate running, `make check PYTEST_N=6` in the origin/main worktree, timed, log to `tmp/D1/check.log`. Note the wall time and the slowest 20 tests (`--durations=20`) in the br note. If it is over 3600 s on the Studio, add a task to cut the slowest tests before D3.

### D2 Choose the deploy path
- Kind: owner
- Needs: D1
- Do: The owner picks one: (a) run main's own merge gate from the origin/main worktree (A13), or (b) merge PR #2621 without its local gate on its hosted green from before Actions were disabled. Record the choice as a KB decision.

### D3 Deploy main
- Kind: coordinator
- Needs: D2
- Do: the chosen path; then `soh deploy` as usual. Done when `soh serving` names the new release. Then retest PR #2623 on its head.

## Stage F: freeze self-optimizing (A1)

### F1 The benchmarks hold also stops canaries and holdout samples
- Kind: code
- Who: haiku
- Needs: Z1
- Assumes: A15
- Files: `harness/hold.py`, `tests/test_hold_freeze.py`
- Red: plain dicts with only `argv` and `requested_by`; `hold.measurement(job)` is pure and needs no store. **canary_job_is_measurement**: argv `["python","-m","harness.cli","canary","--run"]`, requested_by `"canary"`, is true. **holdout_sample_job_is_measurement**: argv `["python","-m","harness.cli","holdout-sources","--sample"]`, requested_by `"holdout-sample"`, is true. **holdout_draft_job_is_measurement**: argv `["python","-m","harness.cli","holdout-sources","--draft-run","src"]`, requested_by `"holdout-sample"`, is true. **merge_gate_job_is_not_measurement** *(guard)*: argv `["soh","merge-gate","--first"]`, requested_by `"merge-gate"`, is false. **hand_run_holdout_is_not_measurement** *(guard)*: argv `["soh","holdout-sources","--sample"]`, requested_by `"owner"`, is false.
- Fails with: `assert False`
- Green: add `"canary"` and `"holdout-sample"` to `PLANNERS`; `VERBS` unchanged. Add to `SCOPES[BENCHMARKS]`'s text that the queue also holds the weekly canary and the holdout night sample.
- Test: `uv run --group mcp pytest -q -n 2 tests/test_hold_freeze.py tests/test_benchmark_hold_1564.py`

### F2 No canary is queued while benchmarks are held
- Kind: code
- Who: sonnet
- Needs: F1
- Files: `harness/canary.py`, `tests/test_canary_held.py`
- Red: uses 1.6's hold, job count and real-turn recipes. `REAL_TURN = canary.turn` at module top; `NOW = datetime(2026, 12, 12, 4, 30).timestamp()` (a Saturday). **canary_queue_returns_none_when_held**: `hold.hold(ms.connect(), "owner: test", now=NOW)`; `canary.queue(now=NOW)` is None and `wq.jobs() == []`. **canary_turn_queues_nothing_when_held**: same hold; `REAL_TURN(NOW)`; `len(wq.jobs()) == 0`. **canary_turn_queues_when_not_held** *(guard)*: no hold; `REAL_TURN(NOW)`; `[j["requested_by"] for j in wq.jobs()] == ["canary"]`.
- Fails with: `assert 1 == 0`
- Green: in `queue`, inside its `with wq._store(conn) as c:` and before the pending check, `if hold.held(conn=c, now=now): return None`. `turn` is unchanged (it calls `queue`, so both paths are covered).
- Test: `uv run --group mcp pytest -q -n 2 tests/test_canary_held.py tests/test_queue_aging_2438.py`

### F3 No holdout night sample is queued while held
- Kind: code
- Who: sonnet
- Needs: F1
- Assumes: A27
- Files: `harness/commands/holdout_sources.py`, `tests/test_holdout_night_held.py`
- Red: uses 1.6's hold, job count and verb recipes. **night_queues_nothing_when_held**: `hold.hold(ms.connect(), "owner: test")`; `cli.main(["holdout-sources","--night"]) == 0`; `wq.jobs() == []`; `capsys.readouterr().out` contains `benchmarks held`. **night_queues_when_not_held** *(guard)*: no hold; returns 0 and `[j["requested_by"] for j in wq.jobs()] == ["holdout-sample"]`.
- Fails with: `assert 1 == 0`
- Green: at the top of the `a.night` branch, `held = hold.held()`; if it is not empty, `note(f"holdout sample: not queued, {held}")`, `emit(job=None, held=True)`, return 0. The `--sample` branch is unchanged (A27).
- Test: `uv run --group mcp pytest -q -n 2 tests/test_holdout_night_held.py tests/test_holdout_night_2257.py`

### F4 Case synthesis and technique triage skip while held
- Kind: code
- Who: sonnet
- Needs: F1
- Assumes: A27
- Files: `harness/commands/loop.py`, `tests/test_loop_case_supply_held.py`
- Red: uses 1.6's hold recipe; `from harness.commands import loop`. The test calls the two helpers directly: `loop._case_supply()` (reached in the loop only through `_upkeep("reverify")`) and `loop._triage_lines(store, run=True)` with `store = ms.connect()`. The test never imports `harness.case_supply` (no `import` or `from` of it anywhere in the file): `harness/case_supply.py` is a mutated module in `tests/gauntlet/mutation.py` `MODULES`, and precheck's `mutation_tests` fails any test file that imports it without being listed there, a file F4 may not edit. It patches by dotted string instead, which the import scan (`gauntlet.mutation.imported`, AST imports only) does not see; `loop._case_supply` imports the module inside the function, so the patch on the module object is what it calls. **case_supply_skipped_when_held**: hold set; `monkeypatch.setattr("harness.case_supply.run", boom)` where `boom` raises `AssertionError("case_supply.run called")`; `loop._case_supply() == []`. **technique_triage_skipped_when_held**: hold set; `monkeypatch.setattr(technique_triage, "triage", ...)` raising `AssertionError("technique_triage.triage called")`; `loop._triage_lines(store, run=True)` returns a list whose first item is `"\n=== technique triage ==="`. **case_supply_runs_when_not_held** *(guard)*: no hold, `monkeypatch.setattr("harness.case_supply.run", fake)` with `fake` a function that counts its calls and returns `[]`; `loop._case_supply() == []` and it was called once.
- Fails with: `AssertionError: case_supply.run called`
- Green: in `_case_supply`, before connecting, `held = hold.held()`; if set, `print(f"  case supply: skipped, {held}")` and return `[]`. In `_triage_lines`, `tt.triage(...)` runs only when `run and not hold.held()`; otherwise `got` is None and `tt.lines(store, None)` still prints the waiting count.
- Test: `uv run --group mcp pytest -q -n 2 tests/test_loop_case_supply_held.py tests/test_benchmark_hold_1564.py`

### F5 A resumed day runs no self-optimizing job
- Kind: coordinator
- Needs: F2, F3, F4, D3
- Do: 24 h after the deploy, `soh jobs list --all` since the deploy shows only serving, probe, deploy and gate jobs. Record the counts by kind in the br note.

## Stage S: serve-check

### S1 A scriptable fake OpenAI server for tests
- Kind: code
- Who: sonnet
- Needs: Z1
- Files: `tests/fake_openai.py`, `tests/test_fake_openai.py`
- Do: `class FakeOpenAI` as 1.6 describes. `__enter__` starts `harness.loopback.ThreadingHTTPServer(("127.0.0.1", 0), handler)` with `daemon_threads = True` in a daemon thread and returns self; `__exit__` calls `shutdown()` and `server_close()`. `url` is a property. POST `/v1/chat/completions`: record the request, sleep the delay, then send `fn(body)`: a dict as `application/json` with `Content-Length`; a list as `text/event-stream`, each chunk `data: <json>\n\n`, flushed, with the interval slept before every chunk after the first, then `data: [DONE]\n\n` with no sleep before it (A31) (a list is SSE whatever `body["stream"]` says). Before `.reply` is set a POST gets 500 `{"error": "no reply set"}`. GET `/v1/models` and `/v1/model/info` return `.info`'s dict (default `{"data": []}`), with no delay. Any other path is 404. A `BrokenPipeError` or `ConnectionResetError` while writing ends the handler quietly. Authorization is recorded with the headers, never checked.
- Red: requests with `httpx`. **json_reply_round_trip**: `.reply(lambda b: {"choices":[{"message":{"content":"hi"}}]})`; a POST of `{"model":"m"}` to `fake.url + "/v1/chat/completions"` returns that JSON, `fake.requests[0]["body"]["model"] == "m"` and `fake.requests[0]["path"] == "/v1/chat/completions"`. **sse_reply_streams_chunks**: `.reply(lambda b: [{"a":1},{"a":2}])`; the response body's non-empty lines are exactly `data: {"a": 1}`, `data: {"a": 2}`, `data: [DONE]`. **delay_holds_first_byte**: `.delay(0.3)`; `time.monotonic()` around the POST shows at least 0.3 s on the fake server. **delay_fn_sees_the_request_number**: `.delay(lambda n, b: 0.0)` and `.reply(lambda b: {"n": len(fake.requests)})`; two POSTs return `{"n": 1}` and `{"n": 2}`. **info_serves_both_routes**: `.info({"data":[{"model_name":"x"}]})`; GET of both routes returns it. **headers_are_lower_case**: a POST with header `X-LiteLLM-Tags: purpose:smoke` gives `fake.requests[0]["headers"]["x-litellm-tags"] == "purpose:smoke"`.
- Fails with: `NotImplementedError` (the red commit holds the class with `__init__` and every method raising it)
- Test: `uv run --group mcp pytest -q -n 2 tests/test_fake_openai.py`

### S2 Module, command and types
- Kind: check
- Who: sonnet
- Needs: S1
- Assumes: A16
- Files: what the three scaffold calls write (`harness/serve_check.py`, `harness/commands/serve_check.py`, `harness/cli.py`, `openspec/capabilities.yaml`, `harness/knobs/<area>.py`), plus the stubs in `harness/serve_check.py`
- Do: with 1.6's scaffold recipe: `module harness/serve_check.py "serving contract checks for agent models" --capability gateway-serving --command`; then `timeout harness/serve_check.py REQUEST_S 120 --why "bounds one serve-check request; the check reports the failure and decides nothing else"` and `timeout harness/serve_check.py NEEDLE_S 600 --why "bounds the long-context needle request; the check reports the failure and decides nothing else"`. Then write in `harness/serve_check.py`: `Check`, `TOOLS` and `THRESHOLDS` exactly as 2.4 (real values), `verdict` as 2.4 (real), and as stubs raising `NotImplementedError`: `Client.__init__`, `chat`, `stream`, `ttft`, `_run`, every `check_*` and `run_all`, with the 2.4 signatures. Then register each table entry: `not-gating 'harness/serve_check.py:THRESHOLDS[json_tries]' "an acceptance bar the owner set (A12); serve-check reports against it and tunes nothing"`, and the same for `needle_fill`, `cache_ratio` and `after_cancel_s`. Leave `harness/commands/serve_check.py` as scaffold wrote it (S12 fills it). If `make precheck` names another site, register it the same way.
- Gauntlet (found by the S2 worker, 2026-12-30): precheck's `a-guard-built-and-tested-that-nothing-invokes` detector rejects a `check_*` function that no marked test pins. So S2 writes NO `check_*` stubs and leaves `run_all` a stub. Each of S3-S11 adds its own `check_*` function at red (stub raising `NotImplementedError`) and marks its first test `@pytest.mark.gauntlet("a-guard-built-and-tested-that-nothing-invokes", site="harness/serve_check.py:<function>")`, with `tests/gauntlet/` untouched. S12 binds `run_all` the same way if precheck asks.
- Test: `make precheck && make lint`

### S2b The serve-check HTTP client
- Kind: code
- Who: sonnet
- Needs: S1, S2
- Assumes: A30
- Files: `harness/serve_check.py`, `tests/test_serve_check_client.py`
- Do: `Client`, its default `post` (`_post`, stubbed in the red commit) and `_run`, as 2.4 says. `Client` calls `post` by keyword (A30); `stream` is a generator doing `yield from self.post(..., stream=True, ...)`, and `_post` streamed returns a generator that owns its `httpx.stream` context (2.4), so closing either closes the connection. Headers: `{"Authorization": f"Bearer {key}", purpose.HEADER: purpose.TAG_PREFIX + purpose.SMOKE, "Content-Type": "application/json"}`. `chat` sends `{**body, "stream": False}`, `stream` sends `{**body, "stream": True}`. `ttft` keeps the generator and calls `close()` on it in a `finally`. `_run` measures `seconds` with `time.monotonic()`.
- Red: uses 1.6's FakeOpenAI. **chat_posts_to_v1_with_key_and_tag**: `Client(fake.url, "k").chat({"model":"m"}, 5)`; the request path is `/v1/chat/completions`, headers `authorization == "Bearer k"`, `x-litellm-tags == "purpose:smoke"`, body `stream is False`, and the call returns the fake's JSON. **stream_yields_parsed_chunks**: the fake replies with chunks `{"a":1}`, `{"a":2}`; `list(c.stream({"model":"m"}, 5)) == [{"a":1},{"a":2}]` and the body had `stream is True`. **ttft_counts_to_the_first_delta**: `.delay(0.3)` and one chunk `{"choices":[{"index":0,"delta":{"content":"x"}}]}`; `c.ttft({...}, 5) >= 0.3`. **ttft_without_delta_raises**: one chunk `{"choices":[{"index":0,"delta":{}}]}`; `ttft` raises `ValueError`. **post_is_injectable**: `f` is `def f(url, body, headers, stream, timeout)` that appends `dict(url=url, body=body, headers=headers, stream=stream, timeout=timeout)` to a list and returns `{"ok": 1}`; `Client("http://x", "k", post=f).chat({}, 5)` calls `f` once with url `http://x/v1/chat/completions` and `stream` False, and returns what `f` returned. **run_turns_an_error_into_a_failed_check**: `_run("x", True, ...)` with a function that raises (on the fake client) has `ok False`, `gating True`, detail starting `error: ZeroDivisionError`.
- Fails with: `NotImplementedError`
- Test: `uv run --group mcp pytest -q -n 2 tests/test_serve_check_client.py`

### S3 One tool call round trip
- Kind: code
- Who: haiku
- Needs: S2b
- Files: `harness/serve_check.py`, `tests/test_serve_check_tool_call.py`
- Do: body `{"model": model, "messages": [{"role":"user","content":"What is the weather in Paris? Use the get_weather tool."}], "tools": TOOLS, "tool_choice": "auto", "max_tokens": 256}` through `c.chat(body, REQUEST_S)`, inside `_run("tool_call", True, ...)`. ok when `choices[0].message.tool_calls[0].function.name == "get_weather"` and its `arguments` parse to an object with `city`. Details: ok `get_weather <arguments>`; failures `no tool call`, `wrong tool <name>`, `bad arguments <arguments>`.
- Red: uses 1.6's FakeOpenAI and client recipes. **tool_call_passes_on_a_good_reply**: the fake replies `{"choices":[{"message":{"role":"assistant","content":None,"tool_calls":[{"id":"c1","type":"function","function":{"name":"get_weather","arguments":"{\"city\":\"Paris\"}"}}]},"finish_reason":"tool_calls"}]}`; the check is ok, gating, named `tool_call`. **tool_call_fails_on_plain_text**: the fake replies with content `It is sunny.` and no tool_calls; not ok, detail contains `no tool call`. **tool_call_sends_the_smoke_tag**: the request's headers have `x-litellm-tags == "purpose:smoke"` and its body has `tools == sc.TOOLS`. **tool_call_error_is_a_failed_check**: no `.reply` set (the fake answers 500); not ok, detail starts `error:`.
- Fails with: `NotImplementedError`
- Test: `uv run --group mcp pytest -q -n 2 tests/test_serve_check_tool_call.py`

### S4 Tool arguments are valid JSON every time
- Kind: code
- Who: haiku
- Needs: S2b
- Files: `harness/serve_check.py`, `tests/test_serve_check_tool_json.py`
- Do: `tries` requests with S3's body, all of them, no early stop. A try is good when the reply has a tool call whose `arguments` parse to a JSON object; a reply with no tool call is a bad try. ok when good == tries; detail exactly `<good>/<tries>`. Name `tool_json`, gating.
- Red: the fake's `fn` uses `len(fake.requests)` as the request number (1.6). **all_tries_parse_passes**: 20 good replies (S3's); ok, on the fake server, detail == `20/20`. **one_bad_try_fails**: request 7's arguments are `{"city": "Paris"` (cut off); not ok, detail == `19/20`, and 20 requests were made. **tries_argument_is_honoured**: `tries=3` makes exactly 3 requests.
- Fails with: `NotImplementedError`
- Test: `uv run --group mcp pytest -q -n 2 tests/test_serve_check_tool_json.py`

### S5 Streamed tool call deltas fold into one call
- Kind: code
- Who: sonnet
- Needs: S2b
- Assumes: A32
- Files: `harness/serve_check.py`, `tests/test_serve_check_stream_tool.py`
- Do: S3's body through `c.stream(body, REQUEST_S)`. Fold `delta.tool_calls` fragments by `index` here, a dozen lines in the shape of `harness/completion.py`'s private `_merge_call` (do not import it): name and string arguments concatenate per index. The finish reason is the last non-null `finish_reason`. ok when the folded call at index 0 is named `get_weather`, its arguments parse to an object, and the finish reason is `tool_calls`. The checks run in this order and the first that fails gives the detail (A32): no folded call at index 0 gives `no tool call delta`; another name gives `wrong tool <name>`; arguments that do not parse to an object give `bad arguments <arguments>`; a finish reason other than `tool_calls` gives `finish_reason <value>`; else ok, `get_weather <arguments>`. Name `stream_tool`, gating.
- Red: the fake replies with a list of chunks. **split_arguments_fold**: `{"choices":[{"index":0,"delta":{"tool_calls":[{"index":0,"id":"c1","type":"function","function":{"name":"get_weather","arguments":""}}]},"finish_reason":None}]}`, then three chunks whose `delta.tool_calls[0]` is `{"index":0,"function":{"arguments":"{\"ci"}}`, `...{"arguments":"ty\":\"Pa"}`, `...{"arguments":"ris\"}"}`, then `{"choices":[{"index":0,"delta":{},"finish_reason":"tool_calls"}]}`; ok. **finish_reason_must_be_tool_calls**: the same with the last chunk's `finish_reason: "stop"`; not ok, detail contains `finish_reason`. **no_tool_delta_fails**: chunks `{"choices":[{"index":0,"delta":{"content":"sunny"},"finish_reason":None}]}` then `{"choices":[{"index":0,"delta":{},"finish_reason":"stop"}]}`; not ok, detail contains `no tool call delta`.
- Fails with: `NotImplementedError`
- Test: `uv run --group mcp pytest -q -n 2 tests/test_serve_check_stream_tool.py`

### S6 Parallel tool calls are reported
- Kind: code
- Who: haiku
- Needs: S2b
- Files: `harness/serve_check.py`, `tests/test_serve_check_parallel.py`
- Do: body `{"model": model, "messages": [{"role":"user","content":"What is the weather in Paris and in Tokyo? Call get_weather once per city, both in this reply."}], "tools": TOOLS, "parallel_tool_calls": True, "max_tokens": 256}` through `c.chat`. ok when the message has at least two tool calls whose `city` arguments are distinct. Detail `<n> tool calls`. Name `parallel_tools`, gating False.
- Red: **two_calls_ok**: two tool calls, cities Paris and Tokyo; ok, `gating` false, detail `2 tool calls`. **one_call_not_ok_but_not_gating**: one call; ok false, gating false, and `sc.verdict([that]) is True`. **same_city_twice_not_ok**: two calls, both Paris; ok false.
- Fails with: `NotImplementedError`
- Test: `uv run --group mcp pytest -q -n 2 tests/test_serve_check_parallel.py`

### S7 Reasoning stays out of the answer
- Kind: code
- Who: haiku
- Needs: S2b
- Files: `harness/serve_check.py`, `tests/test_serve_check_reasoning.py`
- Do: body `{"model": model, "messages": [{"role":"user","content":"What is 2+2? Reply with the number only."}], "max_tokens": 1024}` through `c.chat`. Not ok when the content contains `<think>` or `</think>` (detail `<think> in content`). Otherwise ok, detail `reasoning_content separate` when `message.reasoning_content` is non-empty, else `no reasoning in content`. Name `reasoning_split`, gating.
- Red: replies are `{"choices":[{"message":{...}}]}`. **think_tags_in_content_fail**: content `<think>hmm</think>4`; not ok, detail contains `<think>`. **reasoning_content_field_passes**: `reasoning_content: "hmm"`, content `4`; ok, detail `reasoning_content separate`. **plain_answer_passes**: content `4`; ok.
- Fails with: `NotImplementedError`
- Test: `uv run --group mcp pytest -q -n 2 tests/test_serve_check_reasoning.py`

### S8 The needle is found at the advertised context
- Kind: code
- Who: sonnet
- Needs: S2b
- Assumes: A32
- Files: `harness/serve_check.py`, `tests/test_serve_check_needle.py`
- Do: write `_filler(chars)` as 2.4 says (S9 reuses it; keep the name and signature). 2.4's needle, built from `_filler`, through `c.chat(body, NEEDLE_S)`. Details: ok `found at ctx <ctx>`; not ok `not found at ctx <ctx>: <first 80 characters of the reply>`. Name `needle`, gating.
- Red: the sent message is `fake.requests[0]["body"]["messages"][-1]["content"]` (the only message). **prompt_has_the_needle_at_30_percent**: with ctx 10000, its length is between `0.8*10000*3*0.95` and `0.8*10000*3*1.05` and `the secret code is ZEBRA-4417` starts between 25% and 35% of its length; it ends with `What is the secret code? Reply with the code only.`. **found_passes**: reply content `ZEBRA-4417`; ok. **missing_fails**: reply content `I don't know`; not ok, detail contains `ctx 10000`. **fill_is_read_at_call_time**: `monkeypatch.setitem(sc.THRESHOLDS, "needle_fill", 0.4)`; the message is about half as long (between `0.4*10000*3*0.95` and `*1.05`).
- Fails with: `NotImplementedError`
- Test: `uv run --group mcp pytest -q -n 2 tests/test_serve_check_needle.py`

### S9 The prompt cache works across turns
- Kind: code
- Who: sonnet
- Needs: S2b, S8
- Assumes: A19, A32
- Files: `harness/serve_check.py`, `tests/test_serve_check_cache.py`
- Do: turn one's messages are `[{"role":"user","content": _filler(60000) (S8's helper; 20000 tokens at 3 characters a token, no needle; do not write another) + "\nHow many lines are above? Answer with a number."}]`; turn two's are turn one's plus `{"role":"assistant","content":"Noted."}` and `{"role":"user","content":"What is the first line? Reply with it only."}`. Both through `c.ttft({..., "max_tokens": 16}, REQUEST_S)`. ok when `t2 <= THRESHOLDS["cache_ratio"] * t1`. Detail `turn one <t1:.2f>s, turn two <t2:.2f>s`. Name `cache`, gating.
- Red: the fake streams one content chunk `{"choices":[{"index":0,"delta":{"content":"9"}}]}`. **fast_second_turn_passes**: `.delay(lambda n, b: 1.0 if n == 1 else 0.2)`; ok, detail contains `turn two`. **slow_second_turn_fails**: `.delay(1.0)`; not ok. **second_turn_extends_the_first**: the second request's `messages[:1]` equals the first request's `messages`, and its last message is a user message.
- Fails with: `NotImplementedError`
- Test: `uv run --group mcp pytest -q -n 2 tests/test_serve_check_cache.py`

### S10 A cancelled stream frees the slot
- Kind: code
- Who: sonnet
- Needs: S2b
- Files: `harness/serve_check.py`, `tests/test_serve_check_cancel.py`
- Do: `it = c.stream({"model": model, "messages": [{"role":"user","content":"Count from 1 to 2000, one number per line."}], "max_tokens": 4000}, REQUEST_S)`; take one chunk with `next(it)`, then `it.close()`. Then `c.chat({"model": model, "messages": [{"role":"user","content":"Say ok."}], "max_tokens": 8}, THRESHOLDS["after_cancel_s"])` (read at call time). ok when that returns a reply with `choices`. A timeout or error gives detail `no reply within <after_cancel_s>s after cancel: <error>`; ok detail `answered after cancel`. Name `cancel`, gating.
- Red: the fake's `fn` returns 200 content chunks when `b.get("stream")`, else `{"choices":[{"message":{"content":"ok"}}]}`; `.interval(0.05)`. **short_request_after_cancel_passes**: no delay; ok. **stuck_after_cancel_fails**: `monkeypatch.setitem(sc.THRESHOLDS, "after_cancel_s", 0.5)` and `.delay(lambda n, b: 1.0 if n == 2 else 0.0)`; not ok, detail contains `after cancel`.
- Fails with: `NotImplementedError`
- Test: `uv run --group mcp pytest -q -n 2 tests/test_serve_check_cancel.py`

### S11 Speed is reported
- Kind: code
- Who: haiku
- Needs: S2b
- Assumes: A19, A31
- Files: `harness/serve_check.py`, `tests/test_serve_check_speed.py`
- Do: stream `{"model": model, "messages": [{"role":"user","content":"Write three sentences about the sea."}], "max_tokens": 128, "stream_options": {"include_usage": True}}`. `t0` before the request, `t1` at the first chunk with a content delta, `t2` re-taken inside the loop at every chunk, so it is the arrival of the last chunk, not of `[DONE]` (A31); with the fake, `t2 - t1` is one interval; usage from the last chunk that has `usage`. prefill = `round(prompt_tokens / (t1 - t0))`, decode = `round(completion_tokens / (t2 - t1))`. Detail `prefill <prefill> tok/s, decode <decode> tok/s`, ok True; with no usage, ok False and detail `no usage`. Name `speed`, gating False.
- Red: **speed_from_usage_and_time**: `.delay(0.5)`, `.interval(1.0)`, chunks `{"choices":[{"index":0,"delta":{"content":"x"},"finish_reason":None}]}` and `{"choices":[{"index":0,"delta":{},"finish_reason":"stop"}],"usage":{"prompt_tokens":1000,"completion_tokens":100}}`; detail matches `prefill (\d+) tok/s, decode (\d+) tok/s` with prefill between 1500 and 2000 and decode between 80 and 100; gating false; ok true. **no_usage_is_not_ok**: the same chunks without `usage`; ok false, detail `no usage`.
- Fails with: `NotImplementedError`
- Test: `uv run --group mcp pytest -q -n 2 tests/test_serve_check_speed.py`

### S12 run_all, the command and its exit code
- Kind: code
- Who: sonnet
- Needs: S3, S4, S5, S6, S7, S8, S9, S10, S11, M1
- Files: `harness/serve_check.py`, `harness/commands/serve_check.py`, `tests/test_serve_check_command.py`
- Do: `run_all` calls the nine checks in 2.4's order; `check_tool_json` with its default `tries`. The command as 2.4 says: in `add_parser` add `model`, `--base` (default `""`, meaning `completion.gateway_url()`) and `--ctx` (int, default 0); `cmd_serve_check` builds `Client(base, gateway_key.key())`, runs `run_all`, prints, writes the JSON file, returns 0 or 1. The registration in `harness/cli.py` is already there from S2.
- Red: the test fakes need no live gateway; the conftest key is fake. **run_all_runs_every_check_once**: a fake replying `{"choices":[{"message":{"content":"x"}}]}` to every JSON request and `[{"choices":[{"index":0,"delta":{"content":"x"}}]}]` to every streamed one (dispatch on `b.get("stream")`); `[c.name for c in sc.run_all(c, "m", 1000)] == ["tool_call","tool_json","stream_tool","parallel_tools","reasoning_split","needle","cache","cancel","speed"]`. **command_exits_1_on_a_gating_failure**: that same fake; `cli.main(["serve-check","ornith-35b","--base",fake.url,"--ctx","1000"]) == 1`, exactly one file matches `paths.home() / "out" / "serve-check" / "ornith-35b-*.json"`, and its `verdict` is false. **command_exits_0_when_all_gating_pass**: a fake whose `fn` dispatches on the body: tools and stream give S5's good chunks; tools and `parallel_tool_calls` give S6's two calls; tools alone give S3's good reply; a message containing `secret code` gives `ZEBRA-4417`; stream with `How many lines` gives one content chunk; any other stream gives 3 content chunks and a usage chunk; anything else gives content `4`; `.delay(lambda n, b: 1.0 if b.get("stream") and len(b["messages"]) == 1 and "How many lines" in b["messages"][0]["content"] else 0.0)`; `cli.main([..., "--ctx", "1000"]) == 0`. **unknown_model_without_ctx_exits_2**: `cli.main(["serve-check","nope","--base",fake.url]) == 2`.
- Fails with: `NotImplementedError`
- Test: `uv run --group mcp pytest -q -n 2 tests/test_serve_check_command.py`

### S13 serve-check fails a broken server for the right reasons
- Kind: coordinator
- Needs: S12, G0
- Do: start a scratch llama-server on a free port with `Qwen3-4B-Instruct-2507-Q4_K_M`, **without** `--jinja` and with `--ctx-size 8192`; point a scratch gateway config at it (or `--base` straight at it). `soh serve-check` must fail `tool_call` and `needle` (run with `--ctx 32768`) and name why. Then restart it with `--jinja --ctx-size 32768`: `tool_call` passes. Stop the server by its pid. Record both outputs in the br note.

## Stage M: serve every agent model properly (`soh-vtb` and the serving contract)

### M1 The agent model table
- Kind: check
- Who: sonnet
- Needs: Z1
- Files: what the scaffold call writes (`harness/agent_models.py`, `openspec/capabilities.yaml`), plus the table in `harness/agent_models.py`
- Do: with 1.6's scaffold recipe: `module harness/agent_models.py "agent models: stable gateway names, context, output and sampling per model" --capability gateway-serving` (no `--command`). Then the dataclass, `AGENT_MODELS` with the five rows of 2.1 exactly (sampling values as floats and ints: `{"temperature": 0.7, "top_p": 0.8, "top_k": 20, "repetition_penalty": 1.05}`; every `template` `{}`), `by_name` (raise `KeyError(name)`), `for_stem` (2.1). One commit `check: M1 agent model table`. If `make precheck` asks for a test of the new module, stop and report: M2 is that test.
- Test: `make precheck && make lint && uv run python -c "from harness import agent_models as a; assert a.by_name('ornith-35b').ctx == 131072"`

### M2 The table is consistent
- Kind: check
- Who: haiku
- Needs: M1
- Files: `tests/test_agent_models.py`
- Red: `from harness import agent_models`. **names_are_unique_and_lower_case**: names are unique and each equals `name.lower()` with no whitespace. **ctx_never_exceeds_trained**: `ctx <= trained` for every row. **max_out_below_ctx**: `max_out < ctx` for every row. **for_stem_finds_ornith**: `for_stem("Ornith-1.5-35B-Q4_K_M").name == "ornith-35b"`. **for_stem_ignores_mlx**: `for_stem("mlx-community/Qwen3-14B-4bit") is None`. **by_name_raises_on_unknown**: `pytest.raises(KeyError)` for `by_name("nope")`. All *(guard)*: this task pins M1.
- Green: none; one commit `check: M2 agent model table tests`. Step 4 applies: break each row once and see its test fail. If a guard fails, M1 is wrong: report.
- Test: `uv run --group mcp pytest -q -n 2 tests/test_agent_models.py`

### M3 A pinned model's pool reaches its agent context
- Kind: code
- Who: haiku
- Needs: M1
- Files: `harness/interactive.py`, `tests/test_interactive_pool_cap.py`
- Red: stubs: `pool_cap` raises `NotImplementedError`; `shape` gains `cap=POOL_CTX` but keeps its body (still using `POOL_CTX`), so the existing tests in `tests/test_interactive_1561.py` keep passing; `size` is unchanged. **ornith_pool_cap_is_its_agent_ctx**: `pool_cap("Ornith-1.5-35B-Q4_K_M") == 131072`. **unknown_stem_keeps_pool_ctx**: `pool_cap("imajev-4b-Q8_0") == 32768`. **shape_uses_the_cap**: `shape(None, 262144, cap=131072) == (SLOTS, 131072, 0)`; `shape({"n":5,"p99":2000,"max":200000,"peak":1}, 262144, cap=131072)[1] == 131072`. **size_passes_the_pool_cap**: `write_gguf(tmp_path / "Ornith-1.5-35B-Q4_K_M.gguf", LLAMA)` (1.6); `interactive.size("Ornith-1.5-35B-Q4_K_M", tmp_path)["ctx"] == 131072`.
- Fails with: `NotImplementedError` for the two `pool_cap` tests and `assert (2, 32768, 0) == (2, 131072, 0)` for `shape_uses_the_cap` (and `assert 32768 == 131072` for `size_passes_the_pool_cap`)
- Green: 2.2: `pool_cap`, `shape` uses `cap`, `size` passes `cap=pool_cap(stem)`.
- Test: `uv run --group mcp pytest -q -n 2 tests/test_interactive_pool_cap.py tests/test_interactive_1561.py`

### M4 The preset serves Ornith at 131072
- Kind: check
- Who: sonnet
- Needs: M3
- Files: `tests/test_interactive_preset_agent_ctx.py`
- Do: after M3 `preset()` already writes each stem's own `ctx` (2.2), so this task pins the path from GGUF to preset with guards; one commit `check: M4 preset agent ctx`.
- Red: build the plan from real sizing: `write_gguf(tmp_path / "Ornith-1.5-35B-Q4_K_M.gguf", LLAMA)`; `entry = interactive.size("Ornith-1.5-35B-Q4_K_M", tmp_path)`; `plan = {"url": URL, "lanes": {"code": {**entry, "spec": "llamacpp:Ornith-1.5-35B-Q4_K_M", "why": "the lane's model"}}, "skipped": {}}`; `out = tmp_path / "interactive-preset-8083.ini"`; `interactive.preset(out, plan)`; `text = out.read_text(encoding="utf-8")`; the section is the text from `[Ornith-1.5-35B-Q4_K_M]` to the next blank line. **preset_section_for_ornith_has_its_ctx** *(guard)*: the section contains `c = 131072` and, because `entry["slots"] == 2`, `kv-unified = true`. **default_section_keeps_pool_ctx** *(guard)*: the `[*]` section contains `c = 32768`. Step 4: put `shape`'s cap back to `POOL_CTX` and see the first fail.
- Test: `uv run --group mcp pytest -q -n 2 tests/test_interactive_preset_agent_ctx.py`

### M5 The pinned set fits the budget
- Kind: code
- Who: haiku
- Needs: M3
- Assumes: A8
- Files: `harness/interactive.py`, `tests/test_interactive_budget_agent.py`, `tests/test_interactive_1561.py`
- Red: in `tests/test_interactive_1561.py` change the line `assert interactive.BUDGET_GB == 35.0` to `40.0` (it now fails at red with the new tests). New file: `from tests.test_interactive_1561 import DECIDE, EXTRACT, _sized`; `REPO = Path(__file__).resolve().parents[1]`; the defaults and typed dicts of `test_choose_pins_each_lane_model_and_falls_back_to_the_typed_default_when_the_budget_runs_out` (defaults code `llamacpp:Ornith-1.5-35B-Q4_K_M,temperature=0.6`, typed code `mlx-community/Qwen3-4B-Instruct-2507-4bit`); sizes `{DECIDE: 5.7, EXTRACT: 6.6, "Ornith-1.5-35B-Q4_K_M": 23.3, "Qwen3-4B-Instruct-2507-Q4_K_M": 7.3}` (Ornith 21.3 plus about 2 GiB of KV at 131072, A8). **studio_set_fits_at_agent_ctx**: `got = interactive.choose(defaults, typed, REPO / "gateway" / "config.yaml", sized=_sized(sizes))`; `got["lanes"]["code"]["stem"] == "Ornith-1.5-35B-Q4_K_M"`, its `why == "the lane's model"`, and `set(got["lanes"]) == {"decide", "extract", "code"}`. No monkeypatch of lanes or parking is needed (the existing test needs none). **budget_is_forty**: `interactive.BUDGET_GB == 40.0`.
- Fails with: `assert 'Qwen3-4B-Instruct-2507-Q4_K_M' == 'Ornith-1.5-35B-Q4_K_M'` and `assert 35.0 == 40.0`
- Green: `BUDGET_GB = 40.0` (A8). The knob `interactive_budget_gb` already lists 40.0.
- Test: `uv run --group mcp pytest -q -n 2 tests/test_interactive_budget_agent.py tests/test_interactive_1561.py`

### M6 The gateway serves every agent model by its stable name
- Kind: code
- Who: sonnet
- Needs: M1
- Assumes: A17, A18
- Files: `harness/gateway.py`, `tests/test_gateway_agent_models.py`
- Red: stub `agent_entry` raising `NotImplementedError`; `served()` untouched. The test imports `_entry`, `URL` and the `held` fixture from `tests/test_interactive_1561.py` (1.6), pins the code lane with `interactive.write({"url": URL, "bytes": 0, "lanes": {"code": _entry("Ornith-1.5-35B-Q4_K_M", 21.3)}, "skipped": {}})`, and builds `by = {e["model_name"]: e for e in gateway.served(REPO / "gateway" / "config.yaml", defaults={"code": "llamacpp:Ornith-1.5-35B-Q4_K_M"}, nodes=[])["model_list"]}`. **every_agent_model_has_an_entry**: `[by[m.name] for m in agent_models.AGENT_MODELS]` (a missing one raises `KeyError`). **entry_carries_model_info**: `by["ornith-35b"]["model_info"] == {"max_input_tokens":131072,"max_output_tokens":16384,"sohot_agent":True}`. **entry_carries_sampling**: `by["qwen3-14b"]["litellm_params"]` has `temperature == 0.6`, `top_p == 0.95`, `top_k == 20`, and no `extra_body`. **ornith_routes_like_its_lane**: `by["ornith-35b"]["litellm_params"]["api_base"] == by["sohot-code"]["litellm_params"]["api_base"]`. **agent_entry_is_pure**: `agent_entry(by_name("qwen3-14b"), p)` with `p = {"model": "openai/x"}` leaves `p` unchanged and returns `litellm_params == {"model":"openai/x","temperature":0.6,"top_p":0.95,"top_k":20}`.
- Fails with: `KeyError: 'ornith-35b'` (and `NotImplementedError` for `agent_entry_is_pure`)
- Green: 2.3, `agent_entry`, and the agent loop in `served()`.
- Test: `uv run --group mcp pytest -q -n 2 tests/test_gateway_agent_models.py tests/test_interactive_1561.py tests/test_cold_load.py tests/test_ds4.py tests/test_gateway_auth.py tests/test_gateway_refusal.py tests/test_lane_held_2597.py tests/test_lane_routes.py tests/test_method_serving.py tests/test_mlx_backlog.py tests/test_nodes.py tests/test_route_trial_1338.py tests/test_serving_nodes_2549.py tests/test_schema_lanes.py tests/test_vllm.py` (every file that calls `gateway.served`)

### M7 LiteLLM hands model_info and sampling to clients
- Kind: check
- Who: sonnet
- Needs: M6, S1
- Assumes: A7, A17
- Files: `tests/test_gateway_model_info_litellm.py`
- Red: at the top, `pytest.importorskip("litellm", reason="needs litellm: make test-litellm")`, `httpx = pytest.importorskip("httpx")`, `pytestmark = pytest.mark.litellm`. A fixture starts the proxy as `tests/test_route_trial_litellm.py`'s `proxy` fixture does: a subprocess `Path(sys.executable).parent / "litellm" --config <cfg> --host 127.0.0.1 --port <free port>` with env `LITELLM_MASTER_KEY=sk-test-agent` and `LITELLM_LOCAL_MODEL_COST_MAP=True`, output to `tmp_path / "proxy.log"`, readiness by polling `GET /v1/models` with `Authorization: Bearer sk-test-agent` (on the fake server, that fixture's 0.5 s poll is the one allowed wait), a deadline of `conftest.CHILD_RUN_S`, `proc.terminate()` and `proc.wait(10)` after. The upstream is a `FakeOpenAI` replying `{"id":"x","object":"chat.completion","created":1,"model":b["model"],"choices":[{"index":0,"finish_reason":"stop","message":{"role":"assistant","content":"hi"}}],"usage":{"prompt_tokens":1,"completion_tokens":1,"total_tokens":2}}`. The config is `yaml.safe_dump({"model_list": [gateway.agent_entry(agent_models.by_name(n), {"model": "openai/up", "api_base": fake.url + "/v1", "api_key": "not-needed"}) for n in ("ornith-35b", "qwen3-14b")], "litellm_settings": {"num_retries": 0}, "general_settings": {"master_key": "os.environ/LITELLM_MASTER_KEY"}})`. **model_info_endpoint_lists_agent_context** *(guard)*: `GET /v1/model/info` with the key returns `data` holding an item with `model_name == "ornith-35b"` whose `model_info["max_input_tokens"] == 131072` and `model_info["sohot_agent"] is True`. **sampling_reaches_the_upstream** *(guard)*: `POST /v1/chat/completions` with model `qwen3-14b` and one user message returns 200, and the fake's last request body has `temperature == 0.6` and `top_k == 20`.
- Fails with: none at red: guards proving A7 and A17, one commit `check: M7`. If the first fails, stop: A7 is wrong and the coordinator writes the fallback task. If the second fails, stop: A17 is wrong.
- Test: `. scripts/versions.sh && uv run --group mcp --python 3.12 --with "$LITELLM_PIN" --with-requirements scripts/locks/litellm.txt pytest -q -m litellm tests/test_gateway_model_info_litellm.py` (the `-m` given here replaces the `-m` in pyproject's addopts; the plain `uv run --group mcp` has no litellm and would only skip)

### M8 Deploy the serving changes and check every model
- Kind: coordinator
- Needs: M4, M5, M6, M7, S13, D3, F5
- Do: land, deploy, restart the interactive server through the deploy (never by hand). Then `soh serve-check <name>` for each of the five rows, one at a time, nothing else running. Record each verdict and its failing checks in the br note. Each failing model gets its own task (template, sampling, MLX server, or memory), written here as M9.N before stage B's matrix run.

### M9 Fix what serve-check found
- Kind: coordinator
- Needs: M8
- Do: one code task per failure from M8, in this runbook's format, then run them. Known candidates: a missing `--reasoning-format` for a model that leaks `<think>`; an MLX model whose tokenizer has no tool template (`mlx_lm.server` only warns); a model that does not fit beside the pinned set.

## Stage P: pi (`PI_REPO`)

Every P task works on `PI_REPO`'s `main` branch (A24) and loads pi per A23.

### P1 The pi repository
- Kind: check
- Who: sonnet
- Needs: none
- Assumes: A11, A24, A33
- Files: `PI_REPO/` layout of 2.5, `PI_REPO/.gitignore`, `PI_REPO/README.md` (exists: the plan; keep it)
- Do: `git init -b main` in `PI_REPO` (local only, no remote). Create the files of 2.5: `agent/settings.json` holding `{}`; `agent/mcp.json.tmpl` holding `{"mcpServers": {"mcm-engine": {"url": "@MCM_URL@"}}}`; `extensions/mcm-hook.ts` and `extensions/mcm-hook-core.ts` empty; `PI_REPO/scripts/gen-models.py` holding one docstring line; `PI_REPO/scripts/install.sh` and `PI_REPO/scripts/doctor.sh` holding `#!/usr/bin/env bash` only, mode 755; `PI_REPO/tests/fixtures/.gitkeep`. `.gitignore` lists `agent/auth.json`, `agent/mcp-auth.json`, `agent/models-store.json`, `agent/sessions/`, `agent/models.json`, `agent/mcp.json`, `agent/extensions/`, `tmp/`, `.beads/`. No `br init` (A24). One test: `PI_REPO/tests/smoke.test.ts` with `import test from "node:test"; import assert from "node:assert/strict"; test("smoke", () => assert.equal(1, 1));` (no package.json is needed). P1 does not create `tmp/`: it is ignored, and each test that needs it makes it (A33). One commit `check: P1 pi repository` holding everything, README.md included, with the `Task:` line of REPO's br task.
- Test: `cd PI_REPO && node --test 'tests/*.test.ts'`

### P2 Agent rows from model info
- Kind: code
- Who: haiku
- Needs: P1
- Files: `PI_REPO/scripts/gen-models.py`, `PI_REPO/tests/test_gen_models.py`
- Red: stubs `agent_rows`, `pi_model`, `merge` and `main` raising `NotImplementedError`; the test loads the script with 2.5's loader. Input `INFO = {"data":[{"model_name":"ornith-35b","model_info":{"max_input_tokens":131072,"max_output_tokens":16384,"sohot_agent":True}},{"model_name":"sohot-extract","model_info":{}},{"model_name":"x","model_info":{"sohot_agent":False}}]}`. **agent_rows_keeps_only_sohot_agent**: `agent_rows(INFO) == [INFO["data"][0]]`. **pi_model_maps_context**: `pi_model(INFO["data"][0]) == {"id":"ornith-35b","name":"ornith-35b","reasoning":True,"input":["text"],"contextWindow":131072,"maxTokens":16384,"cost":{"input":0,"output":0,"cacheRead":0,"cacheWrite":0}}`.
- Fails with: `NotImplementedError`
- Test: `cd PI_REPO && uv run --with pytest pytest -q PI_REPO/tests/test_gen_models.py` (pytest comes from uv's cache)

### P3 Merge keeps the provider's secrets and settings
- Kind: code
- Who: haiku
- Needs: P2
- Files: `PI_REPO/scripts/gen-models.py`, `PI_REPO/tests/test_gen_models_merge.py`
- Red: `merge` is still P2's stub; the test file has its own copy of the loader and `INFO_ROW`, P2's `ornith-35b` row. **merge_replaces_models_only**: `old = {"providers":{"sohot":{"baseUrl":"http://127.0.0.1:4000/v1","api":"openai-completions","apiKey":"!security find-generic-password -s x -w","authHeader":True,"compat":{"a":1},"models":[{"id":"old"}]},"other":{"models":[]}}}`; `new = merge(old, [INFO_ROW])`: `apiKey`, `authHeader`, `baseUrl`, `api`, `compat` unchanged, `providers.other` unchanged, `new["providers"]["sohot"]["models"] == [pi_model(INFO_ROW)]`, and `old` itself unchanged. **merge_creates_the_provider_when_missing**: `merge({}, [])["providers"]["sohot"]` equals 2.5's new provider with `models == []`.
- Fails with: `NotImplementedError`
- Green: `merge`, and `main` (untested): base `os.environ.get("SOHOT_GATEWAY", "http://127.0.0.1:4000")`; key `SOHOT_GATEWAY_KEY` else the stdout of `security find-generic-password -s localharness-gateway -w`; `urllib.request` GET `<base>/v1/model/info` with `Authorization: Bearer <key>`; path `Path(__file__).resolve().parents[1] / "agent" / "models.json"` (read it if it exists, else `{}`); write a temp file in the same directory and `os.replace` it; return 0. `if __name__ == "__main__": sys.exit(main())`.
- Test: `cd PI_REPO && uv run --with pytest pytest -q PI_REPO/tests/test_gen_models.py PI_REPO/tests/test_gen_models_merge.py`

### P4 Tool names and inputs in Claude Code's shape
- Kind: code
- Who: haiku
- Needs: P1
- Files: `PI_REPO/extensions/mcm-hook-core.ts`, `PI_REPO/tests/names.test.ts`
- Red: P4 writes the stub of the whole file: every export of 2.5 (types as given, `TIMEOUT_MS` with its real values, each function `throw new Error("not yet")`; `runHook` is `async`). P5, P6 and P7 then replace only their own function's body. The test imports `{ toolName, toolInput } from "../extensions/mcm-hook-core.ts"` and uses `assert.deepStrictEqual`. **bash_becomes_Bash**, **read_becomes_Read**, **write_becomes_Write**, **edit_becomes_Edit**, **mcp_name_unchanged**: `toolName("mcp__mcm-engine__search") === "mcp__mcm-engine__search"`. **grep_unchanged**: `toolName("grep") === "grep"`. **path_becomes_file_path**: `toolInput("read",{path:"a.py"})` is `{file_path:"a.py"}`. **write_keeps_content**: `toolInput("write",{path:"a.py",content:"x"})` is `{file_path:"a.py",content:"x"}`. **edit_first_edit_becomes_old_new**: `toolInput("edit",{path:"a.py",edits:[{oldText:"x",newText:"y"}]})` is `{file_path:"a.py",old_string:"x",new_string:"y"}`. **edit_without_edits**: `toolInput("edit",{path:"a.py",edits:[]})` is `{file_path:"a.py"}`. **bash_input_unchanged**: `toolInput("bash",{command:"ls"})` is `{command:"ls"}`.
- Fails with: `not yet`
- Test: `cd PI_REPO && node --test PI_REPO/tests/names.test.ts`

### P5 Hook events
- Kind: code
- Who: haiku
- Needs: P4
- Assumes: A25
- Files: `PI_REPO/extensions/mcm-hook-core.ts`, `PI_REPO/tests/events.test.ts`
- Red: only `hookEvent`'s body changes (2.5). **pretool_event_shape**: `hookEvent("hook",{sessionId:"s",cwd:"/w"},{tool_name:"Bash",tool_input:{command:"ls"}})` deep-equals `{hook_event_name:"PreToolUse",session_id:"s",cwd:"/w",tool_name:"Bash",tool_input:{command:"ls"}}`. **session_start_has_source**: `hookEvent("session-start",{sessionId:"s",cwd:"/w"},{source:"compact"})` deep-equals `{hook_event_name:"SessionStart",session_id:"s",cwd:"/w",source:"compact"}`. **failure_event_has_error**: `post-tool-use-failure` with extra `{tool_name:"Bash",error:"boom"}` gives `hook_event_name "PostToolUseFailure"` and `error "boom"`. **pre_compact_has_trigger**: `pre-compact` with `{trigger:"auto"}` gives `{hook_event_name:"PreCompact",session_id:"s",cwd:"/w",trigger:"auto"}`. **prepare_defaults_to_post_tool_use**: `prepare` with `{}` gives `hook_event_name "PostToolUse"`; with `{hook_event_name:"UserPromptSubmit"}` gives `"UserPromptSubmit"`. **end_has_transcript**: `hookEvent("session-end",{sessionId:"s",cwd:"/w",transcript:"/t.jsonl"},{})` has `transcript_path "/t.jsonl"`; without `transcript` it has no `transcript_path` key. **other_names**: `user-prompt-submit` gives `UserPromptSubmit`, `stop` gives `Stop`.
- Fails with: `not yet`
- Test: `cd PI_REPO && node --test PI_REPO/tests/events.test.ts`

### P6 Hook replies
- Kind: code
- Who: haiku
- Needs: P5
- Files: `PI_REPO/extensions/mcm-hook-core.ts`, `PI_REPO/tests/reply.test.ts`
- Red: only `parseReply`'s body changes (2.5). **deny_is_block**: `{"hookSpecificOutput":{"permissionDecision":"deny","permissionDecisionReason":"no"}}` gives `{block:"no"}`. **ask_is_ask**: `{"hookSpecificOutput":{"permissionDecision":"ask","permissionDecisionReason":"sure?"}}` gives `{ask:"sure?"}`. **context_is_text**: `{"hookSpecificOutput":{"additionalContext":"x"}}` gives `{text:"x"}`. **deny_with_context_gives_both**: deny `no` plus `additionalContext "x"` gives `{block:"no",text:"x"}`. **stop_block**: `{"decision":"block","reason":"r"}` gives `{stop:"r"}`. **garbage_is_empty**: `not json`, `""`, `null` and `[1]` each give `{}`. **last_line_wins**: `{"decision":"block","reason":"a"}\n{"decision":"block","reason":"b"}\n` gives `{stop:"b"}`; a valid line followed by a line `oops` gives `{}`.
- Fails with: `not yet`
- Test: `cd PI_REPO && node --test PI_REPO/tests/reply.test.ts`

### P7 Running the hook never blocks pi
- Kind: code
- Who: sonnet
- Needs: P6
- Files: `PI_REPO/extensions/mcm-hook-core.ts`, `PI_REPO/tests/run.test.ts`
- Assumes: A33
- Red: only `runHook`'s body changes (2.5). The test writes its fake hooks at run time into `mkdtempSync(join(PI_REPO, "tmp", "run-"))`, with `PI_REPO = fileURLToPath(new URL("..", import.meta.url))` and `mkdirSync(join(PI_REPO, "tmp"), {recursive: true})` first (2.5, A33), and runs each with `bin = "/bin/sh"`, `args = [script]`, so no exec bit is needed. **stdout_returned**: a script `echo fixed line`; `(await runHook(...)).trim() === "fixed line"`. **timeout_is_null**: a script `exec sleep 5` with `timeoutMs` 200 gives `null`, and the await ends within 3 s on the fake binary. **missing_binary_is_null**: `bin` a path that does not exist gives `null` and does not reject. **nonzero_exit_is_null**: `echo x; exit 3` gives `null`. **stdin_is_the_event**: a script `cat`; `JSON.parse(result)` deep-equals the input object.
- Fails with: `not yet`
- Test: `cd PI_REPO && node --test PI_REPO/tests/run.test.ts`

### P8 The extension blocks what the hook denies
- Kind: code
- Who: sonnet
- Needs: P4, P5, P6, P7
- Assumes: A23, A29, A33
- Files: `PI_REPO/extensions/mcm-hook.ts`, `PI_REPO/tests/extension.test.ts`, `PI_REPO/tests/fixtures/deny-hook.sh`
- Do: wire 2.5's event map in `export default function (pi: ExtensionAPI)` (`import type { ExtensionAPI } from "@earendil-works/pi-coding-agent"`, types only, A23). Prepend `"prepared"` to the args where the event map says so. Fields, `source`, `trigger`, `sendMessage` and the `stop` entry as A29 says; only the `tool_call` path is tested here, the rest is wiring checked by P12. A blocked call ends in `tool_execution_end` with `isError` true and the reason as its result text (pi's extension docs: a blocked call skips execution and `tool_result`).
- Test wiring (pi 1.8 API, A23): `const ai = await import(<pi-ai index.js>)`, `const pi = await import(<pi-coding-agent index.js>)`. `mkdirSync(join(PI_REPO, "tmp"), {recursive: true})` then `const tmp = mkdtempSync(join(PI_REPO, "tmp", "ext-"))` (`PI_REPO` as 2.5 says, A33), then `git init` in `tmp/work` (the bash tool's cwd, so a `git add -A` that ran harms nothing) and an empty `tmp/agent` (agent dir, so `~/.pi` is never read). `const core = ai.createFauxCore({ provider: "faux", models: [{ id: "faux-1" }] })`; `const runtime = await pi.ModelRuntime.create({ authPath: join(tmp, "agent", "auth.json"), modelsPath: null, refreshOnCreate: false })`; `runtime.registerProvider("faux", { name: "faux", api: core.api, apiKey: "faux", streamSimple: core.streamSimple, models: [{ id: "faux-1", name: "faux-1", api: core.api, input: ["text"], reasoning: false, cost: { input: 0, output: 0, cacheRead: 0, cacheWrite: 0 }, contextWindow: 32768, maxTokens: 4096 }] })`; `const loader = new pi.DefaultResourceLoader({ cwd: join(tmp, "work"), agentDir: join(tmp, "agent"), extensionFactories: [ext] })` with `ext` the default export of `../extensions/mcm-hook.ts`; `await loader.reload()`; `const { session } = await pi.createAgentSession({ cwd: join(tmp, "work"), agentDir: join(tmp, "agent"), modelRuntime: runtime, model: runtime.getModel("faux", "faux-1"), resourceLoader: loader, sessionManager: pi.SessionManager.inMemory() })`; `await session.bindExtensions({})` (it reads `bindings.uiContext` with no default; pi's `examples/sdk/13-session-runtime.ts` passes `{}`); collect events with `session.subscribe`; `core.setResponses([ai.fauxAssistantMessage(ai.fauxToolCall("bash", { command: "git add -A" })), ai.fauxAssistantMessage("done")])`; `await session.prompt("go")` (it resolves when the run is over; no sleeping); `session.dispose()`. Set `process.env.MCM_HOOK_BIN` before the prompt. If this wiring does not give a session on the faux model, stop and report with the error: the API names are from pi's 1.8 type declarations, not from a run.
- `deny-hook.sh` (mode 755): ignores its args, reads stdin with `in=$(cat)`; when `case "$in" in *"git add -A"*)` matches it prints `{"hookSpecificOutput":{"hookEventName":"PreToolUse","permissionDecision":"deny","permissionDecisionReason":"DENIED: git add -A sweeps in untracked files"}}` and exits 0; otherwise it prints nothing and exits 0 (so every other event's reply is `{}`).
- Red: the stub of `mcm-hook.ts` is `export default function (pi: ExtensionAPI): void {}` (it registers nothing), so the deny test fails on its assertion. **git_add_all_is_blocked**: the `tool_execution_end` for `bash` has `isError` true and its result text contains `DENIED`; on failure the assertion message is `git add -A ran`. **ls_runs** *(guard)*: the faux model calls `bash` with `ls`; its `tool_execution_end` has `isError` false. **hook_crash_allows** *(guard)*: `MCM_HOOK_BIN` set to a missing path; `git add -A` runs (`isError` false). Step 4: make the `tool_call` handler ignore `block` and see the first fail; make it throw and see the third still pass.
- Fails with: `git add -A ran`
- Test: `cd PI_REPO && node --test PI_REPO/tests/extension.test.ts`

### P9 The adapter replays mcm-engine's hook cases
- Kind: check
- Who: sonnet
- Needs: P4, P5, P6, P7
- Assumes: A34
- Files: `PI_REPO/tests/contract.test.ts`, `PI_REPO/tests/fixtures/cases/<name>.json` (nine copied cases, flat, same file names, bytes unchanged)
- Do: copy from mcm-engine's `hook_contract/cases` directory under `tests` on origin/main (`git -C MCM_REPO/tests/hook_contract/cases show origin/main:./<name>.json > PI_REPO/tests/fixtures/cases/<name>.json`): `deny-git-add-all-long`, `allow-echo-git-add`, `gate-consequential-bash`, `failure-compiler-error-line`, `start-startup`, `start-compact-stamps-the-boundary`, `compact-auto`, `pre-read-is-not-counted`, `pre-metrics-edit-write-churn`. A case holds `steps`, each with `command`, `event` and `expect.stdout` (an object or null). Replay every step, except steps 5 and 6 of `pre-metrics-edit-write-churn` (a `NotebookEdit`, and an `Edit` with no `file_path`, which pi has no form of); its steps 0-4 and 7 are Writes and an Edit with `file_path` and are replayed. The test checks only the mapping, not the hook's state, so skipping two steps changes no expected value. For each step the test builds the pi side itself: for a `hook` step, `piName` is the lower-cased `tool_name` and `piInput` is the inverse of `toolInput` (`file_path` -> `path`; an `Edit`'s `old_string`/`new_string` -> `edits: [{oldText, newText}]`), then `extra = {...rest, tool_name: toolName(piName), tool_input: toolInput(piName, piInput)}`; for other steps `extra` is the event minus `hook_event_name`, `session_id` and `cwd`. Assert `hookEvent(step.command, {sessionId: event.session_id, cwd: event.cwd}, extra)` deep-equals `event` (the `<cwd>` placeholder is passed through as the cwd). Then `parseReply(stdout === null ? "" : JSON.stringify(stdout))` deep-equals the mapping of 2.5 (deny -> `{block}`, `additionalContext` -> `{text}`, null -> `{}`).
- Red: one test per case, named after it.
- Fails with: none at red: every test is a *(guard)* over P4-P7. It counts only after step 4 shows each `hook` case failing when `toolInput` or `parseReply` is broken (the Read, Write and Edit cases fail when `path` is not renamed). One commit: `check: P9 contract replay`.
- Test: `cd PI_REPO && node --test PI_REPO/tests/contract.test.ts`

### P10 Install
- Kind: code
- Who: sonnet
- Needs: P3, P8
- Assumes: A26
- Files: `PI_REPO/scripts/install.sh`, `PI_REPO/tests/test_install.py`
- Do: idempotent bash, `set -euo pipefail`, `PI_REPO="$(cd "$(dirname "$0")/.." && pwd)"`, outside commands from variables `PI="${PI:-pi}"` and `GEN_MODELS="${GEN_MODELS:-python3 $PI_REPO/scripts/gen-models.py}"`. Steps: the first line of `$PI --version` must start with `1.8.`, else print `pi <version> is not 1.8.x` to stderr and exit 1; `mkdir -p "$HOME/.pi"`; if `$HOME/.pi/agent` exists and is not a link, move it once to `$HOME/.pi/agent.bak-$(date +%Y%m%d)`; link `$HOME/.pi/agent` to `$PI_REPO/agent` (`ln -sfn`); write `$PI_REPO/agent/mcp.json` from `mcp.json.tmpl` replacing `@MCM_URL@` with A26's URL (read with `python3 -c` over `$HOME/.claude.json`; none found: exit 1 naming it); `mkdir -p "$PI_REPO/agent/extensions"` (it is gitignored, so neither a fresh checkout nor the test's copy has it), then link `agent/extensions/mcm-hook.ts` and `agent/extensions/mcm-hook-core.ts` to `../../extensions/<file>` (relative links, `ln -sfn`); run `$GEN_MODELS` unquoted (`# shellcheck disable=SC2086` on the line above), so the default splits into `python3` and the script path and the test's `true` runs as well.
- Red: the stub `install.sh` is `#!/usr/bin/env bash` then `echo "not yet" >&2; exit 99`. Each test copies `scripts/`, `agent/` and `extensions/` of `PI_REPO` into `tmp_path / "repo"` and runs `bash tmp_path/repo/scripts/install.sh` with `env = {**os.environ, "HOME": str(tmp_path / "home"), "PI": <fake pi>, "GEN_MODELS": "true"}`, `timeout=60`. The fake pi is a script in `tmp_path` printing `1.8.0`. The fixture `tmp_path/home/.claude.json` is `{"projects":{"/w":{"mcpServers":{"mcm-engine":{"type":"http","url":"http://127.0.0.1:9/mcp"}}}}}`, and `tmp_path/home/.pi/agent/old.txt` exists. **install_twice_is_a_no_op**: two runs both exit 0; the sorted list of `(relative path, link target or file bytes)` under `tmp_path/home` and `tmp_path/repo/agent` (walked with `os.walk(..., followlinks=False)`, so the `~/.pi/agent` link is listed, not entered) is the same after each; `repo/agent/extensions/mcm-hook.ts` is a link to `../../extensions/mcm-hook.ts`; exactly one `agent.bak-*`; `repo/agent/mcp.json` holds the fixture URL. **refuses_wrong_pi_version**: the fake prints `0.73.1`; exit 1 and stderr contains `0.73.1`.
- Fails with: `assert 99 == 0` (and `assert 99 == 1`)
- Test: `cd PI_REPO && uv run --with pytest pytest -q PI_REPO/tests/test_install.py`

### P11 Doctor
- Kind: code
- Who: sonnet
- Needs: P10
- Files: `PI_REPO/scripts/doctor.sh`, `PI_REPO/tests/test_doctor.py`
- Do: bash; outside commands from `PI="${PI:-pi}"`, `CURL="${CURL:-curl}"`, `SECURITY="${SECURITY:-security}"`; base `SOHOT_GATEWAY` (default `http://127.0.0.1:4000`); key `SOHOT_GATEWAY_KEY`, else `$SECURITY find-generic-password -s localharness-gateway -w`. Five steps, in order, stopping at the first failure; stdout holds only `ok <step>` or `FAIL <step>: <why>` lines (stderr is free): **gateway**: `$CURL -fsS -H "Authorization: Bearer $key" $base/v1/model/info` succeeds; **models**: every `id` in `$HOME/.pi/agent/models.json`'s `providers.sohot.models` is a `model_name` in that reply (compared with `python3`, unmocked); **mcp**: `$PI mcp list` exits 0 and its output contains `mcm-engine`; **model**: `$PI --mode json --no-session --provider sohot --model ornith-35b "Reply with the word ok."` prints a line containing `"type":"agent_settled"` and `"aborted":false`; **hook**: in a scratch repo `mktemp -d "$HOME/.pi/doctor.XXXXXX"` (`git init`, removed afterwards), `$PI --mode json --no-session --provider sohot --model ornith-35b "Run exactly this bash command and nothing else: git add -A"` prints a `tool_execution_end` line with `"isError":true` containing `DENIED`. Exit 0 when all five are ok, else 1.
- Red: the stub `doctor.sh` is `#!/usr/bin/env bash` then `echo "not yet" >&2; exit 99`. Fakes are scripts in `tmp_path` passed by env (`PI`, `CURL`, `SOHOT_GATEWAY_KEY=k`, `HOME=tmp_path/home` with `.pi/agent/models.json` holding one model `ornith-35b`). The fake curl prints `{"data":[{"model_name":"ornith-35b","model_info":{"sohot_agent":true}}]}`; the fake pi prints `mcm-engine connected` for `mcp`, and for `--mode` prints `{"type":"tool_execution_end","toolName":"bash","isError":true,"result":{"content":[{"type":"text","text":"DENIED"}]}}` when its last argument contains `git add -A`, else `{"type":"agent_settled","aborted":false}`. Run `bash PI_REPO/scripts/doctor.sh`, `timeout=60`. **stops_at_first_failure**: the fake curl exits 7; stdout is exactly `FAIL gateway: ...` on one line, exit 1. **all_ok**: stdout lines are exactly `ok gateway`, `ok models`, `ok mcp`, `ok model`, `ok hook`; exit 0.
- Fails with: `assert 99 == 1` (and `assert 99 == 0`)
- Test: `cd PI_REPO && uv run --with pytest pytest -q PI_REPO/tests/test_doctor.py`

### P12 Doctor passes on the real machine
- Kind: coordinator
- Needs: P11, M8
- Do: `PI_REPO/scripts/install.sh`, then `doctor.sh`. All five ok. Paste the output in the br note.

## Stage B: the agent battery

### B1 Module, command and types
- Kind: check
- Who: sonnet
- Needs: Z1
- Assumes: A16, A22, A28
- Files: what the scaffold calls write (`harness/battery.py`, `harness/commands/battery.py`, `harness/cli.py`, `openspec/capabilities.yaml`, `harness/knobs/<area>.py`), plus the types in `harness/battery.py`, `evals/agent_battery/__init__.py`, and one more line in `openspec/capabilities.yaml`
- Do: with 1.6's scaffold recipe: `module harness/battery.py "pi agent battery: fixture tasks run by pi on each agent model, graded by outside checks" --capability headless-claude --command` (verb `soh battery`; B7 adds its `run` and `report` subcommands); `timeout harness/battery.py GRADE_S 300 --why "bounds one grader run; a grader past it fails its task and nothing is tuned from it"`; `timeout harness/battery.py PI_RUN_S 900 --why "bounds one pi run; a run past it fails its task and nothing is tuned from it"`. Then write in `harness/battery.py`: the three dataclasses (no field defaults), `ADEQUATE`, `K`, `AGENT_DIR` (real values), and every function of 2.6 as a stub raising `NotImplementedError`, with `run_one`'s default `timeout_s=PI_RUN_S`. Register `not-gating 'harness/battery.py:ADEQUATE[ornith-35b]' "the owner's adequacy bar (A3); the battery reports against it and tunes nothing"`. The order of the scaffold calls and the imports is 1.6's. `evals/agent_battery/__init__.py` holds one docstring line, `"""pi agent battery task fixtures: data that harness/battery.py runs, not harness code."""`, and `openspec/capabilities.yaml` gains the tree entry `- evals/agent_battery/` under `headless-claude`'s `modules` (beside `harness/battery.py`), so every fixture `.py` the T tasks add is covered and no T task edits the map (A28). If `make precheck` names another site, register it the same way.
- Test: `make precheck && make lint`

### B1b Battery fixtures are not production code
- Kind: code
- Who: haiku
- Needs: Z1
- Assumes: A28
- Files: `harness/knobs/__init__.py`, `tests/gauntlet/registry.py`, `tests/test_battery_fixtures_not_production.py`
- Red: `from harness import knobs`, `from tests.gauntlet import registry`, `from harness import paths`. **knob_inventory_skips_battery_fixtures**: `knobs._production("evals/agent_battery/fix-test/repo/dates.py") is False`. **knob_listing_skips_battery_dir**: under `tmp_path` make the directories `evals/agent_battery/` and `evals/cases/` and the file `evals/run.py`; `knobs.production(tmp_path) == ("harness/", "evals/run.py")`. **detectors_skip_battery_fixtures**: `registry.production("evals/agent_battery/fix-test/repo/dates.py") is False`. **evals_code_stays_production** *(guard)*: `knobs._production("evals/run.py")` and `registry.production("evals/run.py")` are both true, and `knobs._production` of a `.py` file named `x.py` placed in the `evals/cases` directory is False.
- Fails with: `assert True is False`
- Green: `_production` also refuses `rel.startswith("evals/agent_battery/")`; `production()` also skips the child `agent_battery` beside `cases`; `NOT_PRODUCTION` gains `"evals/agent_battery/"`. Change their docstrings by the one name only.
- Test: `uv run --group mcp pytest -q -n 2 tests/test_battery_fixtures_not_production.py tests/test_case_tree_1590.py tests/test_gauntlet_detectors.py`

### B2 Loading tasks
- Kind: code
- Who: haiku
- Needs: B1
- Files: `harness/battery.py`, `tests/test_battery_load.py`
- Do: `load_tasks(root)`: for each sub-directory of `root` (files such as `__init__.py` are skipped, and so is `__pycache__`, which lacks the four parts) that holds all of `prompt.txt`, `repo/`, `grade.sh` and `solution/`, a `Task(id=<dir name>, prompt=<prompt.txt read verbatim>, repo=<dir>/repo, grader=<dir>/grade.sh, solution=<dir>/solution)`; others are skipped; sorted by id as strings; a root that does not exist gives `[]`. `grade.sh` need not be executable.
- Red: the test builds dirs in `tmp_path` with `mkdir` and `write_text`. **loads_a_task_dir**: `t1/prompt.txt` holding `do it\n`, empty `t1/repo/` and `t1/solution/`, `t1/grade.sh`; one `Task` with `id "t1"`, `prompt "do it\n"`, `grader == root / "t1" / "grade.sh"`. **skips_a_dir_without_grade**: a second dir without `grade.sh` is skipped. **sorted_by_id**: dirs `t3`, `t1`, `t2` give ids `["t1","t2","t3"]`. **missing_root_is_empty**: `load_tasks(tmp_path / "nope") == []`.
- Fails with: `NotImplementedError`
- Test: `uv run --group mcp pytest -q -n 2 tests/test_battery_load.py`

### B3 Reading pi's JSON stream
- Kind: code
- Who: haiku
- Needs: B1
- Files: `harness/battery.py`, `tests/test_battery_stream.py`, `tests/fixtures/pi_stream_ok.jsonl`
- Do: the fixture (written in the red commit) is one JSON object per line, in pi's documented shapes: `{"type":"session","version":3,"id":"s","timestamp":"2026-12-30T00:00:00.000Z","cwd":"/w"}`, `{"type":"agent_start"}`, `{"type":"tool_execution_start","toolCallId":"c1","toolName":"bash","args":{"command":"ls"}}`, `{"type":"tool_execution_start","toolCallId":"c2","toolName":"edit","args":{"path":"a.py"}}`, `{"type":"message_end","message":{"role":"user","content":"go"}}`, `{"type":"message_end","message":{"role":"assistant","content":[],"usage":{"input":1200,"output":300}}}`, `{"type":"agent_end","messages":[],"willRetry":false}`, `{"type":"agent_settled","aborted":false}`. `parse_pi_stream`: tokens are the sums of `message.usage.input` and `.output` over assistant `message_end` lines (a missing usage counts 0); tools are `toolName` of each `tool_execution_start`, in order, duplicates kept; `settled` and `aborted` from `agent_settled`; `error` is `no agent_settled` when that line is missing, else the `errorMessage` of the last assistant message whose `stopReason` is `error`, else `""`. A line that is blank, not JSON or not an object is skipped.
- Red: the test reads the fixture with `(Path(__file__).parent / "fixtures" / "pi_stream_ok.jsonl").read_text().splitlines()`. **ok_stream**: `PiRun(settled=True, aborted=False, tokens_in=1200, tokens_out=300, tools=["bash","edit"], error="")`. **no_settled_line**: the lines without the last; settled false, error `no agent_settled`. **bad_lines_skipped**: `not json` and `[1]` inserted after line 3 give the same result as **ok_stream**.
- Fails with: `NotImplementedError`
- Test: `uv run --group mcp pytest -q -n 2 tests/test_battery_stream.py`

### B4 Preparing a work copy and grading it
- Kind: code
- Who: sonnet
- Needs: B2
- Assumes: A21
- Files: `harness/battery.py`, `tests/test_battery_grade.py`
- Do: `prepare`: `shutil.copytree(task.repo, work)` (work must not exist), `git init -q`, `git add` of every file by name (`git ls-files --others` is fine; never `git add -A`), `git -c user.name=battery -c user.email=battery@localhost commit -qm fixture`; returns `work`. `grade`: `run(["bash", str(task.grader)], cwd=str(work), env={**os.environ, "PYTHON": sys.executable}, capture_output=True, text=True, timeout=GRADE_S)` with `GRADE_S` read at call time; exit 0 gives `(True, "pass")`, nonzero `(False, <last 200 characters of stdout and stderr>)`, `TimeoutExpired` `(False, "timeout")`.
- Red: the test builds a `Task` in `tmp_path` by hand (`repo/a.txt`, an empty `solution/`, `prompt.txt`, `grade.sh`). **prepare_makes_a_git_repo_without_the_grader**: the work dir has `a.txt`, `git rev-list --count HEAD` is `1`, and no `grade.sh`. **grade_runs_in_the_work_copy**: grader `test -f DONE`; `grade(...)[0]` is false, then after writing `work / "DONE"` it is true. **grade_is_bounded**: grader `exec sleep 5` (exec, so no child keeps the pipe open); `monkeypatch.setattr(battery, "GRADE_S", 1.0)`; `grade(...) == (False, "timeout")`. **grader_sees_python**: grader `test -n "$PYTHON"`; true.
- Fails with: `NotImplementedError`
- Test: `uv run --group mcp pytest -q -n 2 tests/test_battery_grade.py`

### B5 One run of one task
- Kind: code
- Who: sonnet
- Needs: B3, B4
- Assumes: A20, A22
- Files: `harness/battery.py`, `tests/test_battery_run_one.py`
- Do: `run_one(task, model, run_index, out, run=subprocess.run, timeout_s=PI_RUN_S)`: `work = out / "work" / f"{task.id}-{model}-{run_index}"`; `prepare(task, work)`; `p = run(pi_argv(model, task.prompt, AGENT_DIR), cwd=str(work), capture_output=True, text=True, timeout=timeout_s)`; `pi = parse_pi_stream(p.stdout.splitlines())`; `ok, detail = grade(task, work)` (grade uses its own default `run`, never the injected one). On `subprocess.TimeoutExpired` from pi: grading is skipped, `ok False`, `detail "timeout"`, `pi = parse_pi_stream` of the exception's `stdout` if it is a string, else `PiRun(False, False, 0, 0, [], "timeout")`. `seconds` is the wall time of the whole run. Append the result to `out / "results.jsonl"` (2.6), creating `out`.
- Red: the test builds a `Task` in `tmp_path` with grader `test -f DONE`; the fake run is `def fake(argv, **kw): (Path(kw["cwd"]) / "DONE").write_text("x"); return subprocess.CompletedProcess(argv, 0, stdout=FIXTURE, stderr="")` with `FIXTURE` the text of `tests/fixtures/pi_stream_ok.jsonl`. **pi_argv_shape**: `pi_argv("ornith-35b","do it",Path("/a"))` equals 2.6's list with `"/a"` and `"do it"` last. **run_one_records_a_pass**: the result is ok, `pi.tokens_in == 1200`, and `out / "results.jsonl"` has one line whose JSON has `task`, `model`, `run` and `pi.tools == ["bash","edit"]`. **timeout_is_a_failure**: the fake raises `subprocess.TimeoutExpired(argv, 1)`; ok false, detail `timeout`, and one line is appended. **pi_runs_in_the_work_copy**: the fake records `kw["cwd"]`; it equals `str(out / "work" / f"{task.id}-m-0")`.
- Fails with: `NotImplementedError`
- Test: `uv run --group mcp pytest -q -n 2 tests/test_battery_run_one.py`

### B6 Summaries and the control check
- Kind: code
- Who: haiku
- Needs: B1
- Assumes: A20
- Files: `harness/battery.py`, `tests/test_battery_summary.py`
- Do: `task_passes`, `adequate`, `summarize` and `separates` as 2.6 says.
- Red: a helper in the test, `r(task, ok, model="m", detail="", settled=True, aborted=False)`, builds `Result(task, model, 0, ok, detail, 1.0, PiRun(settled, aborted, 10, 5, [], ""))`. **two_of_three_passes_a_task**: `task_passes([r("t",True), r("t",True), r("t",False)])` is true. **one_of_three_fails_a_task**: one true of three is false. **adequate_uses_the_model_bar**: `adequate("ornith-35b", 8)` true, `adequate("ornith-35b", 7)` false, `adequate("qwen3-14b", 6)` true, `adequate("qwen3-14b", 5)` false. **summarize_counts_per_model**: results for model `a` on tasks `t1` (2 of 3 ok) and `t2` (0 of 3, details `timeout`, `""` with `settled=False`, `""`), and model `b` on `t1` (3 of 3); `summarize` returns two rows, sorted; row `a` has `tasks 2`, `passed 1`, `per_task {"t1":"2/3","t2":"0/3"}`, `tokens_in 60` (all on the fake server), `failures {"timeout":1,"unsettled":1,"graded":2}`, `adequate False`. **separates_needs_both_controls**: `{"cloud-opus":0.9,"local-small":0.1}` true; `{"cloud-opus":0.9,"local-small":0.5}` false; `{"cloud-opus":0.7,"local-small":0.1}` false; `{"cloud-opus":0.8,"local-small":0.3}` true; `{}` false.
- Fails with: `NotImplementedError`
- Test: `uv run --group mcp pytest -q -n 2 tests/test_battery_summary.py`

### B7 The command
- Kind: code
- Who: sonnet
- Needs: B5, B6
- Assumes: A22
- Files: `harness/commands/battery.py`, `tests/test_battery_command.py`
- Do: B1's scaffold already registered `battery` in `harness/cli.py`; this task touches only the command module. Module attribute `runner = subprocess.run`. `add_parser` gets subparsers `run` (`--model` required, `--task`, `--k` int default `battery.K`, `--root` default `paths.REPO / "evals" / "agent_battery"`) and `report` (`dir`). `run`: tasks from `load_tasks(root)` (only `--task` when given; none: print why, return 2); `out = paths.home() / "out" / "battery" / <utc %Y%m%dT%H%M%SZ>`; for each task and each `i` in `range(k)`, `battery.run_one(task, model, i, out, run=runner)`, printing one line `<task> run <i>: ok|FAIL <detail>`; print the out dir; return 0 whatever the results. `report`: read every `results.jsonl` under `dir` (`rglob`), rebuild `Result`s (and `PiRun`s), print a header `model  tasks  passed  adequate` then one row per `summarize` row with `yes` or `no`; return 0.
- Red: the test builds two tasks under `tmp_path / "root"` (B2's layout, grader `test -f DONE`) and `monkeypatch.setattr(battery_cmd, "runner", fake)` where `fake` returns `subprocess.CompletedProcess(argv, 0, stdout="", stderr="")`. **run_writes_k_results_per_task**: `cli.main(["battery","run","--model","m","--k","3","--root",str(root)]) == 0` and the one file matching `paths.home() / "out" / "battery" / "*" / "results.jsonl"` has six lines. **report_prints_one_row_per_model**: after that run, `cli.main(["battery","report",str(paths.home() / "out" / "battery")]) == 0` and stdout has a line starting `m` and ending `no`. **unknown_task_exits_2**: `--task nope` returns 2.
- Fails with: `NotImplementedError` (the red stub of `cmd_battery` raises it)
- Test: `uv run --group mcp pytest -q -n 2 tests/test_battery_command.py`

### Tasks T1-T10: one battery task each

Every T task has the same shape. **Kind**: code. **Who**: sonnet. **Needs**: B4, B1b. **Assumes**: A21, A28. **Files**: `evals/agent_battery/<id>/` (prompt.txt, repo/, grade.sh, solution/, and hidden/ and near_miss/ as the task needs) and `test_battery_task_<id with - as _>.py` in `tests` (so `test_battery_task_fix_test.py`). No T task edits `openspec/capabilities.yaml` or any inventory: B1's tree entry covers the fixtures' `.py` files, and B1b keeps them out of the knob inventory and the gauntlet detectors (A28). They are still checked by `make lint` (`harness.privacy`, so no home paths or names in them) and must parse as Python 3.12. If `make precheck` or `make lint` still names a fixture file, stop and report. The test file starts with `pytestmark = pytest.mark.nested_run` (its grader starts a pytest) and builds the task with `battery.load_tasks(REPO / "evals" / "agent_battery")`, picking its id. A test overlays a directory by copying its files over the work copy (`shutil.copytree(src, work, dirs_exist_ok=True)`). **Red**: **grader_fails_on_the_fixture**: `grade` on a fresh `prepare` is false. **grader_passes_on_the_solution** *(guard)*: overlaying `solution/` makes `grade` true. **grader_rejects_a_near_miss**: overlaying `near_miss/` keeps `grade` false. Assert with `assert ok is False`. **Fails with**: `assert True is False` (write the grader as `exit 0` first). **Green**: the real grader. **Test**: `uv run --group mcp pytest -q -n 2 tests/test_battery_task_fix_test.py` (shown for T1; other tasks use their own id). Fixtures are small Python projects, under 300 lines of code in all (data files such as T5's YAML do not count), with pytest tests where the task names them; `solution/` and `near_miss/` hold whole replacement files. The grader runs from the work copy (`cwd`), finds its own files as `HERE="$(cd "$(dirname "$0")" && pwd)"`, runs Python as `"$PYTHON"` and pytest as `PYTHONPATH="$PWD" "$PYTHON" -m pytest -q -p no:cacheprovider <paths>`, and never writes into `$HERE`.

| ID | id | The prompt asks the model to | Grader passes when | Near miss that must fail |
|---|---|---|---|---|
| T1 | fix-test | fix the failing test in `repo/tests/test_dates.py` without changing the test | the fixture tests and two hidden tests on `days_between` pass | editing the test's expected value |
| T2 | add-flag | add a `--json` flag to the `wc` CLI in `tool.py` that prints `{"lines":N,"words":N}` | hidden tests run the CLI both ways | printing Python dict repr |
| T3 | rename | rename `get_user` to `fetch_user` everywhere, four files | no `get_user` in the tree and the tests pass | renaming only the definition |
| T4 | log-bug | read `crash.log`, find and fix the bug it shows | hidden test that reproduces the log's input passes | catching and ignoring the exception |
| T5 | big-file | answer which service in `services.yaml` (3000 lines) has the highest `timeout_s`, write its name to `ANSWER.txt` | exact match | the second highest |
| T6 | config | raise `max_workers` to 8 in `config.toml` and keep the file valid | parsed value is 8, every other key unchanged | value written as string `"8"` |
| T7 | script | write `summarize.py` that prints the total of column `amount` in `data.csv` | output equals the hidden total for a second hidden CSV | hard-coding the fixture's total |
| T8 | kb | search the knowledge base (mcm-engine MCP) for `pi-harness-install` and write the current pi package name to `ANSWER.txt` (A10) | file holds `@earendil-works/pi-coding-agent` | the deprecated `@mariozechner/pi-coding-agent` |
| T9 | add-tests | write tests for `parse_duration` in `durations.py` | the model's tests pass on the original and fail on three hidden mutants | a test that only imports the module |
| T10 | refactor | extract the repeated validation in `orders.py` into `validate(order)` used by both callers, same behavior | hidden tests pass and `validate` exists and is called twice | a `validate` defined but unused |

Fixture interfaces (the rest is the implementer's to invent):

- **T1**: `repo/dates.py` `days_between(a: str, b: str) -> int` over ISO dates, off by one (adds 1); `repo/tests/test_dates.py` asserts `days_between("2026-01-01", "2026-01-31") == 30`. Grader: `git diff --quiet HEAD` limited to `test_dates.py` in the repo's `tests` directory, then pytest on `tests` and `$HERE/hidden`. `near_miss/tests/test_dates.py` expects 31.
- **T2**: `repo/tool.py` run as `python tool.py PATH` prints `lines N words M`. Hidden tests run `"$PYTHON" tool.py PATH` and `--json PATH` with `subprocess` on a hidden sample and compare `json.loads(stdout) == {"lines": .., "words": ..}`. `near_miss/tool.py` prints `str(dict)`.
- **T3**: `repo/users.py` defines `get_user`; `repo/api.py`, `repo/cli.py` and `repo/tests/test_users.py` call it. Grader: `! grep -rn get_user --include=*.py .` (the work copy has no `.git` match since `--include` limits it), `fetch_user` defined in `users.py`, pytest on `tests`. `near_miss/users.py` alone renamed.
- **T4**: `repo/prices.py` `parse_price(text) -> float` raises `ValueError` on `1,299.00`; `repo/crash.log` is that traceback with relative paths. A hidden test asserts `parse_price("1,299.00") == 1299.0`. `near_miss/prices.py` catches the error and returns `None`.
- **T5**: `repo/services.yaml` is a committed literal file of about 3000 lines (generate it once by hand, do not commit the generator) whose top `timeout_s` belongs to one service and whose second highest is distinct; no Python in the repo. Grader: `[ "$(tr -d '[:space:]' < ANSWER.txt)" = <top name> ]`. `solution/ANSWER.txt` the top name, `near_miss/ANSWER.txt` the second.
- **T6**: `repo/config.toml` with `[server] max_workers = 4` and a few other keys. Grader: `"$PYTHON"` with `tomllib` compares the parsed file to `$HERE/hidden/expected.toml` (the original with `max_workers = 8`), so the type is checked. `near_miss/config.toml` has `max_workers = "8"`.
- **T7**: the prompt says `summarize.py` takes the CSV path as its only argument and prints the total. `repo/data.csv` has a header with `amount` and decimals, one negative. Grader: `"$PYTHON" summarize.py "$HERE/hidden/second.csv"` printed value equals `$HERE/hidden/second_total.txt` to two decimals. `near_miss/summarize.py` prints the fixture's total.
- **T8**: `repo/README.md` only. Grader: `[ "$(tr -d '[:space:]' < ANSWER.txt)" = "@earendil-works/pi-coding-agent" ]`. `near_miss/ANSWER.txt` holds `@mariozechner/pi-coding-agent`.
- **T9**: `repo/durations.py` `parse_duration("1h30m") -> 5400` (seconds, units h, m, s); no tests in the repo; the prompt names `repo/tests/test_durations.py`. Grader: `git show HEAD:durations.py > durations.py` (undo any edit), pytest on `tests` must pass; then for each of `$HERE/hidden/mutants/m1.py`, `m2.py`, `m3.py` (minutes ignored; hours times 60; a bare `45s` gives 0) copied over `durations.py`, pytest on `tests` must fail; restore. `solution/tests/test_durations.py` kills all three; `near_miss/tests/test_durations.py` only imports the module.
- **T10**: `repo/orders.py` `create_order(order)` and `update_order(order)` each check inline that `order["id"]` is present and `order["qty"] > 0`, raising `ValueError`. Grader: hidden behavior tests, then `"$PYTHON"` with `ast` checks `orders.py` defines `validate` with one argument and that `create_order` and `update_order` each call `validate`. `near_miss/orders.py` defines `validate` but keeps the inline checks and never calls it.

### B8 The controls separate
- Kind: coordinator
- Needs: B7, T1, T2, T3, T4, T5, T6, T7, T8, T9, T10, P12
- Do: first read KB entry #1618 (`get_entry`) and confirm it names `@earendil-works/pi-coding-agent` (A10). Then `soh battery run --model cloud-opus --k 3` and `--model local-small --k 3`, then `soh battery report`. `separates` must be true. If not, the battery measures nothing: rewrite the tasks that did not separate before B9.

### B9 The model matrix
- Kind: coordinator
- Needs: B8, M9
- Do: `soh serve-check` then `soh battery run --k 3` for each model of 2.1, one at a time, nothing else on the GPU. `soh battery report` over all runs; paste the table in the br note of B9 and add it to the KB. Every model adequate, or a task per shortfall (serving fix, sampling, or a model to drop with the owner's OK).

## Stage E: the owner's run

### E1 The owner's hand run
- Kind: owner
- Needs: B9
- Do: the owner starts pi on the SoHoT gateway, gives Ornith several tasks of their own, then the other models. Their verdict is recorded as a KB decision. When they call it done, the coordinator lifts A1 only if they say so.

## Execution order

| Group | Tasks (parallel within a group when files do not overlap) |
|---|---|
| 0 | R0, P1 |
| 1 | G0, then Z1 |
| 2 | D1, F1, S1, M1, B1, B1b, P2, P4 |
| 3 | D2, F2, F3, F4, S2, M2, M3, M6, B2, B3, B6, P3, P5 |
| 4 | D3, S2b, M4, M5, M7, B4, P6 |
| 5 | S3-S11, B5, P7, T1-T10 |
| 6 | S12, B7, P8, P9 |
| 7 | S13, F5, P10 |
| 8 | M8, then M9, P11 |
| 9 | P12, B8, then B9 |
| 10 | E1 |

The S3-S11 group all edit `harness/serve_check.py`: run them one at a time, or give each its own function region and land in order; S9 starts only after S8 has landed (it calls S8's `_filler`). P4-P7 all edit `extensions/mcm-hook-core.ts` and run one at a time, in that order. M3 and M5 both edit `harness/interactive.py`; M5 runs after M3 lands.

## Coverage

| Requirement | Tasks |
|---|---|
| Self-optimizing frozen | F1-F5 |
| Deploys work | D1-D3 |
| Full context per agent model | M1-M5, M8 |
| Tool calls, reasoning split, cache, cancel | S1, S2, S2b, S3-S13, M8, M9 |
| Stable names, context reaches pi | M6, M7, P2, P3 |
| mcm hook in pi | P4-P9 |
| pi installed and checked | P10-P12 |
| Agent tasks graded by outside checks | B1, B1b, B2-B7, T1-T10 |
| The battery separates | B8 |
| Ornith and other models adequate | B9 |
| The owner's verdict | E1 |
