"""Optional aisuite integration — Tier 2 justifications, in the model's words.

A required ``justification`` parameter is added to every tool the model sees, so
the same generation that picks an action also states why; it is stripped before
the real tool runs and stored with ``meta.justification_source = "model"``
(SPEC 8a). Everything here is stdlib-only and imports without aisuite.

Verified end-to-end against aisuite 0.1.14, whose tool path shapes this design:
``create()`` forwards ``tools`` only when ``max_turns`` is set, raises on
anything that is not an iterable of callables (a ``Tools`` instance included, so
subclassing it cannot work), and builds each schema from the function *signature*
and docstring — hence :func:`justified_tool`. Callers holding raw JSON schemas use
:func:`inject_justification_param` and :func:`journaled_tool_calls`."""

from __future__ import annotations

import copy
import functools
import hashlib
import inspect
import json
import re
from types import SimpleNamespace
from typing import Any, Callable

JUSTIFICATION_FIELD = "justification"
JUSTIFICATION_KWARG = "_journal_justification"
JUSTIFICATION_PROMPT = (
    "One sentence: why you are calling this tool right now, given the current goal."
)


def inject_justification_param(schema: dict[str, Any]) -> dict[str, Any]:
    """Copy a JSON tool schema, adding a required ``justification`` string; takes
    aisuite's flat spec or the OpenAI wrapper, and never mutates the input."""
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
    """Split a tool call into ``(name, cleaned_args, justification)``; the field
    rides along as ``_journal_justification`` and never reaches the tool. A model
    that omits it yields None, not a fabricated string."""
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


def _signature_with_justification(fn: Callable[..., Any]) -> inspect.Signature:
    # the tool's signature plus a required keyword-only justification: str
    sig = inspect.signature(fn)
    keep = [p for p in sig.parameters.values() if p.kind is not p.VAR_KEYWORD]
    var_kw = [p for p in sig.parameters.values() if p.kind is p.VAR_KEYWORD]
    added = inspect.Parameter(JUSTIFICATION_FIELD, inspect.Parameter.KEYWORD_ONLY, annotation=str)
    return sig.replace(parameters=[*keep, added, *var_kw])


def _doc_with_justification(fn: Callable[..., Any]) -> str:
    # documents justification, so the generated schema carries the ask
    doc = inspect.getdoc(fn) or fn.__name__
    line = f"    {JUSTIFICATION_FIELD}: {JUSTIFICATION_PROMPT}"
    if re.search(r"^\s*Args:\s*$", doc, re.M):
        return re.sub(r"^(\s*Args:\s*)$", "\\1\n" + line, doc, count=1, flags=re.M)
    return f"{doc}\n\nArgs:\n{line}"


def _journaled(journal: Any, fn: Callable[..., Any], static: str | None = None,
               expose: bool = False) -> Callable[..., Any]:
    # each call becomes a TOOL_CALL entry carrying its justification
    @functools.wraps(fn)
    def wrapper(*args: Any, **kwargs: Any) -> Any:
        declared = kwargs.pop(JUSTIFICATION_FIELD, None) if expose else None
        why, meta = _provenance(declared or kwargs.pop(JUSTIFICATION_KWARG, None), static)
        handle = journal.tool_call(fn.__name__, justification=why, meta=meta, **kwargs)
        if args:
            handle.record_input(args=[repr(a)[:200] for a in args])
        with handle:
            result = fn(*args, **kwargs)
            handle.record_output(**{"return": repr(result)[:500]})
            return result

    if expose:  # aisuite reads the schema off the signature and docstring
        wrapper.__signature__ = _signature_with_justification(fn)
        wrapper.__doc__ = _doc_with_justification(fn)
    return wrapper


def journal_tool(journal: Any, justification: str | None = None
                 ) -> Callable[[Callable[..., Any]], Callable[..., Any]]:
    """Decorator journaling a tool as a TOOL_CALL entry; a model-declared
    justification (``_journal_justification``) beats the static one."""
    return lambda fn: _journaled(journal, fn, static=justification)


def justified_tool(journal: Any, fn: Callable[..., Any]) -> Callable[..., Any]:
    """Wrap a tool so the model must justify each call, and every call is journaled.

    The wrapper keeps the original name and docstring but adds a required
    ``justification`` argument — what puts the field in the generated schema."""
    return _journaled(journal, fn, expose=True)


class JournaledClient:
    """Wrap an aisuite client so every completion becomes a journal entry;
    message content is hashed, not stored, unless ``record_content=True``."""

    def __init__(self, journal: Any, client: Any, record_content: bool = False) -> None:
        self.journal = journal
        self.client = client
        self.record_content = record_content
        self.chat = SimpleNamespace(completions=SimpleNamespace(create=self.create))

    def create(self, model: str, messages: list[dict[str, Any]], **kwargs: Any) -> Any:
        """Journal and forward one call; tools are wrapped with :func:`justified_tool`
        and ``max_turns`` defaults to 1 (aisuite drops tools without it)."""
        blob = json.dumps(messages, default=repr)
        inputs: dict[str, Any] = {"model": model, "n_messages": len(messages)}
        if self.record_content:
            inputs["messages"] = messages
        else:  # privacy default: hash message content, never store it
            inputs["content_sha256"] = hashlib.sha256(blob.encode()).hexdigest()[:16]
            inputs["content_chars"] = len(blob)
        tools = kwargs.pop("tools", None)
        if tools is not None:
            kwargs["tools"] = [justified_tool(self.journal, t) for t in tools]
            kwargs.setdefault("max_turns", 1)
        with self.journal.tool_call("llm_call", **inputs) as step:
            response = self.client.chat.completions.create(model=model, messages=messages, **kwargs)
            choice = (getattr(response, "choices", None) or [None])[0]
            usage = getattr(response, "usage", None)
            step.record_output(
                finish_reason=getattr(choice, "finish_reason", None),
                usage=usage.model_dump() if hasattr(usage, "model_dump") else usage,
            )
            return response
