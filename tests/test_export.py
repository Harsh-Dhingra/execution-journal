from __future__ import annotations

import json
import re

import pytest

from execution_journal import Journal, export_html, export_json, export_markdown

GOAL = "How does a local desktop agent gate side-effectful actions?"
WHY = "The question names a specific codebase; grounding beats recall."
# journals hold arbitrary model output, so a run under test contains markup
HOSTILE = '</script><img src=x onerror="alert(1)">'


@pytest.fixture()
def run(tmp_path):
    """A finished run exercising every field an exporter renders."""
    db = tmp_path / "export.db"
    journal = Journal(goal=GOAL, db_path=db)
    journal.note_plan("1. search 2. answer")
    with journal.tool_call("repo_search", justification=WHY,
                           meta={"justification_source": "model"}, query="approval gate") as step:
        step.record_output(n_hits=3, note=HOSTILE)
        artifact = tmp_path / "answer.md"
        artifact.write_text("the answer", "utf-8")
        step.artifact(artifact, "answer file")
    journal.approval("send_email", granted=False, by="user", reason="Do not contact anyone.")
    with pytest.raises(TimeoutError):
        with journal.step("fetch_docs"):
            raise TimeoutError("doc host did not respond")
    journal.finish("Answered locally.")
    journal.close()
    return db, journal.run_id, tmp_path


def test_json_export_parses_and_counts_match(run):
    db, run_id, tmp_path = run
    out = export_json(db, run_id, tmp_path / "out.json")
    data = json.loads(out.read_text())

    assert data["run_id"] == run_id
    assert len(data["events"]) == 6
    assert data["events"][0]["goal"] == GOAL
    assert any(e["justification"] == WHY for e in data["events"])
    assert any(e["error"] == "TimeoutError: doc host did not respond" for e in data["events"])


def test_markdown_contains_goal_justification_and_evidence(run):
    db, run_id, tmp_path = run
    text = export_markdown(db, run_id, tmp_path / "out.md").read_text()

    assert GOAL in text
    assert WHY in text
    assert "**Why:**" in text
    assert "_(source: model)_" in text
    assert "sha256:" in text
    assert "DENIED" in text
    assert "TimeoutError: doc host did not respond" in text


def test_html_is_one_self_contained_file(run):
    db, run_id, tmp_path = run
    html = export_html(db, run_id, tmp_path / "out.html").read_text()

    assert html.startswith("<!doctype html>")
    assert GOAL in html
    assert WHY in html
    # no external resources: the file must render fully from file://
    assert "http://" not in html
    assert "https://" not in html
    assert re.search(r"src\s*=\s*[\"']\s*//", html) is None


def test_html_embeds_the_events_as_escaped_json(run):
    db, run_id, tmp_path = run
    html = export_html(db, run_id, tmp_path / "out.html").read_text()

    assert '<script type="application/json" id="journal-data">' in html
    # the hostile payload's closing tag must not survive inside the data island
    assert "<\\/" in html
    body = html.split('id="journal-data">')[1].split("</script>")[0]
    data = json.loads(body.replace("<\\/", "</"))
    assert data["run_id"] == run_id
    assert len(data["events"]) == 6


def test_html_escapes_user_data(run):
    db, run_id, tmp_path = run
    html = export_html(db, run_id, tmp_path / "out.html").read_text()
    body, _, rest = html.partition('<script type="application/json" id="journal-data">')
    island, _, _ = rest.partition("</script>")

    # rendered body: user data appears only in escaped form, so nothing is parsed as markup
    assert HOSTILE not in body
    assert "&lt;/script&gt;" in body
    assert "<img" not in body
    assert 'onerror="alert(1)"' not in body

    # data island: no `</` at all, so the script element cannot be closed early
    assert "</" not in island
    assert "<\\/" in island


def test_html_renders_tree_status_and_artifacts(run):
    db, run_id, tmp_path = run
    html = export_html(db, run_id, tmp_path / "out.html").read_text()

    assert 'class="tree"' in html
    assert "✕ fetch_docs" in html  # failures marked in the rail
    assert 'class="stamp bad">failed' in html
    assert "denied by user" in html
    assert "sha256:" in html
    assert 'class="why"' in html  # the signature element
