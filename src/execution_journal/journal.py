"""The instrumentation surface: :class:`Journal`, step handles, and :class:`Replayer`.

Adoption is meant to cost three lines — construct a ``Journal``, wrap the steps
you care about, call ``finish``. Nothing here knows about any agent framework:
adapters translate framework callbacks into these calls, never the reverse.
"""

from __future__ import annotations

import functools
from contextvars import ContextVar
from pathlib import Path
from typing import Any, Callable

from .events import EventKind, JournalEvent, Status, make_artifact, new_id
from .storage import DEFAULT_DB_PATH, SQLiteStore

_ARG_REPR_LIMIT = 200
_RETURN_REPR_LIMIT = 500
# Parent stacks live in a ContextVar keyed by run, so concurrent asyncio tasks and
# threads each nest independently instead of adopting each other's open steps.
_PARENTS: ContextVar[dict[str, tuple[str, ...]]] = ContextVar("_ej_parents", default={})


def safe_repr(value: Any, limit: int) -> str:
    """``repr(value)`` clipped to ``limit`` chars, never raising — instrumentation must not
    break the call it wraps, so a failing ``__repr__`` is recorded rather than raised."""
    try:
        text = repr(value)
    except Exception as exc:  # noqa: BLE001 - any repr failure, however exotic
        text = f"<unreprable {type(value).__name__}: {exc}>"
    return text if len(text) <= limit else text[:limit] + "…"


class _StepHandle:
    """A live journal entry: a context manager plus chainable enrichers. Clean exit
    closes it COMPLETED; an exception is recorded, closed FAILED, and re-raised."""

    def __init__(self, journal: Journal, event: JournalEvent, token: Any = None) -> None:
        self.journal = journal
        self.event = event
        self.token = token

    def record_input(self, **kwargs: Any) -> _StepHandle:
        """Add evidence about what went into this step."""
        self.event.inputs.update(kwargs)
        return self

    def record_output(self, **kwargs: Any) -> _StepHandle:
        """Add evidence about what this step produced."""
        self.event.outputs.update(kwargs)
        return self

    def artifact(self, path: str | Path, description: str = "") -> _StepHandle:
        """Register a file produced by this step, content-hashed at call time."""
        self.event.artifacts.append(make_artifact(path, description))
        return self

    def close(self, status: Status = Status.COMPLETED) -> JournalEvent:
        """Close the entry, persist it, and pop it off the parent stack."""
        self.event.finish(status)
        try:
            self.journal._store.save(self.event)
        finally:  # a failed save must not leave this step parenting the rest of the run
            self.journal._pop(self.token)
        return self.event

    def __enter__(self) -> _StepHandle:
        return self

    def __exit__(self, exc_type, exc, tb) -> bool:
        if exc_type is None:
            self.close(Status.COMPLETED)
        else:
            self.event.error = f"{exc_type.__name__}: {exc}"
            self.close(Status.FAILED)
        return False  # never swallow


class Journal:
    """An execution journal for one agent run, persisted to one SQLite file:
    ``Journal(goal=...)``, ``with journal.tool_call(...)``, ``journal.finish(...)``."""

    def __init__(
        self, goal: str, run_id: str | None = None,
        db_path: str | Path = DEFAULT_DB_PATH, actor: str = "agent",
    ) -> None:
        self.goal = goal
        self.run_id = run_id or new_id()
        self.actor = actor
        self.db_path = Path(db_path)
        self._store = SQLiteStore(self.db_path)

        root = JournalEvent(run_id=self.run_id, kind=EventKind.RUN_START,
                            name="run", goal=goal, meta={"actor": actor})
        root.finish(Status.COMPLETED)
        self._store.save(root)
        self.root_id = root.event_id

    def _parent(self) -> str:
        return _PARENTS.get().get(self.run_id, (self.root_id,))[-1]

    def _push(self, event_id: str) -> Any:
        stacks = dict(_PARENTS.get())
        stacks[self.run_id] = stacks.get(self.run_id, (self.root_id,)) + (event_id,)
        return _PARENTS.set(stacks)

    def _pop(self, token: Any) -> None:
        try:
            _PARENTS.reset(token)
        except ValueError:
            pass  # closed from a different context than it was opened in

    def step(
        self, name: str, goal: str | None = None, justification: str | None = None,
        kind: EventKind = EventKind.ACTION, meta: dict[str, Any] | None = None,
        **inputs: Any,
    ) -> _StepHandle:
        """Open a step; extra keyword arguments are recorded as its inputs.

        Saved immediately as RUNNING (a run in progress is already visible in the
        file) and pushed onto the parent stack, so steps opened inside it become
        children. ``goal``, ``justification``, ``kind`` and ``meta`` are reserved
        names — record inputs so named via ``record_input``."""
        event = JournalEvent(
            run_id=self.run_id, kind=kind, name=name, parent_id=self._parent(),
            goal=goal, justification=justification,
            inputs=dict(inputs), meta=dict(meta or {}),
        )
        self._store.save(event)
        return _StepHandle(self, event, self._push(event.event_id))

    def tool_call(
        self, name: str, justification: str | None = None, goal: str | None = None,
        meta: dict[str, Any] | None = None, **inputs: Any,
    ) -> _StepHandle:
        """Open a step recording an external tool invocation."""
        return self.step(
            name, goal=goal, justification=justification,
            kind=EventKind.TOOL_CALL, meta=meta, **inputs,
        )

    def step_fn(
        self, goal: str | None = None, justification: str | None = None,
        kind: EventKind = EventKind.ACTION, name: str | None = None,
        meta: dict[str, Any] | None = None,
    ) -> Callable[[Callable[..., Any]], Callable[..., Any]]:
        """Decorator factory: journal every call to the wrapped function; arguments
        and return value are recorded as truncated reprs, exceptions re-raised."""

        def decorator(fn: Callable[..., Any]) -> Callable[..., Any]:
            @functools.wraps(fn)
            def wrapper(*args: Any, **kwargs: Any) -> Any:
                handle = self.step(
                    name or fn.__name__, goal=goal,
                    justification=justification, kind=kind, meta=meta,
                )
                handle.record_input(
                    args=[safe_repr(a, _ARG_REPR_LIMIT) for a in args],
                    kwargs={k: safe_repr(v, _ARG_REPR_LIMIT) for k, v in kwargs.items()})
                with handle:
                    result = fn(*args, **kwargs)
                    handle.record_output(**{"return": safe_repr(result, _RETURN_REPR_LIMIT)})
                    return result

            return wrapper

        return decorator

    def _record(
        self, kind: EventKind, name: str, status: Status,
        parent: str | None = None, **fields: Any,
    ) -> JournalEvent:  # one entry that is already complete when recorded
        event = JournalEvent(
            run_id=self.run_id, kind=kind, name=name,
            parent_id=parent or self._parent(), **fields,
        )
        event.finish(status)
        self._store.save(event)
        return event

    def approval(
        self, action: str, granted: bool, by: str = "user", reason: str | None = None,
    ) -> JournalEvent:
        """Record who authorised (or refused) a side-effectful action."""
        return self._record(
            EventKind.APPROVAL, action, Status.APPROVED if granted else Status.DENIED,
            justification=reason, approval={"by": by, "granted": granted},
        )

    def note_plan(self, plan: str, justification: str | None = None) -> JournalEvent:
        """Record the plan the agent intends to follow."""
        return self._record(
            EventKind.PLAN, "plan", Status.COMPLETED,
            justification=justification, outputs={"plan": plan},
        )

    def finish(self, outcome: str, status: Status = Status.COMPLETED) -> JournalEvent:
        """Close the run with a terminal outcome."""
        return self._record(
            EventKind.RUN_END, "run_end", status, parent=self.root_id,
            goal=self.goal, outputs={"outcome": outcome},
        )

    def events(self) -> list[JournalEvent]:
        """This run's events, chronologically."""
        return self._store.events_for_run(self.run_id)

    def search(self, text: str) -> list[JournalEvent]:
        """Substring search across this run's event payloads."""
        return self._store.search(text, run_id=self.run_id)

    def close(self) -> None:
        """Close the underlying store."""
        self._store.close()


class Replayer:
    """Re-drive a recorded run from any point, using the recorded inputs.

    Deliberately minimal in v0.1: it replays the *decisions* in order, handing
    each recorded event to a handler you register. No state snapshotting — the
    handler decides what to do with ``event.inputs``.
    """

    def __init__(self, db_path: str | Path = DEFAULT_DB_PATH) -> None:
        self._store = SQLiteStore(db_path)
        self._handlers: dict[str, Callable[[JournalEvent], Any]] = {}

    def register(self, name: str, fn: Callable[[JournalEvent], Any]) -> None:
        """Register the function to call for steps recorded under ``name``."""
        self._handlers[name] = fn

    def replay_from(self, run_id: str, event_id: str) -> list[tuple[str, Any]]:
        """Replay a run's actions and tool calls from ``event_id`` onwards."""
        results: list[tuple[str, Any]] = []
        started = False
        for event in self._store.events_for_run(run_id):
            started = started or event.event_id == event_id
            if not started or event.kind not in (EventKind.ACTION, EventKind.TOOL_CALL):
                continue
            handler = self._handlers.get(event.name)
            results.append(
                (event.name, handler(event) if handler else "<no handler registered>")
            )
        return results

    def close(self) -> None:
        """Close the underlying store."""
        self._store.close()
