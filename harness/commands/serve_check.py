"""`soh serve-check`: serving contract checks for agent models (#soh-os1.23)."""
from __future__ import annotations

import json
from dataclasses import asdict
from datetime import datetime, timezone

from harness import agent_models, completion, gateway_key, paths, serve_check
from harness.commands.common import emit


def add_parser(sub) -> None:
    p = sub.add_parser("serve-check", help="serving contract checks for agent models")
    p.add_argument("model")
    p.add_argument("--base", default="")
    p.add_argument("--ctx", type=int, default=0)
    p.set_defaults(func=cmd_serve_check)


def cmd_serve_check(a) -> int:
    ctx = a.ctx
    if not ctx:
        try:
            ctx = agent_models.by_name(a.model).ctx
        except KeyError:
            print(f"unknown agent model {a.model!r}; pass --ctx")
            return 2
    base = a.base or completion.gateway_url()
    checks = serve_check.run_all(serve_check.Client(base, gateway_key.key()), a.model, ctx)
    for c in checks:
        print(f"{'ok' if c.ok else 'FAIL' if c.gating else 'note'} {c.name}: {c.detail}")
    now = datetime.now(timezone.utc)
    ok = serve_check.verdict(checks)
    out = paths.home() / "out" / "serve-check" / f"{a.model}-{now.strftime('%Y%m%dT%H%M%SZ')}.json"
    out.parent.mkdir(parents=True, exist_ok=True)
    record = {"model": a.model, "base": base, "ctx": ctx, "at": now.isoformat(), "verdict": ok,
              "checks": [asdict(c) for c in checks]}
    out.write_text(json.dumps(record), encoding="utf-8")
    emit(ok=ok, path=str(out), **record)
    return 0 if ok else 1
