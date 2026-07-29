# docs/

Assets the README and the paper draw on.

| File | What it is | Regenerate with |
|---|---|---|
| `architecture.png` | The layer diagram from [SPEC.md](../SPEC.md) §2 — agent → instrumentation → event model → SQLite → viewer/replay/exports. | Render `architecture.html` (its source, kept here so the diagram stays editable) with the Chrome command below. |
| `screenshot.png` | The HTML journal viewer, showing the demo run. | `python examples/demo_agent.py`, then the Chrome command below against `examples/demo_output/demo.html`. |
| `sample-run.json` | One clean exported trace of the demo run — a stable reference for the schema and a paper figure. | `python examples/demo_agent.py && cp examples/demo_output/demo.json docs/sample-run.json` |

```bash
"/Applications/Google Chrome.app/Contents/MacOS/Google Chrome" \
    --headless --disable-gpu --hide-scrollbars --virtual-time-budget=3000 \
    --window-size=1180,890 --screenshot=docs/architecture.png \
    "file://$PWD/docs/architecture.html"
```

No network is involved: both pages are self-contained, and the demo run is deterministic apart from step timings, so regenerated images stay representative.
