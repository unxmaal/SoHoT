"""`soh code-anchor`: The code screen's anchor subset: cases picked from stored per-model results, validated leave-one-model-out (#2288)."""
from __future__ import annotations

import json
from pathlib import Path

from harness.commands.common import emit, err, note


def add_parser(sub) -> None:
    p = sub.add_parser("code-anchor", help="The code screen's anchor subset: extract the stored results (read-only), validate leave-one-model-out, write the anchors")
    p.add_argument("action", choices=["extract", "validate", "anchors"],
                   help="extract: write the fixture from the store; validate: print the table; anchors: write the subset and its validation")
    p.add_argument("--fixture", default="", help="the fixture file (default: the committed one)")
    p.add_argument("--n", type=int, default=0, help="subset size (default: code anchor cases)")
    p.set_defaults(func=cmd_code_anchor)


def table(report: dict) -> str:
    lines = [f"{report['models']} full-run models over {report['cases']} core holdout cases; error bar {report['error_bar']}"]
    for k, s in sorted(report["sizes"].items()):
        lines.append(f"  n={k:<3} max error {s['max_error_mean']:.4f} (rasch {s['max_error_irt']:.4f}), tau {s['tau_mean']:.3f}, "
                     f"inversions {len(s['inversions_mean'])}, random subset median {s['random_max_error_median']:.4f} "
                     f"p90 {s['random_max_error_p90']:.4f}")
    return "\n".join(lines)


def cmd_code_anchor(a) -> int:
    from evals import code_anchor
    path = Path(a.fixture) if a.fixture else code_anchor.FIXTURE
    n = a.n or code_anchor.CASES
    if a.action == "extract":
        from harness import store
        got = code_anchor.extract(store.open_ro())
        path.write_text(json.dumps(got, sort_keys=True, separators=(",", ":")) + "\n", encoding="utf-8")
        note(f"{len(got['cells'])} models, {len(got['core'])} core cases -> {path}")
        emit(True, models=len(got["cells"]), core=len(got["core"]))
        return 0
    if not path.is_file():
        return err(f"no fixture at {path}; run soh code-anchor extract")
    fixture = code_anchor.load_fixture(path)
    if a.action == "validate":
        report = code_anchor.validate(fixture["cells"], n)
        note(table(report))
        emit(code_anchor.passes(report, n), report=report)
        return 0 if code_anchor.passes(report, n) else 1
    got = code_anchor.make_anchors(fixture, n)
    code_anchor.ANCHORS.write_text(json.dumps(got, indent=1) + "\n", encoding="utf-8")
    note(f"{got['n']} anchors, validation {'PASSED' if got['validation']['passed'] else 'FAILED'}: {got['validation']}")
    emit(got["validation"]["passed"], **got["validation"])
    return 0
