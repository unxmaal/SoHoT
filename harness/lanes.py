"""One definition of what a lane is, because there were four.

Four modules each decided the set of lanes independently and no two agreed:

    discover.LANES          image stt svg text tts video
    screen.LANE_CANDIDATES  image stt code tts
    rank.LANE_PRIORITY      image code web svg video
    evals/cases/*           image stt svg code tts video web extract

`image` was the only lane in all four, so one lane of five could travel the
whole ladder. `code` could be measured and screened and not searched for;
`web` could be measured and nothing else; `svg` could be searched for and not
screened. Issue #207.

These are four genuinely different questions -- what can be searched for, what
can be screened, what is wanted, what can be measured -- so the fix is not one
table. It is one NAMING, here, plus a test that every table covers it.
"""
from __future__ import annotations

from pathlib import Path

#: Every lane, in the priority order this harness was given, then the ones
#: nobody asked for. A directory under evals/cases must exist for each, and
#: tests/test_harness_lanes.py asserts it.
#:
#: `music` is APPENDED rather than inserted. The five before it were ranked
#: explicitly; music was asked for later and has never been ranked against
#: them, so it is wanted and it is wanted last until somebody says otherwise.
#: Issue #237.
#: `decide` is appended the same way: asked for 2026-10-06 to measure
#: Bespoke-Nimble-9B against its baselines, never ranked against the rest. #423.
#: `agent` is appended the same way: a model as opencode and Claude Code use it,
#: tool calls over a repo, asked for 2026-10-06. #474.
#: `ocr`, `retrieval` and `pii` are appended the same way: approved 2026-10-07 once three
#: models from three publishers recurred. #562, #563, #564.
#: `claims` is appended the same way: infovore's claim extraction, asked for 2026-10-08. #654.
#: `repo` is appended the same way: one diff against a real repository's commit, 2026-10-16. #887.
WANTED = ("image", "code", "web", "svg", "video", "music", "decide", "agent", "ocr",
          "retrieval", "pii", "claims", "repo")

#: Measured here, and not on the wanted list. `extract` has more cases than any
#: lane but stt and is a text job; stt and tts have the most measurement
#: history in the project and the person this harness is for does not want them
#: ranked ahead of the five above.
UNWANTED = ("extract", "stt", "tts")

#: Eval lanes discovery never searches or screens for: their cases need an app installed by hand (#1209) or film copies only this machine holds (#1207), or the lane runs named engines only (#1208).
BY_HAND = ("craft", "vision", "shots")
#: lane_source of a lane a screen's own load failure chose; a card read later never moves it back. #1282.
SCREENED_SOURCE = "screen"

ALL = WANTED + UNWANTED

#: Old name -> the name that survives. `text` and `code` were the same lane:
#: discover.py wrote `text` (10 proposals) and inspect.PIPELINE_LANES mapped
#: `text-generation` to `code` (38 proposals). rank.lane_of then discarded
#: `text` as laneless, so half the lane was silently dropped from the queue.
#:
#: `all` is a SOURCE's coverage claim, never a candidate's lane, and recording
#: it as one put 243 of 323 proposals in a lane that does not exist.
ALIASES = {"text": "code", "all": ""}

#: lane -> (why it is not run here, what would change that). A PARKED lane is
#: a DECISION, not a gap, and the difference is the whole point of this table:
#: `unverified` says nobody has got round to it and invites somebody to,
#: whereas parked says somebody looked and chose, and names the condition
#: under which the choice expires.
#: Read from parked_lanes.toml, the one switch every consumer reads. #2465.
PARKED: dict[str, tuple[str, str]] = {}
PARKED_FILE = Path(__file__).with_name("parked_lanes.toml")


def load_parked(path=None) -> dict[str, tuple[str, str]]:
    """The parked lanes of the toml file, lane -> (why, until); ValueError naming a stray lane or a line with no why."""
    import tomllib
    file = Path(path or PARKED_FILE)
    got = tomllib.loads(file.read_text(encoding="utf-8"))
    stray = [str(k) for k in got if k not in ALL]
    if stray:
        raise ValueError(f"{file.name} names {', '.join(stray)}; the lanes are {', '.join(ALL)}")
    out = {}
    for lane, v in got.items():
        if not isinstance(v, dict) or not str(v.get("why") or "").strip():
            raise ValueError(f"{file.name}: {lane} needs a `why`")
        out[lane] = (str(v["why"]).strip(), str(v.get("until") or "").strip())
    return out


PARKED.update(load_parked())


def parked(lane) -> tuple[str, str]:
    """(why, until) for a parked lane, or ("", "") for one that is not."""
    return PARKED.get(canonical(lane), ("", ""))


def is_parked(lane) -> bool:
    return bool(parked(lane)[0])


#: lane -> the lane whose adopted model it serves, read from lane_follows.toml, the one switch every consumer reads. #2463.
FOLLOWS: dict[str, str] = {}
FOLLOWS_FILE = Path(__file__).with_name("lane_follows.toml")


def load_follows(path=None) -> dict[str, str]:
    """lane -> the lane it follows, from the toml file; ValueError for a stray lane, a missing `why`, a chain or a lane that follows itself."""
    import tomllib
    file = Path(path or FOLLOWS_FILE)
    got = tomllib.loads(file.read_text(encoding="utf-8"))
    out = {}
    for lane, v in got.items():
        target = str(v.get("follows") or "").strip() if isinstance(v, dict) else ""
        if lane not in ALL or target not in ALL:
            raise ValueError(f"{file.name}: {lane} follows {target or '(nothing)'}; the lanes are {', '.join(ALL)}")
        if not str(v.get("why") or "").strip():
            raise ValueError(f"{file.name}: {lane} needs a `why`")
        out[lane] = target
    chained = [lane for lane, t in out.items() if t == lane or t in out]
    if chained:
        raise ValueError(f"{file.name}: {', '.join(chained)} follow a lane that follows, or themselves")
    return out


FOLLOWS.update(load_follows())


def follows(lane) -> str:
    """The lane `lane` serves the model of, "" for a lane that serves its own."""
    return FOLLOWS.get(canonical(lane), "")


def followers(target) -> list[str]:
    """The lanes that follow `target`, in lane order."""
    return [n for n in ALL if FOLLOWS.get(n) == canonical(target)]


def closed(lane) -> tuple[str, str]:
    """(why, until) while a lane takes no challenger: parked, or following another lane's model; ("", "") otherwise."""
    why, until = parked(lane)
    if why:
        return why, until
    target = follows(lane)
    return (f"it serves the {target} lane's model", f"{target} adopts another") if target else ("", "")


def is_closed(lane) -> bool:
    return bool(closed(lane)[0])


def closed_says(lane) -> str:
    """One clause for why a lane takes no challenger, naming parking or the lane it follows."""
    name = canonical(lane)
    if is_parked(name):
        return f"the {name} lane is parked: {parked(name)[0]}"
    return f"the {name} lane follows the {follows(name)} lane: it serves that lane's model"


def active(names) -> list[str]:
    """`names` less the parked lanes, in order."""
    return [n for n in names if not is_parked(n)]


def parked_line(names=None) -> str:
    """One line naming each parked lane of `names` (default every lane), or "" with none."""
    got = [n for n in (ALL if names is None else names) if is_parked(n)]
    return "parked: " + ", ".join(got) if got else ""


#: Lanes a text model serves through mlx_lm.server, which takes the request's
#: `model` as a live repo id and swaps to it. One prompt, one completion, a
#: structural check on the output. The four differ in what they ask for and not
#: in what runs them, which is why they can share both a registry query and a
#: candidate spec.
#: `agent` is served by the same text model through the same route; its runner
#: is a tool loop rather than one completion, chosen by modality in evals.run. #474.
TEXT_SERVED = ("code", "web", "svg", "extract", "agent", "repo")

#: Lanes whose GGUF-only repo is linked into llama-server's router: decide needs its schema enforced. #583.
GGUF_SERVED = (*TEXT_SERVED, "decide", "claims")

#: Lanes whose winner no program can pick, so a person does. Not a failure to
#: find the right metric: per the 2026 literature there is no per-clip
#: style-similarity metric at all, FAD is distributional and cannot score one
#: clip, and human preference studies are the field's ground truth. This
#: project reached the same wall three times before naming it -- cover
#: similarity (#272), musical quality (KNOWLEDGE #154), and svg aesthetics
#: (KNOWLEDGE #108, "no check can see that OmniSVG's gear is a better-looking
#: gear"). Issue #273.
#:
#: A lane here still runs every programmatic check it has. `music` keeps its
#: sung-lyric WER and its duration adherence; what it gains is a verdict for
#: the part those cannot see.
HUMAN_JUDGED = ("music", "svg")


def human_judged(lane) -> bool:
    """Whether this lane's winner is decided by a person."""
    return canonical(lane) in HUMAN_JUDGED


#: Lanes whose output a metric cannot rate as better: a holdout win waits for the owner's blind picks. #2183.
PERCEPTUAL = ("image", "music", "video", "tts")


def perceptual(lane) -> bool:
    return canonical(lane) in PERCEPTUAL


def canonical(lane) -> str:
    """The surviving name for `lane`. Empty means no lane at all."""
    got = (lane or "").strip().lower()
    return ALIASES.get(got, got)


def known(lane) -> bool:
    """Is this a lane the harness has a name for?"""
    return canonical(lane) in ALL


#: Words in a proposal's own prose that name a lane. Read only when the
#: registry said nothing, because a model card's `pipeline_tag` is the
#: publisher's own answer and this is a guess at it.
#:
#: DELIBERATELY CONSERVATIVE, and the negative control is the point: of 394
#: laneless sightings, 285 carry no lane word at all, and a pattern set that
#: routed those would be worse than the empty lane it replaced. So a term has
#: to name the OUTPUT, not the topic. `model`, `local`, `fast`, `mlx` and
#: `quantized` appear in most of the 285 and are in none of these patterns.
_PROSE = {
    # The model families are here because a card that says "SDXL" or "FLUX"
    # names its output modality as plainly as the word "image" does, and the
    # feeds talk in family names. Kept short and checked against the negative
    # control: adding them moved it by two rows.
    "image": r"\b(images?|photos?|pictures?|txt2img|text[- ]to[- ]image|"
             r"inpaint\w*|upscal\w+|diffusion|sdxl|sd1\.5|flux)\b",
    "video": r"\b(videos?|animat\w+|keyframes?|text[- ]to[- ]video)\b",
    "svg": r"\b(svg|vector graphics?|vectoriz\w+)\b",
    "web": r"\b(web ?pages?|websites?|html|css|front[- ]?end)\b",
    "tts": r"\b(text[- ]to[- ]speech|tts|speech synthesis|voice clon\w+|"
           r"narrat\w+)\b",
    "stt": r"\b(transcri\w+|speech recognition|asr|dictation)\b",
    "code": r"\b(code|coding|programming|language model|llms?|chat|"
            r"instruct\w*|reasoning|agentic|tokens?)\b",
    # Names the OUTPUT, like the rest of this table. `audio` is deliberately
    # absent: it covers tts, stt and music at once, so it would route speech
    # models into the music lane.
    "music": r"\b(music|songs?|instrumentals?|text[- ]to[- ]music|"
             r"music generation|lyrics)\b",
    # A typed decision over a schema. Not bare "classification": image and
    # audio classifiers say that too.
    "decide": r"\b(typed decisions?|decision models?|structured[- ]prediction|"
              r"text[- ]classif\w+)\b",
    "ocr": r"\b(ocr|optical character recognition|text recognition)\b",
    # Not bare "retrieval": a text model's card says retrieval-augmented generation.
    "retrieval": r"\b(re-?rank\w*|dense retrieval|passage retrieval|document retrieval)\b",
    "pii": r"\b(pii|personally identifiable|privacy filter|de-?identif\w+|anonymi[sz]\w+)\b",
}


def from_prose(text) -> str:
    """The one lane this prose names, or "" when it names none or several.

    AMBIGUITY IS NOT A TIEBREAK. "Juggles a million tokens of text, images and
    video" names three lanes and the honest answer is that a person has to
    read it. Returning the first match would put a video model in the code
    lane, and a wrong lane costs a download and a screen that answers nothing,
    where an empty one costs a line in `lh discover --wanted`.
    """
    import re
    got = [lane for lane, pattern in _PROSE.items()
           if re.search(pattern, str(text or ""), re.I)]
    return got[0] if len(got) == 1 else ""


def testable_in(lane) -> tuple[str, ...]:
    """Every lane a candidate of `lane` can be screened and measured in.

    ONE TEXT MODEL SERVES FOUR LANES. code, web, svg and extract differ in
    what they ask for, not in what runs them: `lh svg` and `lh web` have
    always resolved to the same Qwen the code lane serves, and the svg lane's
    own three-way found a general model writing markup beating both dedicated
    text-to-SVG models (issue #3).

    A proposal carries ONE lane string, so a text candidate was filed under
    `code` and the web and svg lanes read as having zero candidates when they
    had 103. That looked like a reach problem -- no source discusses web page
    design -- and reporting it as one would have sent somebody hunting for
    feeds that do not exist. #207.
    """
    got = canonical(lane)
    if not got:
        return ()
    if got in TEXT_SERVED:
        return (*TEXT_SERVED, *(("claims",) if got == "extract" else ()))
    return (got, "claims") if got == "decide" else (got,)


def serves(candidate_lane, target_lane) -> bool:
    """Can a candidate filed under `candidate_lane` run `target_lane`'s cases?"""
    return canonical(target_lane) in testable_in(candidate_lane)



#: The lanes that carry delegated work, the most work served first. #2033.
WORK = ("extract", "claims", "decide", "code")


#: Every lane an unscoped measure plans a survivor in beyond its filed one, the work lanes first. #2233.
ALSO = (*WORK, "agent", "web", "svg")


def also_in(lane) -> tuple[str, ...]:
    """The other lanes a candidate filed under work lane `lane` is measured in too; a dedicated svg or web model is not one. #2033, #2233."""
    got = canonical(lane)
    return tuple(w for w in ALSO if w != got and serves(got, w)) if got in WORK else ()


#: Not lanes: where a technique goes when it names a text model or a serving system but no lane's task. #631.
SERVING = "serving"
GENERAL = "general"

# A technique is code only on evidence of the task; "Code is available at" is in most abstracts. #631.
_CODE_TASK = (r"\b(?:code\s+(?:generation|completion|repair|writing|llms?|models?|language\s+models?|"
              r"agents?|tasks?|assistants?|benchmarks?)|(?:generating|synthesi[sz]ing)\s+(?:code|programs?)|"
              r"program\s+(?:repair|synthesis)|bug[-_ ]?fix\w*|fixing\s+bugs|unit\s+tests?|"
              r"test\s+generation|software\s+engineering|swe-?bench|"
              r"coding\s+(?:agents?|tasks?|assistants?|benchmarks?|models?)|competitive\s+programming|"
              r"repository-level|code-writing|text-to-sql|humaneval|mbpp|livecodebench)\b")
_SERVING = (r"\b(?:serving|kv[-_ ]?cache|speculative\s+decoding|prefill|batched\s+decoding|"
            r"continuous\s+batching|expert\s+(?:pruning|offloading|parallelism)|paged\s+attention|"
            r"inference\s+engines?)\b")
_GENERAL = (r"\b(?:language\s+models?|llms?|chat|instruct\w*|reasoning|agentic|"
            r"decoder-only|tokeni[sz]\w+)\b")


def technique_route(title, summary="") -> str:
    """A lane, SERVING, GENERAL or "" (unrouted): the title alone first, then with the summary. #631."""
    import re
    both = f"{title or ''} {summary or ''}"
    for text in (str(title or ""), both):
        got = [lane for lane, pattern in _PROSE.items()
               if lane != "code" and re.search(pattern, text, re.I)]
        if len(got) == 1:
            return got[0]
        if re.search(_CODE_TASK, text, re.I):
            return "code"
    if re.search(_SERVING, both, re.I):
        return SERVING
    if re.search(_GENERAL, both, re.I):
        return GENERAL
    return ""
