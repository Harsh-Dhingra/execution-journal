from __future__ import annotations

from execution_journal.events import EventKind, JournalEvent, Status, hash_file, make_artifact


def _event(**kwargs) -> JournalEvent:
    base = dict(run_id="r1", kind=EventKind.TOOL_CALL, name="github_search")
    base.update(kwargs)
    return JournalEvent(**base)


def test_round_trip_through_dict():
    event = _event(
        goal="Find repository context before answering",
        justification="Question names a specific codebase; grounding beats recall.",
        inputs={"query": "approval gate"},
        outputs={"n_hits": 3},
        approval={"by": "user", "granted": False},
        meta={"justification_source": "model"},
    )
    event.finish(Status.COMPLETED)

    restored = JournalEvent.from_dict(event.to_dict())

    assert restored == event
    assert restored.kind is EventKind.TOOL_CALL
    assert restored.status is Status.COMPLETED


def test_to_dict_has_string_enums_and_duration():
    event = _event()
    event.finish()
    data = event.to_dict()
    assert data["kind"] == "tool_call"
    assert data["status"] == "completed"
    assert data["duration_ms"] == event.duration_ms


def test_duration_is_none_until_finished():
    event = _event()
    assert event.duration_ms is None
    event.finish()
    assert isinstance(event.duration_ms, int)
    assert event.duration_ms >= 0


def test_event_ids_are_twelve_hex_chars():
    assert len(_event().event_id) == 12
    assert _event().event_id != _event().event_id


def test_hash_file_and_missing_file(tmp_path):
    path = tmp_path / "artifact.txt"
    path.write_text("journal", "utf-8")

    digest = hash_file(path)
    assert digest.startswith("sha256:")
    assert len(digest) == len("sha256:") + 16
    assert hash_file(path) == digest  # stable

    assert hash_file(tmp_path / "missing.txt") is None
    assert make_artifact(tmp_path / "missing.txt", "gone") == {
        "path": str(tmp_path / "missing.txt"),
        "hash": None,
        "description": "gone",
    }
