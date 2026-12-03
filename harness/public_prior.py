"""A public-evidence prior before fetch: published coding scores, a size ratio learned from stored verdicts, lineage; one function with an owner override (#2287)."""
from __future__ import annotations

import json
import re
from dataclasses import dataclass, field
from pathlib import Path

SNAPSHOT = Path(__file__).with_name("public_scores.json")
LANE = "code"
#: Points of a published coding score a candidate may trail the incumbent by and still be fetched.
SCORE_MARGIN = 8.0
#: A candidate at or above this share of the incumbent's parameters is never refused on size.
SIZE_CEILING = 0.5
#: Stored paired losses within a factor of 2 of the candidate's size, with no win at or below it, before size refuses.
MIN_LOSSES = 5
SCORE, LINEAGE, SIZE = "score", "lineage", "size"
_QUANT = re.compile(r"(-(gguf|mlx|awq|gptq|fp8|nvfp4|mxfp4|[0-9]+bit|bf16|q[0-9]\w*|a[0-9]+(\.[0-9]+)?b))+$", re.I)
_LOOK = re.compile(r"(\d+) gained(?: against |, )(\d+) lost")
_CLAIM = re.compile(r"livecodebench|humaneval|mbpp|swe-?bench|aider|evalplus|bigcodebench|terminal-?bench", re.I)


@dataclass
class Verdict:
    refuse: bool = False
    tier: str = ""
    why: str = ""
    overridden: bool = False

    def said(self) -> str:
        return f"{self.tier}: {self.why}" if self.tier else ""


@dataclass
class Context:
    incumbent: str = ""
    scores: dict = field(default_factory=dict)
    #: (name, size ratio to the incumbent, won or looked ahead of it) per stored paired verdict in the lane.
    trials: list = field(default_factory=list)
    standing: object = None
    as_of: str = ""

    def without(self, name: str) -> "Context":
        """This context as it stood before `name`'s own verdicts: for a replay that must not learn from its answer."""
        gone = canon(name)
        return Context(self.incumbent, self.scores, [t for t in self.trials if canon(t[0]) != gone],
                       self.standing, self.as_of)


def canon(name: str) -> str:
    """A model's identity less its owner, runner prefix, format and active-parameter tags: Ornith-1.5-35B-A3B-GGUF is ornith-1.5-35b."""
    base = (name or "").strip().rsplit("/", 1)[-1].rsplit(":", 1)[-1]
    return _QUANT.sub("", base).lower()


def snapshot(path: Path | None = None) -> dict:
    return json.loads((path or SNAPSHOT).read_text(encoding="utf-8"))


def context(conn, lane: str = LANE, *, scores: dict | None = None) -> Context:
    """The incumbent, the snapshot, and the stored paired verdicts in `lane`, read once for a whole pass."""
    from harness import family, rank, reasons
    from harness.adopt import TIER
    snap = scores if scores is not None else snapshot()
    ctx = Context(scores=snap.get("benchmarks", {}), as_of=snap.get("as_of", ""))
    ctx.incumbent = rank.incumbents(conn).get(lane, "")
    ctx.standing = family.standing(conn)
    inc = rank.params_b(ctx.incumbent)
    for r in conn.execute(
            "SELECT p.name, v.outcome, v.detail FROM verdicts v JOIN proposals p ON p.id = v.proposal_id "
            "WHERE v.tier = ? AND COALESCE(NULLIF(v.lane, ''), p.lane) = ? AND v.reason = ? AND v.outcome IN ('measured', 'declined') "
            "ORDER BY v.id", (TIER, lane, reasons.CANDIDATE)):
        size = rank.params_b(r[0])
        if inc and size:
            ahead = _LOOK.search(r[2] or "")
            ctx.trials.append((r[0], size / inc, r[1] == "measured" or bool(ahead and int(ahead[1]) > int(ahead[2]))))
    return ctx


def _parents(row: dict) -> list[tuple[str, str]]:
    return [(str(p[0]), str(p[1]) if len(p) > 1 else "") if isinstance(p, (tuple, list)) else (str(p), "")
            for p in (row.get("parents") or []) if p]


def claims_gain(row: dict) -> str:
    """The coding benchmark the candidate's own card or tags name, or ''."""
    got = _CLAIM.search(f"{row.get('description') or ''} {row.get('card_tags') or ''}")
    return got.group(0) if got else ""


def _score(ctx: Context, row: dict) -> tuple[str, float, str] | None:
    """(benchmark, score, what it is inherited from or '') for the row on a benchmark the incumbent has too."""
    inc = canon(ctx.incumbent)
    own = canon(row.get("resolved") or row["name"])
    heirs = [("", own)] + [(p, canon(p)) for p, kind in _parents(row) if kind == "quantized" or not claims_gain(row)]
    for bench, table in ctx.scores.items():
        if inc not in table:
            continue
        for via, key in heirs:
            if key in table:
                return bench, float(table[key]), via
    return None


def _lineage(ctx: Context, row: dict) -> str:
    """Why the row inherits a base's paired loss in the lane, or ''; a family that ever won there inherits nothing."""
    from harness import family
    st = ctx.standing
    if st is None:
        return ""
    name = row["name"].lower()
    fam = st.of(row, LANE)
    if fam is None or fam.won or claims_gain(row) or family.exempt(row["name"], LANE):
        return ""
    bases = {p.lower() for p, _ in _parents(row)} | ({fam.root.lower()} - {name})
    if not bases:
        return ""
    base_keys = {family.key(b) for b in bases}
    for lost in fam.lost:
        if lost.lower() != name and (lost.lower() in bases or family.key(lost) in base_keys):
            return f"its base {lost} lost the paired gate in {LANE} and its card claims no coding gain"
    return ""


def _size(ctx: Context, row: dict) -> str:
    from harness import rank
    inc, own = rank.params_b(ctx.incumbent), rank.params_b(row["name"])
    if not (inc and own) or own / inc >= SIZE_CEILING:
        return ""
    ratio = own / inc
    if any(won for _, r, won in ctx.trials if r <= ratio * 2):
        return ""
    losses = [1 for _, r, won in ctx.trials if ratio / 2 <= r <= ratio * 2 and not won]
    if len(losses) < MIN_LOSSES:
        return ""
    return (f"{own:g}B is {ratio:.2f}x the incumbent's {inc:g}B, and none of {len(losses)} stored paired losses "
            f"within a factor of 2 of that size, nor any smaller, ever won in {LANE}")


def prior(row: dict, ctx: Context, *, lane: str = LANE, override: bool = False) -> Verdict:
    """Whether a `lane` candidate is worth a fetch on public evidence; `override` passes it and records what would have refused it."""
    from harness import lanes
    if lanes.canonical(lane) != LANE or not ctx.incumbent or canon(row["name"]) == canon(ctx.incumbent):
        return Verdict()
    got = _score(ctx, row)
    refused = Verdict()
    if got:
        bench, score, via = got
        gap = float(ctx.scores[bench][canon(ctx.incumbent)]) - score
        who = f" (inherited from {via})" if via else ""
        if gap < SCORE_MARGIN:
            return Verdict()
        refused = Verdict(True, SCORE, f"published {bench} {score:g}{who} trails the incumbent's "
                          f"{ctx.scores[bench][canon(ctx.incumbent)]:g} by {gap:.1f}, over the {SCORE_MARGIN:g} allowed "
                          f"(snapshot {ctx.as_of})")
    else:
        for tier, found in ((LINEAGE, _lineage(ctx, row)), (SIZE, _size(ctx, row))):
            if found:
                refused = Verdict(True, tier, found)
                break
    if refused.refuse and override:
        return Verdict(False, refused.tier, refused.why, overridden=True)
    return refused


def cut(kind: str, why: str, conn=None) -> None:
    """Record, where the prior is written down, which registered limit decided a refusal."""
    from harness import cuts
    if kind == SCORE:
        cuts.cut("public_prior_score_margin", why, conn=conn)
    elif kind == SIZE:
        cuts.cut("public_prior_size_ceiling", why, conn=conn)
        cuts.cut("public_prior_min_losses", why, conn=conn)
