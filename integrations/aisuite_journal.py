"""Optional aisuite integration — Tier 2 justifications, in the model's words.

A required ``justification`` parameter is injected into every tool schema before
it reaches the model, so the same generation that picks an action also states
why; it is stripped before the real tool runs and stored with
``meta.justification_source = "model"`` (SPEC 8a).

Checked against aisuite 0.1.14: ``create()`` forwards ``tools`` only with
``max_turns`` set, and aisuite runs the tools itself in ``Tools.execute_tool``
— so :class:`JustifiedTools` hooks that loop, while :func:`journaled_tool_calls`
suits callers dispatching tools themselves. Helpers here are stdlib-only; the
classes need ``pip install execution-journal[aisuite]``."""

from __future__ import annotations

import copy
import functools
import hashlib
import json
from types import SimpleNamespace
from typing import Any, Callable

try:  # optional — the helpers below work without it
    from aisuite.utils.tools import Tools as _AisuiteTools
except ImportError:  # pragma: no cover - only when aisuite is absent
    _AisuiteTools = object

JUSTIFICATION_FIELD = "justification"
JUSTIFICATION_KWARG = "_journal_justification"
JUSTIFICATION_PROMPT = "One sentence: why you are calling this tool now, given the goal."


def inject_justification_param(schema: dict[str, Any]) -> dict[str, Any]:
    """Copy a schema, adding a required ``justification`` string parameter.

    Takes aisuite's flat spec or the OpenAI wrapper; never mutates the input."""
    out = copy.deepcopy(schema)
    target = out["function"] if out.get("type") == "function" else out
    params = target.setdefault("parameters", {})
    params.setdefault("type", "object")
    props = params.setdefault("properties", {})
    props[JUSTIFICATION_FIELD] = {"type": "string", "description": JUSTIFICATION_PROMPT}
    required = params.setdefault("required", [])
    if JUSTIFICATION_FIELD not in required:
        required.append(JUSTIFICATION_FIELD)
    return out


def extract_justification(name: str, arguments: dict[str, Any] | str
                          ) -> tuple[str, dict[str, Any], str | None]:
    """Split a tool call into ``(name, cleaned_args, justification)``.

    The justification never reaches the tool — it rides along as
    ``_journal_justification``. A model that omits it yields None, not a
    fabricated string."""
    args = json.loads(arguments) if isinstance(arguments, str) else dict(arguments)
    why = args.pop(JUSTIFICATION_FIELD, None)
    if why is not None:
        args[JUSTIFICATION_KWARG] = why
    return name, args, why


def journaled_tool_calls(response: Any) -> list[tuple[str, dict[str, Any], str | None]]:
    """Extract ``(name, cleaned_args, justification)`` for a response's tool calls."""
    choices = getattr(response, "choices", None) or []
    calls = (getattr(choices[0].message, "tool_calls", None) or []) if choices else []
    return [extract_justification(c.function.name, c.function.arguments) for c in calls]


def _provenance(declared: str | None, static: str | None) -> tuple[str | None, dict[str, Any]]:
    why = declared or static  # model-declared beats developer-declared
    if why is None:
        return None, {"justification_missing": True}
    return why, {"justification_source": "model" if declared else "developer"}


def journal_tool(journal: Any, justification: str | None = None
                 ) -> Callable[[Callable[..., Any]], Callable[..., Any]]:
    """Decorator journaling a tool function as a TOOL_CALL entry (Tier 2 wins)."""
    def decorator(fn: Callable[..., Any]) -> Callable[..., Any]:
        @functools.wraps(fn)
        def wrapper(*args: Any, **kwargs: Any) -> Any:
            why, meta = _provenance(kwargs.pop(JUSTIFICATION_KWARG, None), justification)
            handle = journal.tool_call(fn.__name__, justification=why, meta=meta, **kwargs)
            if args:
                handle.record_input(args=[repr(a)[:200] for a in args])
            with handle:
                result = fn(*args, **kwargs)
                handle.record_output(**{"return": repr(result)[:500]})
                return result
        return wrapper
    return decorator


class JustifiedTools(_AisuiteTools):  # type: ignore[misc]
    """aisuite ``Tools`` that ask the model to justify each call, and journal it."""

    def __init__(self, journal: Any, tools: list[Callable[..., Any]] | None = None) -> None:
        super().__init__(tools)
        self._journal = journal

    def tools(self, format: str = "openai") -> list[dict[str, Any]]:
        """Return the tool schemas with ``justification`` injected."""
        return [inject_justification_param(spec) for spec in super().tools(format)]

    def execute_tool(self, tool_calls: Any) -> tuple[list[Any], list[Any]]:
        """Strip each call's justification, journal it, then run the real tool."""
        calls = tool_calls if isinstance(tool_calls, list) else [tool_calls]
        results, messages = [], []
        for call in calls:
            fn = call["function"] if isinstance(call, dict) else call.function
            name, raw = ((fn["name"], fn["arguments"]) if isinstance(fn, dict)
                         else (fn.name, fn.arguments))
            _, cleaned, why = extract_justification(name, raw)
            cleaned.pop(JUSTIFICATION_KWARG, None)
            why, meta = _provenance(why, None)  # aisuite calls are always Tier 2
            stripped = {"id": call["id"] if isinstance(call, dict) else getattr(call, "id", ""),
                        "type": "function",
                        "function": {"name": name, "arguments": json.dumps(cleaned)}}
            with self._journal.tool_call(name, justification=why, meta=meta, **cleaned) as step:
                result, message = super().execute_tool(stripped)
                step.record_output(**{"return": repr(result[0])[:500]})
            results.extend(result)
            messages.extend(message)
        return results, messages


class JournaledClient:
    """Wrap an aisuite client so every completion becomes a journal entry;
    message content is hashed, not stored, unless ``record_content=True``."""

    def __init__(self, journal: Any, client: Any, record_content: bool = False) -> None:
        self.journal = journal
        self.client = client
        self.record_content = record_content
        self.chat = SimpleNamespace(completions=SimpleNamespace(create=self.create))

    def create(self, model: str, messages: list[dict[str, Any]], **kwargs: Any) -> Any:
        """Journal and forward one ``chat.completions.create`` call."""
        blob = json.dumps(messages, default=repr)
        inputs: dict[str, Any] = {"model": model, "n_messages": len(messages)}
        if self.record_content:
            inputs["messages"] = messages
        else:  # privacy default: hash message content, never store it
            inputs["content_sha256"] = hashlib.sha256(blob.encode()).hexdigest()[:16]
            inputs["content_chars"] = len(blob)
        tools = kwargs.pop("tools", None)
        if tools is not None:
            kwargs["tools"] = (tools if isinstance(tools, JustifiedTools)
                               else JustifiedTools(self.journal, tools))
            kwargs.setdefault("max_turns", 1)  # aisuite drops tools without it
        with self.journal.tool_call("llm_call", **inputs) as step:
            response = self.client.chat.completions.create(model=model, messages=messages, **kwargs)
            choice = (getattr(response, "choices", None) or [None])[0]
            usage = getattr(response, "usage", None)
            step.record_output(
                finish_reason=getattr(choice, "finish_reason", None),
                usage=usage.model_dump() if hasattr(usage, "model_dump") else usage,
            )
            return response
