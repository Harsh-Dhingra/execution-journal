"""Optional aisuite integration — Tier 2 justifications, in the model's words.

The mechanism lives in :mod:`justification` (stdlib only, needed beside this file);
this module is the aisuite-shaped adapter. For the Anthropic and OpenAI tool loops,
use :mod:`provider_journal` instead — it works on any Python version, while the
aisuite extra is capped at 3.11 by aisuite's own docstring-parser pin.

Verified end-to-end against aisuite 0.1.14, which builds each tool schema from the
function *signature* and docstring, forwards ``tools`` only when ``max_turns`` is set,
and rejects anything that is not an iterable of callables (a ``Tools`` instance
included, so subclassing it cannot work) — hence :func:`justified_tool`, which puts
the parameter on the wrapper's signature.
"""

from __future__ import annotations

import hashlib
import json
from types import SimpleNamespace
from typing import Any

from justification import (  # re-exported: this module is the documented entry point
    JUSTIFICATION_FIELD,
    JUSTIFICATION_KWARG,
    JUSTIFICATION_PROMPT,
    RESERVED,
    extract_justification,
    inject_justification_param,
    journal_tool,
    justified_tool,
)

__all__ = [
    "JUSTIFICATION_FIELD",
    "JUSTIFICATION_KWARG",
    "JUSTIFICATION_PROMPT",
    "JournaledClient",
    "RESERVED",
    "extract_justification",
    "inject_justification_param",
    "journal_tool",
    "journaled_tool_calls",
    "justified_tool",
]


def journaled_tool_calls(response: Any) -> list[tuple[str, dict[str, Any], str | None]]:
    """Extract ``(name, cleaned_args, justification)`` for a response's tool calls."""
    choices = getattr(response, "choices", None) or []
    calls = (getattr(choices[0].message, "tool_calls", None) or []) if choices else []
    return [extract_justification(c.function.name, c.function.arguments) for c in calls]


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
        if kwargs.get("tools") is not None:
            kwargs["tools"] = [justified_tool(self.journal, t) for t in kwargs["tools"]]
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
