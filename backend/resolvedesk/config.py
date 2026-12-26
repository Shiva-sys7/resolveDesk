import os
from dataclasses import dataclass, field


def _env(name: str, default: str) -> str:
    return os.environ.get(name) or default


DEV_SECRET = "dev-only-change-me"


@dataclass(frozen=True)
class Settings:
    env: str = field(default_factory=lambda: _env("RESOLVEDESK_ENV", "dev"))
    database_url: str = field(
        default_factory=lambda: _env(
            "DATABASE_URL", "postgresql://resolve:resolve@localhost:5432/resolve"
        )
    )
    provider: str = field(default_factory=lambda: _env("PROVIDER", "baseline"))
    model: str = field(default_factory=lambda: _env("CLAUDE_MODEL", "claude-sonnet-5-6"))
    effort: str = field(default_factory=lambda: _env("CLAUDE_EFFORT", "low"))
    operator_token: str = field(default_factory=lambda: _env("OPERATOR_TOKEN", DEV_SECRET))
    webhook_secret: str = field(default_factory=lambda: _env("WEBHOOK_SECRET", DEV_SECRET))
    worker_threads: int = field(default_factory=lambda: int(_env("WORKER_THREADS", "4")))
    lease_seconds: float = field(default_factory=lambda: float(_env("LEASE_SECONDS", "120")))
    max_attempts: int = field(default_factory=lambda: int(_env("MAX_ATTEMPTS", "3")))
    # Lets the load test imitate a slow model without paying for one.
    baseline_latency_ms: int = field(default_factory=lambda: int(_env("BASELINE_LATENCY_MS", "0")))

    def check(self) -> None:
        if self.env == "production" and DEV_SECRET in (self.operator_token, self.webhook_secret):
            raise RuntimeError("Set OPERATOR_TOKEN and WEBHOOK_SECRET in production")


def settings() -> Settings:
    s = Settings()
    s.check()
    return s
