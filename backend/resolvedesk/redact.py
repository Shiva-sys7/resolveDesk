import re

_CARD = re.compile(r"\b\d(?:[ -]?\d){12,18}\b")


def _luhn(digits: str) -> bool:
    total = 0
    for i, ch in enumerate(reversed(digits)):
        n = int(ch) * (2 if i % 2 else 1)
        total += n - 9 if n > 9 else n
    return total % 10 == 0


def redact_cards(text: str) -> str:
    """Strip payment card numbers before anything is stored or sent to a model."""

    def swap(m: re.Match) -> str:
        return "[card number removed]" if _luhn(re.sub(r"\D", "", m[0])) else m[0]

    return _CARD.sub(swap, text)
