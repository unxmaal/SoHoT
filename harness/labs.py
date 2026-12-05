"""Top labs' model releases read as a discovery feed (#2287)."""
from __future__ import annotations

import time
from datetime import datetime, timezone

SOURCE = "top-labs"
KIND = "labs"
API = "https://huggingface.co/api/models"
#: Hub organisations whose releases are read directly; a contender from one of them is sighted whatever the popularity feeds rank.
LABS = ("Qwen", "deepseek-ai", "moonshotai", "zai-org", "google", "meta-llama", "mistralai", "openai", "nvidia",
        "microsoft", "ornith-ai", "thinkingmachines", "MiniMaxAI", "LiquidAI", "allenai", "ibm-granite")
#: Days back a release counts as new, and repos read per lab, newest first.
LOOKBACK_DAYS = 21
PER_LAB = 40
TASKS = ("text-generation", "image-text-to-text")


def _get_json(url: str, params: dict | None = None):
    from harness import ratelimit
    return ratelimit.get_json(url, params)


def _age_days(created: str, now: float) -> float:
    try:
        when = datetime.fromisoformat(created.replace("Z", "+00:00")).astimezone(timezone.utc).timestamp()
    except ValueError:
        return float("inf")
    return (now - when) / 86400.0


def releases(lab: str, get, now: float) -> list:
    """The lab's newest base text models inside the lookback, as sightings; a re-quantisation by the lab is not a release."""
    from harness import memory_store as ms
    from harness.quants import FORMAT_SUFFIX
    from harness import cuts
    out, old = [], 0
    for m in get(API, {"author": lab, "sort": "createdAt", "direction": -1, "limit": PER_LAB}):
        repo = m.get("id") or ""
        if m.get("pipeline_tag") not in TASKS or FORMAT_SUFFIX.search(repo.rsplit("/", 1)[-1]):
            continue
        if _age_days(m.get("createdAt") or "", now) > LOOKBACK_DAYS:
            old += 1
            continue
        out.append(ms.Seen(name=repo, source=SOURCE, url=f"https://huggingface.co/{repo}", why=f"released by {lab}",
                           relevance=3, kind="weights", registry=ms.HUGGINGFACE, resolved=repo, category=ms.MODEL))
    if old:
        cuts.cut("top_labs_lookback_days", f"{lab}: releases older than the lookback", kept=len(out), dropped=old)
    return out


def sweep(conn, get=None, now: float | None = None, force: bool = False) -> list:
    """Read each lab's newest releases once per discovery interval and record each as a sighting."""
    from harness import benchmarks, memory_store as ms, ratelimit
    get = get or _get_json
    now = time.time() if now is None else float(now)
    if not benchmarks._due(conn, SOURCE, now, force):
        return []
    out = []
    for lab in LABS:
        try:
            found = releases(lab, get, now)
        except ratelimit.RateLimited as exc:
            ms.record_source(conn, SOURCE, kind=KIND, deferred=True, error=str(exc), at=now)
            return out
        except Exception as exc:  # noqa: BLE001
            ms.record_source(conn, SOURCE, kind=KIND, ok=False, error=f"{lab}: {exc}", at=now)
            return out
        for seen in found:
            ms.record(conn, seen, at=now)
        out += found
    ms.record_source(conn, SOURCE, kind=KIND, url=API, at=now)
    return out
