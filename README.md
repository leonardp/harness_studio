# Harness Studio

A zero-external-diagram-dependency NiceGUI + SQLite web studio for designing wire harnesses, managing reusable connector/wire/signal catalogs, authoring 1:1 connector loops and inline/terminating resistors, attaching multi-image photo galleries, rendering pure-Python multi-column topological SVG wiring diagrams (with automatic multi-row folding for A4 printing), Manufacturing Overviews (with BOM roll-ups), Continuity & Resistance Acceptance Test Reports (ATRs), and one-click downloadable ZIP artifact bundles (SVG, HTML reports, BOM CSV, and photos), plus single-connector-perspective continuity search for 1-to-1, 1-to-N, and loop pin specs.

## Quickstart

```bash
# 1. Create and seed ./harness_studio.db (refuses to overwrite an existing DB unless --reset is passed)
python bootstrap.py
# Recreate from scratch if schema changed:
python bootstrap.py --reset

# 2. Launch with the desired role (headless by default: show=False, reload=False; pass --reload for local dev)
python app.py --role viewer --port 8081   # Tab 1 read-only + Pin-Pair/Loop Search + Picture Gallery + Artifacts
python app.py --role editor --port 8082   # Tabs 1 & 2 (Harnesses, Draft Builder, Loops, Resistors, Pictures; no delete)
python app.py --role admin  --port 8083   # All 6 tabs + Catalog/SSOT + Delete Drawings/Templates

# 3. Verify readiness (SQLite WAL check)
curl http://127.0.0.1:8081/healthz

# 4. Query compatible harnesses from the command line (single-connector perspective, continuity-only)
python search_client.py 1:1 2:4 -u 127.0.0.1:8081 -o matches.html
python search_client.py 1:2,4 -u 127.0.0.1:8081 -o fanout.html
python search_client.py --loop 4:6 --loop 7:8 --exact -u 127.0.0.1:8081 -o loopbacks.html
```

## Documentation

* **[Architecture Overview](docs/architecture.md):** Package layout, 4-phase topological SVG renderer (`studio/diagram.py`), shared Union-Find net graph, SQLite WAL schema, RBAC model, LRU-cached report & ZIP pipeline, and testing design.
* **[Usage Guide, Roles, Loops, Resistors & Search](docs/usage.md):** Launch flags, health check, role permissions matrix, pure-draft Builder workflow, alphabetic revisions, 1:1 loops, inline/terminating resistors, multi-image galleries, ZIP artifact downloads, and `search_client.py` / REST API reference.
* **[Bench Acceptance Test Procedure](docs/acceptance-test-procedure.md):** Shop-floor 4-wire Kelvin continuity, two-sided `Min R`/`Max R` resistor checks, and collapsed-net 1-to-all-others isolation measurement procedure.

## Running Tests

```bash
python -m unittest discover -s tests -t . -v
# or
pytest -v
```
