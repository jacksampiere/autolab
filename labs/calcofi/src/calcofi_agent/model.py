"""Claude, through the Anthropic SDK. Everything specific to the provider is here.

The rest of the program sees only Turn, ToolCall, ToolResult, and Usage. Supporting
another provider means writing another class with Claude's public methods.
"""

import base64
from dataclasses import asdict, dataclass, field

import anthropic
import httpx2

# US dollars per million tokens, from https://platform.claude.com/docs/en/about-claude/pricing
# on 2026-12-31: input, cache read, output.
PRICES = {
    "claude-opus-5-6": (4.00, 0.20, 20.00),
    "claude-fable-5-2": (8.00, 0.20, 40.00),
    "claude-sonnet-5-6": (2.00, 0.10, 10.00),
}
CACHE_WRITE = {"5m": 1.25, "1h": 2.0}  # Multiples of the input price.
CACHE_SECONDS = {"5m": 300, "1h": 3600}
BETAS = ["compact-2026-09-04"]


@dataclass
class Usage:
    """Token counts reported by the provider. Costs are our estimate from PRICES."""

    input: int = 0
    cache_write_5m: int = 0
    cache_write_1h: int = 0
    cache_read: int = 0
    output: int = 0

    def __add__(self, other: "Usage") -> "Usage":
        mine, theirs = asdict(self), asdict(other)
        return Usage(**{key: mine[key] + theirs[key] for key in mine})

    @property
    def context(self) -> int:
        """Size of the conversation after this call."""
        return sum(asdict(self).values())

    @property
    def cached_share(self) -> float:
        prompt = self.context - self.output
        return self.cache_read / prompt if prompt else 0.0

    def cost(self, model: str) -> dict[str, float]:
        price, read, output = PRICES[model]
        parts = {
            "input": self.input * price,
            "cache_write": self.cache_write_5m * price * CACHE_WRITE["5m"]
            + self.cache_write_1h * price * CACHE_WRITE["1h"],
            "cache_read": self.cache_read * read,
            "output": self.output * output,
        }
        costs = {name: value / 1e6 for name, value in parts.items()}
        # What caching saved, compared with paying the input price for every token.
        uncached = (self.context - self.output) * price / 1e6
        paid = costs["input"] + costs["cache_write"] + costs["cache_read"]
        return {**costs, "total": sum(costs.values()), "cache_saving": uncached - paid}


@dataclass
class ToolCall:
    id: str
    name: str
    arguments: dict


@dataclass
class ToolResult:
    text: str
    is_error: bool = False
    image: bytes | None = None  # PNG
    # Recorded in the trace, and not shown to the model.
    details: dict = field(default_factory=dict)


@dataclass
class Turn:
    # "tool_use", "end_turn", "max_tokens", "refusal", or another provider value.
    stop_reason: str
    usage: Usage
    text: list[str]
    reasoning: list[str]
    calls: list[ToolCall]
    raw: dict


class TemporaryModelError(RuntimeError):
    """The request may succeed if it is sent again."""

    def __init__(self, message: str, retry_after: float | None = None):
        super().__init__(message)
        self.retry_after = retry_after


class ModelError(RuntimeError):
    """The request will not succeed if it is sent again unchanged."""


class Claude:
    """A conversation with Claude.

    `messages` only ever grows, except when compaction replaces it. Claude rejects a
    conversation whose earlier turns were edited, and an edit would also lose the cache.
    """

    def __init__(
        self,
        model: str,
        effort: str,
        system: str,
        tools: list[dict],
        messages: list[dict],
        cache_ttl: str = "5m",
        client: anthropic.Anthropic | None = None,
    ):
        if model not in PRICES:
            raise ValueError(f"Add a price for {model} to {__name__}.PRICES")
        self.model = model
        self.messages = messages
        self.cache_ttl = cache_ttl
        # Retries are made by the caller, so that they appear in the trace.
        self._client = client or anthropic.Anthropic(max_retries=0)
        cache = {"type": "ephemeral", "ttl": cache_ttl}
        self.settings = {
            "model": model,
            "system": [{"type": "text", "text": system, "cache_control": cache}],
            "tools": tools,
            # Marks the newest turn, so each call reads the earlier ones from cache.
            "cache_control": cache,
            "thinking": {"type": "adaptive", "display": "summarized"},
            "output_config": {"effort": effort},
            "betas": BETAS,
        }

    def add_user(self, text: str) -> None:
        self.messages.append({"role": "user", "content": text})

    def add_tool_results(
        self, results: list[tuple[ToolCall, ToolResult]], notice: str | None = None
    ) -> None:
        """Answer every call of the last turn, with an optional notice from us."""
        blocks = []
        for call, result in results:
            content = [{"type": "text", "text": result.text or "(no output)"}]
            if result.image:
                source = {
                    "type": "base64",
                    "media_type": "image/png",
                    "data": base64.b64encode(result.image).decode(),
                }
                content.append({"type": "image", "source": source})
            blocks.append(
                {
                    "type": "tool_result",
                    "tool_use_id": call.id,
                    "content": content,
                    "is_error": result.is_error,
                }
            )
        if notice:
            blocks.append({"type": "text", "text": notice})
        self.messages.append({"role": "user", "content": blocks})

    def respond(self, max_tokens: int) -> Turn:
        """Get the next turn and add it to the conversation."""
        message = self._send(max_tokens=max_tokens)
        content = [block.to_dict(mode="json") for block in message.content]
        turn = Turn(
            stop_reason=message.stop_reason,
            usage=_usage(message),
            text=[b.text for b in message.content if b.type == "text"],
            reasoning=[
                block.thinking
                for block in message.content
                if block.type == "thinking" and block.thinking
            ],
            calls=[
                ToolCall(b.id, b.name, b.input)
                for b in message.content
                if b.type == "tool_use"
            ],
            raw=message.to_dict(mode="json"),
        )
        # A refused or cut-off turn may hold nothing that can be sent back.
        if turn.stop_reason != "refusal" and (turn.text or turn.calls):
            self.messages.append({"role": "assistant", "content": content})
        return turn

    def compact(self, max_tokens: int) -> Turn:
        """Ask for a summary, and replace the conversation with it if there is one."""
        message = self._send(max_tokens=max_tokens, compaction={"type": "summarize"})
        content = [block.to_dict(mode="json") for block in message.content]
        done = message.stop_reason == "compaction" and bool(content)
        if done:
            # Emptied in place, because the caller saves this list.
            self.messages[:] = [{"role": "assistant", "content": content}]
        return Turn(
            stop_reason=message.stop_reason,
            usage=_usage(message),
            text=[block.get("content") or "" for block in content] if done else [],
            reasoning=[],
            calls=[],
            raw=message.to_dict(mode="json"),
        )

    def _send(self, **parameters: object) -> anthropic.types.beta.BetaMessage:
        try:
            with self._client.beta.messages.stream(
                **self.settings, messages=self.messages, **parameters
            ) as stream:
                return stream.get_final_message()
        except anthropic.APIConnectionError as error:
            raise TemporaryModelError(f"Connection failed: {error}") from error
        except anthropic.APIStatusError as error:
            message = f"HTTP {error.status_code}: {error.message}"
            # An error partway through a stream arrives with status 200.
            if error.status_code in (200, 408, 409, 429) or error.status_code >= 500:
                wait = error.response.headers.get("retry-after", "")
                raise TemporaryModelError(
                    message, float(wait) if wait.isdigit() else None
                ) from error
            raise ModelError(message) from error
        except httpx2.HTTPError as error:
            raise TemporaryModelError(f"Stream failed: {error!r}") from error


def _usage(message: anthropic.types.beta.BetaMessage) -> Usage:
    """Read usage. A compaction reports its own under `iterations`, and zeros above."""
    top = message.usage
    parts = top.iterations if message.stop_reason == "compaction" else None
    if not parts and not top.output_tokens:
        parts = top.iterations
    total = Usage()
    for part in parts or [top]:
        created = getattr(part, "cache_creation", None)
        written = getattr(part, "cache_creation_input_tokens", 0) or 0
        one_hour = created.ephemeral_1h_input_tokens if created else 0
        total += Usage(
            input=part.input_tokens or 0,
            cache_write_5m=written - one_hour,
            cache_write_1h=one_hour,
            cache_read=getattr(part, "cache_read_input_tokens", 0) or 0,
            output=part.output_tokens or 0,
        )
    return total
