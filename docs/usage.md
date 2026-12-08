# Usage Guide, Roles, Loops, Resistors & Search

Harness Studio manages reusable connector/wire/signal catalogs, authors 1:1 connector loops and inline/terminating resistors, attaches multi-image photo galleries, renders pure-Python topological SVG wiring drawings, BOMs, Manufacturing Overviews, Continuity & Resistance Acceptance Test Reports (ATRs), and downloadable `.zip` artifact bundles, and provides a single-connector-perspective continuity search API and CLI client.

---

## 1. Bootstrapping Sample Data

Before starting the web UI for the first time, optionally create and seed `./harness_studio.db` with the built-in component catalog (DE-9, Molex KK 254, Micro-Fit 3.0, 4 mm Banana, crimp ferrules, tinned leads, hookup/multi-core wires (with paired unshielded and `CASE`/`SHLD` variants for DE-9 connectors and multi-core cables), starter signal groups) and starter templates (`TPL-PROD-0001`, `TPL-PROD-0002`, `TPL-PROD-0003`):

```bash
# Creates ./harness_studio.db in SQLite WAL mode (refuses to touch an existing DB file)
python bootstrap.py

# Explicitly delete and recreate ./harness_studio.db from scratch
python bootstrap.py --reset
```

Pass `--db /path/to/harness_studio.db` (or set `HARNESS_DB_PATH`) to target a custom SQLite database path. HTML reports and ZIP artifact bundles are rendered on demand in memory with a bounded LRU cache.

---

## 2. Running the Web Application (`app.py`)

`app.py` supports three launch roles via `--role` along with `--port`, `--host`, and opt-in `--reload`. By default it runs headless and production-safe (`show=False`, `reload=False`) and logs lifecycle and mutation audit events to the `harness_studio` logger:

```bash
# Viewer: Tab 1 (Harnesses) only, read-only, Pin-Pair/Loop Search panel, no top bar
python app.py --role viewer --port 8081

# Editor: All 5 tabs, add-only (create drawings/revisions, append pictures, add connectors/wires/groups/signals; no update/delete)
python app.py --role editor --port 8082

# Admin (default): All 5 tabs with full Add / Update / Delete across drawings, images, catalogs, and signals
python app.py --role admin --port 8083

# Local development with NiceGUI auto-reload enabled
python app.py --role admin --port 8080 --reload
```

You can also bind a specific network interface with `--host 0.0.0.0`, set the launch role through `HARNESS_STUDIO_ROLE=viewer|editor|admin`, and customize relative external links via `HARNESS_EXTERNAL_LINK_BASE_URL`. Verify server and SQLite WAL readiness via:

```bash
curl http://127.0.0.1:8081/healthz
# -> {"status": "ok", "journal_mode": "wal"}
```

### Role Permissions Matrix

| Capability | Viewer (`--role viewer`) | Editor (`--role editor`) | Admin (`--role admin`, default) |
| :--- | :---: | :---: | :---: |
| **Visible Tabs** | Tab 1 (`Harnesses`) only, no top bar | All 5 tabs (`Harnesses` – `Signals`) | All 5 tabs (`Harnesses` – `Signals`) |
| **Table Filters (`Connectors`, `Drawing / Rev`, `Legacy No`, `Title`, `Type`, `Stage`, `Newest revisions only`)** | Yes | Yes | Yes |
| **UI Pin-Pair / Loop Search Panel (Tab 1)** | Yes | No *(use REST API / CLI)* | No *(use REST API / CLI)* |
| **Health Probe (`GET /healthz`), Search API (`POST /api/harnesses/search`) & CLI** | Yes | Yes | Yes |
| **Open ATR, Manufacturing Overview & Download Artifact Bundles (`.zip`)** | Yes | Yes | Yes |
| **View Attached Drawing Pictures (Gallery)** | Yes | Yes | Yes |
| **Create / Revise Drawings, Loops & Resistors** | No | Yes | Yes |
| **Drawing Pictures (Attach / Modify / Remove)** | View only | Add new photos only (existing locked) | Add, caption, reorder, remove |
| **Connectors, Wires & Signals (Tabs 3–5)** | No | Add new items only (no update/delete) | Full Add / Update / Delete |
| **Delete Drawings & Templates** | No (hidden & blocked) | No (hidden & blocked) | Yes (confirmation modal) |

### Signal Groups & Multi-Group Signals Catalog (Tab 5)

Tab 5 (`5. Signals`) unifies signal groups and signal labels in one place with two cards:

* **Signal Groups:** View all groups (`Group Name`, `Max Current (A)`, `Signals`, `Description`) in a sortable table. Click any row to rename, adjust its current limit, or delete it (admins see a confirmation modal warning that any signals belonging only to that group will also be removed), or click **Clear / New** to add one.
* **Signals:** Add or edit canonical signals (`Signal Name`, multi-select `Groups`, `Rated Current (A)`, `Notes`) right above a sortable, searchable table filterable by free-text search and **Filter Group**. A signal can belong to **multiple groups** at once (validated against every assigned group's max current). Editors can add new groups and signals; only admins can update or delete existing ones (with modal confirmation before permanent deletion).

### Safe Draft-Staged Builder Workflow, Wire Lengths, Markdown Notes & Revisions (Tab 2)

Clicking a row in Tab 1 selects that drawing for Tab 1 actions only (Pictures, Change Status, Delete) without changing or discarding Tab 2's active Builder draft; click **Open in Builder** to load the selected drawing into Tab 2 (`Harness Builder`). All editing in Tab 2 happens strictly in an in-memory **draft copy**—existing drawings in SQLite are never mutated in place. Opening a saved drawing loads a clean draft copy; click **Preview** / **Preview ATR** to inspect your changes, **Export ZIP** to download an unsaved draft bundle, **Revert** to discard unsaved edits, **Save as New Drawing** to create a new drawing number, or **Save as New Revision** to commit your draft edits into the next revision while keeping the original drawing untouched.

In Tab 2, cut length (`Length (m)`) is adjustable independently per wire (`W1`, `W2`, …) and independently of **Overall Length (m)**; **Length Tol (±m)** defaults to **10%** of overall length. Enable **Hide unconnected pins** in Tab 2 to omit unconnected (NC) connector pins from the SVG wiring diagram (connectors with hidden pins show a compact `N/M pins` note in their header; stored per drawing for previews, overviews, ATRs, and ZIP exports). Use the **Renderer** dropdown in Tab 2 to choose and save the diagram renderer per drawing (**Built-in SVG (Default)** or **Disabled (None)**—when disabled, the wiring diagram section and `_diagram.svg` ZIP file are omitted). Manufacturing & Assembly Notes support **Markdown** (headings, lists, tables, code blocks, links, task lists) rendered live via the **Markdown Preview** toggle and directly inside Manufacturing Overview and ATR HTML reports. Each harness also includes an optional **Legacy Part / Drawing No** field (displayed and searchable in Tab 1 between `Title` and `Drawing / Rev`, carried across revisions, and shown on SVG diagrams, Manufacturing Overviews, and ATRs) and an optional **Link** field (relative paths resolve against `HARNESS_EXTERNAL_LINK_BASE_URL` / `DEFAULT_EXTERNAL_LINK_BASE_URL` in `studio/harness.py`, full `http(s)://` URLs are used verbatim, and Tab 1 displays it in the **Link** column in place of the per-row artifact ZIP link). All Standard, Custom, and Template drawings use hyphen-separated numbers (`STD-PROD-1000`, `CC-DEV-1001`, `TPL-PROD-0001`) and share a single uppercase alphabetic revision convention: new drawings start at revision `A` (`TYPE-STAGE-NNNN-RA`), and each subsequent revision increments cleanly (`-RB`, `-RC`, …, `-RZ`, `-RAA`). Sequence numbers always allocate the **lowest unused** number—templates in `0001–0999` and regular (`Standard`/`Custom`) drawings in a single global sequence starting at `1000`—so gaps and higher-numbered drawings never cause lower numbers to be skipped when creating new drawings or changing Type/Stage.

Each connector in Tab 2 carries a **Role** (`source`, `branch`, or `endpoint`) that sets its BOM category label (`Connector (source|branch|endpoint)`), provides the default origin connector for **Auto-Map 1:1**, **Add Net**, **Add Loop**, and **Batch Wire**, and acts as a topological tie-breaker (left-to-right: `source` → `branch` → `endpoint`) in the SVG layout engine.

### Connector Loops & Wire Resistors (Tab 2 — Pin-Mapping & Netlist)

* **Connector `CASE` & Wire `SHLD` Toggles (Tabs 3 & 4):** Connectors and Wires each have a toggleable **CASE / SHLD** checkbox. Enabling it on a connector adds a `CASE` shell terminal to its pin choices, validation, SVG diagram, and BOM (`+ CASE`); enabling it on a wire adds a `SHLD` shield core (replacing the old hardcoded `s` core), renders a `SHLD` shield bar on the diagram, adds `+ SHLD` to the BOM, and enables `ALL_OTHER_NETS+SHIELD` in ATR isolation checks.
* **1-to-N Quick-Add:** Entering comma-separated or range target pins (e.g. `2,4` or `2..4`) in the Quick-Add `To Pin` box inserts one connection row per target pin (advancing cable cores automatically when a cable is selected).
* **1:1 Connector Loops (`Add Loop`):** Click **Add Loop** in the **Pin-Mapping & Netlist** toolbar (or select the same connector for `From` and `To` with `Cable = Direct / Loop` in Quick-Add) to add an intra-connector jumper (e.g., `X1:4 ↔ X1:6`). Loop rows are highlighted in amber, rendered as outer-gutter arcs on the SVG diagram, checked as `LOOP CONTINUITY` in the ATR (`0.05 Ω` default ceiling), and collapsed via Union-Find in isolation checks.
* **Inline & Terminating Resistors (`+ R`):** Click **+ R** (or the resistor chip) on any wire row or 1:1 loop row to open the resistor dialog:
  * **Resistance (`Ω`):** Supports engineering notation such as `120`, `.5`, `220R`, `4.7k`, `4k7`, `10k`, or `1M` (and ATR inputs also recognize `OL` / `OPEN` / `INF` as overload `FAIL`).
  * **Tolerance (`%`):** Defaults to `1.0%` and sets the two-sided ATR pass window (`Min R` .. `Max R`).
  * **Power Rating (`W`, required)** and **Part Number (required):** Validated before saving and rolled up automatically into the Manufacturing Overview **Bill of Materials (BOM)** as `R1`, `R2`, … with derived max current ratings ($\sqrt{P/R}$).
  * **Isolation & Search behavior:** Resistive links are grouped as `[DC-coupled via resistor]` in collapsed-net isolation tables (so high-voltage megger tests are never applied across intentional resistors) and excluded from continuity-only pin-pair/loop searches.

### Downloading Artifact Bundles (`.zip` & Standalone `.svg`)

Every saved harness can be exported as a single self-contained ZIP archive (`artifacts_<id>_<dwg>_<rev>.zip`, built on demand in memory with zero stray files in `./`) containing:

* `<dwg>_<rev>_diagram.svg` — standalone, infinite-zoom topological SVG wiring diagram.
* `<dwg>_<rev>_manufacturing_overview.html` — self-contained offline Manufacturing Overview.
* `<dwg>_<rev>_atr.html` — self-contained interactive/printable Continuity & Resistance ATR form.
* `<dwg>_<rev>_bom.csv` — spreadsheet-ready Bill of Materials (connectors, cables/wires, and rolled-up resistors).
* `<dwg>_<rev>_photo.<ext>` (or `_photo_01.<ext>`, `_photo_02.<ext>`, … when multiple images are attached) — all attached reference photos.

Trigger downloads from the **Download Artifacts (.zip)** / **Download SVG** buttons at the bottom of the Manufacturing Overview and ATR HTML reports, from `search_client.py`'s output table, or via **Export ZIP** in Tab 2 (`Harness Builder`) to export an unsaved draft.

### Drawing Pictures Workflow (Multi-Image Gallery)

* **Attaching & Managing Pictures (`editor` and `admin`):** Click **Attach Image** in Tab 1 (`Harnesses`) or Tab 2 (`Harness Builder`) to open the **Manage Pictures** / **Add Pictures** modal. Upload one or multiple validated image files (`PNG`, `JPG`, `GIF`, `WEBP`, or `SVG`, up to 10 MB each), add optional captions per photo, and click **Save Images**. In **Admin** mode, you can also reorder photos with the up/down arrows (image `#1` is the primary photo), remove individual photos, or click **Remove All**; in **Editor** mode, existing saved photos are locked and newly uploaded photos are appended atomically. All images and captions are stored in SQLite (`harness_images`) and automatically carried forward when saving a new revision.
* **Viewing Pictures (`viewer`, `editor`, and `admin`):** Hover the inline **View** / **View (N)** button in the `Picture` table column for a tooltip preview of the first attached image, or click it to browse the full gallery. All attached pictures and captions are embedded directly inside the **Manufacturing Overview** HTML report (2-column grid for multiple photos) and exported inside the `.zip` artifact bundle.

---

## 3. Continuity Pin-Pair & Loop Search CLI (`search_client.py`)

`search_client.py` queries `POST /api/harnesses/search` over HTTP and writes a standalone HTML table listing matched harnesses with their **first attached picture** thumbnail plus direct links to their **Manufacturing Overview**, **ATR Report**, and **Artifacts (`Download .zip`)** bundle (all rendered on demand by the server). By default, `search_client.py` searches **released non-template drawings only** (pass `--all` / `--include-unreleased` on editor/admin servers to include drafts, review/rejected drawings, and templates; viewer servers always enforce released non-templates only).

Search is **continuity-only** and evaluated from a **single connector's perspective**: resistive wires and terminating resistors are ignored so a resistor never matches a dead-short wire or plain jumper loop. Plain connections and loops are collapsed via Union-Find into per-connector views (`local_pin : remote_pin` directed pairs plus loops on that same connector). A harness matches if **at least one** connector satisfies the entire query from its own perspective (for example, on `TPL-PROD-0003`, `1:6` matches via `X2` and `6:1` matches via `X1`, while `1:6 6:1` does not match because no single connector sees both):

* **Subset matching (default):** Matches any harness where at least one connector sees *at least* the requested directed pairs and local loops.
* **Exact matching (`--exact`):** Matches any harness where at least one connector's own continuity pairs and loops equal the requested sets with *no extra nets on that connector* (e.g., `1:6 --exact` matches `TPL-PROD-0003` via `X2`).

### CLI Options

| Flag | Default | Description |
| :--- | :--- | :--- |
| `pairs` (positional) | *(optional if `--loop` set)* | Inter-connector continuity pin pairs (`1:1`, `2-4`, 1-to-N `1:2,4`, `1:2..4`, straight `1..9`) or inline loops (`L:4:6`) |
| `-l`, `--loop` | `[]` | Repeatable intra-connector continuity loop jumper (`4:6`) |
| `-u`, `--url` | `http://127.0.0.1:8080` | Server URL or `host:port` (`http://` is added automatically if omitted) |
| `--exact` | `False` | Require an exact match with no extra continuity nets or loops on the matched connector |
| `--all`, `--include-unreleased` | `False` | Include draft/review/rejected drawings and templates (default: released non-template drawings only) |
| `-o`, `--output` | `matched_mfg_overviews.html` | Output HTML filename |

### Examples

```bash
# Subset match on released non-template drawings (default)
python search_client.py 1:1 -o subset_1_1.html

# Include templates & unreleased drafts (e.g. to match starter template TPL-PROD-0002 on an editor/admin server)
python search_client.py 1..9 --exact --all -o exact_de9_full.html

# Query a viewer instance running on port 8081
python search_client.py 1:1 2:4 -u 127.0.0.1:8081 -o custom_matches.html

# 1-to-N fan-out search (pin 1 connected to both pin 2 and pin 4)
python search_client.py 1:2,4 -u 127.0.0.1:8081 -o fanout.html

# Search for harnesses or loopback plugs with specific continuity connector loops
python search_client.py --loop 4:6 --loop 7:8 --exact -u 127.0.0.1:8081 -o loopbacks.html
```

### Direct REST API Equivalent

Each match object includes `matched_connectors` (the connector designator(s) satisfying the query), `pin_pairs`, `loops`, `image_count`, `primary_image_url`, `html_url`, `mfg_url`, and `artifacts_url`:

```python
import requests

resp = requests.post(
    "http://127.0.0.1:8081/api/harnesses/search",
    json={"pairs": [["1", "1"], ["1", "2"], ["2", "4"]], "loops": [["4", "6"]], "exact": False, "released_only": True},
    timeout=10,
)
resp.raise_for_status()
print(resp.json())
```

---

## 4. Running the Test Suite

All unit tests live in `tests/` and run headlessly with zero external UI or diagram binaries:

```bash
# Standard library unittest
python -m unittest discover -s tests -t . -v

# Or pytest
pytest -v
```
