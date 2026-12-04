"""The same two candidates on the synthetic holdout and the real-work split, with the per-case agreement between them (#2289).

    uv run python -m evals.split_agreement HOLDOUT_RESULTS.json REAL_RESULTS.json --incumbent A --challenger B
"""
from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

from harness import holdout, paired


def _verdicts(rows: list[dict], candidate: str) -> dict:
    """base case id -> passed (at least half its draws pass); a case with no judged draw is left out."""
    out = {}
    for case, draws in paired.draws(rows, candidate).items():
        judged = [d for d in draws if d is not None]
        if judged:
            out[holdout.base_id(case)] = 2 * sum(1 for d in judged if d) >= len(judged)
    return out


def side(rows: list[dict], incumbent: str, challenger: str) -> dict:
    """One split's table row: pass rates, the paired verdict, and where the two candidates disagree case by case."""
    a, b = _verdicts(rows, incumbent), _verdicts(rows, challenger)
    both = sorted(set(a) & set(b))
    cell = paired.head_to_head(rows, incumbent, challenger)
    split = [c for c in both if a[c] != b[c]]
    return {"cases": len(both), "incumbent": _rate(a, both), "challenger": _rate(b, both),
            "gained": cell.gained, "lost": cell.lost, "p": round(cell.p, 4), "verdict": cell.verdict,
            "agreement": round(1 - len(split) / len(both), 4) if both else None,
            "disagree": split}


def _rate(verdicts: dict, cases: list) -> float | None:
    return round(sum(1 for c in cases if verdicts[c]) / len(cases), 4) if cases else None


def report(synthetic: list[dict], real: list[dict], incumbent: str, challenger: str) -> dict:
    """Both splits, and whether the challenger's gain or loss points the same way on each."""
    got = {"synthetic": side(synthetic, incumbent, challenger), "real": side(real, incumbent, challenger)}
    way = [(s["challenger"] or 0) - (s["incumbent"] or 0) for s in got.values()]
    got["same_direction"] = (way[0] > 0) == (way[1] > 0) and (way[0] < 0) == (way[1] < 0)
    return got


def load(path) -> list[dict]:
    return list(json.loads(Path(path).read_text(encoding="utf-8")).get("rows") or [])


def render(got: dict, incumbent: str, challenger: str) -> str:
    lines = [f"{'split':<10}{'cases':>6}{incumbent[:14]:>16}{challenger[:14]:>16}{'gained':>8}{'lost':>6}{'p':>8}{'agree':>8}  verdict"]
    for name in ("synthetic", "real"):
        s = got[name]
        lines.append(f"{name:<10}{s['cases']:>6}{_fmt(s['incumbent']):>16}{_fmt(s['challenger']):>16}{s['gained']:>8}{s['lost']:>6}"
                     f"{s['p']:>8}{_fmt(s['agreement']):>8}  {s['verdict']}")
    lines.append("same direction on both splits: " + ("yes" if got["same_direction"] else "no"))
    for name in ("synthetic", "real"):
        lines.append(f"{name} cases where the two differ: {', '.join(got[name]['disagree']) or 'none'}")
    return "\n".join(lines)


def _fmt(v) -> str:
    return "-" if v is None else f"{v:.3f}"


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(prog="python -m evals.split_agreement", description=__doc__.splitlines()[0])
    ap.add_argument("synthetic", help="results.json of a --split holdout run holding both candidates")
    ap.add_argument("real", help="results.json of a --split real run holding both candidates")
    ap.add_argument("--incumbent", required=True)
    ap.add_argument("--challenger", required=True)
    ap.add_argument("--json", action="store_true", help="print the report as JSON")
    args = ap.parse_args(argv)
    got = report(load(args.synthetic), load(args.real), args.incumbent, args.challenger)
    print(json.dumps(got, indent=2) if args.json else render(got, args.incumbent, args.challenger))
    return 0 if got["synthetic"]["cases"] and got["real"]["cases"] else 1


if __name__ == "__main__":
    sys.exit(main())
