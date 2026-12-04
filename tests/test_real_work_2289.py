"""Code cases in the shapes of Claude Code subtasks, a split of their own, with a negative control per case. #2289."""
import collections
import importlib
import json
import re

import pytest

from evals import importers, split_agreement
from evals.core import load_cases
from harness import holdout, privacy

real_work = importlib.import_module("evals.importers.real_work")
DIR = importers.CASES / "code" / "real_work"
ROWS = real_work.fetch()
SHAPE_OF = {f"real-work-{r['item']:04d}": r["shape"] for r in ROWS}
SHAPES = sorted(set(SHAPE_OF.values()))
CASES = load_cases(DIR)


def test_the_importer_is_registered_in_the_code_lane():
    assert importers.Source("real_work", "code") in importers.REGISTRY and real_work.LANE == "code"


def test_there_are_at_least_a_hundred_cases_across_the_five_offload_shapes():
    assert len(ROWS) == real_work.COUNT >= 100 == len({r["item"] for r in ROWS}) - 20
    by = collections.Counter(SHAPE_OF.values())
    assert set(by) == {"edit", "tests", "refactor", "log", "diff"} and min(by.values()) >= 16, by
    assert len(CASES) == len(ROWS) and all(len(c.assertions["checks"]) >= 3 for c in CASES)


def test_the_cases_are_deterministic_and_another_seed_draws_other_ones(tmp_path):
    one, two = tmp_path / "a", tmp_path / "b"
    importers.run("real_work", root=one, rows=real_work.fetch(count=15))
    importers.run("real_work", root=two, rows=real_work.fetch(count=15))
    files = sorted(p.relative_to(one) for p in one.rglob("*") if p.is_file())
    assert files and files == sorted(p.relative_to(two) for p in two.rglob("*") if p.is_file())
    assert all((one / f).read_bytes() == (two / f).read_bytes() for f in files)
    other = real_work.fetch(seed=real_work.SEED + 1, count=15)
    assert [r["prompt"] for r in other] != [r["prompt"] for r in real_work.fetch(count=15)]


def test_every_case_says_it_is_synthetic_and_names_the_generator_version_and_seed():
    assert len(real_work.REVISION) == 40 and real_work.LICENSE in importers.ALLOWED_LICENSES
    for row in ROWS:
        att = real_work.convert(row).case["attribution"]
        assert att["origin"] == "synthetic" and att["shape"] == row["shape"] and att["seed"] == real_work.SEED
        assert att["importer"] == real_work.__name__ and att["revision"] == real_work.REVISION


def test_the_committed_cases_are_what_the_generator_writes():
    want = {f"{m.case['id']}.yaml": importers._dump(real_work, m.case) for m in map(real_work.convert, ROWS)}
    have = {p.name: p.read_text(encoding="utf-8") for p in DIR.glob("*.yaml")}
    assert have == want
    pre = (DIR / "preamble.py").read_text(encoding="utf-8")
    assert real_work.PREAMBLE in pre


@pytest.mark.parametrize("shape", SHAPES)
def test_the_reference_passes_and_the_known_wrong_and_an_empty_answer_fail(shape):
    mine = [c for c in CASES if SHAPE_OF[c.id] == shape]
    got = importers.negative_control(mine, real_work.RESPONDERS, real_work.passes)
    assert got == {"reference": (len(mine), len(mine)), "wrong": (0, len(mine)), "empty": (0, len(mine))}, got


def test_a_refactor_left_as_it_was_fails_its_structure_check():
    lazy = [c for c in CASES if SHAPE_OF[c.id] == "refactor"]
    assert len(lazy) >= 20
    for c in lazy:
        assert not real_work.passes(c, real_work._beside(c, "lazy")), c.id


def test_the_wrong_test_suite_passes_the_good_function_but_misses_a_bug():
    for row in (r for r in ROWS if r["shape"] == "tests"):
        good = row["checks"][0]
        assert real_work._grade(row["wrong"], [good]) and not real_work._grade(row["wrong"], row["checks"]), row["item"]
        assert real_work._grade(row["ref"], row["checks"]), row["item"]


def test_the_cases_carry_no_host_user_path_or_secret():
    leak = re.compile(r"/Users/|/home/|C:\\|@[a-z0-9-]+\.[a-z]{2,}|\.(local|lan|internal|corp)\b|https?://|ssh-|AKIA|BEGIN [A-Z ]*KEY|password|secret|api[_-]?key|bearer", re.I)
    for c in CASES:
        text = c.source.read_text(encoding="utf-8")
        body = "".join(ln for ln in text.splitlines(True) if not ln.startswith("#")).split("attribution:")[0]
        assert not privacy.scan(text, str(c.source)), c.id
        assert not leak.search(body), (c.id, leak.search(body).group())
        assert not re.search(r"\b(?!192\.0\.2\.)\d{1,3}\.\d{1,3}\.\d{1,3}\.\d{1,3}\b", body), c.id


# --- the split ----------------------------------------------------------------

def test_the_real_work_cases_are_in_neither_dev_nor_holdout_and_run_as_their_own_split():
    s = holdout.for_lane("code")
    ids = {c.id for c in CASES}
    assert set(s.real) == ids and not ids & set(s.dev) and not ids & set(s.holdout)
    assert {s.side(i) for i in ids} == {"real"} and s.side("real-work-0001#2") == "real"
    every = [c for c in load_cases(importers.CASES / "code" / "code_synth")[:40]] + CASES
    assert {c.id for c in holdout.only(every, "real")} == ids
    assert not ids & ({c.id for c in holdout.only(every, "holdout")} | {c.id for c in holdout.only(every, "dev")})
    assert not ids & {c.id for c in holdout.only(every, "all")}
    assert ids <= {c.id for c in holdout.only(every, "all+real")}


def test_the_other_cases_keep_the_side_they_had_before_the_real_work_cases_existed():
    synth = load_cases(importers.CASES / "code" / "code_synth")
    plain = holdout.assign("code", synth)
    mixed = holdout.assign("code", synth + CASES)
    assert (plain.dev, plain.holdout) == (mixed.dev, mixed.holdout) and mixed.real and not plain.real
    assert "real" in mixed.as_dict() and "real" not in plain.as_dict()


def test_an_unknown_split_is_refused_and_real_is_a_known_one():
    with pytest.raises(ValueError, match="real"):
        holdout.only(CASES, "mine")
    assert len(holdout.only(CASES, "real")) == len(CASES)


# --- the incumbent against a challenger, on both splits ---------------------------------------

def _rows(passes: dict, case_ids):
    return [{"candidate": cand, "case_id": cid, "passed": bool(passes[cand](i)), "failure_class": ""}
            for cand in passes for i, cid in enumerate(case_ids)]


def test_the_agreement_report_pairs_two_candidates_on_each_split_and_names_the_cases_they_differ_on():
    ids = [f"c{i}" for i in range(20)]
    synth = _rows({"inc": lambda i: i < 10, "new": lambda i: i < 16}, ids)
    real = _rows({"inc": lambda i: i < 10, "new": lambda i: 4 <= i < 12}, ids)
    got = split_agreement.report(synth, real, "inc", "new")
    assert got["synthetic"]["cases"] == 20 and got["synthetic"]["gained"] == 6 and got["synthetic"]["lost"] == 0
    assert got["synthetic"]["agreement"] == 0.7 and got["synthetic"]["disagree"] == [f"c{i}" for i in range(10, 16)]
    assert got["real"]["gained"] == 2 and got["real"]["lost"] == 4 and got["same_direction"] is False
    text = split_agreement.render(got, "inc", "new")
    assert "same direction on both splits: no" in text and "c10" in text


def test_the_agreement_command_reads_two_results_files_and_refuses_an_empty_split(tmp_path, capsys):
    ids = [f"c{i}" for i in range(6)]
    full = {"rows": _rows({"a": lambda i: i < 3, "b": lambda i: i < 4}, ids)}
    (tmp_path / "h.json").write_text(json.dumps(full), encoding="utf-8")
    (tmp_path / "r.json").write_text(json.dumps(full), encoding="utf-8")
    (tmp_path / "e.json").write_text(json.dumps({"rows": []}), encoding="utf-8")
    assert split_agreement.main([str(tmp_path / "h.json"), str(tmp_path / "r.json"), "--incumbent", "a", "--challenger", "b"]) == 0
    assert "same direction on both splits: yes" in capsys.readouterr().out
    assert split_agreement.main([str(tmp_path / "h.json"), str(tmp_path / "e.json"), "--incumbent", "a", "--challenger", "b"]) == 1


# --- `all` is the exam it was before these cases existed ------------------------------------------

def _plan(split):
    from evals import run
    args = run.parse_args(["--modality", "code", "--split", split, "--repeat", "1"])
    return run._plan(args)


def test_all_leaves_the_separate_cases_out_and_the_code_exam_digest_for_all_is_what_it_was():
    from evals.core import SHIPPED, cases_digest
    before = [c for c in load_cases(SHIPPED / "code") if c.source.parent.name not in holdout.SEPARATE]
    assert len(before) > len(CASES) and len(before) + len(CASES) == len(load_cases(SHIPPED / "code"))
    side, _, chosen = _plan("all")
    assert side == "all" and cases_digest(chosen) == cases_digest(before)
    assert not {c.id for c in chosen} & {c.id for c in CASES}
    assert holdout.only(CASES + before[:5], "all") == before[:5]


def test_real_runs_only_the_separate_cases_and_all_plus_real_runs_both():
    from evals.core import cases_digest
    ids = {c.id for c in CASES}
    assert {c.id for c in _plan("real")[2]} == ids
    both = {c.id for c in _plan("all+real")[2]}
    assert ids < both and len(both) == len({c.id for c in _plan("all")[2]}) + len(ids)
    assert cases_digest(_plan("all+real")[2]) != cases_digest(_plan("all")[2])


def test_the_case_loader_without_a_split_leaves_the_separate_cases_out():
    from evals import run
    got = run.load_selected(run.parse_args(["--modality", "code"]))
    assert got and not {c.id for c in got} & {c.id for c in CASES}
