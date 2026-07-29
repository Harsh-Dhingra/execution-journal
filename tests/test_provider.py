"""The provider adapter: Anthropic and OpenAI tool loops, no SDK installed."""

from __future__ import annotations

import copy
import json
from types import SimpleNamespace

import pytest

from execution_journal import Journal, Status
from justification import JUSTIFICATION_FIELD, JUSTIFICATION_PROMPT
from provider_journal import journaled_tools, tool_calls, tool_results

WHY = "The question references the codebase; I need the approval implementation."

ANTHROPIC_TOOL = {
    "name": "github_search",
    "description": "Search a repository.",
    "input_schema": {
        "type": "object",
        "properties": {"query": {"type": "string"}},
        "required": ["query"],
    },
}
OPENAI_TOOL = {
    "type": "function",
    "function": {
        "name": "github_search",
        "description": "Search a repository.",
        "parameters": {
            "type": "object",
            "properties": {"query": {"type": "string"}},
            "required": ["query"],
        },
    },
}


@pytest.fixture()
def journal(tmp_path):
    j = Journal(goal="Answer the question", db_path=tmp_path / "p.db")
    yield j
    j.close()


def _anthropic_response(*calls, text="Let me look."):
    """A Messages API response: a text block plus tool_use blocks."""
    blocks = [SimpleNamespace(type="text", text=text)]
    for i, (name, args) in enumerate(calls):
        blocks.append(SimpleNamespace(type="tool_use", id=f"toolu_{i}", name=name, input=args))
    return SimpleNamespace(content=blocks, stop_reason="tool_use")


def _openai_response(*calls):
    """A chat.completions response: tool_calls with JSON-string arguments."""
    tc = [
        SimpleNamespace(
            id=f"call_{i}", type="function",
            function=SimpleNamespace(name=name, arguments=json.dumps(args)),
        )
        for i, (name, args) in enumerate(calls)
    ]
    message = SimpleNamespace(role="assistant", content=None, tool_calls=tc)
    return SimpleNamespace(choices=[SimpleNamespace(message=message, finish_reason="tool_calls")])


# --- schema injection -------------------------------------------------------


def test_injects_into_the_anthropic_input_schema():
    out = journaled_tools([ANTHROPIC_TOOL])[0]
    schema = out["input_schema"]

    assert schema["properties"][JUSTIFICATION_FIELD] == {
        "type": "string", "description": JUSTIFICATION_PROMPT,
    }
    assert schema["required"] == ["query", "justification"]
    assert "parameters" not in out  # must not invent the OpenAI key


def test_injects_into_the_openai_function_parameters():
    out = journaled_tools([OPENAI_TOOL])[0]
    schema = out["function"]["parameters"]

    assert JUSTIFICATION_FIELD in schema["properties"]
    assert JUSTIFICATION_FIELD in schema["required"]
    assert "input_schema" not in out["function"]  # must not invent the Anthropic key


def test_injection_never_mutates_the_callers_tools():
    tools = [copy.deepcopy(ANTHROPIC_TOOL), copy.deepcopy(OPENAI_TOOL)]
    before = copy.deepcopy(tools)
    journaled_tools(tools)
    assert tools == before


def test_injects_into_a_tool_declared_without_a_schema():
    """A bare custom tool: Anthropic requires input_schema, so that is what we create."""
    out = journaled_tools([{"name": "ping", "description": "Ping."}])[0]

    assert out["input_schema"]["type"] == "object"
    assert out["input_schema"]["required"] == ["justification"]
    assert "parameters" not in out


@pytest.mark.parametrize("tool", [
    {"type": "web_search_20260209", "name": "web_search", "max_uses": 5},
    {"type": "bash_20250124", "name": "bash"},
    {"type": "text_editor_20250728", "name": "str_replace_based_edit_tool"},
    {"type": "code_execution_20260521", "name": "code_execution"},
    {"type": "memory_20250818", "name": "memory"},
])
def test_anthropic_defined_tools_pass_through_untouched(tool):
    """Server and built-in tools are declared by type+name; their schema is built into the
    model and cannot be extended. Adding a schema key makes the API reject the request."""
    assert journaled_tools([tool]) == [tool]


def test_a_tool_owning_a_justification_parameter_keeps_it():
    """Hijacking the argument would break the tool, so Tier 2 opts out for that tool."""
    tool = {
        "name": "record_decision",
        "input_schema": {
            "type": "object",
            "properties": {
                "decision": {"type": "string"},
                "justification": {"type": "string", "description": "Stored on the record."},
            },
            "required": ["decision", "justification"],
        },
    }
    assert journaled_tools([tool]) == [tool]


def test_flat_openai_function_tool_is_not_mistaken_for_the_nested_shape():
    """The Responses API declares function tools flat, with no nested "function" object."""
    out = journaled_tools([
        {"type": "function", "name": "get_time", "parameters": {"type": "object",
                                                                "properties": {}}}
    ])[0]
    assert JUSTIFICATION_FIELD in out["parameters"]["properties"]
    assert "function" not in out


def test_mixed_provider_shapes_in_one_list():
    out = journaled_tools([ANTHROPIC_TOOL, OPENAI_TOOL])
    assert JUSTIFICATION_FIELD in out[0]["input_schema"]["properties"]
    assert JUSTIFICATION_FIELD in out[1]["function"]["parameters"]["properties"]


# --- reading tool calls off a response --------------------------------------


def test_reads_anthropic_tool_use_blocks():
    response = _anthropic_response(("github_search", {"query": "gate", "justification": WHY}))
    (call,) = tool_calls(response)

    assert call["name"] == "github_search"
    assert call["justification"] == WHY
    assert call["args"]["query"] == "gate"
    assert JUSTIFICATION_FIELD not in call["args"]  # stripped before the tool sees it
    assert call["id"] == "toolu_0"
    assert call["provider"] == "anthropic"


def test_reads_openai_tool_calls_with_string_arguments():
    response = _openai_response(("github_search", {"query": "gate", "justification": WHY}))
    (call,) = tool_calls(response)

    assert call["justification"] == WHY
    assert call["args"]["query"] == "gate"
    assert call["id"] == "call_0"
    assert call["provider"] == "openai"


def test_reads_raw_http_dicts_for_both_providers():
    anthropic = {"content": [{"type": "tool_use", "id": "toolu_0", "name": "s",
                              "input": {"q": 1, "justification": WHY}}]}
    openai = {"choices": [{"message": {"tool_calls": [
        {"id": "call_0", "function": {"name": "s", "arguments": json.dumps({"q": 1})}}]}}]}

    assert tool_calls(anthropic)[0]["justification"] == WHY
    assert tool_calls(anthropic)[0]["provider"] == "anthropic"
    assert tool_calls(openai)[0]["args"] == {"q": 1}
    assert tool_calls(openai)[0]["provider"] == "openai"


def test_responses_without_tool_calls_yield_nothing():
    assert tool_calls(_anthropic_response()) == []
    assert tool_calls(_openai_response()) == []
    assert tool_calls(SimpleNamespace()) == []
    assert tool_calls({}) == []


def test_missing_justification_is_none_not_invented():
    response = _anthropic_response(("github_search", {"query": "gate"}))
    assert tool_calls(response)[0]["justification"] is None


# --- journaling and dispatch ------------------------------------------------


def test_dispatch_journals_the_model_justification_and_returns_a_result_block(journal):
    seen = {}

    def github_search(query):
        seen["query"] = query
        return {"n_hits": 3}

    response = _anthropic_response(("github_search", {"query": "gate", "justification": WHY}))
    results = tool_results(journal, response, {"github_search": github_search})

    assert seen == {"query": "gate"}  # the tool never sees the justification
    assert results == [{"type": "tool_result", "tool_use_id": "toolu_0",
                        "content": json.dumps({"n_hits": 3})}]

    event = next(e for e in journal.events() if e.name == "github_search")
    assert event.status is Status.COMPLETED
    assert event.justification == WHY
    assert event.meta["justification_source"] == "model"
    assert event.inputs == {"query": "gate"}
    assert event.outputs["result"] == {"n_hits": 3}


def test_dispatch_returns_openai_shaped_results(journal):
    response = _openai_response(("github_search", {"query": "gate", "justification": WHY}))
    results = tool_results(journal, response, {"github_search": lambda query: "ok"})

    assert results == [{"role": "tool", "tool_call_id": "call_0",
                        "name": "github_search", "content": "ok"}]


def test_a_failing_tool_is_journaled_and_reported_to_the_model(journal):
    def github_search(query):
        raise RuntimeError("index offline")

    response = _anthropic_response(("github_search", {"query": "gate", "justification": WHY}))
    results = tool_results(journal, response, {"github_search": github_search})

    assert results[0]["is_error"] is True
    assert "RuntimeError: index offline" in results[0]["content"]

    event = next(e for e in journal.events() if e.name == "github_search")
    assert event.status is Status.FAILED
    assert event.error == "RuntimeError: index offline"


def test_an_unhandled_tool_name_is_reported_not_raised(journal):
    response = _anthropic_response(("unknown_tool", {"justification": WHY}))
    results = tool_results(journal, response, {})

    assert results[0]["is_error"] is True
    assert "no handler registered" in results[0]["content"]
    assert next(e for e in journal.events() if e.name == "unknown_tool").status is Status.FAILED


def test_absent_justification_is_recorded_as_missing(journal):
    response = _anthropic_response(("github_search", {"query": "gate"}))
    tool_results(journal, response, {"github_search": lambda query: "ok"})

    event = next(e for e in journal.events() if e.name == "github_search")
    assert event.justification is None
    assert event.meta == {"justification_missing": True}


def test_arguments_named_like_journal_kwargs_survive(journal):
    seen = {}

    def create_task(name, goal):
        seen.update(name=name, goal=goal)
        return "created"

    response = _anthropic_response(
        ("create_task", {"name": "ship", "goal": "v0.1", "justification": WHY})
    )
    results = tool_results(journal, response, {"create_task": create_task})

    assert seen == {"name": "ship", "goal": "v0.1"}
    assert results[0]["content"] == "created"
    event = next(e for e in journal.events() if e.name == "create_task")
    assert event.inputs == {"name": "ship", "goal": "v0.1"}
    assert event.goal is None  # the tool's `goal` argument is evidence, not the step's goal


def test_unserialisable_results_still_cross_the_wire(journal):
    response = _anthropic_response(("build", {"justification": WHY}))
    results = tool_results(journal, response, {"build": lambda: object()})

    assert results[0]["content"].startswith("<object object")
    assert "is_error" not in results[0]


def test_parallel_tool_calls_each_get_one_result_in_order(journal):
    response = _anthropic_response(
        ("a", {"justification": "first"}),
        ("b", {"justification": "second"}),
        ("c", {"justification": "third"}),
    )
    results = tool_results(journal, response, {
        "a": lambda: "ra", "b": lambda: "rb", "c": lambda: "rc",
    })

    assert [r["tool_use_id"] for r in results] == ["toolu_0", "toolu_1", "toolu_2"]
    assert [r["content"] for r in results] == ["ra", "rb", "rc"]
    assert [e.justification for e in journal.events() if e.name in "abc"] == [
        "first", "second", "third",
    ]


def test_no_argument_tools_send_an_empty_arguments_string(journal):
    """OpenAI sends arguments: "" for a tool with no parameters."""
    response = _openai_response()
    response.choices[0].message.tool_calls = [
        SimpleNamespace(id="call_0", function=SimpleNamespace(name="ping", arguments=""))
    ]
    assert tool_calls(response)[0]["args"] == {}
    assert tool_results(journal, response, {"ping": lambda: "pong"})[0]["content"] == "pong"


@pytest.mark.parametrize("arguments", ["{not json", "[1, 2]", '"a string"'])
def test_malformed_arguments_are_reported_not_raised(journal, arguments):
    """One bad call must not kill dispatch for the others in the batch."""
    response = _openai_response()
    response.choices[0].message.tool_calls = [
        SimpleNamespace(id="call_0", function=SimpleNamespace(name="t", arguments=arguments)),
        SimpleNamespace(id="call_1", function=SimpleNamespace(
            name="ok", arguments=json.dumps({"justification": WHY}))),
    ]

    assert tool_calls(response)[0]["error"]
    results = tool_results(journal, response, {"t": lambda **kw: "x", "ok": lambda: "fine"})

    assert results[0]["content"].startswith("ValueError:")
    assert results[1]["content"] == "fine"  # the good call still ran
    assert next(e for e in journal.events() if e.name == "t").status is Status.FAILED


def test_keyboard_interrupt_closes_the_step_and_still_propagates(journal):
    """A BaseException must not leave an open step corrupting later parenting."""

    def boom():
        raise KeyboardInterrupt("ctrl-c")

    response = _anthropic_response(("boom", {"justification": WHY}))
    with pytest.raises(KeyboardInterrupt):
        tool_results(journal, response, {"boom": boom})

    event = next(e for e in journal.events() if e.name == "boom")
    assert event.status is Status.FAILED
    assert event.error == "KeyboardInterrupt: ctrl-c"

    with journal.step("after"):
        pass
    assert next(e for e in journal.events() if e.name == "after").parent_id == journal.root_id


def test_injection_is_idempotent():
    once = journaled_tools([ANTHROPIC_TOOL])
    twice = journaled_tools(once)
    assert twice[0]["input_schema"]["required"].count(JUSTIFICATION_FIELD) == 1
    assert twice == once


def test_calls_are_siblings_not_nested(journal):
    """Parallel calls must not adopt each other as parents."""
    response = _anthropic_response(("a", {"justification": "x"}), ("b", {"justification": "y"}))
    tool_results(journal, response, {"a": lambda: 1, "b": lambda: 2})

    parents = {e.parent_id for e in journal.events() if e.name in ("a", "b")}
    assert parents == {journal.root_id}


def test_arguments_named_self_do_not_collide(journal):
    """`self` collides with both tool_call's and record_input's own bound parameter."""
    response = _anthropic_response(("t", {"self": 1, "goal": "g", "justification": WHY}))
    results = tool_results(journal, response, {"t": lambda **kw: f"ran {sorted(kw)}"})

    assert results[0]["content"] == "ran ['goal', 'self']"
    event = next(e for e in journal.events() if e.name == "t")
    assert event.inputs == {"self": 1, "goal": "g"}
    assert event.goal is None


def test_a_non_string_justification_stays_renderable(journal, tmp_path):
    """A model can violate its own schema; the viewer must still export."""
    from execution_journal import export_html

    response = _anthropic_response(("s", {"justification": ["one", "two"]}))
    tool_results(journal, response, {"s": lambda: "ok"})

    event = next(e for e in journal.events() if e.name == "s")
    assert isinstance(event.justification, str)
    assert event.meta["justification_source"] == "model"
    assert export_html(journal.db_path, journal.run_id, tmp_path / "v.html").stat().st_size > 0


def test_a_serialiser_failure_is_reported_and_never_leaks_an_open_step(journal, monkeypatch):
    """Nothing after the handler may leak an open step and re-parent the rest of the run."""
    import provider_journal

    monkeypatch.setattr(provider_journal, "_stringify",
                        lambda value: (_ for _ in ()).throw(RecursionError("too deep")))
    response = _anthropic_response(("s", {"justification": WHY}), ("t", {"justification": WHY}))
    results = tool_results(journal, response, {"s": lambda: {"deep": True}, "t": lambda: "ok"})

    assert results[0]["is_error"] is True
    assert "RecursionError: too deep" in results[0]["content"]
    assert next(e for e in journal.events() if e.name == "s").status is Status.FAILED

    with journal.step("after"):
        pass
    assert next(e for e in journal.events() if e.name == "after").parent_id == journal.root_id
