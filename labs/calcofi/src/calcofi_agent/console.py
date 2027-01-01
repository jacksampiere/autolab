"""Readable terminal output. Renders trace events, live or from a saved trace."""

import json

from rich.console import Console
from rich.text import Text

COLORS = {"tool": "cyan", "error": "red", "notice": "yellow", "quiet": "dim"}


class Monitor:
    def __init__(self, limits: dict, console: Console | None = None):
        """`limits` holds the budget settings of the run's Config."""
        self.limits = limits
        self._console = console or Console(highlight=False)

    def show(self, event: dict) -> None:
        handler = getattr(self, f"_{event['event']}", None)
        if handler:
            handler(event)

    def _print(
        self, label: str, text: object, style: str = "", lines: int = 12
    ) -> None:
        if isinstance(text, dict) and "blob" in text:
            text = f"[{text.get('characters', 0):,} characters in {text['blob']}]"
        shown = str(text).strip().splitlines() or [""]
        if len(shown) > lines:
            shown = [*shown[:lines], f"... {len(shown) - lines} more lines"]
        body = "\n".join(line[:400] for line in shown)
        # Text, not markup: output may contain square brackets.
        color = COLORS.get(style, style)
        self._console.print(Text(f"{label} ", f"bold {color}") + Text(body, color))

    def _session_started(self, event: dict) -> None:
        self.limits = event["config"]
        self._console.rule(f"{event['run']}, session {event['session']}")
        config = event["config"]
        limits = (
            f"${config['max_cost_usd']:.2f}, {config['max_minutes']:.0f} min, "
            f"{config['max_model_calls']} calls"
        )
        self._print(config["model"], f"effort {config['effort']}; limits {limits}")
        if event.get("message"):
            self._print("message", event["message"], "notice")

    def _model_request(self, event: dict) -> None:
        if event["purpose"] == "compaction":
            self._print("context", "summarizing the conversation...", "notice")

    def _model_response(self, event: dict) -> None:
        for thought in event["reasoning"]:
            self._print("~", thought, "quiet", lines=8)
        for text in event["text"] if event["purpose"] == "model" else []:
            self._print("agent", text, lines=40)
        usage, seconds = event["usage"], event["total_seconds"]
        prompt = sum(usage.values()) - usage["output"]
        share = max(event["budget_used"], key=event["budget_used"].get)
        clock = f"{int(seconds // 3600)}:{int(seconds // 60 % 60):02}"
        self._print(
            f"[{event['call']}]",
            f"{clock}:{int(seconds % 60):02} | context {prompt / 1000:.1f}k, "
            f"{event['cached_share']:.0%} cached | out {usage['output'] / 1000:.1f}k | "
            f"call ${event['estimated_cost_usd']['total']:.3f} | "
            f"total ${event['total_cost_usd']:.2f} of "
            f"${self.limits['max_cost_usd']:.2f} | "
            f"{event['budget_used'][share]:.0%} of {share} limit",
            "quiet",
        )

    def _model_error(self, event: dict) -> None:
        retry = event.get("retry_in")
        suffix = f" (retrying in {retry:.0f} s)" if retry else ""
        self._print("model error", event["error"] + suffix, "error")

    def _tool_call(self, event: dict) -> None:
        arguments = event["arguments"]
        main = next(iter(arguments.values()), "")
        if event["tool"] == "write_file":
            main = arguments.get("path", "")
        elif len(arguments) > 1 and event["tool"] not in ("python", "shell"):
            main = json.dumps(arguments, ensure_ascii=False)
        self._print(f"> {event['tool']}", main, "tool", lines=15)

    def _tool_result(self, event: dict) -> None:
        seconds = event["details"].get("seconds", 0)
        style = "error" if event["is_error"] else ""
        self._print(f"  ({seconds:.1f} s)", event["text"], style, lines=8)

    def _verification(self, event: dict) -> None:
        good = event["outcome"] == "reproduced"
        text = event["outcome"]
        if supplied := event.get("supplied_data"):
            text += f", given data that was not recomputed: {', '.join(supplied)}"
        self._print("verification", text, "green" if good else "notice")

    def _compacted(self, event: dict) -> None:
        before = event["context_tokens_before"] / 1000
        self._print("context", f"{before:.0f}k tokens replaced by a summary", "notice")

    def _compaction_failed(self, event: dict) -> None:
        self._print("context", "no summary was produced; continuing", "error")

    def _budget_notice(self, event: dict) -> None:
        self._print("notice", event["text"], "notice")

    def _human_request(self, event: dict) -> None:
        self._print("REQUEST FOR YOU", event["request"], "magenta", lines=60)

    def _human_reply(self, event: dict) -> None:
        self._print("your reply", event["reply"], "magenta")

    def _stopped(self, event: dict) -> None:
        good = event["status"] == "finished"
        self._console.rule(event["status"])
        self._print("result", event["detail"], "green" if good else "notice", lines=40)
        if "usage" not in event:
            return
        usage, cost = event["usage"], event["estimated_cost_usd"]
        rows = {
            "uncached input": (usage["input"], cost["input"]),
            "cache writes": (
                usage["cache_write_5m"] + usage["cache_write_1h"],
                cost["cache_write"],
            ),
            "cache reads": (usage["cache_read"], cost["cache_read"]),
            "output": (usage["output"], cost["output"]),
        }
        for name, (tokens, dollars) in rows.items():
            self._console.print(f"  {name:15} {tokens:>12,} tokens  ${dollars:8.3f}")
        self._console.print(
            f"  total ${cost['total']:.3f} (estimated from reported tokens; caching "
            f"saved ${cost['cache_saving']:.3f})\n"
            f"  {event['minutes']} min, {event['model_calls']} model calls, "
            f"{event['compactions']} compactions, OpenAlex ${event['openalex_usd']}, "
            f"{event['tavily_credits']} Tavily searches"
        )
