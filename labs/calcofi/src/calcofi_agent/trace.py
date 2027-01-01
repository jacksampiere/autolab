"""The record of a run. It is written by the host, where the agent cannot reach it."""

import hashlib
import json
from collections.abc import Callable
from datetime import UTC, datetime
from pathlib import Path

# Longer strings are stored once, in files named by their checksum.
MAX_INLINE = 20_000


class Trace:
    """An append-only log of events, one JSON object per line.

    Strings in `secrets` are removed from everything written.
    """

    def __init__(
        self,
        directory: Path,
        secrets: list[str],
        on_event: Callable[[dict], None] = lambda event: None,
    ):
        self.directory = directory
        self._secrets = [secret for secret in secrets if secret]
        self._on_event = on_event
        (directory / "blobs").mkdir(parents=True, exist_ok=True)

    def redact(self, text: str) -> str:
        for secret in self._secrets:
            text = text.replace(secret, "[removed]")
        return text

    def record(self, event: str, **fields: object) -> None:
        time = datetime.now(UTC).isoformat(timespec="milliseconds")
        entry = {"time": time, "event": event, **self._store(fields)}
        with (self.directory / "events.jsonl").open("a", encoding="utf-8") as file:
            file.write(json.dumps(entry, ensure_ascii=False) + "\n")
        self._on_event(entry)

    def save_blob(self, content: bytes, suffix: str) -> str:
        """Store content by checksum. Returns its path relative to the trace."""
        name = f"blobs/{hashlib.sha256(content).hexdigest()[:32]}.{suffix}"
        path = self.directory / name
        if not path.exists():
            path.write_bytes(content)
        return name

    def _store(self, value: object) -> object:
        if isinstance(value, str):
            value = self.redact(value)
            if len(value) <= MAX_INLINE:
                return value
            return {
                "blob": self.save_blob(value.encode("utf-8", "replace"), "txt"),
                "characters": len(value),
            }
        if isinstance(value, bytes):
            return {"blob": self.save_blob(value, "png"), "bytes": len(value)}
        if isinstance(value, dict):
            return {key: self._store(item) for key, item in value.items()}
        if isinstance(value, list | tuple):
            return [self._store(item) for item in value]
        return value


def read_events(directory: Path) -> list[dict]:
    with (directory / "events.jsonl").open(encoding="utf-8") as file:
        return [json.loads(line) for line in file]
