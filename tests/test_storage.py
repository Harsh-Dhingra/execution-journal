from __future__ import annotations

import pytest

from execution_journal import Journal, Status
from execution_journal.events import EventKind, JournalEvent
from execution_journal.storage import SQLiteStore


@pytest.fixture()
def store(tmp_path):
    s = SQLiteStore(tmp_path / "store.db")
    yield s
    s.close()


def _event(run_id="r1", **kwargs) -> JournalEvent:
    base = dict(run_id=run_id, kind=EventKind.ACTION, name="step")
    base.update(kwargs)
    return JournalEvent(**base)


def test_open_then_close_updates_one_row(store):
    event = _event()
    store.save(event)  # opened
    event.finish(Status.COMPLETED)
    store.save(event)  # closed

    rows = store.conn.execute("SELECT status, ts_end_ms FROM events").fetchall()
    assert len(rows) == 1
    assert rows[0]["status"] == "completed"
    assert rows[0]["ts_end_ms"] is not None


def test_events_for_run_is_chronological_and_scoped(store):
    store.save(_event(name="first", ts_start_ms=100))
    store.save(_event(name="third", ts_start_ms=300))
    store.save(_event(name="second", ts_start_ms=200))
    store.save(_event(run_id="other", name="elsewhere", ts_start_ms=150))

    assert [e.name for e in store.events_for_run("r1")] == ["first", "second", "third"]


def test_runs_aggregates_counts(store):
    ok = _event(ts_start_ms=100)
    ok.finish(Status.COMPLETED)
    store.save(ok)
    bad = _event(ts_start_ms=200)
    bad.finish(Status.FAILED)
    store.save(bad)
    other = _event(run_id="r2", ts_start_ms=900)
    other.finish(Status.COMPLETED)
    store.save(other)

    runs = {r["run_id"]: r for r in store.runs()}
    assert runs["r1"]["n_events"] == 2
    assert runs["r1"]["n_failed"] == 1
    assert runs["r1"]["started_ms"] == 100
    assert runs["r2"]["n_failed"] == 0
    assert [r["run_id"] for r in store.runs()] == ["r2", "r1"]  # newest first


def test_search_matches_payload_and_scopes_by_run(store):
    store.save(_event(justification="Grounding beats recall."))
    store.save(_event(run_id="r2", name="other", justification="Grounding beats recall."))

    assert len(store.search("Grounding beats recall.")) == 2
    assert [e.run_id for e in store.search("Grounding", run_id="r2")] == ["r2"]
    assert store.search("no such text") == []


def test_search_treats_like_wildcards_literally(store):
    """`%` and `_` are LIKE wildcards; a substring search must not honour them."""
    store.save(_event(name="pct", justification="progress was 100% complete"))
    store.save(_event(name="under", justification="tail_end of the run"))
    store.save(_event(name="plain", justification="unrelated text"))

    assert [e.name for e in store.search("100%")] == ["pct"]
    assert [e.name for e in store.search("tail_end")] == ["under"]
    assert store.search("ta_l_end") == []  # `_` must not match `i`
    assert [e.name for e in store.search("%")] == ["pct"]  # literal `%`, not "match all"
    assert store.search("\\") == []  # no payload contains a backslash


def test_journal_writes_survive_reopening_the_file(tmp_path):
    db = tmp_path / "run.db"
    journal = Journal(goal="Persisted", db_path=db)
    with journal.tool_call("search", justification="Because."):
        pass
    journal.finish("done")
    run_id = journal.run_id
    journal.close()

    reopened = SQLiteStore(db)
    try:
        names = [e.name for e in reopened.events_for_run(run_id)]
        assert names == ["run", "search", "run_end"]
    finally:
        reopened.close()
