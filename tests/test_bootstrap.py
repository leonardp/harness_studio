"""Tests for bootstrap seeding, clean-slate SQLite schema, catalog images, and CASE/SHLD toggles."""

from __future__ import annotations

from contextlib import redirect_stderr, redirect_stdout
import io
from pathlib import Path
import sqlite3
import struct
import tempfile
import unittest
import xml.etree.ElementTree as ET

from bootstrap import bootstrap_all, bootstrap_component_library, main as bootstrap_main
from nicegui_stubs import open_studio
from studio.catalog import (
    DEFAULT_DB_PATH,
    add_signal_to_group,
    catalog_connection,
    ensure_catalog_tables,
    load_catalog_maps,
    load_signal_groups,
    update_signal_definition,
    upsert_connector,
    upsert_signal_group,
    upsert_wire,
)
from studio.diagram import CONNECTOR_IMG_HEIGHT, WIRE_IMG_WIDTH, render_harness_diagram_svg
from studio.harness import (
    CASE_PIN_LABEL,
    SHIELD_CORE_LABEL,
    ConnectorSpec,
    EndpointRole,
    Harness,
    HarnessBundle,
    HarnessCable,
    HarnessConnection,
    HarnessEndpoint,
    HarnessImage,
    HarnessRepository,
    ValidationCode,
    WireSpec,
    probe_image_dimensions,
    validate_harness_bundle,
)
from studio.reports import build_bom_rows, build_collapsed_isolation_rows, render_manufacturing_overview_html
from studio.views.builder_draft import cores_for_cable, pins_for_endpoint, template_bundle_to_draft


class TestBootstrapAndSchema(unittest.TestCase):
    def test_bootstrap_component_library_creates_de9_ferrules_and_tinned_leads(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            db_file = Path(tmp) / "boot.db"
            summary = bootstrap_component_library(db_file)
            for pn in ("CONN-DE9-M", "CONN-DE9-F", "CONN-DE9-M-SHLD", "CONN-DE9-F-SHLD", "TERM-FERRULE-0.50", "TERM-TINNED-1P"):
                self.assertIn(pn, summary["connectors"])
            self.assertNotIn("CONN-TRS-35MM", summary["connectors"])

            conns_map, wires_map = load_catalog_maps(db_file)
            conn_by_pn = {c.part_number: c for c in conns_map.values()}
            wire_by_pn = {w.part_number: w for w in wires_map.values()}
            self.assertTrue({"D-Sub", "Crimp Ferrule", "Tinned Lead"}.issubset({c.conn_type for c in conns_map.values()}))
            self.assertGreaterEqual(len(wires_map), 8)

            # Verify paired unshielded vs CASE/SHLD variants for D-Sub DE-9 connectors and starter cables
            self.assertFalse(conn_by_pn["CONN-DE9-M"].has_case or conn_by_pn["CONN-DE9-F"].has_case)
            self.assertTrue(conn_by_pn["CONN-DE9-M-SHLD"].has_case and conn_by_pn["CONN-DE9-F-SHLD"].has_case)
            for base_pn in ("WIRE-3C-0.25", "WIRE-4C-0.25", "WIRE-9C-0.25"):
                self.assertIn(base_pn, wire_by_pn)
                self.assertIn(f"{base_pn}-SHLD", wire_by_pn)
                self.assertFalse(wire_by_pn[base_pn].has_shield)
                self.assertTrue(wire_by_pn[f"{base_pn}-SHLD"].has_shield)

    def test_catalog_part_number_and_alt_part_numbers_edit(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            db_file = Path(tmp) / "alt_pn.db"
            ensure_catalog_tables(db_file)
            with sqlite3.connect(str(db_file)) as conn:
                cid = upsert_connector(conn, "CONN-TEST-1", "Test Connector", "D-Sub", "male", ["1", "2"], alt_part_numbers="ALT-1, ALT-2; ALT-1")
                cid = upsert_connector(conn, "CONN-TEST-1-REV", "Test Connector Updated", "D-Sub", "male", ["1", "2"], alt_part_numbers=["ALT-3"], connector_id=cid)
                wid = upsert_wire(conn, "WIRE-TEST-1", "Test Wire", "0.50 mm2", "Multi-core", ["BN", "BU"], alt_part_numbers=["W-ALT-1", "W-ALT-2"])
                conn.commit()

            conns_map, wires_map = load_catalog_maps(db_file)
            self.assertEqual((conns_map[cid].part_number, conns_map[cid].alt_part_numbers), ("CONN-TEST-1-REV", ["ALT-3"]))
            self.assertEqual((wires_map[wid].part_number, wires_map[wid].alt_part_numbers), ("WIRE-TEST-1", ["W-ALT-1", "W-ALT-2"]))

    def test_populate_starter_templates_under_1000_and_auto_increment_from_1000(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            db_file = Path(tmp) / "templates.db"
            repo = HarnessRepository(db_file)
            # Existing DB must be refused without --reset
            repo.upsert_harness(Harness(dwg_no="TPL-PROD-0004", title="Stale Template", rev="A"))
            with self.assertRaises(FileExistsError):
                bootstrap_all(db_file)
            self.assertEqual([h.dwg_no for h in repo.list_harnesses()], ["TPL-PROD-0004"])

            # With reset=True, existing DB is wiped and cleanly recreated with TPL-PROD-0001..TPL-PROD-0003
            ids = bootstrap_all(db_file, reset=True)["templates"]
            assert isinstance(ids, dict)
            self.assertEqual(sorted(ids.keys()), ["TPL-PROD-0001", "TPL-PROD-0002", "TPL-PROD-0003"])
            self.assertEqual([h.dwg_no for h in repo.list_harnesses()][::-1], ["TPL-PROD-0001", "TPL-PROD-0002", "TPL-PROD-0003"])

            conns_map, wires_map = load_catalog_maps(db_file)
            self.assertEqual(repo.next_drawing_number(width=4, cat_l1="Standard", cat_l2="Production"), "STD-PROD-1000")

            for dwg, hid in ids.items():
                bundle = repo.load_bundle(hid)
                assert bundle is not None
                self.assertIn("Template", bundle.harness.title)
                self.assertEqual(validate_harness_bundle(bundle, conns_map, wires_map), [], f"Validation failed for {dwg}")

            # Verify TPL-PROD-0001 daisy-chain (X1..X6 Molex KK 254 female, W1..W5 0.2 m)
            b1 = repo.load_bundle(ids["TPL-PROD-0001"])
            assert b1 is not None
            self.assertEqual(([ep.designator for ep in b1.endpoints], b1.cables[0].length_m, len(b1.cables)), (["X1", "X2", "X3", "X4", "X5", "X6"], 0.2, 5))
            svg1 = render_harness_diagram_svg(b1, conns_map, wires_map)
            self.assertIn('data-designator="X1" data-col="0"', svg1)
            self.assertIn('data-designator="X6" data-col="10"', svg1)

            # Verify TPL-PROD-0002 is a 0.5 m D-Sub 9-pin male-to-female extension cable
            b2 = repo.load_bundle(ids["TPL-PROD-0002"])
            assert b2 is not None
            self.assertEqual((conns_map[b2.endpoints[0].connector_id].conn_type, conns_map[b2.endpoints[0].connector_id].subtype), ("D-Sub", "male"))
            self.assertEqual((conns_map[b2.endpoints[1].connector_id].conn_type, conns_map[b2.endpoints[1].connector_id].subtype), ("D-Sub", "female"))
            self.assertEqual((b2.cables[0].length_m, wires_map[b2.cables[0].wire_id].core_count), (0.5, 9))
            svg2 = render_harness_diagram_svg(b2, conns_map, wires_map)
            for tok in ('data-designator="X1" data-col="0"', 'data-cable="W1" data-col="1"', 'data-designator="X2" data-col="2"'):
                self.assertIn(tok, svg2)

            # Verify TPL-PROD-0003 has single DE-9 (X1) on left (1=CAN_H, 2=CAN_L, 6=12V, 7=GND) via single 4-core bundle W1
            b3 = repo.load_bundle(ids["TPL-PROD-0003"])
            assert b3 is not None
            self.assertEqual((len(b3.cables), b3.cables[0].cable_key, len(b3.connections)), (1, "W1", 4))
            ep_by_d = {ep.designator: ep for ep in b3.endpoints}
            self.assertEqual(
                (conns_map[ep_by_d["X1"].connector_id].conn_type, conns_map[ep_by_d["X2"].connector_id].conn_type, conns_map[ep_by_d["X3"].connector_id].conn_type, conns_map[ep_by_d["X4"].connector_id].subtype),
                ("D-Sub", "Banana 4mm", "Banana 4mm", "female"),
            )
            svg3 = render_harness_diagram_svg(b3, conns_map, wires_map)
            for tok in ("CAN_H", "CAN_L", "12V", "GND", 'data-designator="X1" data-col="0"', 'data-designator="X4" data-col="2"'):
                self.assertIn(tok, svg3)

    def test_bootstrap_unified_signal_groups_and_clean_schema(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            db_file = Path(tmp) / "unified_sigs.db"
            bootstrap_component_library(db_file)

            conns_boot, wires_boot = load_catalog_maps(db_file)
            boot_pns = {c.part_number for c in conns_boot.values()}
            self.assertTrue({"CONN-BANANA-4MM-RD", "CONN-BANANA-4MM-BK"}.issubset(boot_pns))
            self.assertFalse({"BANANA-4MM-RD", "BANANA-4MM-BK"} & boot_pns)
            self.assertIn("WIRE-1C-0.50-RD", {w.part_number for w in wires_boot.values()})

            groups_boot = load_signal_groups(db_file)
            self.assertEqual([g["name"] for g in groups_boot], ["Power Rails", "Power Returns", "Signal A", "Signal B", "Sensors & I/O", "Generic"])
            by_name = {g["name"]: [s["signal_name"] for s in g.get("signals", [])] for g in groups_boot}
            self.assertEqual(
                by_name,
                {
                    "Power Rails": ["+24V", "+12V", "+3.3V", "V+"],
                    "Power Returns": ["GND"],
                    "Signal A": ["PWM", "RS485_A", "CAN_H"],
                    "Signal B": ["FB", "RS485_B", "CAN_L"],
                    "Sensors & I/O": ["ENC_A", "ENC_B", "ENC_Z", "I_SENSE", "V_SENSE", "LIM_SW"],
                    "Generic": ["CASE"],
                },
            )

            # Create a custom group, move CAN_H into it, and rename the group cleanly
            can_gid = upsert_signal_group(db_file, name="CAN Active Bus", max_current_a=5.0, description="CAN lines")
            can_h = next(s for g in groups_boot if g["name"] == "Signal A" for s in g["signals"] if s["signal_name"] == "CAN_H")
            update_signal_definition(db_file, signal_id=int(can_h["id"]), signal_name="CAN_H", typical_current_a=0.5, notes="Moved to CAN bus", group_id=can_gid)
            upsert_signal_group(db_file, name="CAN Bus", max_current_a=5.0, description="Renamed", group_id=can_gid)
            can_grp = next(g for g in load_signal_groups(db_file) if g["id"] == can_gid)
            self.assertEqual((can_grp["name"], [s["signal_name"] for s in can_grp["signals"]]), ("CAN Bus", ["CAN_H"]))

            # Clean-slate signal schema uses signal_group_members without legacy kind/group_id/builder_group_id
            with catalog_connection(db_file) as conn:
                sg_cols = {r[1] for r in conn.execute("PRAGMA table_info(signal_groups)").fetchall()}
                sd_cols = {r[1] for r in conn.execute("PRAGMA table_info(signal_definitions)").fetchall()}
                sm_cols = {r[1] for r in conn.execute("PRAGMA table_info(signal_group_members)").fetchall()}
            self.assertNotIn("kind", sg_cols)
            self.assertFalse({"group_id", "builder_group_id"} & sd_cols)
            self.assertEqual(sm_cols, {"signal_id", "group_id"})

    def test_template_harness_type_numbering_and_create_from_template_workflow(self) -> None:
        with open_studio(bootstrap=True) as (ctrl, db_file, summary):
            tpl_ids = summary["templates"]
            assert isinstance(tpl_ids, dict)
            repo = HarnessRepository(db_file)
            conns_map, wires_map = load_catalog_maps(db_file)

            b_tpl1, b_tpl2 = repo.load_bundle(tpl_ids["TPL-PROD-0001"]), repo.load_bundle(tpl_ids["TPL-PROD-0002"])
            assert b_tpl1 is not None and b_tpl2 is not None
            self.assertEqual((b_tpl1.harness.cat_l1, b_tpl1.harness.dwg_no), ("Template", "TPL-PROD-0001"))
            self.assertEqual((b_tpl2.harness.cat_l1, b_tpl2.harness.dwg_no), ("Template", "TPL-PROD-0002"))
            self.assertEqual((repo.next_template_drawing_number(), repo.next_drawing_number()), ("TPL-PROD-0004", "STD-PROD-1000"))

            # Verify template bundle converts cleanly into a valid DraftHarness via template_bundle_to_draft
            tpl_draft = template_bundle_to_draft(b_tpl2, dwg_no=repo.next_drawing_number(), rev="A", cat_l1="Standard", cat_l2="Production")
            tpl_draft.bundle.harness.title = "Bench RS-232 Extension"
            tpl_draft.bundle.harness.length_m = 1.25
            tpl_draft.bundle.cables[0].length_m = 0.85
            cb = tpl_draft.bundle
            self.assertEqual((cb.harness.dwg_no, cb.harness.cat_l1, cb.harness.title, len(cb.endpoints), len(cb.connections)), ("STD-PROD-1000", "Standard", "Bench RS-232 Extension", 2, 9))
            self.assertAlmostEqual(cb.harness.length_m, 1.25)
            self.assertAlmostEqual(cb.cables[0].length_m, 0.85)
            self.assertEqual(validate_harness_bundle(cb, conns_map, wires_map), [])

            # Verify UI New Harness workflow stages drafts without creating DB rows until explicitly saved
            assert ctrl.builder_tab is not None and ctrl.builder_tab.view is not None
            count_before = len(repo.list_harnesses())
            self.assertTrue(ctrl.builder_tab.create_new_harness(cat_l1="Standard", cat_l2="Development", length_m=0.35))
            self.assertEqual(len(repo.list_harnesses()), count_before)
            self.assertTrue(ctrl.builder_tab.create_new_harness(template_id=tpl_ids["TPL-PROD-0001"]))
            self.assertEqual(len(repo.list_harnesses()), count_before)

            saved_hid = ctrl.builder_tab.save_builder_as_new_drawing()
            self.assertIsNotNone(saved_hid)
            self.assertEqual(len(repo.list_harnesses()), count_before + 1)
            newest = repo.list_harnesses()[0]
            self.assertEqual((newest.dwg_no, newest.cat_l1), ("STD-PROD-1000", "Standard"))
            self.assertTrue(bool(newest.title) and bool(newest.rev))
            nb = repo.load_bundle(int(newest.id))
            assert nb is not None
            self.assertEqual([ep.designator for ep in nb.endpoints], ["X1", "X2", "X3", "X4", "X5", "X6"])

            # Draft mutations (add connector, add wire, auto-map, loop, resistor) stay in draft until saved
            ctrl.builder_tab.create_new_harness(cat_l1="Standard", cat_l2="Production", length_m=0.75)
            self.assertEqual(len(repo.list_harnesses()), count_before + 1)
            ctrl.builder_tab.add_extra_endpoint()
            ctrl.builder_tab.add_extra_endpoint()
            ctrl.builder_tab.add_cable()
            ctrl.builder_tab.auto_map_1to1()
            self.assertTrue(ctrl.builder_tab.add_loop_row(endpoint="X1", pin_a="3", pin_b="4", signal_name="JUMPER"))
            self.assertFalse(ctrl.builder_tab.set_row_resistor(1, resistor_ohm="120", resistor_power_w=None, resistor_pn=""))
            self.assertTrue(ctrl.builder_tab.set_row_resistor(1, resistor_ohm="4.7k", resistor_tol_pct=1.0, resistor_power_w=0.25, resistor_pn="RC0603FR-074K7L"))
            self.assertEqual(len(repo.list_harnesses()), count_before + 1)
            draft_saved_hid = ctrl.builder_tab.save_builder_as_new_drawing()
            saved_draft_b = repo.load_bundle(int(draft_saved_hid))
            assert saved_draft_b is not None
            saved_loops = [c for c in saved_draft_b.connections if c.is_loop]
            self.assertEqual(len(saved_loops), 1)
            self.assertEqual((saved_loops[0].from_endpoint, saved_loops[0].from_pin, saved_loops[0].to_pin, saved_loops[0].cable_key), ("X1", "3", "4", ""))
            self.assertEqual((saved_draft_b.connections[0].resistor_ohm, saved_draft_b.connections[0].resistor_power_w, saved_draft_b.connections[0].resistor_pn), (4700.0, 0.25, "RC0603FR-074K7L"))
            self.assertEqual((len(repo.list_harnesses()), len(saved_draft_b.endpoints), len(saved_draft_b.cables)), (count_before + 2, 2, 1))
            self.assertGreater(len(saved_draft_b.connections), 0)

            # Confirmation dialogs open for both Save as New Drawing and Save as New Revision
            save_dlg, confirm_dlg = ctrl.builder_tab.view.save_dlg, ctrl.builder_tab.view.confirm_dlg
            save_before, confirm_before = save_dlg.open_count, confirm_dlg.open_count
            ctrl.builder_tab.prompt_save_new_drawing_modal()
            ctrl.builder_tab.prompt_new_revision_modal()
            self.assertEqual((save_dlg.open_count, confirm_dlg.open_count), (save_before + 1, confirm_before + 1))

    def test_connector_and_wire_image_path_and_blob_embed_in_svg_diagram(self) -> None:
        sample_png = (
            b"\x89PNG\r\n\x1a\n"
            b"\x00\x00\x00\rIHDR\x00\x00\x00\x01\x00\x00\x00\x01\x08\x02\x00\x00\x00\x90wS\xde"
            b"\x00\x00\x00\x0cIDATx\x9cc\xf8\xcf\xc0\x00\x00\x03\x01\x01\x00\x18\xdd\x8d\xb0"
            b"\x00\x00\x00\x00IEND\xaeB`\x82"
        )

        def _two_ep_bundle(dwg_no: str, title: str, cid: int, wid: int) -> HarnessBundle:
            return HarnessBundle(
                harness=Harness(dwg_no=dwg_no, title=title, rev="A"),
                endpoints=[
                    HarnessEndpoint(harness_id=1, designator="X1", connector_id=cid, role=EndpointRole.SOURCE, sort_order=1),
                    HarnessEndpoint(harness_id=1, designator="X2", connector_id=cid, role=EndpointRole.ENDPOINT, sort_order=2),
                ],
                cables=[HarnessCable(harness_id=1, cable_key="W1", wire_id=wid, length_m=0.5, sort_order=1)],
                connections=[HarnessConnection(harness_id=1, seq=1, from_endpoint="X1", from_pin="1", cable_key="W1", cable_core="1", to_endpoint="X2", to_pin="1")],
            )

        with tempfile.TemporaryDirectory() as tmp:
            db_file = Path(tmp) / "img_catalog.db"
            bootstrap_component_library(db_file)
            with sqlite3.connect(str(db_file)) as conn:
                cid_path = upsert_connector(conn, "IMG-CONN-1", "Image Connector", "D-Sub", "male", ["1", "2"], image_path="assets/de9.png")
                wid_path = upsert_wire(conn, "IMG-WIRE-1", "Image Cable", "0.25 mm2", "Multi-core", ["RD", "BK"], image_path="assets/cable.png")
                cid_blob = upsert_connector(conn, "BLOB-CONN-1", "Blob Connector", "D-Sub", "male", ["1", "2"], image_blob=sample_png, image_mime="image/png")
                wid_blob = upsert_wire(conn, "BLOB-WIRE-1", "Blob Cable", "0.25 mm2", "Multi-core", ["RD", "BK"], image_blob=sample_png, image_mime="image/png")
                conn.commit()

            conns_map, wires_map = load_catalog_maps(db_file)
            self.assertEqual((conns_map[cid_path].image_path, wires_map[wid_path].image_path), ("assets/de9.png", "assets/cable.png"))
            self.assertEqual((conns_map[cid_blob].image_blob, wires_map[wid_blob].image_blob), (sample_png, sample_png))

            svg_path = render_harness_diagram_svg(_two_ep_bundle("DWG-1001", "Img Path Test", cid_path, wid_path), conns_map, wires_map)
            self.assertIn('href="assets/de9.png"', svg_path)
            self.assertIn('href="assets/cable.png"', svg_path)

            svg_blob = render_harness_diagram_svg(_two_ep_bundle("DWG-2002", "Blob Img Test", cid_blob, wid_blob), conns_map, wires_map)
            for tok in ("data:image/png;base64,", 'preserveAspectRatio="xMidYMid meet"', 'class="autoscaled-img"'):
                self.assertIn(tok, svg_blob)

    def test_clean_slate_schema_is_empty_without_bootstrap_and_preserves_edits(self) -> None:
        self.assertEqual(DEFAULT_DB_PATH, Path("./harness_studio.db"))
        with tempfile.TemporaryDirectory() as tmp:
            db_file = Path(tmp) / "clean_slate.db"
            ensure_catalog_tables(db_file)
            HarnessRepository(db_file)

            with sqlite3.connect(str(db_file)) as conn:
                cols = {
                    t: {r[1] for r in conn.execute(f"PRAGMA table_info({t})").fetchall()}
                    for t in ("connectors", "wires", "harnesses", "harness_images", "harness_cables", "harness_connections")
                }
                tables = {r[0] for r in conn.execute("SELECT name FROM sqlite_master WHERE type='table'").fetchall()}

            for img_col in ("image_path", "image_blob", "image_mime"):
                self.assertIn(img_col, cols["connectors"])
                self.assertIn(img_col, cols["wires"])
                self.assertIn(img_col, cols["harness_images"])
                self.assertNotIn(img_col, cols["harnesses"])
            self.assertFalse({"shield_mode", "wirecount", "cable_type"} & cols["harness_cables"])
            self.assertNotIn("is_active", cols["harness_connections"])
            self.assertTrue({"status", "external_link", "diagram_renderer"}.issubset(cols["harnesses"]))
            self.assertIn("has_case", cols["connectors"])
            self.assertIn("has_shield", cols["wires"])
            self.assertFalse({"harness_endpoint_loops", "harness_pin_labels"} & tables)

            # ensure_catalog_tables() does not implicitly seed starter data
            self.assertEqual(load_signal_groups(db_file), [])
            gid = upsert_signal_group(db_file, name="Custom Group", max_current_a=10.0)
            add_signal_to_group(db_file, group_id=gid, signal_name="CUSTOM_AUX_1", typical_current_a=0.5)

            ensure_catalog_tables(db_file)
            groups_after = load_signal_groups(db_file)
            self.assertEqual((len(groups_after), [s["signal_name"] for s in groups_after[0]["signals"]]), (1, ["CUSTOM_AUX_1"]))

    def test_bootstrap_cli_refuses_existing_db_without_reset_and_recreates_with_reset(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            db_file = Path(tmp) / "guarded.db"
            sentinel = b"not-even-a-sqlite-db-must-not-be-touched"
            db_file.write_bytes(sentinel)

            err_buf = io.StringIO()
            with redirect_stderr(err_buf):
                rc = bootstrap_main(["--db", str(db_file)])
            self.assertEqual((rc, db_file.read_bytes()), (1, sentinel))
            self.assertIn("Refusing to modify existing database", err_buf.getvalue())

            out_buf = io.StringIO()
            with redirect_stdout(out_buf):
                rc_reset = bootstrap_main(["--db", str(db_file), "--reset"])
            self.assertEqual((rc_reset, len(HarnessRepository(db_file).list_harnesses())), (0, 3))
            self.assertIn("Bootstrapped", out_buf.getvalue())

    def test_uniform_image_scaling_connectors_by_height_wires_by_width(self) -> None:
        def _fake_png(w: int, h: int) -> bytes:
            return b"\x89PNG\r\n\x1a\n" + b"\x00\x00\x00\rIHDR" + struct.pack(">II", w, h) + b"\x08\x02\x00\x00\x00"

        self.assertEqual(probe_image_dimensions(_fake_png(200, 100)), (200.0, 100.0))
        self.assertEqual(probe_image_dimensions(b"GIF89a" + struct.pack("<HH", 80, 120)), (80.0, 120.0))
        self.assertEqual(probe_image_dimensions(b'<svg viewBox="0 0 300 100"></svg>'), (300.0, 100.0))

        c_tall = ConnectorSpec(id=1, part_number="C-TALL", name="Tall Conn", conn_type="Header", subtype="male", pin_count=2, pins=["1", "2"], image_blob=_fake_png(100, 200), image_mime="image/png")
        c_wide = ConnectorSpec(id=2, part_number="C-WIDE", name="Wide Conn", conn_type="D-Sub", subtype="female", pin_count=2, pins=["1", "2"], image_blob=_fake_png(200, 100), image_mime="image/png")
        w_strip = WireSpec(id=1, part_number="W-STRIP", name="Strip Wire", gauge="0.25 mm2", wire_type="Multi-core", colors=["RD", "BK"], image_blob=_fake_png(400, 100), image_mime="image/png")
        w_med = WireSpec(id=2, part_number="W-MED", name="Med Wire", gauge="0.50 mm2", wire_type="Multi-core", colors=["BU", "BN"], image_blob=_fake_png(200, 100), image_mime="image/png")

        bundle = HarnessBundle(
            harness=Harness(id=1, dwg_no="STD-PROD-1080", title="Uniform Image Scale", rev="A", length_m=0.5),
            endpoints=[
                HarnessEndpoint(id=1, harness_id=1, designator="X1", connector_id=1, role=EndpointRole.SOURCE, sort_order=1),
                HarnessEndpoint(id=2, harness_id=1, designator="X2", connector_id=2, role=EndpointRole.ENDPOINT, sort_order=2),
            ],
            cables=[
                HarnessCable(id=1, harness_id=1, cable_key="W1", wire_id=1, length_m=0.5, sort_order=1),
                HarnessCable(id=2, harness_id=1, cable_key="W2", wire_id=2, length_m=0.5, sort_order=2),
            ],
            connections=[
                HarnessConnection(harness_id=1, seq=1, signal_name="SIG1", from_endpoint="X1", from_pin="1", cable_key="W1", cable_core="1", to_endpoint="X2", to_pin="1"),
                HarnessConnection(harness_id=1, seq=2, signal_name="SIG2", from_endpoint="X1", from_pin="2", cable_key="W2", cable_core="1", to_endpoint="X2", to_pin="2"),
            ],
            images=[HarnessImage(harness_id=1, image_blob=_fake_png(800, 400), image_mime="image/png", image_path="photo1.png")],
        )

        svg = render_harness_diagram_svg(bundle, {1: c_tall, 2: c_wide}, {1: w_strip, 2: w_med})
        root = ET.fromstring(svg)
        ns = {"svg": "http://www.w3.org/2000/svg"}
        dims_by_mode: dict[str, list[tuple[int, int]]] = {"height": [], "width": []}
        for g in root.findall(".//svg:g[@class='autoscaled-img']", ns):
            img_el = g.find("svg:image", ns)
            assert img_el is not None
            mode = g.attrib.get("data-scale-mode", "")
            if mode in dims_by_mode:
                dims_by_mode[mode].append((int(img_el.attrib["width"]), int(img_el.attrib["height"])))

        # Connectors restrained by height == CONNECTOR_IMG_HEIGHT (60); wires by width == WIRE_IMG_WIDTH (140)
        self.assertEqual(dims_by_mode["height"], [(30, CONNECTOR_IMG_HEIGHT), (120, CONNECTOR_IMG_HEIGHT)])
        self.assertEqual(dims_by_mode["width"], [(WIRE_IMG_WIDTH, 35), (WIRE_IMG_WIDTH, 70)])

        mfg_html = render_manufacturing_overview_html(bundle, {1: c_tall, 2: c_wide}, {1: w_strip, 2: w_med}, diagram_svg=svg)
        for tok in ('class="photo-grid-single"', 'class="photo-card"', "height: 280px;"):
            self.assertIn(tok, mfg_html)

    def test_connector_and_wire_case_shld_toggle_replaces_hardcoded_s(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            db_file = Path(tmp) / "case_shld.db"
            ensure_catalog_tables(db_file)
            with catalog_connection(db_file) as conn:
                c_plain = upsert_connector(conn, "C-PLAIN", "Plain 2P", "Header", "male", ["1", "2"], has_case=False)
                c_case = upsert_connector(conn, "C-CASE", "Shielded 2P", "D-Sub", "male", ["1", "2"], has_case=True)
                w_plain = upsert_wire(conn, "W-PLAIN", "Plain 2C", "0.25 mm2", "Multi-core", ["RD", "BK"], has_shield=False)
                w_shld = upsert_wire(conn, "W-SHLD", "Shielded 2C", "0.25 mm2", "Shielded", ["RD", "BK"], has_shield=True)

            conns_map, wires_map = load_catalog_maps(db_file)
            self.assertEqual((conns_map[c_plain].has_case, conns_map[c_case].has_case), (False, True))
            self.assertEqual((wires_map[w_plain].has_shield, wires_map[w_shld].has_shield), (False, True))

            # Plain bundle: NO hardcoded 's', NO 'SHLD', NO 'CASE'
            b_plain = HarnessBundle(
                harness=Harness(id=1, dwg_no="STD-PROD-1100", title="Plain", rev="A"),
                endpoints=[
                    HarnessEndpoint(id=1, harness_id=1, designator="X1", connector_id=c_plain, role=EndpointRole.SOURCE, sort_order=1),
                    HarnessEndpoint(id=2, harness_id=1, designator="X2", connector_id=c_plain, role=EndpointRole.ENDPOINT, sort_order=2),
                ],
                cables=[HarnessCable(id=1, harness_id=1, cable_key="W1", wire_id=w_plain, length_m=0.5, sort_order=1)],
                connections=[HarnessConnection(harness_id=1, seq=1, signal_name="SIG1", from_endpoint="X1", from_pin="1", cable_key="W1", cable_core="1", to_endpoint="X2", to_pin="1")],
            )
            self.assertEqual(pins_for_endpoint(b_plain, "X1", conns_map), ["1", "2"])
            plain_cores = cores_for_cable(b_plain, "W1", wires_map)
            self.assertEqual(plain_cores, ["1", "2"])
            self.assertFalse({"s", SHIELD_CORE_LABEL, "RD", "BK"} & set(plain_cores))
            from studio.views.builder_draft import core_options_for_cable
            self.assertEqual(core_options_for_cable(b_plain, "W1", wires_map), {"1": "1 (RD)", "2": "2 (BK)"})

            # Using CASE on a connector without has_case fails validation
            b_bad_case = HarnessBundle(
                harness=b_plain.harness,
                endpoints=b_plain.endpoints,
                cables=b_plain.cables,
                connections=[HarnessConnection(harness_id=1, seq=1, signal_name="CASE", from_endpoint="X1", from_pin=CASE_PIN_LABEL, cable_key="W1", cable_core="1", to_endpoint="X2", to_pin="1")],
            )
            self.assertTrue(any(i.code == ValidationCode.PIN_OUT_OF_RANGE for i in validate_harness_bundle(b_bad_case, conns_map, wires_map)))

            # Shielded bundle: exposes CASE on connectors & SHLD on wire, validates cleanly, renders in SVG/BOM/ATR
            b_shld = HarnessBundle(
                harness=Harness(id=2, dwg_no="STD-PROD-1101", title="Shielded", rev="A"),
                endpoints=[
                    HarnessEndpoint(id=1, harness_id=2, designator="X1", connector_id=c_case, role=EndpointRole.SOURCE, sort_order=1),
                    HarnessEndpoint(id=2, harness_id=2, designator="X2", connector_id=c_case, role=EndpointRole.ENDPOINT, sort_order=2),
                ],
                cables=[HarnessCable(id=1, harness_id=2, cable_key="W1", wire_id=w_shld, length_m=0.5, sort_order=1)],
                connections=[
                    HarnessConnection(harness_id=2, seq=1, signal_name="SIG1", from_endpoint="X1", from_pin="1", cable_key="W1", cable_core="1", to_endpoint="X2", to_pin="1"),
                    HarnessConnection(harness_id=2, seq=2, signal_name="CASE", from_endpoint="X1", from_pin=CASE_PIN_LABEL, cable_key="W1", cable_core=SHIELD_CORE_LABEL, to_endpoint="X2", to_pin=CASE_PIN_LABEL),
                ],
            )
            self.assertEqual(pins_for_endpoint(b_shld, "X1", conns_map), ["1", "2", CASE_PIN_LABEL])
            shld_cores = cores_for_cable(b_shld, "W1", wires_map)
            self.assertEqual(shld_cores, ["1", "2", SHIELD_CORE_LABEL])
            self.assertEqual(
                core_options_for_cable(b_shld, "W1", wires_map),
                {"1": "1 (RD)", "2": "2 (BK)", SHIELD_CORE_LABEL: SHIELD_CORE_LABEL},
            )
            self.assertNotIn("s", shld_cores)
            self.assertEqual(validate_harness_bundle(b_shld, conns_map, wires_map), [])

            svg_shld = render_harness_diagram_svg(b_shld, conns_map, wires_map)
            self.assertIn(">CASE<", svg_shld)
            self.assertIn(">SHLD<", svg_shld)
            bom_shld = {b["ref"]: b for b in build_bom_rows(b_shld, conns_map, wires_map)}
            self.assertIn("+ CASE", bom_shld["X1"]["spec"])
            self.assertIn("+ SHLD", bom_shld["W1"]["spec"])
            self.assertEqual(build_collapsed_isolation_rows(b_shld, conns_map, wires_map)[0]["isolation_check"], "ALL_OTHER_NETS+SHIELD")

            # Admin Catalog UI checkboxes in Tabs 3 & 4 create connectors/wires with has_case / has_shield
            with open_studio(db_file) as (ctrl, _, _):
                assert ctrl.admin_tabs is not None and ctrl.admin_tabs.catalog_view is not None
                cat_view = ctrl.admin_tabs.catalog_view

                ctrl.admin_tabs.start_new_connector()
                cat_view.comp_conn_pn.value = "C-UI-CASE"
                cat_view.comp_conn_name.value = "UI Shielded Conn"
                cat_view.comp_conn_has_case.value = True
                ctrl.admin_tabs.save_connector(as_new=True)

                ctrl.admin_tabs.start_new_wire()
                cat_view.comp_wire_pn.value = "W-UI-SHLD"
                cat_view.comp_wire_name.value = "UI Shielded Wire"
                cat_view.comp_wire_has_shield.value = True
                ctrl.admin_tabs.save_wire(as_new=True)

                c_map2, w_map2 = load_catalog_maps(db_file)
                self.assertTrue(next(c for c in c_map2.values() if c.part_number == "C-UI-CASE").has_case)
                self.assertTrue(next(w for w in w_map2.values() if w.part_number == "W-UI-SHLD").has_shield)


if __name__ == "__main__":
    unittest.main()
