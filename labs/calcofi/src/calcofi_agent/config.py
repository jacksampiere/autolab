"""Settings for an investigation, read from a TOML file in configs/."""

import tomllib
from dataclasses import dataclass, fields
from pathlib import Path


@dataclass
class Config:
    # Instructions, relative to prompts/. Appended to prompts/environment.md.
    prompt: str
    model: str
    effort: str

    # Budget. All three also apply across continuations of the same run.
    max_cost_usd: float
    max_minutes: float
    max_model_calls: int
    # The agent is told to write up once this share of any limit is used.
    wrap_up_at: float = 0.8

    # Conversation size at which older turns are replaced by a summary.
    compact_at_tokens: int = 150_000
    max_output_tokens: int = 64_000
    # "5m" or "1h". Writes cost 1.25 or 2 times the input price.
    cache_ttl: str = "5m"

    # The longest the agent may let one tool call run.
    max_tool_seconds: int = 1200
    memory: str = "4g"
    cpus: int = 8

    # Whether the run reviews a saved finding, which the agent sees in /original.
    review: bool = False

    def __post_init__(self) -> None:
        for name in ("max_cost_usd", "max_minutes", "max_model_calls"):
            if getattr(self, name) <= 0:
                raise ValueError(f"{name} must be positive")
        if not 0 < self.wrap_up_at < 1:
            raise ValueError("wrap_up_at must be between 0 and 1")
        if self.cache_ttl not in ("5m", "1h"):
            raise ValueError("cache_ttl must be '5m' or '1h'")


def load_config(path: Path) -> Config:
    settings = tomllib.loads(path.read_text())
    unknown = settings.keys() - {field.name for field in fields(Config)}
    if unknown:
        raise ValueError(f"Unknown settings in {path}: {', '.join(sorted(unknown))}")
    return Config(**settings)
