import anthropic

from ..pricing import Usage
from .base import ModelTurn, PermanentError, ToolCall


class ClaudeProvider:
    def __init__(self, model: str, effort: str = "low", client: anthropic.Anthropic | None = None):
        self.model = model
        self.effort = effort
        # The SDK retries 408, 409, 429 and 5xx with backoff. The job queue covers longer outages.
        self.client = client or anthropic.Anthropic(max_retries=2, timeout=60)

    def start(self, system: str, tools: list[dict]) -> "ClaudeSession":
        return ClaudeSession(self, system, tools)


class ClaudeSession:
    def __init__(self, provider: ClaudeProvider, system: str, tools: list[dict]):
        self.p = provider
        self.tools = tools
        # The cache prefix runs tools -> system, so one breakpoint here covers both.
        self.system = [{"type": "text", "text": system, "cache_control": {"type": "ephemeral"}}]

    def step(self, messages: list[dict]) -> ModelTurn:
        try:
            r = self.p.client.messages.create(
                model=self.p.model,
                max_tokens=8000,  # includes adaptive thinking
                system=self.system,
                tools=self.tools,
                # Current models reject forced tool choice, so the agent loop nudges instead.
                tool_choice={"type": "auto"},
                output_config={"effort": self.p.effort},
                messages=messages,
            )
        except (
            anthropic.BadRequestError,
            anthropic.AuthenticationError,
            anthropic.PermissionDeniedError,
            anthropic.NotFoundError,
        ) as e:
            raise PermanentError(f"{type(e).__name__}: {e}") from e
        u = r.usage
        return ModelTurn(
            tool_calls=[
                ToolCall(b.id, b.name, dict(b.input)) for b in r.content if b.type == "tool_use"
            ],
            stop_reason=r.stop_reason or "",
            text="".join(b.text for b in r.content if b.type == "text"),
            usage=Usage(
                u.input_tokens,
                u.output_tokens,
                u.cache_read_input_tokens or 0,
                u.cache_creation_input_tokens or 0,
            ),
            raw=r.content,  # thinking blocks must go back unchanged
        )
