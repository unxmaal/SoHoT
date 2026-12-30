"""A tiny in-memory order book."""
from __future__ import annotations

ORDERS: dict[str, dict] = {}


def validate(order: dict) -> None:
    if not order.get("id"):
        raise ValueError("order id is required")
    if order.get("qty", 0) <= 0:
        raise ValueError("qty must be positive")


def create_order(order: dict) -> dict:
    if not order.get("id"):
        raise ValueError("order id is required")
    if order.get("qty", 0) <= 0:
        raise ValueError("qty must be positive")
    ORDERS[order["id"]] = dict(order)
    return ORDERS[order["id"]]


def update_order(order: dict) -> dict:
    if not order.get("id"):
        raise ValueError("order id is required")
    if order.get("qty", 0) <= 0:
        raise ValueError("qty must be positive")
    if order["id"] not in ORDERS:
        raise KeyError(order["id"])
    ORDERS[order["id"]].update(order)
    return ORDERS[order["id"]]
