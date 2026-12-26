import os

from ..config import Settings
from .base import Provider


def make_provider(s: Settings) -> Provider:
    if s.provider == "claude":
        if not os.environ.get("ANTHROPIC_API_KEY"):
            raise RuntimeError("PROVIDER=claude needs ANTHROPIC_API_KEY. Put it in .env")
        from .claude import ClaudeProvider

        return ClaudeProvider(s.model, s.effort)
    if s.provider == "baseline":
        from .baseline import BaselineProvider

        return BaselineProvider(s.baseline_latency_ms)
    raise ValueError(f"Unknown PROVIDER: {s.provider}")
