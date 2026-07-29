"""Tier 2 justifications for the Anthropic and OpenAI tool-calling loops.

Needs :mod:`justification` beside it. Deliberately provider-neutral: it rewrites tool
schemas and reads tool calls off a response, and never imports or constructs an SDK
client — you keep ownership of the call, so this works with the Anthropic SDK, the
OpenAI SDK, raw HTTP, or anything that speaks either wire shape, on any Python version.

    from execution_journal import Journal
    from provider_journal import journaled_tools, tool_results

    journal = Journal(goal="Answer the user's question")
    response = client.messages.create(
        model="claude-opus-5", max_tokens=4096,
        tools=journaled_tools(TOOLS),          # justification injected
        messages=messages,
    )
    results = tool_results(journal, response, {"github_search": github_search})
    if results:                                # empty on the turn the model answers in text
        messages += [{"role": "assistant", "content": response.content},
                     {"role": "user", "content": results}]

Each tool call becomes a TOOL_CALL entry carrying the model's own justification, and
``results`` is already in the shape that provider expects — ``tool_result`` blocks for
Anthropic, ``role: "tool"`` messages for OpenAI. The tools themselves never see the
justification argument.
"""

from __future__ import annotations

import json
from typing import Any, Callable

from execution_journal import Status
from justification import (
    JUSTIFICATION_KWARG,
    extract_justification,
    inject_justification_param,
    open_step,
    provenance,
)

ANTHROPIC, OPENAI = "anthropic", "openai"


def journaled_tools(tools: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """Return the tool schemas with a required ``justification`` added to each.

    Accepts Anthropic (``input_schema``) and OpenAI (``function.parameters``) shapes,
    mixed freely; the input list and its schemas are never mutated."""
    return [inject_justification_param(tool) for tool in tools]


def _blocks(response: Any, key: str) -> Any:
    """Read a field off an SDK object or the equivalent raw-HTTP dict."""
    if isinstance(response, dict):
        return response.get(key)
    return getattr(response, key, None)


def tool_calls(response: Any) -> list[dict[str, Any]]:
    """Extract this response's tool calls, justification split out from the arguments.

    Returns one dict per call: ``name``, ``args`` (the justification removed, so it is
    safe to splat into the tool), ``justification`` (None if the model omitted it,
    never fabricated), ``id`` (for the matching result), and ``provider``.
    """
    calls: list[dict[str, Any]] = []
    content = _blocks(response, "content")
    choices = _blocks(response, "choices")

    if content is not None and choices is None:  # Anthropic: tool_use content blocks
        for block in content:
            if _blocks(block, "type") != "tool_use":
                continue
            calls.append(_call(_blocks(block, "name"), _blocks(block, "input") or {},
                               _blocks(block, "id"), ANTHROPIC))
    elif choices:  # OpenAI: message.tool_calls with JSON-string arguments
        message = _blocks(choices[0], "message")
        for call in _blocks(message, "tool_calls") or []:
            fn = _blocks(call, "function")
            calls.append(_call(_blocks(fn, "name"), _blocks(fn, "arguments") or {},
                               _blocks(call, "id"), OPENAI))
    return calls


def _call(name: str, arguments: Any, call_id: Any, provider: str) -> dict[str, Any]:
    """One normalised call; malformed arguments are carried as ``error``, not raised,
    so one bad call in a parallel batch cannot kill the whole dispatch loop."""
    try:
        name, args, why = extract_justification(name, arguments)
    except ValueError as exc:
        return {"name": name, "args": {}, "justification": None, "id": call_id,
                "provider": provider, "error": str(exc)}
    args.pop(JUSTIFICATION_KWARG, None)  # splat-safe: the rider is for decorators, not callers
    return {"name": name, "args": args, "justification": why, "id": call_id,
            "provider": provider, "error": None}


def _result_block(call: dict[str, Any], content: str, is_error: bool) -> dict[str, Any]:
    """Shape one tool result the way its provider expects."""
    if call["provider"] == ANTHROPIC:
        block = {"type": "tool_result", "tool_use_id": call["id"], "content": content}
        if is_error:
            block["is_error"] = True  # never drop a failed call — the model must see it
        return block
    return {"role": "tool", "tool_call_id": call["id"], "name": call["name"],
            "content": content}


def tool_results(journal: Any, response: Any,
                 handlers: dict[str, Callable[..., Any]]) -> list[dict[str, Any]]:
    """Journal and run every tool call in a response; return the provider's result blocks.

    Each call opens a TOOL_CALL entry with the model's justification and
    ``meta.justification_source``, then runs ``handlers[name](**args)``. A handler that
    raises is recorded as a FAILED entry and returned as an error result rather than
    propagating, because a tool failure is information the model needs in order to
    recover — the journal keeps the traceback either way. An unhandled tool name is
    reported to the model the same way instead of raising.

    Pass **plain** functions as handlers. This adapter does the journaling, so a handler
    already wrapped in ``journal_tool``/``justified_tool`` would record a second, weaker
    entry for the same call.
    """
    results = []
    for call in tool_calls(response):
        args, why_raw = call["args"], call["justification"]
        why, meta = provenance(why_raw, None)
        handler = handlers.get(call["name"])
        step = open_step(journal, call["name"], why, meta, args)
        content, is_error = "", True
        try:
            if call["error"]:
                raise ValueError(call["error"])
            if handler is None:
                raise LookupError(f"no handler registered for {call['name']!r}")
            value = handler(**args)
            content, is_error = _stringify(value), False
            step.record_output(result=value if _jsonable(value) else content)
        except Exception as exc:  # noqa: BLE001 - reported to the model, not raised
            content = f"{type(exc).__name__}: {exc}"
            step.event.error = content
            step.record_output(error=content)
        except BaseException as exc:  # KeyboardInterrupt/SystemExit: close, then re-raise
            step.event.error = f"{type(exc).__name__}: {exc}"
            step.close(Status.FAILED)
            raise
        finally:  # a serialiser blowing up must not leak an open step either
            if step.event.ts_end_ms is None:
                step.close(Status.FAILED if is_error else Status.COMPLETED)
        results.append(_result_block(call, content, is_error))
    return results


def _jsonable(value: Any) -> bool:
    try:
        json.dumps(value)
    except (TypeError, ValueError):
        return False
    return True


def _stringify(value: Any) -> str:
    """Tool results cross the wire as text; keep JSON readable, pass strings through."""
    if isinstance(value, str):
        return value
    return json.dumps(value) if _jsonable(value) else str(value)
