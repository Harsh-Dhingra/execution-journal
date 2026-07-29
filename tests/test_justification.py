"""Justification provenance (SPEC 8a) — unit-testable without aisuite installed."""

from __future__ import annotations

import copy
import inspect

import pytest

from aisuite_journal import (
    JUSTIFICATION_KWARG,
    JUSTIFICATION_PROMPT,
    extract_justification,
    inject_justification_param,
    journal_tool,
    journaled_tool_calls,
    justified_tool,
)
from execution_journal import Journal

SCHEMA = {
    "name": "github_search",
    "description": "Search a repository.",
    "parameters": {
        "type": "object",
        "properties": {"query": {"type": "string"}},
        "required": ["query"],
    },
}


def test_injection_adds_a_required_justification_string():
    out = inject_justification_param(SCHEMA)
    prop = out["parameters"]["properties"]["justification"]

    assert prop["type"] == "string"
    assert "why you are calling this tool" in prop["description"]
    assert out["parameters"]["required"] == ["query", "justification"]


def test_injection_does_not_mutate_the_original_schema():
    original = copy.deepcopy(SCHEMA)
    inject_justification_param(SCHEMA)
    assert SCHEMA == original


def test_injection_handles_the_openai_function_wrapper():
    wrapped = {"type": "function", "function": copy.deepcopy(SCHEMA)}
    out = inject_justification_param(wrapped)
    params = out["function"]["parameters"]

    assert "justification" in params["properties"]
    assert "justification" in params["required"]
    assert "justification" not in wrapped["function"]["parameters"]["properties"]


def test_extraction_strips_the_field_from_tool_arguments():
    name, args, why = extract_justification(
        "github_search",
        '{"query": "approval gate", "justification": "The question references the codebase."}',
    )

    assert name == "github_search"
    assert why == "The question references the codebase."
    assert "justification" not in args
    assert args["query"] == "approval gate"
    assert args[JUSTIFICATION_KWARG] == why  # rides along for journal_tool


def test_extraction_of_a_missing_justification_never_fabricates():
    _, args, why = extract_justification("github_search", {"query": "gate"})
    assert why is None
    assert args == {"query": "gate"}


def test_journaled_tool_calls_reads_a_response_object():
    class Fn:
        name = "github_search"
        arguments = '{"query": "gate", "justification": "Grounding beats recall."}'

    class Call:
        function = Fn()

    class Message:
        tool_calls = [Call()]

    class Choice:
        message = Message()

    class Response:
        choices = [Choice()]

    assert journaled_tool_calls(Response()) == [
        ("github_search", {"query": "gate", JUSTIFICATION_KWARG: "Grounding beats recall."},
         "Grounding beats recall."),
    ]
    assert journaled_tool_calls(object()) == []


@pytest.fixture()
def journal(tmp_path):
    j = Journal(goal="Answer the question", db_path=tmp_path / "j.db")
    yield j
    j.close()


def _entry(journal, name="github_search"):
    return next(e for e in journal.events() if e.name == name)


def test_model_declared_justification_beats_the_static_one(journal):
    @journal_tool(journal, justification="Static developer reason.")
    def github_search(query, **kwargs):
        return {"n_hits": 3}

    github_search(query="gate", **{JUSTIFICATION_KWARG: "Model reason at decision time."})

    event = _entry(journal)
    assert event.justification == "Model reason at decision time."
    assert event.meta["justification_source"] == "model"
    assert event.inputs == {"query": "gate"}  # the tool never sees the field


def test_static_justification_is_used_when_the_model_declares_none(journal):
    @journal_tool(journal, justification="Retry once against the cached mirror.")
    def github_search(query):
        return {"n_hits": 1}

    github_search(query="gate")

    event = _entry(journal)
    assert event.justification == "Retry once against the cached mirror."
    assert event.meta["justification_source"] == "developer"


def test_absent_justification_is_recorded_as_missing(journal):
    @journal_tool(journal)
    def github_search(query):
        return {"n_hits": 0}

    github_search(query="gate")

    event = _entry(journal)
    assert event.justification is None
    assert event.meta == {"justification_missing": True}
    assert "justification_source" not in event.meta


def test_injection_description_matches_the_spec_prompt():
    prop = inject_justification_param(SCHEMA)["parameters"]["properties"]["justification"]
    assert prop["description"] == JUSTIFICATION_PROMPT
    assert JUSTIFICATION_PROMPT == (
        "One sentence: why you are calling this tool right now, given the current goal."
    )


def test_justified_tool_puts_justification_on_the_signature(journal):
    """aisuite builds each tool schema from the signature, so the field must live there."""

    def github_search(query: str, repo: str) -> dict:
        """Search a repository.

        Args:
            query: what to search for
            repo: which repo
        """
        return {"n_hits": 3}

    wrapped = justified_tool(journal, github_search)
    params = inspect.signature(wrapped).parameters

    assert list(params) == ["query", "repo", "justification"]
    assert params["justification"].annotation is str
    assert params["justification"].default is inspect.Parameter.empty  # required
    assert wrapped.__name__ == "github_search"
    assert f"justification: {JUSTIFICATION_PROMPT}" in wrapped.__doc__
    assert "query: what to search for" in wrapped.__doc__  # original Args preserved


def test_justified_tool_documents_justification_without_an_args_section(journal):
    def ping() -> str:
        """Ping the service."""
        return "pong"

    doc = justified_tool(journal, ping).__doc__
    assert doc.startswith("Ping the service.")
    assert f"Args:\n    justification: {JUSTIFICATION_PROMPT}" in doc


def test_justified_tool_strips_justification_before_calling_the_tool(journal):
    seen = {}

    def github_search(query: str) -> dict:
        """Search."""
        seen.update(query=query)
        return {"n_hits": 3}

    wrapped = justified_tool(journal, github_search)
    assert wrapped(query="gate", justification="Grounding beats recall.") == {"n_hits": 3}

    assert seen == {"query": "gate"}  # the tool never sees the field
    event = _entry(journal)
    assert event.justification == "Grounding beats recall."
    assert event.meta["justification_source"] == "model"
    assert event.inputs == {"query": "gate"}


def test_justified_tool_survives_arguments_named_like_journal_kwargs(journal):
    """A tool argument called `name` or `goal` must not collide with Journal.tool_call."""
    seen = {}

    def create_task(name: str, goal: str, kind: str = "chore") -> str:
        """Create a task."""
        seen.update(name=name, goal=goal, kind=kind)
        return f"{name}:{goal}"

    wrapped = justified_tool(journal, create_task)
    assert wrapped(name="ship", goal="v0.1", justification="The plan says so.") == "ship:v0.1"

    assert seen == {"name": "ship", "goal": "v0.1", "kind": "chore"}  # tool got everything
    event = next(e for e in journal.events() if e.name == "create_task")
    assert event.inputs == {"name": "ship", "goal": "v0.1"}  # recorded, not forwarded as kwargs
    assert event.goal is None  # the tool's `goal` argument is evidence, not the step's goal
    assert event.justification == "The plan says so."


def test_rider_kwarg_never_leaks_when_both_are_present(journal):
    """Both justification channels present: neither may reach the tool."""
    seen = {}

    def search(query: str) -> str:
        """Search."""
        seen.update(query=query)
        return query

    wrapped = justified_tool(journal, search)
    assert wrapped(query="gate", justification="model reason",
                   **{JUSTIFICATION_KWARG: "rider reason"}) == "gate"

    assert seen == {"query": "gate"}
    event = next(e for e in journal.events() if e.name == "search")
    assert event.justification == "model reason"  # the exposed field wins over the rider
    assert event.inputs == {"query": "gate"}


def test_justified_tool_keeps_var_keyword_last(journal):
    def tool(query: str, **extra) -> str:
        """Search."""
        return query

    params = list(inspect.signature(justified_tool(journal, tool)).parameters)
    assert params == ["query", "justification", "extra"]


def test_tool_exceptions_are_journaled_and_re_raised(journal):
    @journal_tool(journal, justification="Because.")
    def github_search(query):
        raise RuntimeError("index offline")

    with pytest.raises(RuntimeError, match="index offline"):
        github_search(query="gate")

    assert _entry(journal).error == "RuntimeError: index offline"
