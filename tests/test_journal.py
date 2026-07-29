from __future__ import annotations

import asyncio
import threading

import pytest

from execution_journal import EventKind, Journal, Status


@pytest.fixture()
def journal(tmp_path):
    j = Journal(goal="Answer the question", db_path=tmp_path / "j.db")
    yield j
    j.close()


def _by_name(journal: Journal, name: str):
    return next(e for e in journal.events() if e.name == name)


def test_run_start_is_the_root(journal):
    root = journal.events()[0]
    assert root.kind is EventKind.RUN_START
    assert root.parent_id is None
    assert root.goal == "Answer the question"
    assert root.event_id == journal.root_id


def test_step_records_completed_with_intent_and_evidence(journal):
    with journal.step("search", goal="Ground the answer", justification="Recall is unreliable.",
                      query="approval gate") as step:
        step.record_output(n_hits=3)

    event = _by_name(journal, "search")
    assert event.status is Status.COMPLETED
    assert event.goal == "Ground the answer"
    assert event.justification == "Recall is unreliable."
    assert event.inputs == {"query": "approval gate"}
    assert event.outputs == {"n_hits": 3}
    assert event.duration_ms is not None


def test_step_is_visible_while_running(journal):
    with journal.step("slow") as step:
        mid_run = _by_name(journal, "slow")
        assert mid_run.status is Status.RUNNING
        assert mid_run.ts_end_ms is None
        step.record_output(done=True)
    assert _by_name(journal, "slow").status is Status.COMPLETED


def test_exception_is_recorded_and_re_raised(journal):
    with pytest.raises(TimeoutError, match="upstream"):
        with journal.step("fetch"):
            raise TimeoutError("upstream is slow")

    event = _by_name(journal, "fetch")
    assert event.status is Status.FAILED
    assert event.error == "TimeoutError: upstream is slow"


def test_nesting_builds_a_parent_chain(journal):
    with journal.step("outer"):
        with journal.step("middle"):
            with journal.step("inner"):
                pass

    outer, middle, inner = (_by_name(journal, n) for n in ("outer", "middle", "inner"))
    assert outer.parent_id == journal.root_id
    assert middle.parent_id == outer.event_id
    assert inner.parent_id == middle.event_id

    # the stack unwinds, so a later sibling is a child of the root again
    with journal.step("sibling"):
        pass
    assert _by_name(journal, "sibling").parent_id == journal.root_id


def test_concurrent_threads_record_independently(journal):
    """A shared connection and a shared parent stack must not lose or mis-parent steps."""
    failures: list[str] = []

    def worker(i: int) -> None:
        try:
            with journal.step(f"worker_{i}") as step:
                step.record_output(i=i)
        except Exception as exc:  # noqa: BLE001 - any failure is the thing under test
            failures.append(repr(exc))

    threads = [threading.Thread(target=worker, args=(i,)) for i in range(8)]
    for t in threads:
        t.start()
    for t in threads:
        t.join()

    workers = [e for e in journal.events() if e.name.startswith("worker_")]
    assert failures == []
    assert len(workers) == 8
    assert {e.parent_id for e in workers} == {journal.root_id}  # siblings, not a chain


def test_concurrent_async_tasks_do_not_adopt_each_others_steps(journal):
    """Interleaved tasks must nest by task, not by wall-clock order."""

    async def task(i: int) -> None:
        with journal.step(f"task_{i}"):
            await asyncio.sleep(0.01 * (i % 3 + 1))
            with journal.step(f"child_{i}"):
                await asyncio.sleep(0.005)

    async def main() -> None:
        await asyncio.gather(*(task(i) for i in range(5)))

    asyncio.run(main())

    events = {e.name: e for e in journal.events()}
    for i in range(5):
        assert events[f"task_{i}"].parent_id == journal.root_id
        assert events[f"child_{i}"].parent_id == events[f"task_{i}"].event_id


def test_tool_call_uses_the_tool_call_kind(journal):
    with journal.tool_call("github_search", justification="Grounding.", query="gate"):
        pass
    event = _by_name(journal, "github_search")
    assert event.kind is EventKind.TOOL_CALL
    assert event.inputs == {"query": "gate"}


def test_decorator_records_inputs_and_outputs(journal):
    @journal.step_fn(goal="Add numbers", justification="Arithmetic is deterministic.")
    def add(a, b, scale=1):
        return (a + b) * scale

    assert add(2, 3, scale=10) == 50

    event = _by_name(journal, "add")
    assert event.status is Status.COMPLETED
    assert event.inputs["args"] == ["2", "3"]
    assert event.inputs["kwargs"] == {"scale": "10"}
    assert event.outputs["return"] == "50"
    assert event.justification == "Arithmetic is deterministic."


def test_decorator_records_failure_and_re_raises(journal):
    @journal.step_fn()
    def boom():
        raise ValueError("no")

    with pytest.raises(ValueError):
        boom()
    assert _by_name(journal, "boom").status is Status.FAILED


def test_decorator_truncates_long_values(journal):
    @journal.step_fn()
    def echo(blob):
        return blob

    echo("x" * 900)
    event = _by_name(journal, "echo")
    assert len(event.inputs["args"][0]) == 201  # 200 chars + ellipsis
    assert len(event.outputs["return"]) == 501


def test_a_failing_repr_does_not_break_the_wrapped_call(journal):
    """Instrumentation must never be the reason a call fails."""

    class Unreprable:
        def __repr__(self):
            raise ValueError("repr exploded")

    @journal.step_fn()
    def handle(payload):
        return "handled"

    assert handle(Unreprable()) == "handled"

    event = _by_name(journal, "handle")
    assert event.status is Status.COMPLETED
    assert "unreprable Unreprable" in event.inputs["args"][0]
    assert "repr exploded" in event.inputs["args"][0]


def test_approval_records_authority(journal):
    granted = journal.approval("send_email", granted=True, by="harsh")
    denied = journal.approval("delete_repo", granted=False, by="harsh", reason="Too risky.")

    assert granted.status is Status.APPROVED
    assert granted.approval == {"by": "harsh", "granted": True}
    assert denied.status is Status.DENIED
    assert denied.approval == {"by": "harsh", "granted": False}
    assert denied.justification == "Too risky."


def test_note_plan_and_finish(journal):
    journal.note_plan("1. search 2. answer", justification="Plan first.")
    end = journal.finish("Answered with citations.")

    plan = _by_name(journal, "plan")
    assert plan.kind is EventKind.PLAN
    assert plan.outputs["plan"] == "1. search 2. answer"
    assert end.kind is EventKind.RUN_END
    assert end.parent_id == journal.root_id
    assert end.outputs["outcome"] == "Answered with citations."


def test_artifact_is_hashed_at_call_time(tmp_path, journal):
    path = tmp_path / "out.md"
    path.write_text("hello", "utf-8")

    with journal.step("write") as step:
        step.artifact(path, "the answer")
        step.artifact(tmp_path / "missing.md")

    artifacts = _by_name(journal, "write").artifacts
    assert artifacts[0]["hash"].startswith("sha256:")
    assert artifacts[0]["description"] == "the answer"
    assert artifacts[1]["hash"] is None


def test_search_finds_justification_text(journal):
    with journal.tool_call("search", justification="Because the docs are authoritative."):
        pass
    assert [e.name for e in journal.search("authoritative")] == ["search"]
    assert journal.search("nothing here") == []


def test_meta_records_justification_provenance(journal):
    with journal.tool_call("search", justification="Model said so.",
                           meta={"justification_source": "model"}):
        pass
    assert _by_name(journal, "search").meta == {"justification_source": "model"}


def test_a_failed_save_still_pops_the_parent_stack(journal):
    """A locked database must not leave one step parenting the remainder of the run."""
    handle = journal.step("doomed")
    journal._store.save = lambda event: (_ for _ in ()).throw(RuntimeError("db locked"))

    with pytest.raises(RuntimeError, match="db locked"):
        handle.close()

    del journal._store.save
    with journal.step("after"):
        pass
    assert _by_name(journal, "after").parent_id == journal.root_id
