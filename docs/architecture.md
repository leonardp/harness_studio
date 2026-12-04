# Architecture Overview

Harness Studio is a modular Python + NiceGUI web application backed by SQLite, with **zero external diagram binaries**. Wiring drawings are rendered directly in pure Python via a 4-phase multi-column topological SVG layout engine (`studio/diagram.py`), and a shared Union-Find electrical graph (`studio/harness.py`) guarantees consistent net collapsing across DMM-aligned Continuity/Resistance ATRs, `50 MΩ @ 50 V` collapsed-net isolation checks, and the single-connector-perspective continuity search API.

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
│   ├── catalog.py                     # SQLite WAL catalog_connection(), Connectors/Wires (has_case/has_shield) & M:N Signal Groups CRUD
│   ├── harness.py                     # Dataclasses, image probing, 10% length tol, loops/resistors, validation, Union-Find graph, HarnessRepository
│   ├── diagram.py                     # 4-phase topological SVG renderer (auto-folding, height/width-scaled images, CASE/SHLD, loops, resistors)
│   ├── reports.py                     # Markdown notes, DMM-aligned ATR (50 MΩ @ 50 V), Manufacturing Overview + BOM (±10% cut lengths), BOM CSV
│   ├── report_service.py              # 64-entry LRU report cache, in-memory ZIP artifact bundler, /healthz, search & report routes
│   ├── search.py                      # Single-query bulk SQL + Union-Find per-connector continuity search (directed pairs & loops)
│   └── views/
│       ├── __init__.py
│       ├── tabs.py                    # Role-aware top tab strip builder (5 tabs for editor/admin; Tab 1 for viewer)
│       ├── harnesses_tab.py           # Tab 1: Harnesses view (Connectors-first, Legacy No & newest-rev filters), Viewer pin-pair search, gallery & delete modals
│       ├── builder_draft.py           # Pure draft-state, longest-cable length, pin/core, signal-filtering, and drawing-numbering helpers
│       ├── builder_pin_table.py       # Tab 2 Pin-Mapping & Netlist section (Quick-Add 1-to-N, 1:1 loops, resistors, Auto-Map, Batch Wire)
│       ├── builder_tab.py             # Tab 2 coordinator (100% draft-staged editing, wire lengths, Markdown preview, revert, preview, save/revision)
│       ├── admin_tabs.py              # Tabs 3–5 coordinator returning AdminTabsController
│       ├── admin_catalog_tabs.py      # Tabs 3–4: Connectors & Wires editors (CASE/SHLD toggles), tables, image uploaders (editor: add-only; admin: CRUD)
│       └── admin_signals_tab.py       # Tab 5: Unified Signal Groups & M:N Signals catalog (editor: add-only; admin: full CRUD)
├── docs/
│   ├── architecture.md                # This document
│   ├── usage.md                       # Launch commands, RBAC matrix, wire lengths, CASE/SHLD, loops/resistors, galleries, CLI search & testing
│   └── acceptance-test-procedure.md   # Shop-floor DMM continuity, resistance window & 50 MΩ @ 50 V collapsed-net isolation procedure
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
                      └── admin_signals_tab.py                       │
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

## 3. Clean-Slate SQLite Schema, Revisions & Shared Union-Find Graph

All persistent state lives in SQLite (`./harness_studio.db` by default, configurable via `HARNESS_DB_PATH`; rendered HTML reports default to `./`, configurable via `HARNESS_REPORTS_DIR`) with `PRAGMA journal_mode = WAL`, `PRAGMA synchronous = NORMAL`, `PRAGMA foreign_keys = ON`, and `PRAGMA busy_timeout = 5000` applied on every connection via the shared `configure_sqlite_connection()` helper (`studio/harness.py` and `studio/catalog.py`). `studio/catalog.py` creates empty tables only—all starter connectors (with paired unshielded and `CASE`/`SHLD` DE-9 variants), wires (with paired unshielded and `-SHLD` multi-core variants), signal groups, and templates (`TPL-PROD-0001`..`TPL-PROD-0003`) live exclusively in `bootstrap.py`.

Because Tab 2 is 100% draft-staged, `HarnessRepository` stays lean and focused on whole-drawing reads (`load_bundle`, `list_harnesses`, `connector_ids_by_harness`), saves (`upsert_harness`, `upsert_endpoint`, `upsert_cable`, `replace_connections`, `set_pin_label`/`set_pin_labels`), numbering (`next_drawing_number`, `next_template_drawing_number`, `next_revision_for_base`), gallery updates (`list_harness_images`, `replace_harness_images`), and admin deletion (`delete_harness`). All drawings and templates share a unified uppercase alphabetic revision sequence (`A → B → … → Z → AA`, normalized by `normalize_alpha_revision()` and `next_revision_label()`).

```text
connectors (..., has_case) ◄── harness_endpoints ──► harnesses
   (1:N)                              │                  │
                                      ▼                  ├──► harness_cables (length_m) ──► wires (..., has_shield)
                               harness_pin_labels        ├──► harness_connections (wires, stubs, 1:1 loops & resistors)
                                                         └──► harness_images (ordered multi-photo BLOB gallery + captions)

signal_groups (name, max_current_a, description) ◄── signal_group_members (M:N) ──► signal_definitions (signal_name, typical_current_a, notes)
```

* **Unified `harness_connections` (wires, stubs, 1:1 loops & resistors):** Both connector loops (`from_endpoint == to_endpoint`, `cable_key = ""`) and inline/terminating resistors (`resistor_ohm`, `resistor_tol_pct`, required `resistor_power_w`, required `resistor_pn`) live directly on `harness_connections` rows.
* **Per-wire cut length & ±10% tolerance:** Each `harness_cables` row stores its own `length_m`; Tab 2 automatically sets the harness overall length to the longest cable (`longest_cable_length_m()`) and defaults `tol_m` to 10% (`default_length_tolerance_m()`). Both the BOM and Wire & Net Routing Schedule format each cable with `±10%` cut tolerance (`format_cut_length_with_tol()`).
* **Shared Union-Find (`collapse_pin_graph()` & `build_electrical_nets()` in `studio/harness.py`):**
  * **ATR Continuity & Resistance (`studio/reports.py`):** Emits DMM-formatted `Min R` / `Max R` bounds (`format_dmm_resistance()`, e.g., `0.07 Ω`, `118.8 Ω`, `47.12 kΩ`) with two-sided JavaScript `parseDmmResistance()` evaluation (`minR <= val <= maxR`) and right-aligned numeric input fields.
  * **Collapsed-Net Isolation (`studio/reports.py`):** Unions all active DC-coupled connections (cables, loops, and resistors) so bridged/terminated nets collapse together (annotated `[DC-coupled via resistor]`) and evaluates `Meas R_iso (MΩ)` against the default **`50 MΩ @ 50 V`** threshold (`ALL_OTHER_NETS+SHIELD` whenever any cable uses a `has_shield=True` wire).
  * **Markdown Notes (`studio/reports.py`):** `render_markdown_html()` renders Manufacturing & Assembly Notes into XSS-safe HTML (using NiceGUI's bundled `markdown2` with `safe_mode="escape"` when installed, or an equivalent zero-dependency stdlib fallback) in both Manufacturing Overviews and ATRs.
  * **Node Filter API (`studio/search.py`):** Continuity-only single bulk SQL query over `harness_connections` excluding resistive rows (`resistor_ohm IS NULL OR resistor_ohm <= 0`), running `collapse_pin_graph()` to build per-connector views `(directed_pairs, same_connector_loops)`.

---

## 4. Pure-Python Multi-Column Topological SVG Diagram (`studio/diagram.py`)

`render_harness_diagram_svg()` renders self-contained SVG wiring drawings in four pure phases (`_build_diagram_inputs()` → `_assign_folded_bands()` → `_compute_band_geometry()` → `_render_svg_layers()`) backed by typed `@dataclass` state (`_DiagramInputs`, `_FoldedPlan`, `_BandGeometry`):

1. **Longest-path bipartite layering with DFS cycle guard:** Assigns connectors to even columns (`0, 2, 4, …`) and cables to odd columns (`1, 3, 5, …`), supporting both cable-routed segments and direct connector-to-connector (`cable_key = ""`) connections.
2. **Barycenter vertical ordering:** Sorts nodes top-to-bottom within each column by average connected predecessor Y-coordinate to minimize wire crossings.
3. **Automatic multi-row folding for wide chains:** Harnesses spanning more than 5 logical columns automatically fold into stacked horizontal bands (`~1,160 px` max width) with dashed `↳ Xn (cont.)` continuation anchors, dedicated per-band routing channels and a right-hand vertical bus gutter, and responsive `viewBox` sizing for crisp A4 printing.
4. **Uniform image scaling & rich vector rendering:** `probe_image_dimensions()` (pure-Python PNG/JPEG/GIF/WEBP/SVG header parser) sizes connector thumbnails uniformly by height (`60 px`, `data-scale-mode="height"`) and wire thumbnails uniformly by width (`140 px`, `data-scale-mode="width"`). When `Harness.hide_unconnected_pins` is enabled, `_build_diagram_inputs()` filters each connector's rendered pin rows to actively connected pins (wires, stubs, and loops) and adds a compact `N/M pins` indicator to connector headers whenever pins are omitted. Diagrams render IEC 60757 single- and dual-color wire bands, `CASE` pins, `SHLD` cores & dashed shield bars, NC/stub markers, outer-gutter connector loop arcs, and amber IEC resistor symbols.

---

## 5. RBAC, Production Hygiene & On-Demand Reports

* **`RoleCapabilities` (`studio/state.py`):** Enforces `viewer` (Tab 1 read-only), `editor` (all 5 tabs, add-only: create drawings/revisions, append pictures, add connectors/wires/signal groups/signals; no updates or deletions), and `admin` (all 5 tabs with full add/update/delete) via conditional UI construction and backend `allow_update` / delete guards. Every `main_page()` call allocates an isolated `SessionState` and returns a `StudioController`.
* **100% Draft-Staged Builder:** Opening any existing drawing in Tab 2 snapshots it into `state.draft_harness` via `bundle_to_draft()`. Every interactive edit modifies only the in-memory draft—saved SQLite drawings are never overwritten in place and are only persisted via **Save as New Drawing** or **Save as New Revision** (or discarded via **Revert**).
* **NiceGUI UI safety patterns:** Modals use persistent top-level `ui.dialog()` containers (cleared and rebuilt per open) to prevent slot-deletion warnings, and dynamic `ui.select` updates go through `set_select_options()` with re-entrancy guards to avoid `ChoiceElement` recursion cascades.
* **Production hygiene:** `app.py` launches headless by default (`show=False`, `reload=False`, opt-in `--reload` for local dev), enforces a `10 MB` per-image upload cap (`MAX_IMAGE_UPLOAD_BYTES` / `check_upload_size()`), and emits stdlib `harness_studio` audit logs for startup, drawing/revision saves, deletions, image updates, and catalog CRUD.
* **FastAPI routes (`studio/report_service.py`):** Registers `GET /healthz` (SQLite readiness check), `POST /api/harnesses/search`, and on-demand `GET /reports/{filename}` (`Cache-Control: no-store`) once per NiceGUI app instance, backed by a bounded 64-entry LRU cache (`_REPORT_HTML_CACHE`), serving both HTML reports (`continuity_*.html`, `mfg_overview_*.html`) and in-memory ZIP artifact bundles (`artifacts_<id>_<dwg>_<rev>.zip`).
