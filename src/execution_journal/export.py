"""Portable renderings of a run: JSON, Markdown, and a self-contained HTML journal.

Each exporter takes ``(db_path, run_id, out_path)`` and returns the written
:class:`~pathlib.Path`. The HTML export is one file with no external requests,
so it opens from ``file://`` and can be attached to a bug report or archived
for an audit exactly as it is.
"""

from __future__ import annotations

import html
import json
from pathlib import Path
from typing import Any

from .events import EventKind, JournalEvent, Status
from .storage import DEFAULT_DB_PATH, SQLiteStore

_JSON_BLOCK_LIMIT = 1500


def _load_run(db_path: str | Path, run_id: str) -> list[JournalEvent]:
    store = SQLiteStore(db_path)
    try:
        return store.events_for_run(run_id)
    finally:
        store.close()


def _run_goal(events: list[JournalEvent]) -> str:
    for event in events:
        if event.kind is EventKind.RUN_START:
            return event.goal or "(no goal recorded)"
    return "(no goal recorded)"


def _pretty(value: Any, limit: int = _JSON_BLOCK_LIMIT) -> str:
    text = json.dumps(value, indent=2, ensure_ascii=False, default=repr)
    if len(text) > limit:
        text = text[:limit] + "\n… (truncated)"
    return text


def _duration(event: JournalEvent) -> str:
    ms = event.duration_ms
    return "—" if ms is None else f"{ms} ms"


def export_json(
    db_path: str | Path = DEFAULT_DB_PATH,
    run_id: str = "",
    out_path: str | Path = "journal.json",
) -> Path:
    """Write the run as machine-readable JSON."""
    events = _load_run(db_path, run_id)
    payload = {"run_id": run_id, "events": [e.to_dict() for e in events]}
    out = Path(out_path)
    out.write_text(json.dumps(payload, indent=2, ensure_ascii=False, default=repr), "utf-8")
    return out


def export_markdown(
    db_path: str | Path = DEFAULT_DB_PATH,
    run_id: str = "",
    out_path: str | Path = "journal.md",
) -> Path:
    """Write the run as a readable Markdown journal."""
    events = _load_run(db_path, run_id)
    lines: list[str] = [
        f"# Execution journal — {_run_goal(events)}",
        "",
        f"Run `{run_id}` · {len(events)} entries",
        "",
    ]
    for event in events:
        lines.append(
            f"## {event.name} — {event.kind.value} · {event.status.value} · {_duration(event)}"
        )
        lines.append("")
        if event.goal:
            lines.append(f"**Goal:** {event.goal}")
            lines.append("")
        if event.justification:
            source = event.meta.get("justification_source")
            suffix = f" _(source: {source})_" if source else ""
            lines.append(f"**Why:** {event.justification}{suffix}")
            lines.append("")
        for label, value in (("Inputs", event.inputs), ("Outputs", event.outputs)):
            if value:
                lines += [f"{label}:", "```json", _pretty(value), "```", ""]
        for art in event.artifacts:
            lines.append(
                f"- Artifact: `{art.get('path')}` · `{art.get('hash')}`"
                + (f" — {art['description']}" if art.get("description") else "")
            )
        if event.artifacts:
            lines.append("")
        if event.approval:
            verdict = "GRANTED" if event.approval.get("granted") else "DENIED"
            lines += [f"**Approval:** {verdict} by {event.approval.get('by')}", ""]
        if event.error:
            lines += [f"**Error:** `{event.error}`", ""]
    out = Path(out_path)
    out.write_text("\n".join(lines), "utf-8")
    return out


# --- HTML ----------------------------------------------------------------


def _tree_rows(events: list[JournalEvent]) -> list[tuple[JournalEvent, int]]:
    """Order events as a depth-indented tree using their parent links."""
    children: dict[str | None, list[JournalEvent]] = {}
    for event in events:
        children.setdefault(event.parent_id, []).append(event)
    known = {e.event_id for e in events}
    roots = [e for e in events if e.parent_id is None or e.parent_id not in known]

    rows: list[tuple[JournalEvent, int]] = []
    seen: set[str] = set()

    def walk(event: JournalEvent, depth: int) -> None:
        if event.event_id in seen:
            return
        seen.add(event.event_id)
        rows.append((event, depth))
        for child in children.get(event.event_id, []):
            walk(child, depth + 1)

    for root in roots:
        walk(root, 0)
    for event in events:  # anything orphaned by odd nesting still gets listed
        walk(event, 0)
    return rows


def _status_class(status: Status) -> str:
    if status in (Status.COMPLETED, Status.APPROVED):
        return "ok"
    if status in (Status.FAILED, Status.DENIED):
        return "bad"
    return "open"


def _searchable(event: JournalEvent) -> str:
    parts = [
        event.name,
        event.kind.value,
        event.status.value,
        event.goal or "",
        event.justification or "",
        json.dumps(event.inputs, default=repr),
        json.dumps(event.outputs, default=repr),
        event.error or "",
    ]
    return " ".join(parts).lower()


def _entry_html(event: JournalEvent) -> str:
    e = html.escape
    out: list[str] = [
        f'<article class="entry" id="event-{e(event.event_id)}" '
        f'data-search="{e(_searchable(event))}">',
        '<div class="entry-head">',
        f'<h2>{e(event.name)}</h2>',
        f'<span class="kind">{e(event.kind.value)}</span>',
        f'<span class="stamp {_status_class(event.status)}">{e(event.status.value)}</span>',
        f'<span class="dur">{e(_duration(event))}</span>',
        "</div>",
    ]
    if event.goal:
        out.append(
            f'<p class="goal"><span class="lbl">Goal</span>'
            f'<span class="txt">{e(event.goal)}</span></p>'
        )
    if event.justification:
        source = event.meta.get("justification_source")
        tag = f'<span class="src">{e(str(source))}</span>' if source else ""
        out.append(
            f'<blockquote class="why"><span class="lbl">Why</span>'
            f'<span class="txt">{e(event.justification)}{tag}</span></blockquote>'
        )
    elif event.meta.get("justification_missing"):
        out.append('<p class="why missing">No justification recorded for this step.</p>')
    for label, value in (("inputs", event.inputs), ("outputs", event.outputs)):
        if value:
            out.append(
                f"<details><summary>{label}</summary>"
                f"<pre>{e(_pretty(value))}</pre></details>"
            )
    for art in event.artifacts:
        desc = f' — {e(str(art["description"]))}' if art.get("description") else ""
        out.append(
            f'<p class="artifact"><span class="lbl">Artifact</span>'
            f'<code>{e(str(art.get("path")))}</code>'
            f'<code class="hash">{e(str(art.get("hash")))}</code>{desc}</p>'
        )
    if event.approval:
        granted = bool(event.approval.get("granted"))
        verdict = "granted" if granted else "denied"
        out.append(
            f'<p class="approval {"ok" if granted else "bad"}">'
            f'<span class="lbl">Approval</span>{verdict} by '
            f'{e(str(event.approval.get("by")))}</p>'
        )
    if event.error:
        out.append(f'<p class="error">{e(event.error)}</p>')
    out.append("</article>")
    return "\n".join(out)


def export_html(
    db_path: str | Path = DEFAULT_DB_PATH,
    run_id: str = "",
    out_path: str | Path = "journal.html",
) -> Path:
    """Write the run as a single self-contained HTML journal.

    Every value is HTML-escaped before insertion — journals hold arbitrary
    model output — and the embedded JSON keeps the file machine-readable.
    """
    e = html.escape
    events = _load_run(db_path, run_id)
    goal = _run_goal(events)

    tree: list[str] = []
    for event, depth in _tree_rows(events):
        mark = "✕ " if event.status in (Status.FAILED, Status.DENIED) else ""
        tree.append(
            f'<li class="d{min(depth, 6)} {_status_class(event.status)}" '
            f'data-search="{e(_searchable(event))}">'
            f'<a href="#event-{e(event.event_id)}">{mark}{e(event.name)}</a></li>'
        )

    entries = "\n".join(_entry_html(ev) for ev in events)
    data = json.dumps(
        {"run_id": run_id, "goal": goal, "events": [ev.to_dict() for ev in events]},
        ensure_ascii=False,
        default=repr,
    ).replace("</", "<\\/")

    document = _HTML_TEMPLATE.format(
        title=e(f"Execution journal — {goal}"),
        goal=e(goal),
        run_id=e(run_id),
        n_events=len(events),
        tree="\n".join(tree),
        entries=entries,
        data=data,
        style=_HTML_STYLE,
        script=_HTML_SCRIPT,
    )
    out = Path(out_path)
    out.write_text(document, "utf-8")
    return out


_HTML_STYLE = """
:root {
  --paper: #fbfaf6; --ink: #1b1a17; --muted: #6b675e; --rule: #e0dbcf;
  --card: #ffffff; --why: #f4efe2; --whyline: #b99a4a;
  --ok: #2f6f43; --okbg: #e6f0e7; --bad: #9c2f2f; --badbg: #f6e6e4;
}
@media (prefers-color-scheme: dark) {
  :root {
    --paper: #14140f; --ink: #e9e5da; --muted: #9b968a; --rule: #2e2c26;
    --card: #1b1a15; --why: #241f14; --whyline: #c8a75a;
    --ok: #8fc79c; --okbg: #1c2a1f; --bad: #e39a94; --badbg: #2c1a19;
  }
}
* { box-sizing: border-box; }
body {
  margin: 0; background: var(--paper); color: var(--ink);
  font: 15px/1.55 ui-sans-serif, -apple-system, BlinkMacSystemFont, "Segoe UI",
        Roboto, Helvetica, Arial, sans-serif;
}
code, pre, .hash, .dur { font-family: ui-monospace, SFMono-Regular, Menlo, Consolas, monospace; }
header { border-bottom: 1px solid var(--rule); padding: 22px 28px; }
header h1 { margin: 0 0 6px; font-size: 19px; font-weight: 620; letter-spacing: -0.01em; }
header .sub { color: var(--muted); font-size: 13px; }
.wrap { display: flex; align-items: flex-start; gap: 28px; padding: 22px 28px 64px; }
.rail { position: sticky; top: 22px; width: 260px; flex: 0 0 260px; }
.rail input {
  width: 100%; padding: 7px 10px; margin-bottom: 12px; border-radius: 6px;
  border: 1px solid var(--rule); background: var(--card); color: inherit; font: inherit;
}
.tree { list-style: none; margin: 0; padding: 0; font-size: 13px; border-left: 1px solid var(--rule); }
.tree li { padding: 2px 0 2px 10px; }
.tree li a { color: var(--ink); text-decoration: none; opacity: 0.85; }
.tree li a:hover { text-decoration: underline; }
.tree li.bad a { color: var(--bad); }
.d1 { padding-left: 24px !important; } .d2 { padding-left: 38px !important; }
.d3 { padding-left: 52px !important; } .d4 { padding-left: 66px !important; }
.d5 { padding-left: 80px !important; } .d6 { padding-left: 94px !important; }
main { flex: 1 1 auto; min-width: 0; }
.entry {
  background: var(--card); border: 1px solid var(--rule); border-radius: 8px;
  padding: 16px 18px; margin-bottom: 14px; scroll-margin-top: 16px;
}
.entry-head { display: flex; align-items: center; flex-wrap: wrap; gap: 9px; }
.entry-head h2 { margin: 0; font-size: 15.5px; font-weight: 620; }
.kind { font-size: 11.5px; color: var(--muted); letter-spacing: 0.04em; text-transform: uppercase; }
.stamp {
  font-size: 11px; letter-spacing: 0.06em; text-transform: uppercase;
  padding: 2px 8px; border-radius: 3px; border: 1px solid;
}
.stamp.ok { color: var(--ok); background: var(--okbg); border-color: var(--ok); }
.stamp.bad { color: var(--bad); background: var(--badbg); border-color: var(--bad); }
.stamp.open { color: var(--muted); border-style: dashed; border-color: var(--muted); background: none; }
.dur { margin-left: auto; font-size: 12px; color: var(--muted); }
.lbl {
  flex: 0 0 auto; min-width: 62px; padding-right: 14px; font-size: 10.5px;
  letter-spacing: 0.08em; text-transform: uppercase; color: var(--muted);
}
.goal, .why, .artifact, .approval { display: flex; align-items: baseline; }
.goal { margin: 12px 0 0; }
.why {
  margin: 10px 0 0; padding: 10px 14px; background: var(--why);
  border-left: 3px solid var(--whyline); border-radius: 0 5px 5px 0;
}
.why .txt, .goal .txt { flex: 1 1 auto; }
.why.missing { color: var(--muted); font-style: italic; }
.src {
  margin-left: 8px; font-size: 10.5px; letter-spacing: 0.06em; text-transform: uppercase;
  color: var(--muted); border: 1px solid var(--rule); border-radius: 3px; padding: 1px 6px;
}
details { margin-top: 10px; }
summary {
  cursor: pointer; font-size: 11px; letter-spacing: 0.08em;
  text-transform: uppercase; color: var(--muted);
}
pre {
  margin: 8px 0 0; padding: 10px 12px; overflow-x: auto; font-size: 12.5px;
  background: var(--paper); border: 1px solid var(--rule); border-radius: 5px;
}
.artifact, .approval, .error { margin: 10px 0 0; font-size: 14px; }
.artifact code { font-size: 12.5px; margin-right: 8px; }
.hash { color: var(--muted); }
.approval.ok { color: var(--ok); } .approval.bad { color: var(--bad); }
.error {
  color: var(--bad); background: var(--badbg); border-radius: 5px;
  padding: 8px 12px; font-family: ui-monospace, SFMono-Regular, Menlo, monospace; font-size: 12.5px;
}
.hidden { display: none; }
@media (max-width: 760px) { .rail { display: none; } .wrap { padding: 16px; } }
"""

_HTML_SCRIPT = """
(function () {
  var box = document.getElementById('q');
  var entries = Array.prototype.slice.call(document.querySelectorAll('.entry'));
  var rows = Array.prototype.slice.call(document.querySelectorAll('.tree li'));
  function filter() {
    var q = box.value.trim().toLowerCase();
    [entries, rows].forEach(function (group) {
      group.forEach(function (el) {
        var hit = !q || (el.getAttribute('data-search') || '').indexOf(q) !== -1;
        el.classList.toggle('hidden', !hit);
      });
    });
  }
  box.addEventListener('input', filter);
})();
"""

_HTML_TEMPLATE = """<!doctype html>
<html lang="en">
<head>
<meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<title>{title}</title>
<style>{style}</style>
</head>
<body>
<header>
  <h1>{goal}</h1>
  <div class="sub">run {run_id} · {n_events} entries · execution-journal</div>
</header>
<div class="wrap">
  <nav class="rail">
    <input id="q" type="search" placeholder="Search this run" aria-label="Search this run">
    <ul class="tree">
{tree}
    </ul>
  </nav>
  <main>
{entries}
  </main>
</div>
<script type="application/json" id="journal-data">{data}</script>
<script>{script}</script>
</body>
</html>
"""
