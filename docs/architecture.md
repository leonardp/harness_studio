# Architecture Overview

Harness Studio is a modular Python + NiceGUI web application backed by SQLite, with **zero external diagram binaries**. Wiring drawings are rendered directly in pure Python via a 4-phase multi-column topological SVG layout engine (`studio/diagram.py`), and a shared Union-Find electrical graph (`studio/validation.py`, re-exported by `studio/harness.py`) guarantees consistent net collapsing across DMM-aligned Continuity/Resistance ATRs, `50 MΩ @ 50 V` collapsed-net isolation checks, and the single-connector-perspective continuity search API.

---

## 1. Repository Layout

```text
.
├── README.md                          # Project overview and quickstart
├── app.py                             # NiceGUI server entrypoint (--role, --port, --host, --reload, --help), audit logging & StudioController
├── bootstrap.py                       # Fresh DB initializer & starter catalog/signal/template seeder CLI (--reset)
├── search_client.py                   # Continuity-only pin-pair (1-to-1, 1-to-N) & loop (L:a:b / --loop) search CLI client
├── studio/                            # Core application package
│   ├── __init__.py
│   ├── state.py                       # AppRole, RoleCapabilities (incl. can_delete_catalog), SessionState, upload caps (10 MB), UI helpers
│   ├── models.py                      # Enums, dataclasses, drawing/revision/slug/URL/external-link helpers, SI resistance parsing & formatting
│   ├── images.py                      # Magic-byte image MIME sniffing, allowlist validation, safe data-URI/URL resolution & header dimension probing
│   ├── validation.py                  # Revision filtering, Union-Find electrical net collapsing, pin-signal lookup & bundle validation
│   ├── repository.py                  # SQLite WAL schema, sqlite_transaction(), bounded DDL cache & HarnessRepository CRUD
│   ├── harness.py                     # Backwards-compatible public facade re-exporting models, images, validation, and repository symbols
│   ├── catalog.py                     # SQLite WAL catalog helpers, bounded DDL cache, Connectors/Wires (include_blobs=False & single-row loaders) & M:N Signal Groups CRUD
│   ├── diagram.py                     # 4-phase topological SVG renderer (auto-folding, height/width-scaled images, CASE/SHLD, loops, resistors)
│   ├── reports.py                     # markdown2 notes (link & img sanitization), DMM-aligned ATR (PENDING default, OL/leading-dot JS, AWG 10–30, 50 MΩ @ 50 V), Manufacturing Overview + BOM, BOM CSV
│   ├── report_service.py              # Thread-safe 64-entry LRU report cache, in-memory ZIP bundler, allowlisted & sandboxed photo serving, /healthz, search & report routes
│   ├── search.py                      # Single-query bulk SQL + Union-Find per-connector continuity search (directed pairs & loops)
│   └── views/
│       ├── __init__.py
│       ├── tabs.py                    # Role-aware top tab strip builder (5 tabs for editor/admin; Tab 1 for viewer)
│       ├── harnesses_tab.py           # Tab 1: HarnessesTab (row selection decoupled from Tab 2, Connectors-first/Legacy No/newest-rev filters), Viewer search, gallery & delete modals
│       ├── builder_draft.py           # Pure draft-state, pin/physical-core, signal-filtering, and drawing-numbering helpers
│       ├── builder_pin_table.py       # Tab 2: PinTableView (Quick-Add 1-to-N, 1:1 loops, resistors, Auto-Map, Batch Wire)
│       ├── builder_tab.py             # Tab 2: BuilderTab (100% draft-staged editing, wire lengths, Markdown preview, unified revision target, revert, preview, save/revision)
│       ├── admin_tabs.py              # Tabs 3–5 coordinator returning AdminTabsController
│       ├── admin_catalog_tabs.py      # Tabs 3–4: AdminCatalogTabs (Connectors & Wires editors, CASE/SHLD toggles, delete confirmation, validated image uploaders)
│       └── admin_signals_tab.py       # Tab 5: AdminSignalsTab (Unified Signal Groups & M:N Signals catalog with delete confirmation modals; editor: add-only, admin: full CRUD)
├── docs/
│   ├── architecture.md                # This document
│   ├── usage.md                       # Launch commands, RBAC matrix, wire lengths, CASE/SHLD, loops/resistors, galleries, CLI search & testing
│   └── acceptance-test-procedure.md   # Shop-floor DMM continuity, resistance window & 50 MΩ @ 50 V collapsed-net isolation procedure
└── tests/
    ├── __init__.py
    ├── nicegui_stubs.py               # Shared headless NiceGUI stubs (slot-stack deletion, event tracking & ChoiceElement semantics)
    └── test_*.py                      # Full headless unit & regression test suite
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
                  └── studio/harness.py (facade) ◄──┴────────────────┘
                      ├── studio/models.py
                      ├── studio/images.py
                      ├── studio/validation.py
                      └── studio/repository.py
                        │
Persistence:          SQLite (./harness_studio.db)
```

---

## 3. Clean-Slate SQLite Schema, Revisions & Shared Union-Find Graph

All persistent state lives in SQLite (`./harness_studio.db` by default, configurable via `HARNESS_DB_PATH`; rendered HTML reports and ZIP archives are served on demand from memory with no stray output files on disk) with `PRAGMA journal_mode = WAL`, `PRAGMA synchronous = NORMAL`, `PRAGMA foreign_keys = ON`, and `PRAGMA busy_timeout = 5000` applied on every connection via the shared `sqlite_transaction()` / `configure_sqlite_connection()` helpers in `studio/repository.py` (re-exported by `studio/harness.py`). Schema DDL initialization is cached in a bounded per-file map (`(resolved_path, dev, ino) -> schema_cookie`) via `sqlite_schema_cache_key()` so HTTP requests and catalog reads do not re-run `CREATE TABLE IF NOT EXISTS` statements. UI tables and dropdowns call `load_catalog_maps(..., include_blobs=False)` (fetching BLOBs only on demand via `load_connector()` / `load_wire()` or SVG rendering). `studio/catalog.py` creates empty tables only—all starter connectors (with paired unshielded and `CASE`/`SHLD` DE-9 variants), wires (with paired unshielded and `-SHLD` multi-core variants), signal groups, and templates (`TPL-PROD-0001`..`TPL-PROD-0003`) live exclusively in `bootstrap.py`.

Because Tab 2 is 100% draft-staged, `HarnessRepository` (`studio/repository.py`) stays lean and focused on snapshot-consistent whole-drawing reads (`load_bundle`, `list_harnesses`, `connector_ids_by_harness`), atomic strict-insert saves (`create_bundle` using `BEGIN IMMEDIATE` with in-lock drawing/revision allocation, plus `upsert_harness`, `upsert_endpoint`, `upsert_cable`, `replace_connections` which all bump `updated_at`), numbering (`next_drawing_number`, `next_template_drawing_number`, `next_revision_for_base`), validated gallery updates (`list_harness_images`, `append_harness_images`, `replace_harness_images`), and admin deletion (`delete_harness`). Pin-to-signal labels are derived directly from `harness_connections` via `pin_signal_lookup()`. All drawings and templates share a unified uppercase alphabetic revision sequence (`A → B → … → Z → AA`, normalized by `normalize_alpha_revision()` and `next_revision_label()`).

```text
connectors (..., has_case) ◄── harness_endpoints ──► harnesses
   (1:N)                                                 ├──► harness_cables (length_m) ──► wires (..., has_shield)
                                                         ├──► harness_connections (wires, stubs, 1:1 loops & resistors)
                                                         └──► harness_images (ordered multi-photo BLOB gallery + captions)

signal_groups (name, max_current_a, description) ◄── signal_group_members (M:N) ──► signal_definitions (signal_name, typical_current_a, notes)
```

* **Unified `harness_connections` (wires, stubs, 1:1 loops & resistors):** Both connector loops (`from_endpoint == to_endpoint`, `cable_key = ""`) and inline/terminating resistors (`resistor_ohm`, `resistor_tol_pct`, required `resistor_power_w`, required `resistor_pn`) live directly on `harness_connections` rows.
* **Independent per-wire cut lengths & ±10% tolerance:** Each `harness_cables` row stores its own `length_m` independently of `Harness.length_m`, and `default_length_tolerance_m()` sets the default ±10% length tolerance.
* **Shared Union-Find (`collapse_pin_graph()` & `build_electrical_nets()` in `studio/validation.py`):**
  * **ATR Continuity & Resistance (`studio/reports.py`):** Emits DMM-formatted `Min R` / `Max R` bounds (`format_dmm_resistance()`, covering AWG 10–30 and mm² gauges, e.g., `0.07 Ω`, `118.8 Ω`, `47.12 kΩ`) with default `PENDING` verdicts (`FAIL` on validation errors), two-sided JavaScript `parseDmmResistance()` evaluation (`minR <= val <= maxR`, accepting leading-dot decimals like `.08`, distinguishing lowercase `m` milliohms from uppercase `M` megaohms, treating `OL` / `OPEN` / `INF` as `Infinity` → `FAIL`, and resetting stale verdicts on malformed input), and right-aligned numeric input fields.
  * **Collapsed-Net Isolation (`studio/reports.py`):** Unions all active DC-coupled connections (cables, loops, and resistors) so bridged/terminated nets collapse together (annotated `[DC-coupled via resistor]`) and evaluates `Meas R_iso (MΩ)` against the default **`50 MΩ @ 50 V`** threshold (`ALL_OTHER_NETS+SHIELD` whenever any cable uses a `has_shield=True` wire).
  * **Markdown Notes (`studio/reports.py`):** `render_markdown_html()` renders Manufacturing & Assembly Notes into XSS-safe HTML via `markdown2` (`safe_mode="escape"` plus link-scheme, protocol-relative `//`, and `<img>` sanitization) in both Manufacturing Overviews and ATRs.
  * **Node Filter API (`studio/search.py`):** Continuity-only single bulk SQL query over `harness_connections` excluding resistive rows (`resistor_ohm IS NULL OR resistor_ohm <= 0`), running `collapse_pin_graph()` to build per-connector views `(directed_pairs, same_connector_loops)`.

---

## 4. Pure-Python Multi-Column Topological SVG Diagram (`studio/diagram.py`)

`render_harness_diagram_svg()` renders self-contained SVG wiring drawings in four pure phases (`_build_diagram_inputs()` → `_assign_folded_bands()` → `_compute_band_geometry()` → `_render_svg_layers()`) backed by typed `@dataclass` state (`_DiagramInputs`, `_FoldedPlan`, `_BandGeometry`):

1. **Longest-path bipartite layering with DFS cycle guard:** Assigns connectors to even columns (`0, 2, 4, …`) and cables to odd columns (`1, 3, 5, …`), supporting both cable-routed segments and direct connector-to-connector (`cable_key = ""`) connections.
2. **Barycenter vertical ordering:** Sorts nodes top-to-bottom within each column by average connected predecessor Y-coordinate to minimize wire crossings.
3. **Automatic multi-row folding for wide chains:** Harnesses spanning more than 5 logical columns automatically fold into stacked horizontal bands (`~1,160 px` max width) with dashed `↳ Xn (cont.)` continuation anchors, dedicated per-band routing channels and a right-hand vertical bus gutter, and responsive `viewBox` sizing for crisp A4 printing.
4. **Uniform image scaling, pluggable renderers & rich vector rendering:** `studio/diagram.py` exposes a pluggable renderer registry (`register_diagram_renderer()`, `unregister_diagram_renderer()`, `list_diagram_renderers()`, `resolve_diagram_renderer()`) persisted per drawing on `Harness.diagram_renderer` (`"builtin"` default topological SVG and `"none"` disabled, which cleanly omits the diagram section and `_diagram.svg` from reports/ZIPs). `probe_image_dimensions()` (pure-Python PNG/JPEG/GIF/WEBP/SVG header parser in `studio/images.py` operating strictly on in-memory bytes/data URIs) sizes connector thumbnails uniformly by height (`60 px`, `data-scale-mode="height"`) and wire thumbnails uniformly by width (`140 px`, `data-scale-mode="width"`). When `Harness.hide_unconnected_pins` is enabled, `_build_diagram_inputs()` filters each connector's rendered pin rows to actively connected pins (wires, stubs, and loops) and adds a compact `N/M pins` indicator to connector headers whenever pins are omitted. Diagrams render IEC 60757 single- and dual-color wire bands, `CASE` pins, `SHLD` cores & dashed shield bars, NC/stub markers, outer-gutter connector loop arcs, and amber IEC resistor symbols.

---

## 5. RBAC, Production Hygiene & On-Demand Reports

* **`RoleCapabilities` (`studio/state.py`):** Enforces `viewer` (Tab 1 read-only, strictly scoped to `released` non-template drawings across UI, search API, and `/reports/*`), `editor` (all 5 tabs, add-only: create drawings/revisions, atomically append pictures, add connectors/wires/signal groups/signals; no updates or deletions), and `admin` (all 5 tabs with full add/update/delete, separating `can_delete_drawings` from `can_delete_catalog`) via conditional UI construction and backend `allow_update` / delete guards. Every `main_page()` call allocates an isolated `SessionState` and returns a `StudioController`.
* **100% Draft-Staged Builder & Decoupled Tab 1 Selection:** Clicking a row in Tab 1 selects that row for Tab 1 actions only and never overwrites Tab 2's active draft; a drawing is only loaded into Tab 2 (`bundle_to_draft()`) when clicking **Open in Builder** (or starting a new/template draft). Every interactive edit modifies only the in-memory draft—saved SQLite drawings are never overwritten in place and are only persisted via **Save as New Drawing** or **Save as New Revision** (or discarded via **Revert**).
* **NiceGUI UI safety patterns:** Destructive deletes across Harnesses (Tab 1), Connectors/Wires (Tabs 3–4), and Signal Groups/Signals (Tab 5) all require modal confirmation inside persistent top-level `ui.dialog()` containers (cleared and rebuilt per open) to prevent slot-deletion warnings, and dynamic `ui.select` updates go through `set_select_options()` with re-entrancy guards to avoid `ChoiceElement` recursion cascades.
* **Production hygiene & image security:** `app.py` holds launch settings in `AppConfig` (parsed via a single `argparse` definition supporting `--help`), launches headless by default (`show=False`, `reload=False`, opt-in `--reload` for local dev), supports configurable `HARNESS_EXTERNAL_LINK_BASE_URL`, enforces a `10 MB` per-image upload cap (`MAX_IMAGE_UPLOAD_BYTES` / `check_upload_size()`), validates uploaded image magic bytes and allowlisted MIME types (`studio/images.py`), and emits stdlib `harness_studio` audit logs for startup, drawing/revision saves, deletions, image updates, and catalog CRUD.
* **FastAPI routes (`studio/report_service.py`):** Registers `GET /healthz` (SQLite readiness check), `POST /api/harnesses/search`, and on-demand `GET /reports/{filename}` (`Cache-Control: no-store`, `X-Content-Type-Options: nosniff`, and strict MIME allowlisting plus unconditional `Content-Security-Policy: sandbox` on `/reports/photo_<id>.img`) once per NiceGUI app instance, backed by a thread-safe 64-entry LRU cache (`_REPORT_HTML_CACHE`), serving HTML reports (`continuity_*.html`, `mfg_overview_*.html`) and in-memory ZIP artifact bundles (`artifacts_<id>_<dwg>_<rev>.zip`).
