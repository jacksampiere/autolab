import json

import pytest
from fake_claude import FakeClaude, failure, reply, text, tool

from calcofi_agent.config import Config
from calcofi_agent.investigation import Investigation, State, _shorten_notes
from calcofi_agent.model import Claude, ToolResult
from calcofi_agent.sandbox import SandboxError
from calcofi_agent.trace import Trace, read_events

SUMMARY = {"type": "compaction", "content": "summary", "signature": "signed"}


class FakeSandbox:
    def __init__(self):
        self.files = {"report.md": {"bytes": 5, "sha256": "r"}}

    def manifest(self, paths=None):
        return {p: f for p, f in self.files.items() if not paths or p in paths}

    def execute(self, command):
        return type("Result", (), {"output": b"my notes"})


class FakeTools:
    """Stands in for Tools, without a container or network."""

    def __init__(self):
        self.sandbox = FakeSandbox()
        self.literature = type("L", (), {"openalex_usd": 0, "tavily_credits": 0})
        self.ran = []
        self.action = lambda call: ToolResult(f"ran {call.arguments}")

    def run(self, call, seconds_left):
        self.ran.append(call.id)
        return self.action(call)


class Lab:
    """A run directory that can be worked on repeatedly, as the command line does."""

    def __init__(self, path):
        self.path = path
        self.tools = FakeTools()
        self.slept = []

    def work(self, *replies, human=lambda request: None, state=None, **settings):
        defaults = {"max_cost_usd": 10, "max_minutes": 60, "max_model_calls": 50}
        config = Config("x.md", "claude-opus-5-6", "high", **(defaults | settings))
        self.fake = FakeClaude(*replies)
        if state is None:
            state = State.load(self.path / "state.json")
        self.trace = Trace(self.path, ["secret-key"])
        model = Claude(
            config.model, "high", "system", [], state.messages, client=self.fake.client
        )
        self.investigation = Investigation(
            config,
            model,
            self.tools,
            self.trace,
            state,
            self.path / "state.json",
            human,
            self.slept.append,
        )
        return self.investigation.run()

    def events(self, name):
        return [e for e in read_events(self.path) if e["event"] == name]


@pytest.fixture
def lab(tmp_path):
    return Lab(tmp_path)


def finish(identifier="f", **arguments):
    return reply(
        tool("finish", identifier, summary="s", unverified_reason="test", **arguments)
    )


def test_runs_tools_until_the_agent_finishes(lab):
    status = lab.work(
        reply(tool("shell", "a", command="ls"), tool("shell", "b", command="pwd")),
        finish(),
        state=State(message="Begin"),
    )
    assert status == "finished"
    assert lab.tools.ran == ["a", "b"]
    results = lab.fake.requests[1]["messages"][-1]["content"]
    assert [block["tool_use_id"] for block in results] == ["a", "b"]


def test_trace_can_rebuild_everything_the_model_saw(lab):
    lab.work(
        reply(tool("shell", "a", command="ls")), finish(), state=State(message="B")
    )
    seen = []
    for request in lab.events("model_request"):
        assert request["messages_before"] == len(seen)
        seen += request["new_messages"]
        response = lab.events("model_response")[request["call"] - 1]["response"]
        seen.append({"role": "assistant", "content": response["content"]})
    assert seen[:-1] == lab.fake.requests[-1]["messages"]
    assert len(lab.events("tool_call")) == len(lab.events("tool_result")) == 2
    assert lab.events("stopped")[0]["status"] == "finished"


def test_secrets_are_removed_from_the_trace(lab):
    lab.tools.action = lambda call: ToolResult("leaked secret-key")
    lab.work(reply(tool("shell", "a", command="x")), finish(), state=State(message="B"))
    assert "secret-key" not in (lab.path / "events.jsonl").read_text()


def test_stops_at_the_call_limit_and_continues_with_a_larger_one(lab):
    status = lab.work(
        reply(tool("shell", "a", command="1")),
        reply(tool("shell", "b", command="2")),
        state=State(message="Begin"),
        max_model_calls=2,
    )
    assert status == "budget_reached"
    before = len(read_events(lab.path))

    state = State.load(lab.path / "state.json")
    state.message = "Extended"
    assert lab.work(finish(), state=state, max_model_calls=5) == "finished"
    sent = lab.fake.requests[0]["messages"]
    assert sent[0]["content"] == "Begin"
    assert sent[-1]["content"] == "Extended"
    # The earlier trajectory is still there, and the later one follows it.
    assert len(read_events(lab.path)) > before
    assert [e["status"] for e in lab.events("stopped")] == [
        "budget_reached",
        "finished",
    ]
    assert state.model_calls == 3


def test_a_finished_investigation_can_be_extended(lab):
    lab.work(finish(), state=State(message="Begin"))
    state = State.load(lab.path / "state.json")
    state.message = "Look further"
    assert lab.work(finish("f2"), state=state) == "finished"
    last = lab.fake.requests[0]["messages"][-1]
    assert last == {"role": "user", "content": "Look further"}


def test_warns_before_the_limit_and_stops_when_money_runs_out(lab):
    spend = {"output_tokens": 45_000}  # $0.90
    status = lab.work(
        reply(tool("shell", "a", command="1"), **spend),
        state=State(message="Begin"),
        max_cost_usd=1,
    )
    assert status == "budget_reached"
    (notice,) = lab.events("budget_notice")
    assert "call finish" in notice["text"]
    # The reply was limited to what the budget could pay for.
    assert lab.fake.requests[0]["max_tokens"] < 50_000


def test_stops_at_the_time_limit(lab):
    state = State(message="Begin", seconds=3600)
    assert lab.work(state=state, max_minutes=60) == "budget_reached"
    assert lab.fake.requests == []


def test_temporary_errors_are_retried_and_recorded(lab):
    replies = [failure(529), failure(429, **{"retry-after": "90"}), finish()]
    assert lab.work(*replies, state=State(message="Begin")) == "finished"
    assert lab.slept == [5, 90]
    assert len(lab.events("model_error")) == 2


def test_a_lasting_error_stops_the_run_without_losing_it(lab):
    assert lab.work(failure(400), state=State(message="Begin")) == "model_error"
    assert lab.work(finish()) == "finished"


def test_a_cut_off_reply_runs_no_tools(lab):
    cut = reply(tool("shell", "a", command="rm"), stop="max_tokens")
    assert lab.work(cut, finish(), state=State(message="Begin")) == "finished"
    assert lab.tools.ran == []
    (result,) = lab.fake.requests[1]["messages"][-1]["content"]
    assert result["is_error"]


def test_a_refusal_stops_the_run(lab):
    refused = reply(text("partial"), stop="refusal")
    assert lab.work(refused, state=State(message="Begin")) == "refusal"


def test_an_agent_that_stops_calling_tools_is_prompted_then_stopped(lab):
    idle = [reply(text("hello")) for _ in range(3)]
    assert lab.work(*idle, state=State(message="Begin")) == "stalled"


def test_bad_arguments_are_returned_to_the_agent(lab):
    lab.work(reply(tool("shell", "a", cmd="ls")), finish(), state=State(message="B"))
    (result,) = lab.fake.requests[1]["messages"][-1]["content"]
    assert result["is_error"] and "command" in result["content"][0]["text"]
    assert lab.tools.ran == []


def test_compaction_keeps_notes_files_and_the_full_history(lab):
    large = {"cache_read_input_tokens": 200_000}
    status = lab.work(
        reply(tool("shell", "a", command="ls"), **large),
        reply(SUMMARY, stop="compaction"),
        finish(),
        state=State(message="Begin"),
        compact_at_tokens=150_000,
    )
    assert status == "finished"
    compacted, reminder = lab.fake.requests[2]["messages"]
    assert compacted["content"] == [SUMMARY]
    assert "my notes" in reminder["content"] and "report.md" in reminder["content"]
    (event,) = lab.events("compacted")
    assert event["summary"] == "summary"
    assert lab.events("model_request")[0]["new_messages"][0]["content"] == "Begin"


def test_long_notes_keep_their_newest_entries():
    notes = "first entry\n" + "x" * 50_000 + "\nnewest entry"
    shown = _shorten_notes(notes)
    assert shown.startswith("first entry") and shown.endswith("newest entry")
    assert "not shown" in shown and len(shown) < 25_000
    assert _shorten_notes("short") == "short"


def test_pauses_for_a_person_and_resumes_with_the_reply(lab):
    calls = tool("shell", "a", command="ls"), tool("request_human", "h", request="ok?")
    assert lab.work(reply(*calls), state=State(message="B")) == "waiting_for_human"

    assert lab.work(finish(), human=lambda request: f"yes to {request}") == "finished"
    first, second = lab.fake.requests[0]["messages"][-1]["content"]
    assert "ran" in first["content"][0]["text"]
    assert "yes to ok?" in second["content"][0]["text"]
    assert lab.tools.ran == ["a"]  # Not run again.


def test_a_crash_during_a_tool_call_can_be_continued(lab):
    def crash(call):
        raise KeyboardInterrupt

    lab.tools.action = crash
    calls = tool("shell", "a", command="1"), tool("shell", "b", command="2")
    assert lab.work(reply(*calls), state=State(message="B")) == "interrupted"

    lab.tools.action = lambda call: ToolResult("fine")
    assert lab.work(finish()) == "finished"
    first, second = lab.fake.requests[0]["messages"][-1]["content"]
    assert "interrupted" in first["content"][0]["text"]
    assert second["content"][0]["text"] == "fine"


def verification(outcome="reproduced"):
    record = {
        "outcome": outcome,
        "input_files": {"a.py": {"bytes": 1, "sha256": "a"}},
        "original_outputs": {"a.csv": {"bytes": 1, "sha256": "c"}},
    }
    return ToolResult("checked", details={"verification": record})


@pytest.mark.parametrize("change", [None, "a.csv"])
def test_finishing_needs_a_current_verification(lab, change):
    lab.tools.sandbox.files |= {
        "a.py": {"bytes": 1, "sha256": "a"},
        "a.csv": {"bytes": 1, "sha256": "c"},
    }

    def action(call):
        if call.name == "verify_reproduction":
            return verification()
        if change:
            lab.tools.sandbox.files[change] = {"bytes": 2, "sha256": "new"}
        return ToolResult("")

    lab.tools.action = action
    check = {"command": "python a.py", "files": ["a.py"], "outputs": ["a.csv"]}
    lab.work(
        reply(tool("finish", "1", summary="s")),
        reply(tool("verify_reproduction", "2", **check)),
        reply(tool("shell", "3", command="edit")),
        reply(tool("finish", "4", summary="s")),
        finish("5"),
        state=State(message="Begin"),
    )
    results = {e["id"]: e for e in lab.events("tool_result")}
    assert "not attempted" in results["1"]["text"]
    assert results["4"]["is_error"] == bool(change)
    (status,) = lab.events("verification_status")
    expected = "out of date: files changed after verification" if change else None
    assert status["status"] == (expected or "reproduced")


def test_state_survives_saving_with_an_image(tmp_path):
    state = State(results={"a": ToolResult("x", image=b"\x00png")})
    state.save(tmp_path / "state.json")
    assert State.load(tmp_path / "state.json") == state


def test_finish_reports_a_broken_sandbox(lab):
    def broken(paths=None):
        raise SandboxError("gone")

    lab.tools.sandbox.manifest = broken
    status = lab.work(finish(), state=State(message="B"), max_model_calls=1)
    assert status == "budget_reached"
    json.loads((lab.path / "state.json").read_text())
