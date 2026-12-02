# Architecture Overview

Harness Studio is a modular Python + NiceGUI web application backed by SQLite, with **zero external diagram binaries**. Wiring drawings are rendered directly in pure Python via a 4-phase multi-column topological SVG layout engine (`studio/diagram.py`), and a shared Union-Find electrical graph (`studio/harness.py`) guarantees consistent net collapsing across Continuity/Resistance ATRs, 1-to-all-others isolation checks, and the single-connector-perspective continuity search API.

---

## 1. Repository Layout

```text
.
├── README.md                          # Project overview and quickstart
├── app.py                             # NiceGUI server entrypoint (--role, --port, --host, --reload), audit logging & StudioController
├── bootstrap.py                       # Fresh DB initializer & starter catalog/signal/template seeder CLI (--reset)
├── search_client.py                   # Continuity-only pin-pair (1-to-1, 1-to-N) & loop search CLI client
├── studio/                            # Core application package
│   ├── __init__.py
│   ├── state.py                       # AppRole, RoleCapabilities, SessionState, upload size caps (10 MB), UI & ChoiceElement helpers
│   ├── catalog.py                     # SQLite WAL catalog_connection(), catalog & Signal SSOT schema and CRUD persistence
│   ├── harness.py                     # Dataclasses, loops/resistors, alphabetic revisions, validation, Union-Find graph, HarnessRepository
│   ├── diagram.py                     # 4-phase pure-Python multi-column topological SVG renderer (auto-folding, images, loops, resistors)
│   ├── reports.py                     # Continuity & Resistance ATR (HTML), Manufacturing Overview + BOM (HTML), and BOM CSV
│   ├── report_service.py              # 64-entry LRU report cache, in-memory ZIP artifact bundler, /healthz, search & report routes
│   ├── search.py                      # Single-query bulk SQL + Union-Find per-connector continuity search (directed pairs & loops)
│   └── views/
│       ├── __init__.py
│       ├── tabs.py                    # Role-aware top tab strip builder
│       ├── harnesses_tab.py           # Tab 1: Unified Harnesses view, Viewer pin-pair/loop filter, multi-image gallery & delete modals
│       ├── builder_draft.py           # Pure draft-state, pin/core, signal-filtering, and drawing-numbering helpers
│       ├── builder_pin_table.py       # Tab 2 Pin-Mapping & Netlist section (Quick-Add 1-to-N, 1:1 loops, resistors, Auto-Map, Batch Wire)
│       ├── builder_tab.py             # Tab 2 coordinator (100% draft-staged editing, revert, preview, Export ZIP, save/revision commits)
│       ├── admin_tabs.py              # Tabs 3–6 coordinator returning AdminTabsController
│       ├── admin_catalog_tabs.py      # Tabs 3–4: Admin-only Connectors & Wires editors, tables, image uploaders
│       └── admin_signal_tabs.py       # Tabs 5–6: Admin-only Signal Groups & Signal SSOT management
├── docs/
│   ├── architecture.md                # This document
│   ├── usage.md                       # Launch commands, RBAC matrix, loops/resistors, multi-image galleries, CLI search & testing
│   └── acceptance-test-procedure.md   # Shop-floor continuity, resistance window & collapsed-net isolation procedure
└── tests/
    ├── __init__.py
    ├── conftest.py                    # Repo root & tests/ sys.path setup for unittest/pytest
    ├── nicegui_stubs.py               # Shared headless NiceGUI stubs (slot-stack deletion & ChoiceElement semantics)
    └── test_*.py                      # Full headless unit test suite
```

---

## 2. Layered Dependency Architecture

Dependencies flow strictly downward from entrypoints and views toward services and the domain/persistence core:

```text
CLI Entrypoints:      app.py            bootstrap.py          search_client.py
                        │                     │                      │
UI Views:         studio/views/*              │                      │
                  ├── tabs.py                 │                      │
                  ├── harnesses_tab.py        │                      │
                  ├── builder_tab.py          │                      │
                  │   ├── builder_pin_table.py│                      │
                  │   └── builder_draft.py    │                      │
                  └── admin_tabs.py           │                      │
                      ├── admin_catalog_tabs.py                      │
                      └── admin_signal_tabs.py                       │
                        │                     │                      │
Session & State:  studio/state.py             │                      │
                        │                     │                      │
Services:         studio/report_service.py ◄──┘                      │
                  ├── studio/reports.py                              │
                  ├── studio/diagram.py                              │
                  └── studio/search.py                               │
                        │                     │                      │
Data & Domain:    studio/catalog.py           │                      │
                  └── studio/harness.py ◄─────┴──────────────────────┘
                        │
Persistence:          SQLite (./harness_studio.db)
```

---

## 3. Data Model, Alphabetic Revisions & Shared Union-Find Graph

All persistent state lives in SQLite (`./harness_studio.db` by default, configurable via `HARNESS_DB_PATH`; rendered HTML reports default to `./`, configurable via `HARNESS_REPORTS_DIR`) with `PRAGMA journal_mode = WAL`, `PRAGMA synchronous = NORMAL`, `PRAGMA foreign_keys = ON`, and `PRAGMA busy_timeout = 5000` enforced on every connection (`catalog_connection()` and `HarnessRepository.transaction()`). `studio/catalog.py` creates empty tables only—all starter connectors, wires, signal groups, and templates (`TPL/PROD-0001`..`TPL/PROD-0003`) live exclusively in `bootstrap.py`.

Because Tab 2 is 100% draft-staged, `HarnessRepository` stays lean and focused on whole-drawing reads (`load_bundle`, `list_harnesses`), saves (`upsert_harness`, `upsert_endpoint`, `upsert_cable`, `replace_connections`, `set_pin_label`/`set_pin_labels`), numbering (`next_drawing_number`, `next_template_drawing_number`, `next_revision_for_base`), multi-image gallery updates (`list_harness_images`, `replace_harness_images`), and admin deletion (`delete_harness`). All drawings and templates share a unified uppercase alphabetic revision sequence (`A → B → … → Z → AA`, normalized by `normalize_alpha_revision()` and `next_revision_label()`).

```text
connectors ◄──────────── harness_endpoints ──► harnesses
   (1:N)                        │                  │
                                ▼                  ├──► harness_cables ──► wires
                         harness_pin_labels        ├──► harness_connections (wires, stubs, 1:1 loops & resistors)
                                                   └──► harness_images (ordered multi-photo BLOB gallery + captions)

signal_groups (kind='role' | 'builder') ◄── signal_definitions (group_id, builder_group_id)
```

* **Unified `harness_connections` (wires, stubs, 1:1 loops & resistors):** Both connector loops (`from_endpoint == to_endpoint`, `cable_key = ""`) and inline/terminating resistors (`resistor_ohm`, `resistor_tol_pct`, required `resistor_power_w`, required `resistor_pn`) live directly on `harness_connections` rows. They are authored in the Pin-Mapping & Netlist table (`Add Loop`, `+ R` resistor modal) and automatically inherit revision cloning, endpoint renaming/deletion, draft staging, BOM roll-up, and validation.
* **Shared Union-Find (`collapse_pin_graph()` & `build_electrical_nets()` in `studio/harness.py`):**
  * **ATR Continuity & Resistance (`studio/reports.py`):** Emits `Min R (Ω)` and `Max R (Ω)` bounds with two-sided HTML evaluation (`minR <= val <= maxR`). Plain wires/loops check `0 .. Max R`; resistive rows (`RESISTANCE CHECK` / `LOOP RESISTANCE`) check `R × (1 - tol%) .. R × (1 + tol%) + R_wire`.
  * **Collapsed-Net Isolation (`studio/reports.py`):** Unions all active DC-coupled connections (cables, loops, and resistors) so bridged/terminated nets collapse together (preventing high-voltage megger tests across intentional resistors) and are labeled `[DC-coupled via resistor]`.
  * **Node Filter API (`studio/search.py`):** Continuity-only single bulk SQL query over `harness_connections` excluding resistive rows (`resistor_ohm IS NULL OR resistor_ohm <= 0`), running `collapse_pin_graph()` to build per-connector views `(directed_pairs, same_connector_loops)`. A harness matches when at least one connector `ep` satisfies all requested directed pairs `(local_pin, remote_pin)` and local loops from its own perspective (`exact=True` checks exact equality on that matched connector's view).

---

## 4. Pure-Python Multi-Column Topological SVG Diagram (`studio/diagram.py`)

`render_harness_diagram_svg()` renders self-contained SVG wiring drawings in four pure phases (`_build_diagram_inputs()` → `_assign_folded_bands()` → `_compute_band_geometry()` → `_render_svg_layers()`) backed by typed `@dataclass` state (`_DiagramInputs`, `_FoldedPlan`, `_BandGeometry`):

1. **Longest-path bipartite layering with DFS cycle guard:** Assigns connectors to even columns (`0, 2, 4, …`) and cables to odd columns (`1, 3, 5, …`), supporting both cable-routed segments and direct connector-to-connector (`cable_key = ""`) connections. Back-edges in cyclic harnesses route through bottom channels; skip-column wires route through top channels.
2. **Barycenter vertical ordering:** Sorts nodes top-to-bottom within each column by average connected predecessor Y-coordinate to minimize wire crossings.
3. **Automatic multi-row folding for wide chains:** Harnesses spanning more than 5 logical columns automatically fold into stacked horizontal bands (`~1,160 px` max width) with dashed `↳ Xn (cont.)` continuation anchors, dedicated per-band routing channels and a right-hand vertical bus gutter for arbitrary cross-row wires (with staggered jog lanes and loop-arc clearance), and responsive `viewBox` sizing for crisp A4 printing.
4. **Rich vector rendering:** IEC 60757 single- and dual-color wire bands, shield indicators, inline base64 `<image>` tags, NC/stub markers, nested outer-gutter connector loop arcs, and amber IEC resistor symbols with resistance/tolerance labels on both series wires and terminating loops.

---

## 5. RBAC, Production Hygiene & On-Demand Reports

* **`RoleCapabilities` (`studio/state.py`):** Enforces `viewer` (Tab 1 only), `editor` (Tabs 1–2, attach pictures, no deletion), and `admin` (all 6 tabs + deletion) via true conditional tab construction and backend guards. Every `main_page()` call allocates an isolated `SessionState` and returns a `StudioController`.
* **100% Draft-Staged Builder:** Opening any existing drawing in Tab 2 snapshots it into `state.draft_harness` via `bundle_to_draft()`. Every interactive edit (endpoints, cables, wires, loops, resistors, notes, metadata) modifies only the in-memory draft—saved SQLite drawings are never overwritten in place and are only persisted via **Save as New Drawing** or **Save as New Revision** (or discarded via **Revert**).
* **NiceGUI UI safety patterns:** Modals use persistent top-level `ui.dialog()` containers (cleared and rebuilt per open) to prevent slot-deletion warnings, and dynamic `ui.select` updates go through `set_select_options()` with re-entrancy guards to avoid `ChoiceElement` recursion cascades.
* **Production hygiene:** `app.py` launches headless by default (`show=False`, `reload=False`, opt-in `--reload` for local dev), enforces a `10 MB` per-image upload cap (`MAX_IMAGE_UPLOAD_BYTES` / `check_upload_size()`), and emits stdlib `harness_studio` audit logs for startup, drawing/revision saves, deletions, image updates, catalog CRUD, and workspace resets.
* **FastAPI routes (`studio/report_service.py`):** Registers `GET /healthz` (SQLite readiness check), `POST /api/harnesses/search`, and on-demand `GET /reports/{filename}` once per NiceGUI app instance, backed by a bounded 64-entry LRU cache (`_REPORT_HTML_CACHE`), serving both signature-cached HTML reports (`continuity_*.html`, `mfg_overview_*.html`) and in-memory ZIP artifact bundles (`artifacts_<id>_<dwg>_<rev>.zip` containing diagram SVG, Manufacturing Overview HTML, ATR HTML, BOM CSV, and all attached drawing photos) without writing stray ZIP files to disk.
