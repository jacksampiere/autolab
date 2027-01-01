"""The agent loop: ask the model, run the tools it calls, repeat."""

import json
import os
import time
from collections.abc import Callable
from dataclasses import asdict, dataclass, field
from pathlib import Path

from calcofi_agent.config import Config
from calcofi_agent.model import (
    CACHE_SECONDS,
    CACHE_WRITE,
    PRICES,
    Claude,
    ModelError,
    TemporaryModelError,
    ToolCall,
    ToolResult,
    Turn,
    Usage,
)
from calcofi_agent.sandbox import SandboxError
from calcofi_agent.tools import Tools, check_arguments
from calcofi_agent.trace import Trace

# A reply shorter than this is not worth paying for.
MIN_OUTPUT_TOKENS = 4_000
RETRY_SECONDS = (5, 15, 45, 120, 300)
MAX_IDLE_TURNS = 3
MAX_FAILED_TURNS = 10
NOTICE_SHARES = (0.5, 0.95)
MAX_NOTES = 24_000


@dataclass
class State:
    """Everything needed to continue a run. Saved after every step."""

    status: str = "new"
    messages: list[dict] = field(default_factory=list)
    usage: Usage = field(default_factory=Usage)
    cost_usd: float = 0.0
    seconds: float = 0.0
    model_calls: int = 0
    sessions: int = 0
    compactions: int = 0
    openalex_usd: float = 0.0
    tavily_credits: int = 0

    # The last turn's tool calls, the results so far, and the one that was running.
    calls: list[ToolCall] = field(default_factory=list)
    results: dict[str, ToolResult] = field(default_factory=dict)
    running: str | None = None

    # From the person supervising, to be passed on once no tool call is pending.
    message: str | None = None
    # How much of the conversation the trace has.
    traced_messages: int = 0

    context_tokens: int = 0
    compact_after: int = 0
    notified: list[float] = field(default_factory=list)
    idle_turns: int = 0
    failed_turns: int = 0
    verification: dict | None = None

    def save(self, path: Path) -> None:
        # Images occur in messages as text already, and in results only until the
        # turn is complete.
        content = json.dumps(asdict(self), default=lambda image: {"hex": image.hex()})
        temporary = path.with_suffix(".tmp")
        temporary.write_text(content)
        os.replace(temporary, path)

    @classmethod
    def load(cls, path: Path) -> "State":
        values = json.loads(path.read_text())
        values["usage"] = Usage(**values["usage"])
        values["calls"] = [ToolCall(**call) for call in values["calls"]]
        for key, result in values["results"].items():
            if result["image"]:
                result["image"] = bytes.fromhex(result["image"]["hex"])
            values["results"][key] = ToolResult(**result)
        return cls(**values)


class Investigation:
    def __init__(
        self,
        config: Config,
        model: Claude,
        tools: Tools,
        trace: Trace,
        state: State,
        state_path: Path,
        ask_human: Callable[[str], str | None],
        sleep: Callable[[float], None] = time.sleep,
    ):
        """`ask_human` returns a reply, or None to pause the run until there is one."""
        self.config = config
        self.model = model
        self.tools = tools
        self.trace = trace
        self.state = state
        self._state_path = state_path
        self._ask_human = ask_human
        self._sleep = sleep
        self._resumed_at = time.monotonic()
        self._seconds_before = state.seconds
        self._last_call_at = -1e9
        self._services = (state.openalex_usd, state.tavily_credits)
        # These count what happened in a row, which a new session interrupts.
        state.idle_turns = state.failed_turns = 0
        # A larger budget makes earlier warnings out of date.
        state.notified = [s for s in state.notified if max(self.used().values()) >= s]

    def run(self) -> str:
        """Work until the agent finishes or something stops it. Returns the status."""
        self.state.status = "running"
        self._save()
        try:
            status, detail = self._loop()
        except KeyboardInterrupt:
            status, detail = "interrupted", "Stopped from the terminal"
        except Exception as error:
            self.state.status = "crashed"
            self._save()
            self.trace.record("stopped", status="crashed", detail=repr(error))
            raise
        self.state.status = status
        self._save()
        self.trace.record("stopped", status=status, detail=detail, **self._totals())
        return status

    def used(self) -> dict[str, float]:
        """Share of each limit that has been used."""
        return {
            "cost": self.state.cost_usd / self.config.max_cost_usd,
            "time": self.state.seconds / 60 / self.config.max_minutes,
            "model calls": self.state.model_calls / self.config.max_model_calls,
        }

    def budget(self) -> str:
        state, config = self.state, self.config
        return (
            f"${state.cost_usd:.2f} of ${config.max_cost_usd:.2f}, "
            f"{state.seconds / 60:.0f} of {config.max_minutes:.0f} minutes, and "
            f"{state.model_calls} of {config.max_model_calls} model calls used"
        )

    def _loop(self) -> tuple[str, str]:
        while True:
            if self.state.calls:
                stopped = self._run_tools()
                if stopped:
                    return stopped
            if self.state.message:
                self.model.add_user(self.state.message)
                self.state.message = None
                self._save()
            if self.state.failed_turns >= MAX_FAILED_TURNS:
                return "repeated_errors", f"{MAX_FAILED_TURNS} turns of failed tools"
            self._compact_if_needed()

            for name, share in self.used().items():
                if share >= 1:
                    return "budget_reached", f"The {name} limit was reached"
            max_tokens = self._affordable_tokens()
            if max_tokens < MIN_OUTPUT_TOKENS:
                return "budget_reached", "Too little budget is left for another call"

            try:
                turn = self._call_model(
                    "model", lambda: self.model.respond(max_tokens), max_tokens
                )
            except (ModelError, TemporaryModelError) as error:
                return "model_error", str(error)
            if turn is None:
                return "budget_reached", "The time limit was reached during retries"
            self.state.context_tokens = turn.usage.context

            if turn.stop_reason == "tool_use":
                self.state.calls = turn.calls
                self.state.idle_turns = 0
            elif turn.stop_reason == "max_tokens":
                self._handle_cut_off(turn)
            elif turn.stop_reason == "end_turn":
                self.state.idle_turns += 1
                if self.state.idle_turns >= MAX_IDLE_TURNS:
                    return "stalled", "The agent stopped calling tools"
                self.model.add_user(
                    "You ended your turn without calling a tool. Nobody is reading "
                    "along. Continue the investigation, or call finish if it is done."
                )
            else:
                details = turn.raw.get("stop_details")
                return turn.stop_reason, f"The model stopped early: {details}"
            self._save()

    def _run_tools(self) -> tuple[str, str] | None:
        """Run the pending calls, then give the model all results together."""
        state = self.state
        finished = None
        for call in state.calls:
            if call.id in state.results:
                continue
            if state.running == call.id and call.name != "request_human":
                result = ToolResult(
                    "The investigation was interrupted during this call. It may have "
                    "partly run.",
                    is_error=True,
                )
            else:
                state.running = call.id
                self._save()
                self.trace.record(
                    "tool_call", id=call.id, tool=call.name, arguments=call.arguments
                )
                started = time.monotonic()
                result = self._run_tool(call)
                if result is None:
                    return "waiting_for_human", call.arguments["request"]
                result.details["seconds"] = round(time.monotonic() - started, 2)
            if call.name == "finish" and not result.is_error:
                finished = call.arguments["summary"]
            if "verification" in result.details:
                state.verification = result.details["verification"]
                self.trace.record("verification", **state.verification)
            self.trace.record(
                "tool_result",
                id=call.id,
                tool=call.name,
                is_error=result.is_error,
                text=result.text,
                image=result.image,
                details=result.details,
            )
            # The trace has these now, so the saved state can stay small.
            result.details = {}
            state.results[call.id] = result
            self._save()

        results = [(call, state.results[call.id]) for call in state.calls]
        all_failed = all(result.is_error for _, result in results)
        state.failed_turns = state.failed_turns + 1 if all_failed else 0
        notice = None if finished is not None else self._budget_notice()
        self.model.add_tool_results(results, notice)
        for _, result in results:
            state.context_tokens += len(result.text) // 3 + 1600 * bool(result.image)
        state.calls, state.results, state.running = [], {}, None
        self._save()
        return ("finished", finished) if finished is not None else None

    def _run_tool(self, call: ToolCall) -> ToolResult | None:
        if problem := check_arguments(call):
            return ToolResult(problem, is_error=True)
        if call.name == "finish":
            return self._check_finish(call.arguments.get("unverified_reason"))
        if call.name == "request_human":
            return self._request_human(call.arguments["request"])
        seconds_left = self.config.max_minutes * 60 - self.state.seconds
        return self.tools.run(call, seconds_left)

    def _request_human(self, request: str) -> ToolResult | None:
        self.trace.record("human_request", request=request)
        # Waiting for a person does not use up the time limit.
        self._seconds_before = self._elapsed()
        reply = self._ask_human(request)
        self._resumed_at = time.monotonic()
        if reply is None:
            return None
        self.trace.record("human_reply", reply=reply)
        return ToolResult(f"Reply from the person supervising: {reply}")

    def _check_finish(self, unverified_reason: str | None) -> ToolResult:
        try:
            if "report.md" not in self.tools.sandbox.manifest(["report.md"]):
                return ToolResult("There is no /workspace/report.md.", is_error=True)
            status = self._verification_status()
        except SandboxError as error:
            return ToolResult(str(error), is_error=True)
        if status != "reproduced" and not unverified_reason:
            return ToolResult(
                f"The final analysis is not verified ({status}). Use "
                "verify_reproduction, or explain in unverified_reason why it could not "
                "be verified.",
                is_error=True,
            )
        supplied = (self.state.verification or {}).get("supplied_data", [])
        self.trace.record(
            "verification_status",
            status=status,
            supplied_data=supplied,
            unverified_reason=unverified_reason,
        )
        return ToolResult(f"Investigation finished. Verification status: {status}.")

    def _verification_status(self) -> str:
        """The last verification's outcome, if its files have not changed since."""
        record = self.state.verification
        if record is None:
            return "not attempted"
        checked = {**record["input_files"], **record["original_outputs"]}
        if self.tools.sandbox.manifest(list(checked)) != checked:
            return "out of date: files changed after verification"
        return record["outcome"]

    def _handle_cut_off(self, turn: Turn) -> None:
        """A reply hit the output limit. Its tool calls may be incomplete."""
        message = (
            "Your response was cut off at the output limit, so nothing in it was run. "
            "Continue in smaller steps."
        )
        if turn.calls:
            result = ToolResult(message, is_error=True)
            self.model.add_tool_results([(call, result) for call in turn.calls])
        else:
            self.model.add_user(message)
        self.state.failed_turns += 1

    def _compact_if_needed(self) -> None:
        state = self.state
        threshold = max(self.config.compact_at_tokens, state.compact_after)
        max_tokens = self._affordable_tokens()
        # A summary that runs out of room is lost, so do not start a short one.
        if state.context_tokens < threshold or max_tokens < 20_000:
            return
        before = state.context_tokens
        try:
            turn = self._call_model(
                "compaction", lambda: self.model.compact(max_tokens), max_tokens
            )
        except (ModelError, TemporaryModelError):
            turn = None
        if turn is None or not turn.text:
            # Carry on with the full conversation, and try again when it has grown.
            state.compact_after = before + 25_000
            self.trace.record("compaction_failed", context_tokens=before)
            return
        self.state.traced_messages = 0
        state.compactions += 1
        state.compact_after = 0
        state.context_tokens = turn.usage.output + 10_000
        self.model.add_user(self._reminder())
        self.trace.record(
            "compacted", context_tokens_before=before, summary=turn.text[0]
        )
        self._save()

    def _reminder(self) -> str:
        """What the agent needs to pick up its work after a compaction."""
        try:
            files = self.tools.sandbox.manifest()
            notes = self.tools.sandbox.execute(["cat", "notes.md"])
            notes_text = _shorten_notes(notes.output.decode("utf-8", "replace"))
        except SandboxError:
            files, notes_text = {}, ""
        listing = [f"{path} ({item['bytes']:,} bytes)" for path, item in files.items()]
        if len(listing) > 150:
            listing = [*listing[:150], f"... and {len(listing) - 150} more"]
        return (
            "The earlier conversation was replaced by the summary above to free up "
            "space. Your files are unchanged, and the Python session still has its "
            f"variables.\n\nBudget: {self.budget()}.{self._advice()}\n\n"
            "Files in /workspace:\n"
            + ("\n".join(listing) or "none")
            + "\n\nnotes.md:\n"
            + (notes_text or "does not exist")
            + "\n\nContinue the investigation."
        )

    def _budget_notice(self) -> str | None:
        """Tell the agent when it passes a share of its most used limit."""
        share = max(self.used().values())
        points = sorted({*NOTICE_SHARES, self.config.wrap_up_at})
        passed = [p for p in points if share >= p and p not in self.state.notified]
        if not passed:
            return None
        self.state.notified += passed
        notice = (
            "The program running this investigation sent the following while you were "
            f"working. Budget: {self.budget()}.{self._advice()}"
        )
        self.trace.record("budget_notice", text=notice)
        return notice

    def _advice(self) -> str:
        if max(self.used().values()) < self.config.wrap_up_at:
            return ""
        return (
            " Work stops when any limit is reached. Bring the investigation to a close "
            "now: complete the report, verify the final analysis, and call finish."
        )

    def _affordable_tokens(self) -> int:
        """The longest reply that the remaining budget can pay for."""
        price, read, output = PRICES[self.config.model]
        ttl = self.config.cache_ttl
        warm = time.monotonic() - self._last_call_at < CACHE_SECONDS[ttl]
        context = max(self.state.context_tokens, 5_000)
        # With a warm cache, only the newest text is written at the higher price.
        new = min(context, 10_000) if warm else context
        prompt = new * price * CACHE_WRITE[ttl] + (context - new) * read
        remaining = (self.config.max_cost_usd - self.state.cost_usd) * 1e6 - prompt
        return min(self.config.max_output_tokens, int(remaining / output))

    def _call_model(
        self, purpose: str, request: Callable[[], Turn], max_tokens: int
    ) -> Turn | None:
        """Make a request, retrying temporary failures. None if time ran out."""
        messages = self.model.messages
        self.trace.record(
            "model_request",
            purpose=purpose,
            call=self.state.model_calls + 1,
            messages_before=self.state.traced_messages,
            new_messages=_without_images(messages[self.state.traced_messages :]),
            max_tokens=max_tokens,
        )
        self.state.traced_messages = len(messages)
        for attempt in range(len(RETRY_SECONDS) + 1):
            started = time.monotonic()
            try:
                turn = request()
                break
            except TemporaryModelError as error:
                last = attempt == len(RETRY_SECONDS)
                wait = (
                    0 if last else max(RETRY_SECONDS[attempt], error.retry_after or 0)
                )
                self.trace.record(
                    "model_error", error=str(error), attempt=attempt + 1, retry_in=wait
                )
                if last:
                    raise
                self._sleep(wait)
                self._save()
                if self.used()["time"] >= 1:
                    return None
            except ModelError as error:
                self.trace.record("model_error", error=str(error), attempt=attempt + 1)
                raise
        self._last_call_at = started
        cost = turn.usage.cost(self.config.model)
        self.state.usage += turn.usage
        self.state.cost_usd += cost["total"]
        self.state.model_calls += 1
        self.state.seconds = self._elapsed()
        self.state.traced_messages = len(self.model.messages)
        self.trace.record(
            "model_response",
            purpose=purpose,
            call=self.state.model_calls,
            stop_reason=turn.stop_reason,
            reasoning=turn.reasoning,
            text=turn.text,
            usage=asdict(turn.usage),
            cached_share=round(turn.usage.cached_share, 3),
            estimated_cost_usd=cost,
            seconds=round(time.monotonic() - started, 1),
            budget_used=self.used(),
            total_cost_usd=self.state.cost_usd,
            total_seconds=self.state.seconds,
            response=turn.raw,
        )
        return turn

    def _elapsed(self) -> float:
        return self._seconds_before + time.monotonic() - self._resumed_at

    def _totals(self) -> dict:
        state = self.state
        return {
            "usage": asdict(state.usage),
            "estimated_cost_usd": state.usage.cost(self.config.model),
            "minutes": round(state.seconds / 60, 1),
            "model_calls": state.model_calls,
            "compactions": state.compactions,
            "openalex_usd": round(state.openalex_usd, 4),
            "tavily_credits": state.tavily_credits,
        }

    def _save(self) -> None:
        state = self.state
        state.messages = self.model.messages
        state.seconds = self._elapsed()
        literature = self.tools.literature
        state.openalex_usd = self._services[0] + literature.openalex_usd
        state.tavily_credits = self._services[1] + literature.tavily_credits
        state.save(self._state_path)


def _shorten_notes(text: str) -> str:
    """Keep the start of long notes, and more of the end, which is newest."""
    if len(text) <= MAX_NOTES:
        return text
    head, tail = text[: MAX_NOTES // 3], text[-MAX_NOTES * 2 // 3 :]
    removed = len(text) - len(head) - len(tail)
    return (
        f"{head}\n\n[{removed:,} characters from the middle are not shown here. Read "
        f"/workspace/notes.md for all of it.]\n\n{tail}"
    )


def _without_images(messages: list[dict]) -> list[dict]:
    """Leave out image data, which the trace already has with the tool result."""

    def strip(value: object) -> object:
        if isinstance(value, dict):
            if value.get("type") == "image":
                return {"type": "image", "source": "see tool_result"}
            return {key: strip(item) for key, item in value.items()}
        return [strip(item) for item in value] if isinstance(value, list) else value

    return strip(messages)
