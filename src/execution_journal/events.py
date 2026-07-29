"""The journal event model — a journal is not a log.

A log line records *what happened*. A journal entry records *why*, and that
difference is three families of fields logs and chronological traces lack:

* **Intent** — ``goal`` (what this step is trying to accomplish) and
  ``justification`` (why the agent chose this step, now).
* **Evidence** — ``inputs``, ``outputs``, and content-hashed ``artifacts``,
  so an output can be traced back to the step that produced it.
* **Authority** — ``approval``, recording who allowed a side effect.

Every event also carries ``parent_id``, linking entries into an execution
graph rather than a flat timeline. That is the whole contribution: the schema.
Everything else in this package stores, renders, or replays these events.

A canonical entry, as stored::

    {"kind": "tool_call", "name": "github_search", "status": "completed",
     "goal": "Find repository context before answering",
     "justification": "Question names a specific codebase; grounding beats recall.",
     "inputs": {"query": "approval gate"}, "outputs": {"n_hits": 3},
     "artifacts": [], "approval": null, "duration_ms": 840, ...}
"""

from __future__ import annotations

import hashlib
import json
import time
import uuid
from dataclasses import dataclass, field
from enum import Enum
from pathlib import Path
from typing import Any


class EventKind(str, Enum):
    """What sort of thing an entry records."""

    RUN_START = "run_start"
    PLAN = "plan"
    ACTION = "action"
    TOOL_CALL = "tool_call"
    APPROVAL = "approval"
    ARTIFACT = "artifact"
    VERIFICATION = "verification"
    ERROR = "error"
    RUN_END = "run_end"


class Status(str, Enum):
    """Where an entry ended up."""

    RUNNING = "running"
    COMPLETED = "completed"
    FAILED = "failed"
    SKIPPED = "skipped"
    APPROVED = "approved"
    DENIED = "denied"
    PENDING = "pending"


def new_id() -> str:
    """Return a 12-hex-character identifier (a uuid4 fragment)."""
    return uuid.uuid4().hex[:12]


def now_ms() -> int:
    """Return the current time as epoch milliseconds."""
    return int(time.time() * 1000)


def hash_file(path: str | Path) -> str | None:
    """Content-hash a file as ``"sha256:" + first 16 hex chars``, or None if missing.

    A missing artifact is recorded honestly rather than silently dropped.
    """
    try:
        digest = hashlib.sha256(Path(path).read_bytes()).hexdigest()
    except OSError:
        return None
    return "sha256:" + digest[:16]


def make_artifact(path: str | Path, description: str = "") -> dict[str, Any]:
    """Build an artifact record ``{path, hash, description}``, hashing now."""
    return {"path": str(path), "hash": hash_file(path), "description": description}


@dataclass
class JournalEvent:
    """One entry in an execution journal: intent, evidence, authority, links."""

    run_id: str
    kind: EventKind
    name: str
    event_id: str = field(default_factory=new_id)
    parent_id: str | None = None
    goal: str | None = None
    justification: str | None = None
    status: Status = Status.RUNNING
    ts_start_ms: int = field(default_factory=now_ms)
    ts_end_ms: int | None = None
    inputs: dict[str, Any] = field(default_factory=dict)
    outputs: dict[str, Any] = field(default_factory=dict)
    artifacts: list[dict[str, Any]] = field(default_factory=list)
    approval: dict[str, Any] | None = None
    error: str | None = None
    meta: dict[str, Any] = field(default_factory=dict)

    @property
    def duration_ms(self) -> int | None:
        """Elapsed milliseconds, or None while the entry is still open."""
        if self.ts_end_ms is None:
            return None
        return self.ts_end_ms - self.ts_start_ms

    def finish(self, status: Status = Status.COMPLETED) -> JournalEvent:
        """Close the entry with a terminal status and stamp the end time."""
        self.status = status
        self.ts_end_ms = now_ms()
        return self

    def to_dict(self) -> dict[str, Any]:
        """Serialise to plain JSON types, including computed ``duration_ms``."""
        return {
            "run_id": self.run_id, "event_id": self.event_id, "parent_id": self.parent_id,
            "kind": self.kind.value, "name": self.name, "goal": self.goal,
            "justification": self.justification, "status": self.status.value,
            "ts_start_ms": self.ts_start_ms, "ts_end_ms": self.ts_end_ms,
            "duration_ms": self.duration_ms, "inputs": self.inputs,
            "outputs": self.outputs, "artifacts": self.artifacts,
            "approval": self.approval, "error": self.error, "meta": self.meta,
        }

    def to_json(self) -> str:
        """Serialise to a JSON string; unserialisable values fall back to repr."""
        return json.dumps(self.to_dict(), ensure_ascii=False, default=repr)

    @classmethod
    def from_dict(cls, data: dict[str, Any]) -> JournalEvent:
        """Rebuild an event from :meth:`to_dict` output (``duration_ms`` is dropped)."""
        d = {k: v for k, v in data.items() if k != "duration_ms"}
        d["kind"] = EventKind(d["kind"])
        d["status"] = Status(d["status"])
        return cls(**d)
