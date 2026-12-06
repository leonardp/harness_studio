# Harness Studio

A zero-external-diagram-dependency NiceGUI + SQLite web studio for designing wire harnesses, managing reusable connector/wire/signal catalogs (with toggleable `CASE` / `SHLD` shielding and many-to-many signal groups), authoring 1:1 connector loops and inline/terminating resistors, setting per-wire cut lengths (with automatic overall length and ±10% length tolerance), attaching multi-image photo galleries, rendering pure-Python multi-column topological SVG wiring diagrams (with automatic multi-row folding and uniform image scaling), Markdown-formatted Manufacturing Overviews (with BOM roll-ups), DMM-aligned Continuity & Resistance Acceptance Test Reports (ATRs with `50 MΩ @ 50 V` collapsed-net isolation), and one-click downloadable ZIP artifact bundles, plus single-connector-perspective continuity search for 1-to-1, 1-to-N, and loop pin specs.

## Quickstart

```bash
# 1. Create and seed ./harness_studio.db (refuses to overwrite an existing DB unless --reset is passed)
python bootstrap.py
# Recreate from scratch if schema changed:
python bootstrap.py --reset

# 2. Launch with the desired role (headless by default: show=False, reload=False; pass --reload for local dev)
python app.py --role viewer --port 8081   # Tab 1 read-only (released non-templates only) + Pin-Pair Search + Gallery + Artifacts
python app.py --role editor --port 8082   # All 5 tabs, add-only (add harnesses/revisions/images/connectors/wires/signals; no update/delete)
python app.py --role admin  --port 8083   # All 5 tabs with full Add / Update / Delete

# 3. Verify readiness (SQLite WAL check)
curl http://127.0.0.1:8081/healthz

# 4. Query compatible harnesses from the command line (single-connector perspective, continuity-only)
python search_client.py 1:1 2:4 -u 127.0.0.1:8081 -o matches.html
python search_client.py 1:2,4 -u 127.0.0.1:8081 -o fanout.html
python search_client.py --loop 4:6 --loop 7:8 --exact -u 127.0.0.1:8081 -o loopbacks.html
```

## Nix Flake & `uv` Workflow

```bash
# Enter dev shell and generate uv.lock once (required before `nix build` / `nix run`)
nix develop
uv lock

# Run directly via Nix apps
nix run .#bootstrap -- --reset
nix run .#viewer -- --port 8081
nix run .#editor -- --port 8082
nix run .#admin  -- --port 8083
nix run .#search -- 1:1 2:4 -u 127.0.0.1:8081 -o matches.html

# Or run inside the dev shell via uv
uv run harness-studio-viewer --port 8081
```

## Documentation

* **[Architecture Overview](docs/architecture.md):** Package layout, 4-phase topological SVG renderer (`studio/diagram.py`), uniform image scaling (`probe_image_dimensions()`), shared Union-Find net graph, clean-slate SQLite WAL schema, RBAC model, LRU-cached report & ZIP pipeline, and testing design.
* **[Usage Guide, Roles, Loops, Resistors & Search](docs/usage.md):** Launch flags, health check, role permissions matrix, pure-draft Builder workflow, per-wire lengths & 10% tolerance, `CASE`/`SHLD` toggles, 1:1 loops, inline/terminating resistors, multi-image galleries, ZIP artifact downloads, and `search_client.py` / REST API reference.
* **[Bench Acceptance Test Procedure](docs/acceptance-test-procedure.md):** Shop-floor DMM continuity, two-sided `Min R`/`Max R` resistor checks, and collapsed-net `50 MΩ @ 50 V` 1-to-all-others isolation measurement procedure.

## Running Tests

```bash
python -m unittest discover -s tests -t . -v
# or
pytest -v
```
