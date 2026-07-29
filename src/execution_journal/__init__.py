"""execution-journal — a minimal, local-first execution journal for AI agents.

Logs record what happened. A journal records why: goals, justifications,
artifacts, and approvals, linked into a graph you can search and replay.
"""

from __future__ import annotations

from .events import EventKind, JournalEvent, Status, hash_file, make_artifact
from .export import export_html, export_json, export_markdown
from .journal import Journal, Replayer
from .storage import SQLiteStore

__version__ = "0.1.0"

__all__ = [
    "EventKind",
    "Journal",
    "JournalEvent",
    "Replayer",
    "SQLiteStore",
    "Status",
    "__version__",
    "export_html",
    "export_json",
    "export_markdown",
    "hash_file",
    "make_artifact",
]
