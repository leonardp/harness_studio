"""Tests for bootstrap seeding, clean-slate SQLite schema, catalog images, and CASE/SHLD toggles."""

import sqlite3
import tempfile
from pathlib import Path
import unittest

from bootstrap import (
    bootstrap_all,
    bootstrap_component_library,
)
from studio.catalog import ensure_catalog_tables, load_catalog_maps, upsert_connector, upsert_wire
from studio.harness import HarnessRepository, validate_harness_bundle


class TestBootstrapAndSchema(unittest.TestCase):
    def test_bootstrap_component_library_creates_de9_ferrules_and_tinned_leads(self):
        with tempfile.TemporaryDirectory() as tmp:
            db_file = Path(tmp) / "boot.db"
            summary = bootstrap_component_library(db_file)
            self.assertIn("CONN-DE9-M", summary["connectors"])
            self.assertIn("CONN-DE9-F", summary["connectors"])
            self.assertIn("CONN-DE9-M-SHLD", summary["connectors"])
            self.assertIn("CONN-DE9-F-SHLD", summary["connectors"])
            self.assertIn("TERM-FERRULE-0.50", summary["connectors"])
            self.assertIn("TERM-TINNED-1P", summary["connectors"])
            self.assertNotIn("CONN-TRS-35MM", summary["connectors"])

            conns_map, wires_map = load_catalog_maps(db_file)
            conn_by_pn = {c.part_number: c for c in conns_map.values()}
            wire_by_pn = {w.part_number: w for w in wires_map.values()}
            conn_types = {c.conn_type for c in conns_map.values()}
            self.assertIn("D-Sub", conn_types)
            self.assertIn("Crimp Ferrule", conn_types)
            self.assertIn("Tinned Lead", conn_types)
            self.assertGreaterEqual(len(wires_map), 8)

            # Verify paired unshielded vs CASE/SHLD variants for D-Sub DE-9 connectors
            self.assertFalse(conn_by_pn["CONN-DE9-M"].has_case)
            self.assertFalse(conn_by_pn["CONN-DE9-F"].has_case)
            self.assertTrue(conn_by_pn["CONN-DE9-M-SHLD"].has_case)
            self.assertTrue(conn_by_pn["CONN-DE9-F-SHLD"].has_case)

            # Verify paired unshielded vs shielded variants for multi-core starter cables
            for base_pn in ("WIRE-3C-0.25", "WIRE-4C-0.25", "WIRE-9C-0.25"):
                self.assertIn(base_pn, wire_by_pn)
                self.assertIn(f"{base_pn}-SHLD", wire_by_pn)
                self.assertFalse(wire_by_pn[base_pn].has_shield)
                self.assertTrue(wire_by_pn[f"{base_pn}-SHLD"].has_shield)

    def test_catalog_part_number_and_alt_part_numbers_edit(self):
        with tempfile.TemporaryDirectory() as tmp:
            db_file = Path(tmp) / "alt_pn.db"
            with sqlite3.connect(str(db_file)) as conn:
                ensure_catalog_tables(db_file)
                cid = upsert_connector(
                    conn,
                    "CONN-TEST-1",
                    "Test Connector",
                    "D-Sub",
                    "male",
                    ["1", "2"],
                    alt_part_numbers="ALT-1, ALT-2; ALT-1",
                )
                cid = upsert_connector(
                    conn,
                    "CONN-TEST-1-REV",
                    "Test Connector Updated",
                    "D-Sub",
                    "male",
                    ["1", "2"],
                    alt_part_numbers=["ALT-3"],
                    connector_id=cid,
                )
                wid = upsert_wire(
                    conn,
                    "WIRE-TEST-1",
                    "Test Wire",
                    "0.50 mm2",
                    "Multi-core",
                    ["BN", "BU"],
                    alt_part_numbers=["W-ALT-1", "W-ALT-2"],
                )
                conn.commit()

            conns_map, wires_map = load_catalog_maps(db_file)
            self.assertEqual(conns_map[cid].part_number, "CONN-TEST-1-REV")
            self.assertEqual(conns_map[cid].alt_part_numbers, ["ALT-3"])
            self.assertEqual(wires_map[wid].part_number, "WIRE-TEST-1")
            self.assertEqual(wires_map[wid].alt_part_numbers, ["W-ALT-1", "W-ALT-2"])

    def test_populate_starter_templates_under_1000_and_auto_increment_from_1000(self):
        from studio.harness import Harness
        from studio.diagram import render_harness_diagram_svg

        with tempfile.TemporaryDirectory() as tmp:
            db_file = Path(tmp) / "templates.db"
            repo = HarnessRepository(db_file)
            # Existing DB must be refused without --reset
            repo.upsert_harness(Harness(dwg_no="TPL-PROD-0004", title="Stale Template", rev="A"))
            with self.assertRaises(FileExistsError):
                bootstrap_all(db_file)
            self.assertEqual([h.dwg_no for h in repo.list_harnesses()], ["TPL-PROD-0004"])

            # With reset=True, existing DB is wiped and cleanly recreated with TPL-PROD-0001..TPL-PROD-0003
            summary = bootstrap_all(db_file, reset=True)
            ids = summary["templates"]
            assert isinstance(ids, dict)
            self.assertEqual(len(ids), 3)
            self.assertEqual(sorted(ids.keys()), ["TPL-PROD-0001", "TPL-PROD-0002", "TPL-PROD-0003"])
            self.assertEqual([h.dwg_no for h in repo.list_harnesses()][::-1], ["TPL-PROD-0001", "TPL-PROD-0002", "TPL-PROD-0003"])

            for dwg in ids.keys():
                self.assertTrue(dwg.startswith("TPL-PROD-"))

            conns_map, wires_map = load_catalog_maps(db_file)
            self.assertEqual(repo.next_drawing_number(width=4, cat_l1="Standard", cat_l2="Production"), "STD-PROD-1000")

            for dwg, hid in ids.items():
                bundle = repo.load_bundle(hid)
                self.assertIsNotNone(bundle)
                assert bundle is not None
                self.assertIn("Template", bundle.harness.title)
                issues = validate_harness_bundle(bundle, conns_map, wires_map)
                self.assertEqual(issues, [], f"Validation failed for {dwg}: {issues}")

            # Verify TPL-PROD-0001 daisy-chain (X1..X6 Molex KK 254 female, W1..W5 0.2 m)
            b1 = repo.load_bundle(ids["TPL-PROD-0001"])
            assert b1 is not None
            self.assertEqual([ep.designator for ep in b1.endpoints], ["X1", "X2", "X3", "X4", "X5", "X6"])
            self.assertEqual(b1.cables[0].length_m, 0.2)
            self.assertEqual(len(b1.cables), 5)
            svg1 = render_harness_diagram_svg(b1, conns_map, wires_map)
            self.assertIn('data-designator="X1" data-col="0"', svg1)
            self.assertIn('data-designator="X6" data-col="10"', svg1)

            # Verify TPL-PROD-0002 is a 0.5 m D-Sub 9-pin male-to-female extension cable
            b2 = repo.load_bundle(ids["TPL-PROD-0002"])
            assert b2 is not None
            self.assertEqual(conns_map[b2.endpoints[0].connector_id].conn_type, "D-Sub")
            self.assertEqual(conns_map[b2.endpoints[0].connector_id].subtype, "male")
            self.assertEqual(conns_map[b2.endpoints[1].connector_id].conn_type, "D-Sub")
            self.assertEqual(conns_map[b2.endpoints[1].connector_id].subtype, "female")
            self.assertEqual(b2.cables[0].length_m, 0.5)
            self.assertEqual(wires_map[b2.cables[0].wire_id].core_count, 9)
            svg2 = render_harness_diagram_svg(b2, conns_map, wires_map)
            self.assertIn('data-designator="X1" data-col="0"', svg2)
            self.assertIn('data-cable="W1" data-col="1"', svg2)
            self.assertIn('data-designator="X2" data-col="2"', svg2)

            # Verify TPL-PROD-0003 has single DE-9 (X1) on left (1=CAN_H, 2=CAN_L, 6=12V, 7=GND) via single 4-core bundle W1
            b3 = repo.load_bundle(ids["TPL-PROD-0003"])
            assert b3 is not None
            self.assertEqual(len(b3.cables), 1)
            self.assertEqual(b3.cables[0].cable_key, "W1")
            self.assertEqual(len(b3.connections), 4)
            ep_by_d = {ep.designator: ep for ep in b3.endpoints}
            self.assertEqual(conns_map[ep_by_d["X1"].connector_id].conn_type, "D-Sub")
            self.assertEqual(conns_map[ep_by_d["X2"].connector_id].conn_type, "Banana 4mm")
            self.assertEqual(conns_map[ep_by_d["X3"].connector_id].conn_type, "Banana 4mm")
            self.assertEqual(conns_map[ep_by_d["X4"].connector_id].subtype, "female")
            svg3 = render_harness_diagram_svg(b3, conns_map, wires_map)
            self.assertIn("CAN_H", svg3)
            self.assertIn("CAN_L", svg3)
            self.assertIn("12V", svg3)
            self.assertIn("GND", svg3)
            self.assertIn('data-designator="X1" data-col="0"', svg3)
            self.assertIn('data-designator="X4" data-col="2"', svg3)

    def test_bootstrap_unified_signal_groups_and_clean_schema(self):
        from studio.catalog import (
            catalog_connection,
            load_signal_groups,
            update_signal_definition,
            upsert_signal_group,
        )

        with tempfile.TemporaryDirectory() as tmp:
            db_file = Path(tmp) / "unified_sigs.db"
            bootstrap_component_library(db_file)

            conns_boot, wires_boot = load_catalog_maps(db_file)
            boot_pns = {c.part_number for c in conns_boot.values()}
            boot_wpns = {w.part_number for w in wires_boot.values()}
            self.assertIn("CONN-BANANA-4MM-RD", boot_pns)
            self.assertIn("CONN-BANANA-4MM-BK", boot_pns)
            self.assertNotIn("BANANA-4MM-RD", boot_pns)
            self.assertNotIn("BANANA-4MM-BK", boot_pns)
            self.assertIn("WIRE-1C-0.50-RD", boot_wpns)

            groups_boot = load_signal_groups(db_file)
            self.assertEqual(
                [g["name"] for g in groups_boot],
                ["Power Rails", "Power Returns", "Signal A", "Signal B", "Sensors & I/O", "Generic"],
            )
            by_name = {g["name"]: [s["signal_name"] for s in g.get("signals", [])] for g in groups_boot}
            self.assertEqual(by_name["Power Rails"], ["+24V", "+12V", "+3.3V", "V+"])
            self.assertEqual(by_name["Power Returns"], ["GND"])
            self.assertEqual(by_name["Signal A"], ["PWM", "RS485_A", "CAN_H"])
            self.assertEqual(by_name["Signal B"], ["FB", "RS485_B", "CAN_L"])
            self.assertEqual(by_name["Sensors & I/O"], ["ENC_A", "ENC_B", "ENC_Z", "I_SENSE", "V_SENSE", "LIM_SW"])
            self.assertEqual(by_name["Generic"], ["CASE"])

            # Create a custom group, move CAN_H into it, and rename the group cleanly
            can_gid = upsert_signal_group(db_file, name="CAN Active Bus", max_current_a=5.0, description="CAN lines")
            sig_a_grp = next(g for g in groups_boot if g["name"] == "Signal A")
            can_h = next(s for s in sig_a_grp["signals"] if s["signal_name"] == "CAN_H")
            update_signal_definition(
                db_file,
                signal_id=int(can_h["id"]),
                signal_name="CAN_H",
                typical_current_a=0.5,
                notes="Moved to CAN bus",
                group_id=can_gid,
            )
            upsert_signal_group(db_file, name="CAN Bus", max_current_a=5.0, description="Renamed", group_id=can_gid)
            reloaded = load_signal_groups(db_file)
            can_grp = next(g for g in reloaded if g["id"] == can_gid)
            self.assertEqual(can_grp["name"], "CAN Bus")
            self.assertEqual([s["signal_name"] for s in can_grp["signals"]], ["CAN_H"])

            # Clean-slate signal schema uses signal_group_members without legacy kind/group_id/builder_group_id
            with catalog_connection(db_file) as conn:
                sg_cols = {r[1] for r in conn.execute("PRAGMA table_info(signal_groups)").fetchall()}
                sd_cols = {r[1] for r in conn.execute("PRAGMA table_info(signal_definitions)").fetchall()}
                sm_cols = {r[1] for r in conn.execute("PRAGMA table_info(signal_group_members)").fetchall()}
            self.assertNotIn("kind", sg_cols)
            self.assertNotIn("group_id", sd_cols)
            self.assertNotIn("builder_group_id", sd_cols)
            self.assertEqual(sm_cols, {"signal_id", "group_id"})

    def test_template_harness_type_numbering_and_create_from_template_workflow(self):
        import importlib
        import os
        import sys
        from nicegui_stubs import DummyElem as _DummyElem, install_nicegui_stubs as _install_nicegui_stubs

        with tempfile.TemporaryDirectory() as tmp:
            db_file = Path(tmp) / "tpl_workflow.db"
            summary = bootstrap_all(db_file)
            tpl_ids = summary["templates"]
            assert isinstance(tpl_ids, dict)

            repo = HarnessRepository(db_file)
            conns_map, wires_map = load_catalog_maps(db_file)

            # Bootstrapped templates have Type == "Template" and TPL-0001 / TPL-0002 drawing numbers
            b_tpl1 = repo.load_bundle(tpl_ids["TPL-PROD-0001"])
            assert b_tpl1 is not None
            self.assertEqual(b_tpl1.harness.cat_l1, "Template")
            self.assertEqual(b_tpl1.harness.dwg_no, "TPL-PROD-0001")

            b_tpl2 = repo.load_bundle(tpl_ids["TPL-PROD-0002"])
            assert b_tpl2 is not None
            self.assertEqual(b_tpl2.harness.cat_l1, "Template")
            self.assertEqual(b_tpl2.harness.dwg_no, "TPL-PROD-0002")

            # Next template number is TPL-0003 (< 1000), while standard/custom starts at DWG-1000
            self.assertEqual(repo.next_template_drawing_number(), "TPL-PROD-0004")
            self.assertEqual(repo.next_drawing_number(), "STD-PROD-1000")

            # Verify template bundle converts cleanly into a valid DraftHarness via template_bundle_to_draft
            from studio.views.builder_draft import template_bundle_to_draft

            tpl_draft = template_bundle_to_draft(
                b_tpl2,
                dwg_no=repo.next_drawing_number(),
                rev="A",
                cat_l1="Standard",
                cat_l2="Production",
            )
            tpl_draft.bundle.harness.title = "Bench RS-232 Extension"
            tpl_draft.bundle.harness.length_m = 1.25
            tpl_draft.bundle.cables[0].length_m = 0.85
            cloned_bundle = tpl_draft.bundle
            self.assertEqual(cloned_bundle.harness.dwg_no, "STD-PROD-1000")
            self.assertEqual(cloned_bundle.harness.cat_l1, "Standard")
            self.assertEqual(cloned_bundle.harness.title, "Bench RS-232 Extension")
            self.assertAlmostEqual(cloned_bundle.harness.length_m, 1.25)
            self.assertAlmostEqual(cloned_bundle.cables[0].length_m, 0.85)
            self.assertEqual(len(cloned_bundle.endpoints), 2)
            self.assertEqual(len(cloned_bundle.connections), 9)
            self.assertEqual(validate_harness_bundle(cloned_bundle, conns_map, wires_map), [])

            # Verify UI New Harness dialog opens without immediately creating a drawing until submitted
            prev_db = os.environ.get("HARNESS_DB_PATH")
            os.environ["HARNESS_DB_PATH"] = str(db_file)
            try:
                _install_nicegui_stubs()
                ui_mod = sys.modules["nicegui"].ui
                dialogs_opened = []

                class _DummyDialog(_DummyElem):
                    def open(self):
                        dialogs_opened.append(self)

                    def close(self):
                        pass

                ui_mod.dialog = lambda *_a, **_kw: _DummyDialog()
                import app as app_mod

                importlib.reload(app_mod)
                ctrl = app_mod.main_page()

                count_before = len(repo.list_harnesses())
                # 1 & 2: New Harness starts an empty draft in the builder without creating a table row
                ok_empty = ctrl.builder_tab.create_new_harness(cat_l1="Standard", cat_l2="Development", length_m=0.35)
                self.assertTrue(ok_empty)
                self.assertEqual(len(repo.list_harnesses()), count_before)

                # 5 & 6: Populating from template populates builder without creating a table row yet
                ok_tpl = ctrl.builder_tab.create_new_harness(template_id=tpl_ids["TPL-PROD-0001"])
                self.assertTrue(ok_tpl)
                self.assertEqual(len(repo.list_harnesses()), count_before)

                # 7 & 8: Saving current builder data creates a new drawing and infers title/rev when blank
                saved_hid = ctrl.builder_tab.save_builder_as_new_drawing()
                self.assertIsNotNone(saved_hid)
                self.assertEqual(len(repo.list_harnesses()), count_before + 1)
                newest = repo.list_harnesses()[0]
                self.assertEqual(newest.dwg_no, "STD-PROD-1000")
                self.assertEqual(newest.cat_l1, "Standard")
                self.assertTrue(bool(newest.title))
                self.assertTrue(bool(newest.rev))
                nb = repo.load_bundle(int(newest.id))
                assert nb is not None
                self.assertEqual([ep.designator for ep in nb.endpoints], ["X1", "X2", "X3", "X4", "X5", "X6"])

                # Verify draft mutations (add connector, add wire, auto-map) stay in draft until saved
                ctrl.builder_tab.create_new_harness(cat_l1="Standard", cat_l2="Production", length_m=0.75)
                self.assertEqual(len(repo.list_harnesses()), count_before + 1)
                ctrl.builder_tab.add_extra_endpoint()
                ctrl.builder_tab.add_extra_endpoint()
                ctrl.builder_tab.add_cable()
                ctrl.builder_tab.auto_map_1to1()
                self.assertTrue(ctrl.builder_tab.add_loop_row(endpoint="X1", pin_a="3", pin_b="4", signal_name="JUMPER"))
                # Reject missing power rating or part number, then set valid inline resistor on row #1
                self.assertFalse(ctrl.builder_tab.set_row_resistor(1, resistor_ohm="120", resistor_power_w=None, resistor_pn=""))
                self.assertTrue(
                    ctrl.builder_tab.set_row_resistor(
                        1, resistor_ohm="4.7k", resistor_tol_pct=1.0, resistor_power_w=0.25, resistor_pn="RC0603FR-074K7L"
                    )
                )
                self.assertEqual(len(repo.list_harnesses()), count_before + 1)
                draft_saved_hid = ctrl.builder_tab.save_builder_as_new_drawing()
                saved_draft_b = repo.load_bundle(int(draft_saved_hid))
                assert saved_draft_b is not None
                saved_loops = [c for c in saved_draft_b.connections if c.is_loop]
                self.assertEqual(len(saved_loops), 1)
                self.assertEqual((saved_loops[0].from_endpoint, saved_loops[0].from_pin, saved_loops[0].to_pin, saved_loops[0].cable_key), ("X1", "3", "4", ""))
                self.assertEqual(saved_draft_b.connections[0].resistor_ohm, 4700.0)
                self.assertEqual(saved_draft_b.connections[0].resistor_power_w, 0.25)
                self.assertEqual(saved_draft_b.connections[0].resistor_pn, "RC0603FR-074K7L")
                self.assertIsNotNone(draft_saved_hid)
                self.assertEqual(len(repo.list_harnesses()), count_before + 2)
                draft_bundle = repo.load_bundle(int(draft_saved_hid))
                assert draft_bundle is not None
                self.assertEqual(len(draft_bundle.endpoints), 2)
                self.assertEqual(len(draft_bundle.cables), 1)
                self.assertGreater(len(draft_bundle.connections), 0)

                # Verify confirmation modals open for both Save as New Drawing and Save as New Revision
                dlg_before = len(dialogs_opened)
                ctrl.builder_tab.prompt_save_new_drawing_modal()
                ctrl.builder_tab.prompt_new_revision_modal()
                self.assertEqual(len(dialogs_opened), dlg_before + 2)
            finally:
                if prev_db is None:
                    os.environ.pop("HARNESS_DB_PATH", None)
                else:
                    os.environ["HARNESS_DB_PATH"] = prev_db

    def test_connector_and_wire_image_path_and_blob_embed_in_svg_diagram(self):
        import sqlite3
        from studio.catalog import load_catalog_maps, upsert_connector, upsert_wire
        from studio.diagram import render_harness_diagram_svg
        from studio.harness import (
            EndpointRole,
            Harness,
            HarnessBundle,
            HarnessCable,
            HarnessConnection,
            HarnessEndpoint,
        )

        sample_png = (
            b"\x89PNG\r\n\x1a\n"
            b"\x00\x00\x00\rIHDR\x00\x00\x00\x01\x00\x00\x00\x01\x08\x02\x00\x00\x00\x90wS\xde"
            b"\x00\x00\x00\x0cIDATx\x9cc\xf8\xcf\xc0\x00\x00\x03\x01\x01\x00\x18\xdd\x8d\xb0"
            b"\x00\x00\x00\x00IEND\xaeB`\x82"
        )
        with tempfile.TemporaryDirectory() as tmp:
            db_file = Path(tmp) / "img_catalog.db"
            bootstrap_component_library(db_file)
            with sqlite3.connect(str(db_file)) as conn:
                cid_path = upsert_connector(
                    conn, "IMG-CONN-1", "Image Connector", "D-Sub", "male", ["1", "2"], image_path="assets/de9.png"
                )
                wid_path = upsert_wire(
                    conn, "IMG-WIRE-1", "Image Cable", "0.25 mm2", "Multi-core", ["RD", "BK"], image_path="assets/cable.png"
                )
                cid_blob = upsert_connector(
                    conn, "BLOB-CONN-1", "Blob Connector", "D-Sub", "male", ["1", "2"], image_blob=sample_png, image_mime="image/png"
                )
                wid_blob = upsert_wire(
                    conn, "BLOB-WIRE-1", "Blob Cable", "0.25 mm2", "Multi-core", ["RD", "BK"], image_blob=sample_png, image_mime="image/png"
                )
                conn.commit()

            conns_map, wires_map = load_catalog_maps(db_file)
            self.assertEqual(conns_map[cid_path].image_path, "assets/de9.png")
            self.assertEqual(wires_map[wid_path].image_path, "assets/cable.png")
            self.assertEqual(conns_map[cid_blob].image_blob, sample_png)
            self.assertEqual(wires_map[wid_blob].image_blob, sample_png)

            b_path = HarnessBundle(
                harness=Harness(dwg_no="DWG-1001", title="Img Path Test", rev="A"),
                endpoints=[
                    HarnessEndpoint(harness_id=1, designator="X1", connector_id=cid_path, role=EndpointRole.SOURCE, sort_order=1),
                    HarnessEndpoint(harness_id=1, designator="X2", connector_id=cid_path, role=EndpointRole.ENDPOINT, sort_order=2),
                ],
                cables=[HarnessCable(harness_id=1, cable_key="W1", wire_id=wid_path, length_m=0.5, sort_order=1)],
                connections=[
                    HarnessConnection(harness_id=1, seq=1, from_endpoint="X1", from_pin="1", cable_key="W1", cable_core="1", to_endpoint="X2", to_pin="1"),
                ],
            )
            svg_path = render_harness_diagram_svg(b_path, conns_map, wires_map)
            self.assertIn('href="assets/de9.png"', svg_path)
            self.assertIn('href="assets/cable.png"', svg_path)

            b_blob = HarnessBundle(
                harness=Harness(dwg_no="DWG-2002", title="Blob Img Test", rev="A"),
                endpoints=[
                    HarnessEndpoint(harness_id=1, designator="X1", connector_id=cid_blob, role=EndpointRole.SOURCE, sort_order=1),
                    HarnessEndpoint(harness_id=1, designator="X2", connector_id=cid_blob, role=EndpointRole.ENDPOINT, sort_order=2),
                ],
                cables=[HarnessCable(harness_id=1, cable_key="W1", wire_id=wid_blob, length_m=0.5, sort_order=1)],
                connections=[
                    HarnessConnection(harness_id=1, seq=1, from_endpoint="X1", from_pin="1", cable_key="W1", cable_core="1", to_endpoint="X2", to_pin="1"),
                ],
            )
            svg_blob = render_harness_diagram_svg(b_blob, conns_map, wires_map)
            self.assertIn("data:image/png;base64,", svg_blob)
            self.assertIn('preserveAspectRatio="xMidYMid meet"', svg_blob)
            self.assertIn('class="autoscaled-img"', svg_blob)

    def test_clean_slate_schema_is_empty_without_bootstrap_and_preserves_edits(self):
        import sqlite3
        from studio.catalog import (
            DEFAULT_DB_PATH,
            add_signal_to_group,
            ensure_catalog_tables,
            load_signal_groups,
            upsert_signal_group,
        )

        self.assertEqual(DEFAULT_DB_PATH, Path("./harness_studio.db"))

        with tempfile.TemporaryDirectory() as tmp:
            db_file = Path(tmp) / "clean_slate.db"
            ensure_catalog_tables(db_file)
            HarnessRepository(db_file)

            with sqlite3.connect(str(db_file)) as conn:
                conn_cols = {r[1] for r in conn.execute("PRAGMA table_info(connectors)").fetchall()}
                wire_cols = {r[1] for r in conn.execute("PRAGMA table_info(wires)").fetchall()}
                h_cols = {r[1] for r in conn.execute("PRAGMA table_info(harnesses)").fetchall()}
                hi_cols = {r[1] for r in conn.execute("PRAGMA table_info(harness_images)").fetchall()}
                hc_cols = {r[1] for r in conn.execute("PRAGMA table_info(harness_cables)").fetchall()}
                hconn_cols = {r[1] for r in conn.execute("PRAGMA table_info(harness_connections)").fetchall()}
                tables = {r[0] for r in conn.execute("SELECT name FROM sqlite_master WHERE type='table'").fetchall()}

            for img_col in ("image_path", "image_blob", "image_mime"):
                self.assertIn(img_col, conn_cols)
                self.assertIn(img_col, wire_cols)
                self.assertIn(img_col, hi_cols)
                self.assertNotIn(img_col, h_cols)
            for dead_cab_col in ("shield_mode", "wirecount", "cable_type"):
                self.assertNotIn(dead_cab_col, hc_cols)
            self.assertNotIn("is_active", hconn_cols)
            self.assertIn("status", h_cols)
            self.assertIn("external_link", h_cols)
            self.assertIn("has_case", conn_cols)
            self.assertIn("has_shield", wire_cols)
            self.assertNotIn("harness_endpoint_loops", tables)
            self.assertNotIn("harness_pin_labels", tables)

            # ensure_catalog_tables() does not implicitly seed starter data
            self.assertEqual(load_signal_groups(db_file), [])

            gid = upsert_signal_group(db_file, name="Custom Group", max_current_a=10.0)
            add_signal_to_group(db_file, group_id=gid, signal_name="CUSTOM_AUX_1", typical_current_a=0.5)

            ensure_catalog_tables(db_file)
            groups_after = load_signal_groups(db_file)
            self.assertEqual(len(groups_after), 1)
            self.assertEqual([s["signal_name"] for s in groups_after[0]["signals"]], ["CUSTOM_AUX_1"])

    def test_bootstrap_cli_refuses_existing_db_without_reset_and_recreates_with_reset(self):
        import io
        from contextlib import redirect_stderr, redirect_stdout
        from bootstrap import main as bootstrap_main

        with tempfile.TemporaryDirectory() as tmp:
            db_file = Path(tmp) / "guarded.db"
            sentinel = b"not-even-a-sqlite-db-must-not-be-touched"
            db_file.write_bytes(sentinel)

            err_buf = io.StringIO()
            with redirect_stderr(err_buf):
                rc = bootstrap_main(["--db", str(db_file)])
            self.assertEqual(rc, 1)
            self.assertIn("Refusing to modify existing database", err_buf.getvalue())
            # Existing file is byte-for-byte untouched
            self.assertEqual(db_file.read_bytes(), sentinel)

            out_buf = io.StringIO()
            with redirect_stdout(out_buf):
                rc_reset = bootstrap_main(["--db", str(db_file), "--reset"])
            self.assertEqual(rc_reset, 0)
            self.assertIn("Bootstrapped", out_buf.getvalue())
            repo = HarnessRepository(db_file)
            self.assertEqual(len(repo.list_harnesses()), 3)

    def test_uniform_image_scaling_connectors_by_height_wires_by_width(self):
        import struct
        import xml.etree.ElementTree as ET
        from studio.diagram import CONNECTOR_IMG_HEIGHT, WIRE_IMG_WIDTH, render_harness_diagram_svg
        from studio.harness import (
            ConnectorSpec,
            EndpointRole,
            Harness,
            HarnessBundle,
            HarnessCable,
            HarnessConnection,
            HarnessEndpoint,
            HarnessImage,
            WireSpec,
            probe_image_dimensions,
        )
        from studio.reports import render_manufacturing_overview_html

        def _fake_png(w: int, h: int) -> bytes:
            return b"\x89PNG\r\n\x1a\n" + b"\x00\x00\x00\rIHDR" + struct.pack(">II", w, h) + b"\x08\x02\x00\x00\x00"

        # Test dimension probing across PNG, GIF, and SVG
        self.assertEqual(probe_image_dimensions(_fake_png(200, 100)), (200.0, 100.0))
        self.assertEqual(probe_image_dimensions(b"GIF89a" + struct.pack("<HH", 80, 120)), (80.0, 120.0))
        self.assertEqual(probe_image_dimensions(b'<svg viewBox="0 0 300 100"></svg>'), (300.0, 100.0))

        # Two connectors with very different aspect ratios (1:2 portrait vs 2:1 landscape) -> BOTH restrained to CONNECTOR_IMG_HEIGHT
        c_tall = ConnectorSpec(id=1, part_number="C-TALL", name="Tall Conn", conn_type="Header", subtype="male", pin_count=2, pins=["1", "2"], image_blob=_fake_png(100, 200), image_mime="image/png")
        c_wide = ConnectorSpec(id=2, part_number="C-WIDE", name="Wide Conn", conn_type="D-Sub", subtype="female", pin_count=2, pins=["1", "2"], image_blob=_fake_png(200, 100), image_mime="image/png")

        # Two wires with different aspect ratios (4:1 strip vs 2:1 cable) -> BOTH restrained to WIRE_IMG_WIDTH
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
            images=[
                HarnessImage(harness_id=1, image_blob=_fake_png(800, 400), image_mime="image/png", image_path="photo1.png"),
            ],
        )

        svg = render_harness_diagram_svg(bundle, {1: c_tall, 2: c_wide}, {1: w_strip, 2: w_med})
        root = ET.fromstring(svg)
        ns = {"svg": "http://www.w3.org/2000/svg"}

        conn_imgs = []
        wire_imgs = []
        for g in root.findall(".//svg:g[@class='autoscaled-img']", ns):
            mode = g.attrib.get("data-scale-mode")
            img_el = g.find("svg:image", ns)
            self.assertIsNotNone(img_el)
            assert img_el is not None
            w_val = int(img_el.attrib["width"])
            h_val = int(img_el.attrib["height"])
            if mode == "height":
                conn_imgs.append((w_val, h_val))
            elif mode == "width":
                wire_imgs.append((w_val, h_val))

        # Connectors: restrained by height == CONNECTOR_IMG_HEIGHT (60); widths scale by aspect ratio (30 & 120)
        self.assertEqual(conn_imgs, [(30, CONNECTOR_IMG_HEIGHT), (120, CONNECTOR_IMG_HEIGHT)])
        # Wires: restrained by width == WIRE_IMG_WIDTH (140); heights scale by aspect ratio (35 & 70)
        self.assertEqual(wire_imgs, [(WIRE_IMG_WIDTH, 35), (WIRE_IMG_WIDTH, 70)])

        # Attached reference photo in Manufacturing Overview uses uniform .photo-card (280px height)
        mfg_html = render_manufacturing_overview_html(bundle, {1: c_tall, 2: c_wide}, {1: w_strip, 2: w_med}, diagram_svg=svg)
        self.assertIn('class="photo-grid-single"', mfg_html)
        self.assertIn('class="photo-card"', mfg_html)
        self.assertIn("height: 280px;", mfg_html)

    def test_connector_and_wire_case_shld_toggle_replaces_hardcoded_s(self):
        import sys
        from unittest import mock
        from nicegui_stubs import install_nicegui_stubs
        from studio.catalog import catalog_connection, ensure_catalog_tables, load_catalog_maps, upsert_connector, upsert_wire
        from studio.diagram import render_harness_diagram_svg
        from studio.harness import (
            CASE_PIN_LABEL,
            SHIELD_CORE_LABEL,
            EndpointRole,
            Harness,
            HarnessBundle,
            HarnessCable,
            HarnessConnection,
            HarnessEndpoint,
            ValidationCode,
            validate_harness_bundle,
        )
        from studio.reports import build_bom_rows, build_collapsed_isolation_rows
        from studio.views.builder_draft import cores_for_cable, pins_for_endpoint

        with tempfile.TemporaryDirectory() as tmp:
            # 2. Unshielded vs CASE/SHLD-enabled connectors & wires
            db_file = Path(tmp) / "case_shld.db"
            ensure_catalog_tables(db_file)
            with catalog_connection(db_file) as conn:
                c_plain = upsert_connector(conn, "C-PLAIN", "Plain 2P", "Header", "male", ["1", "2"], has_case=False)
                c_case = upsert_connector(conn, "C-CASE", "Shielded 2P", "D-Sub", "male", ["1", "2"], has_case=True)
                w_plain = upsert_wire(conn, "W-PLAIN", "Plain 2C", "0.25 mm2", "Multi-core", ["RD", "BK"], has_shield=False)
                w_shld = upsert_wire(conn, "W-SHLD", "Shielded 2C", "0.25 mm2", "Shielded", ["RD", "BK"], has_shield=True)

            conns_map, wires_map = load_catalog_maps(db_file)
            self.assertFalse(conns_map[c_plain].has_case)
            self.assertTrue(conns_map[c_case].has_case)
            self.assertFalse(wires_map[w_plain].has_shield)
            self.assertTrue(wires_map[w_shld].has_shield)

            # Plain bundle: NO hardcoded 's', NO 'SHLD', NO 'CASE'
            b_plain = HarnessBundle(
                harness=Harness(id=1, dwg_no="STD-PROD-1100", title="Plain", rev="A"),
                endpoints=[
                    HarnessEndpoint(id=1, harness_id=1, designator="X1", connector_id=c_plain, role=EndpointRole.SOURCE, sort_order=1),
                    HarnessEndpoint(id=2, harness_id=1, designator="X2", connector_id=c_plain, role=EndpointRole.ENDPOINT, sort_order=2),
                ],
                cables=[HarnessCable(id=1, harness_id=1, cable_key="W1", wire_id=w_plain, length_m=0.5, sort_order=1)],
                connections=[
                    HarnessConnection(harness_id=1, seq=1, signal_name="SIG1", from_endpoint="X1", from_pin="1", cable_key="W1", cable_core="1", to_endpoint="X2", to_pin="1"),
                ],
            )
            self.assertEqual(pins_for_endpoint(b_plain, "X1", conns_map), ["1", "2"])
            plain_cores = cores_for_cable(b_plain, "W1", wires_map)
            self.assertEqual(plain_cores, ["1", "2", "RD", "BK"])
            self.assertNotIn("s", plain_cores)
            self.assertNotIn(SHIELD_CORE_LABEL, plain_cores)

            # Using CASE on a connector without has_case fails validation
            b_bad_case = HarnessBundle(
                harness=b_plain.harness,
                endpoints=b_plain.endpoints,
                cables=b_plain.cables,
                connections=[
                    HarnessConnection(harness_id=1, seq=1, signal_name="CASE", from_endpoint="X1", from_pin=CASE_PIN_LABEL, cable_key="W1", cable_core="1", to_endpoint="X2", to_pin="1"),
                ],
            )
            bad_issues = validate_harness_bundle(b_bad_case, conns_map, wires_map)
            self.assertTrue(any(i.code == ValidationCode.PIN_OUT_OF_RANGE for i in bad_issues))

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
            self.assertIn(SHIELD_CORE_LABEL, shld_cores)
            self.assertNotIn("s", shld_cores)
            self.assertEqual(validate_harness_bundle(b_shld, conns_map, wires_map), [])

            svg_shld = render_harness_diagram_svg(b_shld, conns_map, wires_map)
            self.assertIn(">CASE<", svg_shld)
            self.assertIn(">SHLD<", svg_shld)

            bom_shld = {b["ref"]: b for b in build_bom_rows(b_shld, conns_map, wires_map)}
            self.assertIn("+ CASE", bom_shld["X1"]["spec"])
            self.assertIn("+ SHLD", bom_shld["W1"]["spec"])

            iso_shld = build_collapsed_isolation_rows(b_shld, conns_map, wires_map)
            self.assertEqual(iso_shld[0]["isolation_check"], "ALL_OTHER_NETS+SHIELD")

            # 3. Admin Catalog UI checkboxes in Tabs 3 & 4 create connectors/wires with has_case / has_shield
            install_nicegui_stubs()
            ui_mod = sys.modules["nicegui"].ui
            created_inputs = []
            created_checkboxes = []
            orig_input = ui_mod.input
            orig_checkbox = ui_mod.checkbox

            def _cap_input(*a, **kw):
                el = orig_input(*a, **kw)
                created_inputs.append(el)
                return el

            def _cap_checkbox(*a, **kw):
                el = orig_checkbox(*a, **kw)
                created_checkboxes.append(el)
                return el

            import app as app_mod

            ui_mod.input = _cap_input
            ui_mod.checkbox = _cap_checkbox
            try:
                with mock.patch.object(app_mod, "DEFAULT_DB_PATH", db_file):
                    ctrl = app_mod.main_page()
                    case_chks = [c for c in created_checkboxes if getattr(c, "text", "") == "CASE / SHLD"]
                    self.assertEqual(len(case_chks), 2)
                    conn_case_chk, wire_shld_chk = case_chks[0], case_chks[1]

                    # Create a new connector with CASE / SHLD checked
                    ctrl.admin_tabs.start_new_connector()
                    pn_inps = [i for i in created_inputs if getattr(i, "label", "") == "Part Number"]
                    name_inps = [i for i in created_inputs if getattr(i, "label", "") == "Name"]
                    pn_inps[0].value = "C-UI-CASE"
                    name_inps[0].value = "UI Shielded Conn"
                    conn_case_chk.value = True
                    ctrl.admin_tabs.save_connector(as_new=True)

                    # Create a new wire with CASE / SHLD checked
                    ctrl.admin_tabs.start_new_wire()
                    pn_inps[2].value = "W-UI-SHLD"
                    name_inps[2].value = "UI Shielded Wire"
                    wire_shld_chk.value = True
                    ctrl.admin_tabs.save_wire(as_new=True)

                    c_map2, w_map2 = load_catalog_maps(db_file)
                    c_ui = next(c for c in c_map2.values() if c.part_number == "C-UI-CASE")
                    w_ui = next(w for w in w_map2.values() if w.part_number == "W-UI-SHLD")
                    self.assertTrue(c_ui.has_case)
                    self.assertTrue(w_ui.has_shield)
            finally:
                ui_mod.input = orig_input
                ui_mod.checkbox = orig_checkbox


if __name__ == "__main__":
    unittest.main()
