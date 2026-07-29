"""SQLite persistence for journal events.

One file per project; the file *is* the deliverable. Storage knows nothing
about journal semantics — it writes indexed columns plus the full event JSON,
so the event schema can gain optional fields without a database migration.
"""

from __future__ import annotations

import json
import sqlite3
import threading
from pathlib import Path
from typing import Any

from .events import JournalEvent

_SCHEMA = """
CREATE TABLE IF NOT EXISTS events (
    event_id    TEXT PRIMARY KEY,
    run_id      TEXT NOT NULL,
    parent_id   TEXT,
    kind        TEXT NOT NULL,
    name        TEXT NOT NULL,
    status      TEXT NOT NULL,
    ts_start_ms INTEGER NOT NULL,
    ts_end_ms   INTEGER,
    payload     TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS idx_events_run  ON events(run_id, ts_start_ms);
CREATE INDEX IF NOT EXISTS idx_events_kind ON events(kind);
"""

DEFAULT_DB_PATH = ".execution_journal.db"


class SQLiteStore:
    """Append-mostly event store backed by a single SQLite file."""

    def __init__(self, db_path: str | Path = DEFAULT_DB_PATH) -> None:
        self.db_path = Path(db_path)
        if self.db_path.parent and not self.db_path.parent.exists():
            self.db_path.parent.mkdir(parents=True, exist_ok=True)
        # one connection shared across threads, so every use is serialised by _lock
        self._lock = threading.Lock()
        self.conn = sqlite3.connect(str(self.db_path), check_same_thread=False)
        self.conn.row_factory = sqlite3.Row
        # WAL lets a viewer or export read a run that is still in progress.
        self.conn.execute("PRAGMA journal_mode=WAL")
        self.conn.executescript(_SCHEMA)
        self.conn.commit()

    def save(self, event: JournalEvent) -> None:
        """Insert an event, or update it in place when it is saved again.

        A step is written twice: once when it opens (status ``running``, so it
        is visible mid-run) and once when it closes.
        """
        with self._lock:
            self._save(event)

    def _save(self, event: JournalEvent) -> None:
        self.conn.execute(
            """
            INSERT INTO events
                (event_id, run_id, parent_id, kind, name, status,
                 ts_start_ms, ts_end_ms, payload)
            VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)
            ON CONFLICT(event_id) DO UPDATE SET
                status      = excluded.status,
                ts_end_ms   = excluded.ts_end_ms,
                payload     = excluded.payload
            """,
            (
                event.event_id,
                event.run_id,
                event.parent_id,
                event.kind.value,
                event.name,
                event.status.value,
                event.ts_start_ms,
                event.ts_end_ms,
                event.to_json(),
            ),
        )
        self.conn.commit()

    def events_for_run(self, run_id: str) -> list[JournalEvent]:
        """Return a run's events in chronological order."""
        with self._lock:
            rows = self.conn.execute(
                "SELECT payload FROM events WHERE run_id = ? ORDER BY ts_start_ms, rowid",
                (run_id,),
            ).fetchall()
        return [_load(row["payload"]) for row in rows]

    def runs(self) -> list[dict[str, Any]]:
        """Summarise every run in the file, newest first."""
        with self._lock:
            rows = self.conn.execute(
                """
                SELECT run_id,
                       MIN(ts_start_ms) AS started_ms,
                       MAX(ts_end_ms)   AS ended_ms,
                       COUNT(*)         AS n_events,
                       SUM(CASE WHEN status = 'failed' THEN 1 ELSE 0 END) AS n_failed
                FROM events
                GROUP BY run_id
                ORDER BY started_ms DESC
                """
            ).fetchall()
        return [dict(row) for row in rows]

    def search(self, text: str, run_id: str | None = None) -> list[JournalEvent]:
        """Substring search over the full event payload (goals, justifications, IO).

        The text is matched literally: LIKE's ``%`` and ``_`` wildcards are escaped,
        so searching for ``100%`` finds ``100%`` and not everything.
        """
        escaped = text.replace("\\", "\\\\").replace("%", "\\%").replace("_", "\\_")
        sql = "SELECT payload FROM events WHERE payload LIKE ? ESCAPE '\\'"
        params: list[Any] = [f"%{escaped}%"]
        if run_id is not None:
            sql += " AND run_id = ?"
            params.append(run_id)
        sql += " ORDER BY ts_start_ms, rowid"
        with self._lock:
            rows = self.conn.execute(sql, params).fetchall()
        return [_load(row["payload"]) for row in rows]

    def close(self) -> None:
        """Close the underlying connection."""
        self.conn.close()


def _load(payload: str) -> JournalEvent:
    return JournalEvent.from_dict(json.loads(payload))
