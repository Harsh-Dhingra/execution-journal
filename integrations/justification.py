"""Tier 2 justifications — the shared mechanism, stdlib only, no SDK imports.

A required ``justification`` parameter is added to every tool the model sees, so the
same generation that picks an action also states why. The field is stripped before
the real tool runs and stored on the journal entry with
``meta.justification_source = "model"`` (SPEC 8a).

This module is provider-neutral: it rewrites JSON tool schemas and reads tool-call
arguments, and never constructs a client or calls an API. The provider-specific
adapters sit next to it — :mod:`provider_journal` for the Anthropic and OpenAI wire
shapes, :mod:`aisuite_journal` for aisuite, which generates schemas from function
signatures instead of accepting JSON.

Three schema shapes are handled, because the field lives in a different place in each:

===================  =============================================================
Anthropic Messages   ``{"name", "description", "input_schema": {...}}``
OpenAI chat          ``{"type": "function", "function": {..., "parameters": {...}}}``
aisuite flat spec    ``{"name", "description", "parameters": {...}}``
===================  =============================================================
"""

from __future__ import annotations

import copy
import functools
import inspect
import json
import re
from typing import Any, Callable

from execution_journal.journal import safe_repr

JUSTIFICATION_FIELD = "justification"
JUSTIFICATION_KWARG = "_journal_justification"
JUSTIFICATION_PROMPT = (
    "One sentence: why you are calling this tool right now, given the current goal."
)
# Journal.step's own keyword names, plus the implicit ones a bound method already has:
# a tool argument so named is recorded as evidence rather than forwarded as a kwarg
RESERVED = ("name", "goal", "justification", "kind", "meta", "self", "cls")


def schema_of(tool: dict[str, Any], create: bool = True) -> dict[str, Any] | None:
    """Return the mutable JSON-Schema object inside a tool definition, or None.

    None means this tool has no schema to inject into and none may be invented —
    Anthropic's server and built-in tools are declared by ``type`` and ``name`` alone
    (``{"type": "web_search_20260209", "name": "web_search"}``), and adding a schema
    key to one makes the Messages API reject the whole request.
    """
    body = tool.get("function")
    target = body if isinstance(body, dict) else tool  # OpenAI nests, everyone else doesn't
    for key in ("input_schema", "parameters"):
        if isinstance(target.get(key), dict):
            schema = target[key]
            schema.setdefault("type", "object")
            schema.setdefault("properties", {})
            return schema
    kind = tool.get("type")
    if kind not in (None, "function") or not create:
        return None  # a typed, schema-less tool is Anthropic-defined — leave it alone
    # A bare {name, description}: Anthropic custom tools require input_schema, while a
    # flat OpenAI function tool uses parameters.
    schema = target.setdefault("parameters" if kind == "function" else "input_schema", {})
    schema.update({"type": "object", "properties": schema.get("properties", {})})
    return schema


def owns_justification(tool: dict[str, Any]) -> bool:
    """True if the tool declares its own ``justification`` parameter, which we must not steal."""
    schema = schema_of(tool, create=False) or {}
    prop = schema.get("properties", {}).get(JUSTIFICATION_FIELD)
    return bool(prop) and prop.get("description") != JUSTIFICATION_PROMPT


def inject_justification_param(tool: dict[str, Any]) -> dict[str, Any]:
    """Copy a tool definition, adding a required ``justification`` string.

    Handles the Anthropic (``input_schema``), OpenAI (nested or flat ``parameters``) and
    aisuite shapes, and never mutates its input. Returns the tool **unchanged** when
    there is no schema to inject into, or when the tool already declares a
    ``justification`` parameter of its own — hijacking that argument would break the
    tool, so Tier 2 is simply unavailable for it."""
    out = copy.deepcopy(tool)
    if owns_justification(out):
        return out
    schema = schema_of(out)
    if schema is None:
        return out
    schema["properties"][JUSTIFICATION_FIELD] = {
        "type": "string", "description": JUSTIFICATION_PROMPT,
    }
    required = schema.setdefault("required", [])
    if JUSTIFICATION_FIELD not in required:
        required.append(JUSTIFICATION_FIELD)
    return out


def extract_justification(name: str, arguments: dict[str, Any] | str
                          ) -> tuple[str, dict[str, Any], str | None]:
    """Split a tool call into ``(name, cleaned_args, justification)``.

    Accepts a parsed dict (Anthropic ``tool_use.input``) or a JSON string (OpenAI
    ``function.arguments``). The field never reaches the tool — it rides along as
    ``_journal_justification``. A model that omits it yields None, not a fabricated
    string.

    Raises ValueError on arguments that are not a JSON object — models do occasionally
    emit malformed JSON, and callers dispatching in a loop need to tell that apart from
    a tool that genuinely failed."""
    if isinstance(arguments, str):
        try:
            arguments = json.loads(arguments)
        except json.JSONDecodeError as exc:
            raise ValueError(f"tool {name!r} sent malformed JSON arguments: {exc}") from exc
    if not isinstance(arguments, dict):
        raise ValueError(
            f"tool {name!r} arguments must be a JSON object, got {type(arguments).__name__}"
        )
    args = dict(arguments)
    why = args.pop(JUSTIFICATION_FIELD, None)
    if why is not None:
        args[JUSTIFICATION_KWARG] = why
    return name, args, why


def provenance(declared: str | None, static: str | None) -> tuple[str | None, dict[str, Any]]:
    """Resolve which justification won, and the ``meta`` recording that."""
    why = declared or static  # model-declared beats developer-declared
    if why is None:
        return None, {"justification_missing": True}
    if not isinstance(why, str):
        why = str(why)  # models do violate their own schema; exporters need text
    return why, {"justification_source": "model" if declared else "developer"}


def open_step(journal: Any, name: str, why: str | None, meta: dict[str, Any],
              args: dict[str, Any]) -> Any:
    """Open a TOOL_CALL entry, keeping Journal's reserved kwargs out of ``**inputs``."""
    safe = {k: v for k, v in args.items() if k not in RESERVED}
    handle = journal.tool_call(name, justification=why, meta=meta, **safe)
    # Reserved names are set on the event directly: passing them as kwargs would collide
    # with tool_call's own parameters, and with record_input's `self`.
    handle.event.inputs.update({k: v for k, v in args.items() if k in RESERVED})
    return handle


def _signature_with_justification(fn: Callable[..., Any]) -> inspect.Signature:
    # the tool's signature plus a required keyword-only justification: str
    params = list((sig := inspect.signature(fn)).parameters.values())
    added = inspect.Parameter(JUSTIFICATION_FIELD, inspect.Parameter.KEYWORD_ONLY, annotation=str)
    at = next((i for i, p in enumerate(params) if p.kind is p.VAR_KEYWORD), len(params))
    return sig.replace(parameters=[*params[:at], added, *params[at:]])


def _doc_with_justification(fn: Callable[..., Any]) -> str:
    # documents justification, so a signature-derived schema carries the ask
    doc = inspect.getdoc(fn) or fn.__name__
    line = f"    {JUSTIFICATION_FIELD}: {JUSTIFICATION_PROMPT}"
    if re.search(r"^\s*Args:\s*$", doc, re.M):
        return re.sub(r"^(\s*Args:\s*)$", "\\1\n" + line, doc, count=1, flags=re.M)
    return f"{doc}\n\nArgs:\n{line}"


def journaled(journal: Any, fn: Callable[..., Any], static: str | None = None,
              expose: bool = False) -> Callable[..., Any]:
    """Wrap a tool so each call is a TOOL_CALL entry carrying its justification.

    With ``expose``, the wrapper also takes a required ``justification`` argument and
    documents it — for frameworks that derive the schema from the signature."""

    owns = JUSTIFICATION_FIELD in inspect.signature(fn).parameters
    intercept = expose and not owns  # never steal a parameter the tool declares itself

    @functools.wraps(fn)
    def wrapper(*args: Any, **kwargs: Any) -> Any:
        rider = kwargs.pop(JUSTIFICATION_KWARG, None)  # popped even if unused, never leaks
        declared = (kwargs.pop(JUSTIFICATION_FIELD, None) if intercept else None) or rider
        why, meta = provenance(declared, static)
        handle = open_step(journal, fn.__name__, why, meta, kwargs)
        if args:
            handle.record_input(args=[safe_repr(a, 200) for a in args])
        with handle:
            result = fn(*args, **kwargs)
            handle.record_output(**{"return": safe_repr(result, 500)})
            return result

    if intercept:
        wrapper.__signature__ = _signature_with_justification(fn)
        wrapper.__doc__ = _doc_with_justification(fn)
    return wrapper


def journal_tool(journal: Any, justification: str | None = None
                 ) -> Callable[[Callable[..., Any]], Callable[..., Any]]:
    """Decorator journaling a tool as a TOOL_CALL entry; a model-declared justification
    (``_journal_justification``) beats the static one given here."""
    return lambda fn: journaled(journal, fn, static=justification)


def justified_tool(journal: Any, fn: Callable[..., Any]) -> Callable[..., Any]:
    """Wrap a tool so the model must justify each call; the wrapper keeps the tool's
    name and docstring, adding the required ``justification`` argument."""
    return journaled(journal, fn, expose=True)
