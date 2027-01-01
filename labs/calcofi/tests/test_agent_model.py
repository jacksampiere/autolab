import pytest
from fake_claude import FakeClaude, failure, reply, text, thinking, tool

from calcofi_agent.model import (
    Claude,
    ModelError,
    TemporaryModelError,
    ToolResult,
    Usage,
)


def conversation(fake: FakeClaude, **options: object) -> Claude:
    return Claude(
        "claude-opus-5-6", "high", "system", [], [], client=fake.client, **options
    )


def test_history_only_grows_and_is_returned_unchanged():
    fake = FakeClaude(
        reply(thinking("hm"), text("Running"), tool("shell", command="ls")),
        reply(text("done")),
    )
    model = conversation(fake)
    model.add_user("go")
    turn = model.respond(1000)
    assert turn.calls[0].arguments == {"command": "ls"}
    assert (turn.reasoning, turn.text) == (["hm"], ["Running"])

    model.add_tool_results([(turn.calls[0], ToolResult("x", image=b"png"))], "notice")
    model.respond(1000)
    first, second = fake.requests
    for key in ("system", "tools", "model"):
        assert first[key] == second[key]
    assert second["messages"][:1] == first["messages"]
    assert second["messages"][1]["content"] == [
        thinking("hm"),
        text("Running"),
        tool("shell", command="ls"),
    ]
    kinds = [block["type"] for block in second["messages"][2]["content"]]
    assert kinds == ["tool_result", "text"]


def test_requests_mark_the_system_prompt_and_newest_turn_for_caching():
    fake = FakeClaude(reply(text("hi")))
    model = conversation(fake, cache_ttl="1h")
    model.add_user("go")
    model.respond(1000)
    marker = {"type": "ephemeral", "ttl": "1h"}
    assert fake.requests[0]["cache_control"] == marker
    assert fake.requests[0]["system"][0]["cache_control"] == marker


def test_usage_separates_cache_writes_and_reads():
    usage = {
        "cache_creation_input_tokens": 3000,
        "cache_read_input_tokens": 6000,
        "cache_creation": {
            "ephemeral_5m_input_tokens": 1000,
            "ephemeral_1h_input_tokens": 2000,
        },
    }
    model = conversation(FakeClaude(reply(text("hi"), **usage)))
    model.add_user("go")
    used = model.respond(1000).usage
    assert used == Usage(10, 1000, 2000, 6000, 100)
    assert used.context == 9110


def test_costs_match_published_prices():
    million = 1_000_000
    usage = Usage(million, million, million, million, million)
    cost = usage.cost("claude-opus-5-6")
    assert cost["input"] == 4
    assert cost["cache_write"] == 5 + 8
    assert cost["cache_read"] == pytest.approx(0.2)
    assert cost["output"] == 20
    assert cost["cache_saving"] == pytest.approx(16 - 17.2)


def test_compaction_replaces_the_conversation_and_counts_its_usage():
    block = {"type": "compaction", "content": "summary", "signature": "signed"}
    part = {
        "type": "compaction",
        "input_tokens": 7,
        "output_tokens": 50,
        "cache_read_input_tokens": 900,
        "cache_creation_input_tokens": 0,
    }
    zeros = {"input_tokens": 0, "output_tokens": 0, "iterations": [part]}
    fake = FakeClaude(reply(block, stop="compaction", **zeros), reply(text("ok")))
    model = conversation(fake)
    model.add_user("long conversation")
    messages = model.messages
    turn = model.compact(20_000)
    assert turn.text == ["summary"]
    assert turn.usage == Usage(7, 0, 0, 900, 50)
    assert fake.requests[0]["compaction"] == {"type": "summarize"}

    model.add_user("continue")
    model.respond(1000)
    assert fake.requests[1]["messages"] == [
        {"role": "assistant", "content": [block]},
        {"role": "user", "content": "continue"},
    ]
    assert model.messages is messages


def test_failed_compaction_keeps_the_conversation():
    model = conversation(FakeClaude(reply(stop="max_tokens")))
    model.add_user("long conversation")
    assert model.compact(20_000).text == []
    assert len(model.messages) == 1


def test_errors_are_sorted_by_whether_a_retry_can_help():
    fake = FakeClaude(failure(429, **{"retry-after": "7"}), failure(529), failure(400))
    model = conversation(fake)
    model.add_user("go")
    with pytest.raises(TemporaryModelError) as limited:
        model.respond(1000)
    assert limited.value.retry_after == 7
    with pytest.raises(TemporaryModelError):
        model.respond(1000)
    with pytest.raises(ModelError):
        model.respond(1000)
    assert len(model.messages) == 1


def test_a_model_without_a_price_is_refused():
    with pytest.raises(ValueError, match="price"):
        Claude("unknown", "high", "", [], [])
