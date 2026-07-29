# Contributing

This is an experimental pre-1.0 project. Bug reports and provider/framework adapters are the
most useful things you can send.

## Setup

```bash
git clone https://github.com/Harsh-Dhingra/execution-journal
cd execution-journal
pip install -e ".[dev]"
pytest
python examples/demo_agent.py && open examples/demo_output/demo.html
```

## Two constraints that shape everything

**1. `execution_journal` imports only the standard library.** No exceptions. The whole adoption
argument is that dropping this into an agent costs you nothing transitively, and one convenience
dependency ends that. Integrations live in `integrations/`, are not installed by the package, and
may depend on whatever they need.

**2. The event schema only grows.** New fields are optional; existing fields don't change meaning
or type. Events are stored as indexed columns plus the full JSON payload precisely so the schema
can evolve without a database migration, and a journal written by an older version must still open
in a newer one.

## What a good change looks like

- **Tests for the behaviour, not the implementation.** Every bug fixed so far has a regression
  test that fails without the fix. If you can't write one, say so in the PR and explain why.
- **Instrumentation never breaks the thing it observes.** A failing `__repr__`, a locked database,
  a tool that raises, an argument named `self` — none of these may take down the caller's agent or
  corrupt the run's parent graph. Several past bugs were exactly this, so it gets checked.
- **Exceptions are recorded, never swallowed.** A failed step is a first-class journal entry and
  the exception still propagates. The one deliberate exception is the provider adapter's tool
  dispatch, which reports a tool failure back to the model instead — because that is information
  the model needs in order to recover.
- **Line budgets hold.** `events.py` ≤ 150, `storage.py` ≤ 150, `journal.py` ≤ 250, `export.py`
  ≤ 300 excluding the HTML template. They exist to keep the core readable in one sitting; if a
  change genuinely needs more room, argue for it in the PR rather than silently going over.
- **No prints in library code**, and nothing that writes secrets to the journal. The aisuite
  wrapper hashes message content by default for this reason.

## Adding a provider or framework adapter

Adapters go in `integrations/` as standalone modules a user can copy next to their agent. Look at
`provider_journal.py` first: it imports no SDK, works on the wire shapes, and leaves the API call
to the caller. That is the pattern to follow — it keeps the adapter testable without the SDK
installed and without network access, which is why the whole suite runs offline.

If a framework derives tool schemas from function signatures rather than JSON, see
`aisuite_journal.py` for that variant.

## Reporting a bug

Include the journal. A `.db` file, or the JSON export, is usually enough to see what happened —
that's the point of the project. If the bug is in the viewer, attach the HTML.
