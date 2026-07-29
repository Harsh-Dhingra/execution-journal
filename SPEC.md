# SPEC — execution-journal v0.1

Build specification. This document is the source of truth: build to it, don't improvise beyond it. Where the spec is silent, choose the simplest option consistent with the design principles below.

---

## 1. What this is

**execution-journal** is a minimal, local-first execution journal for AI agents. It records the *why* of an agent run — goal, justification, artifacts, and approvals — as first-class fields in a replayable execution graph, stored in a single SQLite file, added to any Python agent with a decorator or context manager.

**One-line pitch (use verbatim in README/docs):**
> Logs record what happened. A journal records why: goals, justifications, artifacts, and approvals, linked into a graph you can search and replay.

**Positioning (never deviate):**
- Say "minimal" and "local-first". NEVER say "first", "novel", or "nobody has done this".
- We sit between cloud tracing SaaS (LangSmith, Langfuse — chronological spans, no intent/approval semantics) and heavyweight governance (cryptographic receipts, formal policy engines). We are the lightweight embeddable middle.
- Frame against the June 2026 arXiv survey "From Agent Traces to Trust: Evidence Tracing and Execution Provenance in LLM Agents" (arXiv:2606.04990) — we are a concrete minimal implementation of what it calls for.
- Do NOT use the phrase "flight recorder" (already in circulation in this space).
- Target audience framing: "the OpenWorker class of local-first desktop agents" — agents that run on the user's machine, gate side-effectful actions behind approvals, and produce file artifacts.

## 1a. Background & motivation (context for every design decision)

Agent frameworks and tracing platforms answer *what happened*: token streams, tool-call sequences, span waterfalls. When a multi-step agent fails or does something surprising, the debugging question is different: *what was it trying to do, why did it pick this action, who allowed the side effect, and which output came from which step?* Flat chronological traces cannot answer these because the answers were never recorded — intent, justification, authority, and artifact provenance are not fields in a log line.

This gap has three concrete consequences the project addresses:
1. **Debugging**: agent failures are often decision failures, not code failures. Without recorded justifications, the developer reconstructs intent by guessing.
2. **Auditability**: local agents increasingly take consequential actions (send, write, execute) behind approval gates. Regulators and reviewers ask "reproduce this decision" — which requires complete records of inputs, authority, and outputs at decision time. (The EU AI Act's logging mandates for high-risk systems, in force August 2026, make this a live requirement, not a hypothetical.)
3. **Reproducibility**: agent failures are flaky. Recording per-step inputs turns a one-off failure into a deterministic replay target.

The bet of this project: a *minimal schema* (intent + evidence + authority + graph links) in a *local file* with a *decorator-level integration cost* captures most of the practical value of heavyweight provenance systems, at near-zero adoption cost.

## 1b. Landscape (who exists, where we sit)

| System class | Examples | What they record | What they lack (our gap) |
|---|---|---|---|
| Cloud tracing SaaS | LangSmith, Langfuse, Arize | Chronological spans, LLM calls, latency, session replay | Intent/justification fields, approval semantics, local-first storage; framework lock-in |
| Telemetry standards | OpenTelemetry GenAI semantic conventions | Execution metadata on spans | Decision reasoning; conventions are execution-focused, not intent-focused |
| Governance platforms | AgentBound-style receipt systems | Cryptographically verifiable action↔policy bindings | Lightweight adoption; these are enterprise machinery, not a pip-installable library |
| Trace-diff tools | DProvenanceKit | Queryable, diffable run traces for regression | Intent/authority fields, artifact hashing, HTML journal deliverable |
| Academic framing | arXiv:2606.04990 survey (June 2026) | Taxonomy of evidence tracing & execution provenance | It's a survey — it names the gap; we ship a minimal implementation of it |

Positioning consequence: our comparison table in README/paper maps our schema fields against OTel GenAI conventions, LangSmith traces, and governance receipts. We compete on *minimalism, locality, and intent-first schema* — never on feature count.

## 2. Architecture

```
                         YOUR AGENT (any framework)
          ┌──────────────┬──────────────────┬──────────────────┐
          │   aisuite    │    LangGraph*    │   OpenAI SDK*    │   * roadmap adapters
          └──────┬───────┴────────┬─────────┴────────┬─────────┘
                 │                │                  │
        ┌────────▼────────────────▼──────────────────▼─────────┐
        │              INSTRUMENTATION LAYER                    │
        │   @journal.step_fn()  ·  with journal.step(...)       │
        │   journal.tool_call() ·  journal.approval()           │
        │   (≤3-line adoption; wraps, never replaces)           │
        └───────────────────────┬───────────────────────────────┘
                                │ emits
        ┌───────────────────────▼───────────────────────────────┐
        │           JOURNAL EVENT MODEL  (the contribution)     │
        │  ┌─────────────┐  ┌──────────────┐  ┌──────────────┐  │
        │  │   INTENT    │  │   EVIDENCE   │  │  AUTHORITY   │  │
        │  │ goal        │  │ inputs       │  │ approval.by  │  │
        │  │ justification│ │ outputs      │  │ granted /    │  │
        │  │             │  │ artifacts+hash│ │ denied       │  │
        │  └─────────────┘  └──────────────┘  └──────────────┘  │
        │        + parent_id links → EXECUTION GRAPH            │
        └───────────────────────┬───────────────────────────────┘
                                │ append-mostly
        ┌───────────────────────▼───────────────────────────────┐
        │        LOCAL STORE — one SQLite file per project      │
        │   indexed columns + full JSON payload (no migrations) │
        │   the .db file IS the audit deliverable               │
        └───────┬───────────────────┬───────────────────┬───────┘
                │                   │                   │
        ┌───────▼──────┐   ┌────────▼───────┐   ┌───────▼───────┐
        │    VIEWER    │   │     REPLAY     │   │    EXPORTS    │
        │ single-file  │   │ re-drive from  │   │ JSON · MD ·   │
        │ HTML: tree + │   │ any node with  │   │ self-contained│
        │ timeline +   │   │ recorded inputs│   │ HTML          │
        │ search       │   │ (flaky→determ.)│   │               │
        └──────────────┘   └────────────────┘   └───────────────┘
          "what & why"       "reproduce it"       "share/archive"
```

**Data flow in one sentence:** the agent's steps pass through thin instrumentation, become intent/evidence/authority-structured events linked into a graph, land append-mostly in one SQLite file, and are consumed by a human viewer, a deterministic replayer, and portable exports.

**Layer responsibilities & boundaries:**
- *Instrumentation* knows about frameworks; the event model does not. Adapters translate framework callbacks into `Journal` calls — new framework support never touches `events.py`.
- *Event model* is the stable contract. Schema changes are additive (new optional fields), enabled by the JSON-payload storage design.
- *Storage* knows nothing about semantics; it persists and queries. Swappable in principle (roadmap), but v0.1 is SQLite only.
- *Consumers* read only via `SQLiteStore` queries — viewer, replayer, and exports are peers with no dependencies on each other.

**Canonical event example (use in README, paper, and docstrings):**

```json
{
  "run_id": "a3f9c2e11b04",
  "event_id": "7d1e0aa93c55",
  "parent_id": "f21bb8d0447a",
  "kind": "tool_call",
  "name": "github_search",
  "goal": "Find repository context before answering",
  "justification": "Question names a specific codebase; grounding beats recall.",
  "status": "completed",
  "ts_start_ms": 1753715000123,
  "ts_end_ms": 1753715000963,
  "duration_ms": 840,
  "inputs": {"query": "approval gate", "repo": "andrewyng/openworker"},
  "outputs": {"n_hits": 3, "top_file": "coworker/approvals.py"},
  "artifacts": [],
  "approval": null,
  "error": null,
  "meta": {}
}
```

## 2a. Design principles

1. **Zero dependencies in core.** `execution_journal` imports only the Python stdlib. Integrations are optional extras.
2. **Local-first.** One SQLite file per project. No server, no account, no network calls, ever.
3. **Adoptable in minutes.** A working journal must require ≤3 lines of change to an existing agent (construct Journal, wrap steps).
4. **The journal file IS the deliverable.** A run's journal can be attached to a bug report, archived for audit, or handed to a reviewer as-is.
5. **Append-mostly, migration-free.** Events stored as indexed columns + full JSON payload so the schema can evolve without DB migrations.
6. **Honest failure capture.** Exceptions are recorded, never swallowed. A failed step is a first-class journal entry.

## 3. Package identity

- Repo name: `execution-journal`. Python package: `execution_journal`. PyPI name: `execution-journal` — **check availability on PyPI first**; if taken, fall back to `agent-execution-journal` (repo name unchanged).
- License: MIT.
- Python: ≥3.10. Type hints throughout, `from __future__ import annotations`.
- Version: 0.1.0.
- Build system: `pyproject.toml` with hatchling or setuptools, `src/` layout.
- Dev deps: `pytest`. Optional extras: `[aisuite]` → `aisuite`.

## 4. Repository layout

```
execution-journal/
├── README.md
├── LICENSE                      # MIT
├── SPEC.md                      # this file
├── pyproject.toml
├── .gitignore                   # ignore *.db, __pycache__, dist, .venv, demo output files
├── src/execution_journal/
│   ├── __init__.py              # public API re-exports, __version__
│   ├── events.py                # EventKind, Status, JournalEvent
│   ├── journal.py               # Journal, _StepHandle, Replayer
│   ├── storage.py               # SQLiteStore
│   └── export.py                # export_json, export_markdown, export_html
├── integrations/
│   └── aisuite_journal.py       # optional aisuite wrapper (documented, not installed by core)
├── examples/
│   └── demo_agent.py            # end-to-end demo, produces all export formats
├── tests/
│   ├── test_events.py
│   ├── test_journal.py
│   ├── test_storage.py
│   ├── test_export.py
│   └── test_replay.py
└── docs/
    └── architecture.png         # (added manually later; README references it)
```

## 5. Event schema (`events.py`) — THE CORE CONTRIBUTION

Three field families distinguish a journal entry from a log line:
- **Intent**: `goal`, `justification`
- **Evidence**: `inputs`, `outputs`, `artifacts` (content-hashed)
- **Authority**: `approval`

### Enums

```python
class EventKind(str, Enum):
    RUN_START = "run_start"      # top-level goal declared
    PLAN = "plan"                # agent produced/updated a plan
    ACTION = "action"            # a reasoning or framework step
    TOOL_CALL = "tool_call"      # an external tool invocation
    APPROVAL = "approval"        # a human approval decision
    ARTIFACT = "artifact"        # standalone artifact registration
    VERIFICATION = "verification"# a check of prior work
    ERROR = "error"              # standalone failure record
    RUN_END = "run_end"          # terminal event with outcome

class Status(str, Enum):
    RUNNING = "running"
    COMPLETED = "completed"
    FAILED = "failed"
    SKIPPED = "skipped"
    APPROVED = "approved"
    DENIED = "denied"
    PENDING = "pending"
```

### JournalEvent (dataclass)

| field           | type                    | notes |
|-----------------|-------------------------|-------|
| `run_id`        | str                     | required |
| `kind`          | EventKind               | required |
| `name`          | str                     | required; step/tool/action name |
| `event_id`      | str                     | default: 12-hex uuid4 fragment |
| `parent_id`     | str \| None             | forms the execution graph; None only for run_start |
| `goal`          | str \| None             | what this step is trying to accomplish |
| `justification` | str \| None             | why the agent chose this step now |
| `status`        | Status                  | default RUNNING |
| `ts_start_ms`   | int                     | epoch millis, default now |
| `ts_end_ms`     | int \| None             | set by `finish()` |
| `inputs`        | dict[str, Any]          | default {} |
| `outputs`       | dict[str, Any]          | default {} |
| `artifacts`     | list[dict]              | items: `{path, hash, description}`; hash = `"sha256:" + first 16 hex chars` of file content, or None if file missing |
| `approval`      | dict \| None            | `{by: str, granted: bool}` |
| `error`         | str \| None             | `"ExcType: message"` |
| `meta`          | dict[str, Any]          | free-form, default {} |

Methods: `duration_ms` (property), `finish(status=COMPLETED)`, `to_dict()` (enum values as strings, includes computed `duration_ms`), `to_json()`, `from_dict()` (round-trips `to_dict()` output; drops `duration_ms`).

## 6. Journal API (`journal.py`)

```python
class Journal:
    def __init__(self, goal: str, run_id: str | None = None,
                 db_path: str | Path = ".execution_journal.db",
                 actor: str = "agent") -> None
```

Constructor writes a RUN_START event (finished immediately) whose `event_id` becomes the graph root.

**Recording methods:**

- `step(name, goal=None, justification=None, kind=EventKind.ACTION, **inputs) -> _StepHandle`
  - Saves the event immediately with status RUNNING (visible mid-run), pushes it onto an internal parent stack so nested steps become children.
- `tool_call(name, justification=None, **inputs) -> _StepHandle` — sugar for `step(kind=TOOL_CALL)`.
- `step_fn(goal=None, justification=None, kind=ACTION)` — decorator factory. Wraps a function: records repr of args/kwargs (truncated to 200 chars each) as inputs, repr of return (truncated 500) as output. Re-raises exceptions after recording.
- `approval(action, granted: bool, by="user", reason=None) -> JournalEvent` — finished immediately with APPROVED/DENIED.
- `note_plan(plan: str, justification=None) -> JournalEvent`
- `finish(outcome: str, status=Status.COMPLETED)` — writes RUN_END parented to root.

**_StepHandle** (returned by `step`/`tool_call`):
- Context manager. On clean exit: `finish(COMPLETED)`, save, pop parent stack. On exception: record `error`, `finish(FAILED)`, save, pop, **re-raise** (never swallow).
- Chainable enrichers: `record_input(**kw)`, `record_output(**kw)`, `artifact(path, description="")` (hashes file at call time).

**Reading:** `events() -> list[JournalEvent]` (chronological), `search(text) -> list[JournalEvent]` (substring over payload).

**Replayer:**

```python
class Replayer:
    def __init__(self, db_path=".execution_journal.db")
    def register(self, name: str, fn: Callable[[JournalEvent], Any]) -> None
    def replay_from(self, run_id: str, event_id: str) -> list[tuple[str, Any]]
```

Iterates the run's events chronologically from `event_id`; for each ACTION/TOOL_CALL event, calls the registered handler with the recorded event (handler decides how to use recorded inputs); unregistered names yield `(name, "<no handler registered>")`. This is deliberate v0.1 minimalism — deterministic re-driving, not state snapshotting.

## 7. Storage (`storage.py`)

SQLite, stdlib `sqlite3`.

```sql
CREATE TABLE IF NOT EXISTS events (
    event_id    TEXT PRIMARY KEY,
    run_id      TEXT NOT NULL,
    parent_id   TEXT,
    kind        TEXT NOT NULL,
    name        TEXT NOT NULL,
    status      TEXT NOT NULL,
    ts_start_ms INTEGER NOT NULL,
    ts_end_ms   INTEGER,
    payload     TEXT NOT NULL      -- full event JSON
);
CREATE INDEX IF NOT EXISTS idx_events_run  ON events(run_id, ts_start_ms);
CREATE INDEX IF NOT EXISTS idx_events_kind ON events(kind);
```

- `save(event)`: INSERT with `ON CONFLICT(event_id) DO UPDATE` on status/ts_end_ms/payload (a step is saved at open and again at close).
- `events_for_run(run_id)`: chronological.
- `runs()`: list of `{run_id, started_ms, ended_ms, n_events, n_failed}` newest first.
- `search(text, run_id=None)`: `payload LIKE %text%`.
- `close()`.

## 8. Exports (`export.py`)

All three take `(db_path, run_id, out_path)` and return the written Path.

1. **`export_json`** — `{"run_id": ..., "events": [event dicts]}`, indent=2.
2. **`export_markdown`** — H1 with run goal; per event: name/kind/status/duration heading, goal, justification, inputs/outputs as fenced JSON (truncate each block at 1500 chars), artifact lines with hashes, approval verdict, error.
3. **`export_html`** — **single self-contained file**, no external requests, works from `file://`. Contents:
   - Events embedded as JSON in a `<script>` (escape `</` as `<\/`).
   - Left rail: execution tree built from parent links (indented, click scrolls to entry; failed/denied marked ✕) + a search input filtering entries by substring.
   - Main column: one entry per event — name, kind, status badge, duration; goal line; justification set off visually (this is the signature element — the field logs don't have); collapsible `<details>` for inputs/outputs JSON; artifact rows with hashes; approval verdict; error text.
   - Design: ledger/lab-notebook aesthetic. System font stacks only (no webfonts). Light + dark via `prefers-color-scheme`. Status badges styled as stamps (green completed/approved, red failed/denied, dashed neutral for running/pending). Responsive: tree rail hidden under 760px.
   - All user data HTML-escaped before insertion (XSS-safe: journals may contain arbitrary model output).

## 8a. Justification provenance — where the "why" comes from

The `justification` field has three sources, tiered by trust and coverage. The event records which source produced it, in `meta.justification_source`, with one of the values: `"developer"`, `"model"`, `"framework"`.

**Tier 1 — developer-declared (core API, always available).** The instrumenting developer writes the justification: `journal.tool_call("github_search", justification="...")` or via `step_fn(justification=...)`. Reliable for deterministic code paths (retries, fallbacks, verification steps) where the "why" is a design decision. Limitation: static — same string every run; captures intended reason, not in-the-moment reason. `meta.justification_source = "developer"`.

**Tier 2 — model-declared at decision time (the key mechanism; implemented in the aisuite integration, §9).** A required `justification` parameter is injected into every tool's JSON schema before it is sent to the model. When the model emits a tool call, the same generation that chose the action also states why it chose it:

```json
{"name": "github_search",
 "arguments": {"query": "approval gate",
               "justification": "The question references OpenWorker's codebase; I need the approval implementation before answering."}}
```

The integration layer then: (1) extracts and removes `justification` from the arguments, (2) invokes the real tool with the cleaned arguments (the tool function never sees the field), (3) writes the extracted string to the journal event's `justification` with `meta.justification_source = "model"`. Cost: a few tokens per call. Coverage: every dynamic decision, in the model's own words, at the moment of decision. Injection details: the field is appended to the tool's `parameters.properties` as `{"type": "string", "description": "One sentence: why you are calling this tool right now, given the current goal."}` and added to `required`. If the model omits it despite `required` (provider quirk), record `justification = None` and `meta.justification_missing = true` — never fabricate.

**Tier 3 — framework-extracted (roadmap, NOT v0.1).** Harvesting ReAct-style "Thought:" lines, planner outputs, and scratchpads from framework internals and attaching them to adjacent steps. Listed in README roadmap; do not build or stub.

**Faithfulness caveat (must appear in README and paper Limitations, in this spirit):** a model-declared justification is the agent's *stated* reason at decision time, not verified ground truth; models can produce plausible post-hoc rationalizations (cite the reasoning-faithfulness literature). The journal's claim is precisely scoped: it records asserted intent with provenance and timing — the record an auditor asks for, and a debugging signal that localizes wrong world-models — while faithfulness verification is explicitly out of scope. Never word README/docs to imply the justification is verified or guaranteed truthful.

## 9. aisuite integration (`integrations/aisuite_journal.py`)

Optional module, imported only by users who install `[aisuite]`. Two pieces:

**`JournaledClient(journal: Journal, client, record_content: bool = False)`** — wraps an aisuite client.
- Each `chat.completions.create` call becomes a TOOL_CALL event named `llm_call`, with model + message-count as inputs and finish reason + usage as outputs. Privacy default: do NOT store message contents; store `content_sha256` hash and lengths. `record_content=True` overrides.
- **Schema injection (Tier 2 of §8a):** if the call includes `tools`, the wrapper injects the required `justification` parameter into each tool schema before forwarding. When the response contains tool calls, the wrapper extracts each call's `justification` argument, strips it from the arguments, and exposes a helper `journaled_tool_calls(response)` returning `(name, cleaned_args, justification)` tuples so the caller's dispatch loop can pass the justification into `journal.tool_call(name, justification=..., **cleaned_args)`.
- If the user's dispatch executes tools through `journal_tool`-decorated functions instead, the decorator picks the justification up from a `_journal_justification` kwarg that the helper includes in `cleaned_args` — one mechanism, two entry points, no double-recording (the decorator pops the kwarg).

**`journal_tool(journal, justification=None)`** — decorator for tool functions, delegating to `journal.step_fn(kind=TOOL_CALL)`; a static `justification` argument (Tier 1) is used only when no model-declared justification (Tier 2) arrives via `_journal_justification`. Model-declared wins; record the source accordingly in `meta.justification_source`.

Constraints: adapt to aisuite's actual installed API surface — check the package, don't trust memory; if aisuite cannot be installed in the build environment, write against its documented API and mark the example untested in a comment. Keep the module ≤160 lines.

## 10. Demo (`examples/demo_agent.py`)

A mock research agent (no API keys, no network) exercising every feature, in this order:
1. `Journal(goal=...)` + `note_plan(...)`
2. A `tool_call` with inputs/outputs and a small `time.sleep` for realistic durations
3. A nested `step` (child of another step) to show the graph
4. An `approval(..., granted=False, ...)` — a DENIED approval (best screenshot)
5. A step that raises (TimeoutError), caught by the caller — shows FAILED capture
6. A retry step that succeeds
7. A step producing a real file artifact via `.artifact(path)` (hash recorded)
8. `finish(...)`
9. Export all three formats; print run_id and file names.

Demo theme: the agent is answering a question about how a local agent app gates side-effectful actions (grounded, realistic, on-message). The demo's tool_call events set `meta={"justification_source": "model"}` with realistic first-person justifications (simulating Tier 2 without network); deterministic steps (retry, verify) use developer-declared justifications with `justification_source: "developer"` — so the exported viewer shows both provenance types.

## 11. Tests (pytest, no network, tmp_path for DBs)

Minimum coverage:
- **events**: round-trip `to_dict`/`from_dict`; `duration_ms` None while open, int after finish.
- **journal**: step context manager records COMPLETED; exception inside step records FAILED + error string AND re-raises; nesting produces correct parent_id chain; decorator records inputs/outputs; approval granted→APPROVED, denied→DENIED; artifact hashing produces stable `sha256:` prefix for a temp file and None for missing file.
- **storage**: save-then-update on conflict (open then close same step = 1 row, final status COMPLETED); `runs()` aggregates counts; `search` finds justification text.
- **export**: JSON parses and event count matches; Markdown contains goal and justification strings; HTML is a single file containing the embedded data, an escaped `<\/` sequence check, and no `http://`/`https://` resource loads.
- **replay**: registered handler receives recorded event and returns value; unregistered yields placeholder; replay starts at the given event_id (earlier events untouched).
- **justification provenance** (unit-testable without aisuite): schema-injection helper adds a required `justification` string property to a sample tool schema without mutating the original dict; extraction helper returns `(name, cleaned_args, justification)` with the field stripped from args; missing justification yields `None` + `meta.justification_missing=true`, never a fabricated string; model-declared justification overrides a static decorator justification and `meta.justification_source` records the winner.

CI: single GitHub Actions workflow, `pip install -e .[dev] && pytest`, Python 3.10 and 3.12.

## 12. README.md (write it like a launch page)

Order: one-line pitch → 10-line quickstart code block (the ≤3-line adoption story) → screenshot of the HTML viewer → "A journal is not a log" section (the three field families, short table comparing to logs/traces) → "Where the why comes from" section (the three tiers of §8a, the schema-injection JSON example, and the faithfulness caveat stated plainly) → architecture diagram (`docs/architecture.png`) → exports → replay example → aisuite integration snippet → roadmap → citation section (placeholder for arXiv ID) → license.

**Roadmap section (verbatim items, frames cut scope as vision):** LangGraph and OpenAI Agents SDK adapters · OpenTelemetry span export mapping journal fields to GenAI semantic conventions · run-vs-run diffing · multi-agent runs · signed/tamper-evident journals · richer replay with state snapshots.

## 13. Non-goals for v0.1 (do not build, do not stub)

No server or web service. No cloud sync. No OTel exporter. No React app. No LangGraph/OpenAI adapters. No cryptographic signing. No CLI (function API only; CLI is roadmap). No async API (sync only; asyncio support is roadmap). No OpenWorker code dependency of any kind — OpenWorker is positioning narrative only.

## 14. Definitions of done

- **Day 1**: core library + storage complete; `pytest` fully green; demo runs and produces a `.db`.
- **Day 2**: all three exports working; HTML viewer opens cleanly from `file://` in light and dark mode; aisuite example written; README complete; screenshots + one clean JSON trace captured and saved (these become paper figures — same day, not retroactive).
- **Day 3**: repo public on GitHub with CI green badge; LinkedIn launch post live (problem line + architecture image + demo GIF + repo link); paper submitted to arXiv (or PDF committed to repo if endorsement pending).

## 15. Style constraints for the implementation

- Core modules stay small: events ≤150 lines, storage ≤150, journal ≤250, export ≤300 (HTML template excluded from count).
- Docstrings on every public class/function; the events.py module docstring carries the "journal is not a log" framing.
- No print statements in library code; demo may print.
- Never log or store secrets; the aisuite wrapper's content-hashing default exists for this reason.
