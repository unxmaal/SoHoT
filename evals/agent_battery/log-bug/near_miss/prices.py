"""Price parsing for the checkout service."""


def parse_price(text: str) -> float | None:
    cleaned = text.strip()
    if cleaned.startswith("$"):
        cleaned = cleaned[1:]
    try:
        return float(cleaned)
    except ValueError:
        return None


def total(prices: list[str]) -> float:
    return round(sum(parse_price(p) or 0.0 for p in prices), 2)
