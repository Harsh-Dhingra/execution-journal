from __future__ import annotations

import pytest

from execution_journal import Journal, Replayer


@pytest.fixture()
def recorded(tmp_path):
    """A run with three journaled steps; yields (db_path, run_id, events)."""
    db = tmp_path / "replay.db"
    journal = Journal(goal="Answer the question", db_path=db)
    with journal.step("first", query="a"):
        pass
    with journal.tool_call("second", justification="Because.", query="b"):
        pass
    with journal.step("third", query="c"):
        pass
    journal.finish("done")
    events = journal.events()
    journal.close()
    return db, journal.run_id, events


def _event_id(events, name):
    return next(e.event_id for e in events if e.name == name)


def test_registered_handler_receives_the_recorded_event(recorded):
    db, run_id, events = recorded
    replayer = Replayer(db)
    seen = []

    def handler(event):
        seen.append(event)
        return f"replayed {event.inputs['query']}"

    for name in ("first", "second", "third"):
        replayer.register(name, handler)

    results = replayer.replay_from(run_id, _event_id(events, "first"))
    replayer.close()

    assert results == [
        ("first", "replayed a"),
        ("second", "replayed b"),
        ("third", "replayed c"),
    ]
    assert seen[1].justification == "Because."


def test_unregistered_step_yields_a_placeholder(recorded):
    db, run_id, events = recorded
    replayer = Replayer(db)
    replayer.register("first", lambda event: "ok")

    results = replayer.replay_from(run_id, _event_id(events, "first"))
    replayer.close()

    assert results[0] == ("first", "ok")
    assert results[1] == ("second", "<no handler registered>")


def test_replay_starts_at_the_given_event(recorded):
    db, run_id, events = recorded
    replayer = Replayer(db)
    called = []
    for name in ("first", "second", "third"):
        replayer.register(name, lambda event: called.append(event.name))

    results = replayer.replay_from(run_id, _event_id(events, "second"))
    replayer.close()

    assert [name for name, _ in results] == ["second", "third"]
    assert "first" not in called


def test_run_scaffolding_is_not_replayed(recorded):
    db, run_id, events = recorded
    replayer = Replayer(db)
    results = replayer.replay_from(run_id, _event_id(events, "first"))
    replayer.close()

    assert "run" not in [name for name, _ in results]
    assert "run_end" not in [name for name, _ in results]
