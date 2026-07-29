"""End-to-end demo: a mock research agent, journaled.

No API keys, no network — every "model" and "tool" result is canned, so the run
is deterministic and the exported journal is stable enough to screenshot. The
agent is answering a question about how a local desktop agent gates
side-effectful actions, and the run deliberately includes a denied approval, a
failed step, a retry, and a file artifact.

Run it with ``python examples/demo_agent.py``; it writes a ``.db`` plus JSON,
Markdown, and HTML exports into ``examples/demo_output/``.
"""

from __future__ import annotations

import sys
import time
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))

from execution_journal import (  # noqa: E402
    EventKind,
    Journal,
    Status,
    export_html,
    export_json,
    export_markdown,
)

OUT = Path(__file__).parent / "demo_output"
QUESTION = "How does a local desktop agent gate side-effectful actions?"

# Model-declared justifications (Tier 2) would arrive from the aisuite
# integration at decision time; the demo hardcodes realistic ones so the
# viewer shows both provenance types without a network call.
MODEL = {"justification_source": "model"}
DEV = {"justification_source": "developer"}


def main() -> str:
    OUT.mkdir(exist_ok=True)
    journal = Journal(goal=QUESTION, db_path=OUT / "demo.db", actor="research-agent")

    journal.note_plan(
        "1. Search the codebase for the approval gate. 2. Read the handler. "
        "3. Ask before sending anything. 4. Write the answer to a file.",
        justification="The question is about a specific mechanism, so read the code before answering.",
    )

    # 2 + 3: a tool call, with a nested step that becomes its child.
    with journal.tool_call(
        "repo_search",
        justification="The question names a local agent app; I should ground the answer "
        "in its approval code rather than recall.",
        meta=MODEL,
        query="approval gate",
        scope="src/",
    ) as search:
        time.sleep(0.12)
        search.record_output(n_hits=3, top_file="agent/approvals.py")

        with journal.step(
            "rank_hits",
            goal="Pick the file that actually implements the gate",
            justification="Three hits mention approvals; only one defines the gate itself.",
            meta=DEV,
        ) as rank:
            time.sleep(0.05)
            rank.record_output(chosen="agent/approvals.py", reason="defines require_approval()")

    with journal.tool_call(
        "read_file",
        justification="I need the exact branch that blocks the action before I describe it.",
        meta=MODEL,
        path="agent/approvals.py",
    ) as read:
        time.sleep(0.08)
        read.record_output(
            lines=64,
            summary="require_approval() blocks the call until the user answers; denial raises.",
        )

    # 4: a denied approval — authority, recorded as a first-class entry.
    journal.approval(
        "email_findings_to_maintainer",
        granted=False,
        by="user",
        reason="Answer the question locally; do not contact anyone.",
    )

    # 5: a step that fails, caught by the caller.
    try:
        with journal.tool_call(
            "fetch_docs",
            justification="The code references a design doc; fetching it would confirm intent.",
            meta=MODEL,
            url="docs.internal/approvals",
        ) as fetch:
            time.sleep(0.06)
            raise TimeoutError("doc host did not respond within 2s")
    except TimeoutError:
        pass  # recorded as FAILED by the journal, then re-raised to us

    # 6: the retry — a deterministic code path, so the "why" is a design decision.
    with journal.step(
        "fetch_docs_retry",
        goal="Recover from the doc fetch timeout",
        justification="One retry against the cached mirror before falling back to code-only evidence.",
        kind=EventKind.TOOL_CALL,
        meta=DEV,
        source="local cache",
    ) as retry:
        time.sleep(0.07)
        retry.record_output(hit=True, note="cached copy from last week; matches the code")

    # 7: a verification step that writes a real file and hashes it.
    answer = OUT / "answer.md"
    with journal.step(
        "write_answer",
        goal="Produce the answer file the user asked for",
        justification="Verify the claim against the code I read before writing it down.",
        kind=EventKind.VERIFICATION,
        meta=DEV,
    ) as write:
        answer.write_text(
            "# How the gate works\n\n"
            "`require_approval()` suspends the action and waits for a user verdict. "
            "A denial raises, so the side effect never runs; the verdict is recorded "
            "with the action it authorised.\n",
            "utf-8",
        )
        write.artifact(answer, "answer to the user's question").record_output(chars=len(answer.read_text()))

    journal.finish("Answered from code evidence; no email sent (approval denied).", Status.COMPLETED)

    run_id = journal.run_id
    db = journal.db_path
    journal.close()

    print(f"run_id: {run_id}")
    print(f"journal: {db}")
    for path in (
        export_json(db, run_id, OUT / "demo.json"),
        export_markdown(db, run_id, OUT / "demo.md"),
        export_html(db, run_id, OUT / "demo.html"),
    ):
        print(f"export:  {path}")
    return run_id


if __name__ == "__main__":
    main()
