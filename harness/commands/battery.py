"""`soh battery`: pi agent battery: fixture tasks run by pi on each agent model, graded by outside checks (#soh-os1.57)."""
from __future__ import annotations

from harness.commands.common import emit


def add_parser(sub) -> None:
    p = sub.add_parser("battery", help="pi agent battery: fixture tasks run by pi on each agent model, graded by outside checks")
    p.set_defaults(func=cmd_battery)


def cmd_battery(a) -> int:
    emit()
    return 0
