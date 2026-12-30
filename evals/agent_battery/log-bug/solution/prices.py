"""Price parsing for the checkout service."""


def parse_price(text: str) -> float:
    cleaned = text.strip()
    if cleaned.startswith("$"):
        cleaned = cleaned[1:]
    return float(cleaned.replace(",", ""))


def total(prices: list[str]) -> float:
    return round(sum(parse_price(p) for p in prices), 2)
