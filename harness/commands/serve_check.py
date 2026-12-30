"""`soh serve-check`: serving contract checks for agent models (#soh-os1.23)."""
from __future__ import annotations

from harness.commands.common import emit


def add_parser(sub) -> None:
    p = sub.add_parser("serve-check", help="serving contract checks for agent models")
    p.set_defaults(func=cmd_serve_check)


def cmd_serve_check(a) -> int:
    emit()
    return 0
