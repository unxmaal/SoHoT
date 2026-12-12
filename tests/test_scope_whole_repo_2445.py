"""A new module selects the whole-repo ratchets: the seam count and the scanners read every file, not what imports them. #2445."""
import re
from pathlib import Path

from tests.gauntlet import scope

REPO = Path(__file__).resolve().parent.parent
NEW = "evals/zz_new_module_2445.py"
SEAM = "tests/test_store_postgres_1507.py"
DETECTORS = "tests/test_gauntlet_detectors.py"
SCANNERS = ("tests/test_ps_width_1065.py", "tests/test_stub_binding_1796.py", "tests/test_sweep_check_1062.py")

# Tests that read code or script files but are not code-tree ratchets: each says why.
EXEMPT = {
    "tests/test_agent_weight_1260.py": "reads a temp directory",
    "tests/test_cover_task.py": "reads a case directory of a temp repository",
    "tests/test_ds4.py": "reads a log directory",
    "tests/test_chaos.py": "reads scripts and workflows; a workflow change runs the whole suite",
    "tests/test_ci_retry_1440.py": "reads workflows, which run the whole suite when changed",
    "tests/test_covmap_1571.py": "builds its own trees",
    "tests/test_harness_lanes.py": "reads the case tree, a data directory the selector traces",
    "tests/test_harness_repo.py": "builds its own git repository",
    "tests/test_repo_screen_1176.py": "reads the case tree, a data directory the selector traces",
    "tests/test_live_audit.py": "audits the live store, not the code tree",
    "tests/test_scaffold_1697.py": "copies the checkout, so it runs for a scaffold change",
    "tests/test_scope_walkers_2053.py": "feeds the selector its own fixtures",
    "tests/test_served_ctx_limit.py": "reads the case tree, a data directory the selector traces",
    "tests/test_store_guard_1591.py": "copies scripts into a temp deploy",
    "tests/test_transcripts_importer.py": "reads the case tree, a data directory the selector traces",
}
_READS = re.compile(r"rglob\(|\.glob\(|iterdir\(|ls-files|scan_tree\(|store_audit|os\.walk\(")
_ROOTED = re.compile(r"REPO|ROOT|HARNESS|\"harness\"|\"evals\"|\"scripts\"|'harness'|'evals'|'scripts'")


def _selection(extra=NEW):
    files = sorted(set(scope.tracked()) | {extra})
    texts = scope.sources(scope.tracked())
    texts[extra] = "X = 1\n"
    tests = {p for p in files if scope.is_test(p)}
    chosen, _ = scope.select([extra], texts, tests, files)
    return chosen, texts


def test_one_new_module_selects_the_seam_ratchet_and_the_gauntlet_detectors():
    chosen, _ = _selection()
    assert chosen is not None and {SEAM, DETECTORS} <= set(chosen)


def test_one_new_module_selects_the_ratchets_that_scan_through_the_gauntlet_scanners():
    chosen, _ = _selection()
    assert set(SCANNERS) <= set(chosen)


def test_every_marked_ratchet_is_a_real_test_file():
    marked = scope.marked(scope.sources(scope.tracked()))
    assert marked and [t for t in marked if not (REPO / t).is_file()] == []


def test_every_test_that_reads_the_code_tree_is_selected_for_a_new_module_or_says_why_not():
    chosen, texts = _selection()
    missing = []
    for rel, text in sorted(texts.items()):
        if not scope.is_test(rel) or rel in chosen or rel in EXEMPT:
            continue
        if any("store_audit" in line or (_READS.search(line) and _ROOTED.search(line) and "tmp" not in line)
               for line in text.splitlines()):
            missing.append(rel)
    assert not missing, (f"{missing} read the code tree but a new module does not select them: set WHOLE_REPO = True "
                         "at module level, or add each to EXEMPT with the reason")
    assert [t for t in EXEMPT if t in chosen or not (REPO / t).is_file()] == [], "EXEMPT names a selected or missing file"


def test_the_marker_is_read_from_a_module_level_assignment_only():
    texts = {"tests/test_a.py": "WHOLE_REPO = True\n", "tests/test_b.py": "def f():\n    WHOLE_REPO = True\n",
             "tests/test_c.py": "WHOLE_REPO = False\n", "harness/x.py": "WHOLE_REPO = True\n"}
    assert scope.marked(texts) == {"tests/test_a.py"}
