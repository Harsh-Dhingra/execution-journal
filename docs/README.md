# docs/

Two images the README links to, both added by hand:

- **`architecture.png`** — the layer diagram from [SPEC.md](../SPEC.md) §2 (agent → instrumentation → event model → SQLite → viewer/replay/exports), drawn up for the README and the paper.
- **`screenshot.png`** — the HTML viewer. Regenerate the source page with:

  ```bash
  python examples/demo_agent.py
  open examples/demo_output/demo.html      # or capture headlessly:
  "/Applications/Google Chrome.app/Contents/MacOS/Google Chrome" \
      --headless --screenshot=docs/screenshot.png --window-size=1440,1000 \
      "file://$PWD/examples/demo_output/demo.html"
  ```

  The demo run is deterministic apart from timings, so the screenshot stays representative between runs.

Until both files exist, the README shows two broken image links.
