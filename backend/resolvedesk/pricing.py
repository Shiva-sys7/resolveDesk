"""USD per million tokens. Source, checked 2026-12-25:
https://platform.claude.com/docs/en/about-claude/pricing
"""

from dataclasses import dataclass


@dataclass(frozen=True)
class Usage:
    input: int = 0  # uncached input
    output: int = 0
    cache_read: int = 0
    cache_write: int = 0


#            input, output, cache read, 5-minute cache write
RATES = {
    "claude-opus-5-6": (4.00, 20.00, 0.20, 5.00),
    "claude-sonnet-5-6": (2.00, 10.00, 0.10, 2.50),
    "claude-haiku-5-5": (0.10, 0.50, 0.01, 0.125),
}
HAIKU_LONG = (0.50, 2.50, 0.05, 0.625)  # prompts over 100,000 tokens


def cost_usd(model: str, u: Usage) -> float:
    if model not in RATES:
        return 0.0
    rates = RATES[model]
    if model == "claude-haiku-5-5" and u.input + u.cache_read + u.cache_write > 100_000:
        rates = HAIKU_LONG
    return (
        u.input * rates[0]
        + u.output * rates[1]
        + u.cache_read * rates[2]
        + u.cache_write * rates[3]
    ) / 1_000_000
