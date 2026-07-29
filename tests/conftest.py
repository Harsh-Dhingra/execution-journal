"""Make the package and the optional integration importable without installing."""

from __future__ import annotations

import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
for extra in (ROOT / "src", ROOT / "integrations"):
    if str(extra) not in sys.path:
        sys.path.insert(0, str(extra))
