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


class TestBootstrapAndTemplates(unittest.TestCase):
    def test_bootstrap_component_library_creates_de9_ferrules_and_tinned_leads(self):
        with tempfile.TemporaryDirectory() as tmp:
            db_file = Path(tmp) / "boot.db"
            summary = bootstrap_component_library(db_file)
            self.assertIn("CONN-DE9-M", summary["connectors"])
            self.assertIn("CONN-DE9-F", summary["connectors"])
            self.assertIn("TERM-FERRULE-0.50", summary["connectors"])
            self.assertIn("TERM-TINNED-1P", summary["connectors"])
            self.assertNotIn("CONN-TRS-35MM", summary["connectors"])

            conns_map, wires_map = load_catalog_maps(db_file)
            conn_types = {c.conn_type for c in conns_map.values()}
            self.assertIn("D-Sub", conn_types)
            self.assertIn("Crimp Ferrule", conn_types)
            self.assertIn("Tinned Lead", conn_types)
            self.assertGreaterEqual(len(wires_map), 4)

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

    def test_populate_only_two_templates_under_1000_and_auto_increment_from_1000(self):
        from studio.harness import Harness
        from studio.diagram import render_harness_diagram_svg

        with tempfile.TemporaryDirectory() as tmp:
            db_file = Path(tmp) / "templates.db"
            repo = HarnessRepository(db_file)
            # Existing DB must be refused without --reset
            repo.upsert_harness(Harness(dwg_no="TPL-0004", title="Stale Template", rev="A"))
            with self.assertRaises(FileExistsError):
                bootstrap_all(db_file)
            self.assertEqual([h.dwg_no for h in repo.list_harnesses()], ["TPL-0004"])

            # With reset=True, existing DB is wiped and cleanly recreated with TPL-0001..TPL-0003
            summary = bootstrap_all(db_file, reset=True)
            ids = summary["templates"]
            assert isinstance(ids, dict)
            self.assertEqual(len(ids), 3)
            self.assertEqual(sorted(ids.keys()), ["TPL/PROD-0001", "TPL/PROD-0002", "TPL/PROD-0003"])
            self.assertEqual([h.dwg_no for h in repo.list_harnesses()][::-1], ["TPL/PROD-0001", "TPL/PROD-0002", "TPL/PROD-0003"])

            for dwg in ids.keys():
                self.assertTrue(dwg.startswith("TPL/PROD-"))

            conns_map, wires_map = load_catalog_maps(db_file)
            self.assertEqual(repo.next_drawing_number(prefix="DWG-", width=4), "DWG-1000")
            self.assertEqual(repo.next_drawing_number(width=4, cat_l1="Standard", cat_l2="Prod"), "STD/PROD-1000")

            for dwg, hid in ids.items():
                bundle = repo.load_bundle(hid)
                self.assertIsNotNone(bundle)
                assert bundle is not None
                self.assertIn("Template", bundle.harness.title)
                issues = validate_harness_bundle(bundle, conns_map, wires_map)
                self.assertEqual(issues, [], f"Validation failed for {dwg}: {issues}")

            # Verify TPL-0001 daisy-chain (X1..X6 Molex KK 254 female, W1..W5 0.2 m)
            b1 = repo.load_bundle(ids["TPL/PROD-0001"])
            assert b1 is not None
            self.assertEqual([ep.designator for ep in b1.endpoints], ["X1", "X2", "X3", "X4", "X5", "X6"])
            self.assertEqual(b1.cables[0].length_m, 0.2)
            self.assertEqual(len(b1.cables), 5)
            svg1 = render_harness_diagram_svg(b1, conns_map, wires_map)
            self.assertIn('data-designator="X1" data-col="0"', svg1)
            self.assertIn('data-designator="X6" data-col="10"', svg1)

            # Verify TPL-0002 is a 0.5 m D-Sub 9-pin male-to-female extension cable
            b2 = repo.load_bundle(ids["TPL/PROD-0002"])
            assert b2 is not None
            self.assertEqual(conns_map[b2.endpoints[0].connector_id].conn_type, "D-Sub")
            self.assertEqual(conns_map[b2.endpoints[0].connector_id].subtype, "male")
            self.assertEqual(conns_map[b2.endpoints[1].connector_id].conn_type, "D-Sub")
            self.assertEqual(conns_map[b2.endpoints[1].connector_id].subtype, "female")
            self.assertEqual(b2.cables[0].length_m, 0.5)
            self.assertEqual(b2.cables[0].wirecount, 9)
            svg2 = render_harness_diagram_svg(b2, conns_map, wires_map)
            self.assertIn('data-designator="X1" data-col="0"', svg2)
            self.assertIn('data-cable="W1" data-col="1"', svg2)
            self.assertIn('data-designator="X2" data-col="2"', svg2)

            # Verify TPL-0003 has single DE-9 (X1) on left (1=CAN_H, 2=CAN_L, 6=12V, 7=GND) via single 4-core bundle W1
            b3 = repo.load_bundle(ids["TPL/PROD-0003"])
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


    def test_bootstrap_ssot_preserved_and_builder_groups_filter_harness_builder(self):
        from studio.catalog import add_signal_to_group, load_signal_groups, upsert_signal_group

        with tempfile.TemporaryDirectory() as tmp:
            db_file = Path(tmp) / "ssot_builder.db"
            bootstrap_component_library(db_file)

            ssot_groups = load_signal_groups(db_file, kind="role")
            self.assertEqual(
                [g["name"] for g in ssot_groups],
                ["Power Rails", "Low Power Signal", "Generic / Multi-Role"],
            )
            conns_boot, wires_boot = load_catalog_maps(db_file)
            boot_pns = {c.part_number for c in conns_boot.values()}
            boot_wpns = {w.part_number for w in wires_boot.values()}
            self.assertIn("CONN-BANANA-4MM-RD", boot_pns)
            self.assertIn("CONN-BANANA-4MM-BK", boot_pns)
            self.assertNotIn("BANANA-4MM-RD", boot_pns)
            self.assertNotIn("BANANA-4MM-BK", boot_pns)
            self.assertIn("WIRE-1C-0.50-RD", boot_wpns)

            builder_groups_boot = load_signal_groups(db_file, kind="builder")
            self.assertEqual(
                [g["name"] for g in builder_groups_boot],
                ["Power Rails", "Power Returns", "Signal A", "Signal B", "Generic"],
            )
            by_bname = {g["name"]: [s["signal_name"] for s in g.get("signals", [])] for g in builder_groups_boot}
            self.assertEqual(by_bname["Power Rails"], ["+24V", "+12V", "+3.3V", "V+"])
            self.assertEqual(by_bname["Power Returns"], ["GND"])
            self.assertEqual(by_bname["Signal A"], ["PWM", "RS485_A", "CAN_H"])
            self.assertEqual(by_bname["Signal B"], ["FB", "RS485_B", "CAN_L"])
            self.assertEqual(by_bname["Generic"], ["CASE"])

            role_by_name = {g["name"]: g for g in ssot_groups}
            add_signal_to_group(db_file, group_id=int(role_by_name["Low Power Signal"]["id"]), signal_name="CAN_Z", typical_current_a=0.1)
            all_builder_sigs = [
                s["signal_name"]
                for g in load_signal_groups(db_file, kind="builder")
                for s in g.get("signals", [])
            ]
            self.assertNotIn("CAN_Z", all_builder_sigs)

            # Add a builder group and assign CAN_H to it (leaving CAN_L unassigned in builder)
            b_gid = upsert_signal_group(
                db_file,
                name="CAN Active Bus",
                max_current_a=5.0,
                description="Active builder group",
                kind="builder",
            )
            role_by_name = {g["name"]: g for g in ssot_groups}
            can_h = next(s for s in role_by_name["Low Power Signal"]["signals"] if s["signal_name"] == "CAN_H")
            add_signal_to_group(
                db_file,
                group_id=int(role_by_name["Low Power Signal"]["id"]),
                signal_name="CAN_H",
                typical_current_a=float(can_h["typical_current_a"]),
                notes=str(can_h["notes"]),
                builder_group_id=b_gid,
            )

            builder_groups = load_signal_groups(db_file, kind="builder")
            can_bus_grp = next(g for g in builder_groups if g["name"] == "CAN Active Bus")
            self.assertEqual([s["signal_name"] for s in can_bus_grp["signals"]], ["CAN_H"])
            # Unassigned signals like CAN_Z must not leak into Harness Builder groups
            all_builder_sigs = [
                s["signal_name"]
                for g in load_signal_groups(db_file, kind="builder")
                for s in g.get("signals", [])
            ]
            self.assertNotIn("CAN_Z", all_builder_sigs)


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
            b_tpl1 = repo.load_bundle(tpl_ids["TPL/PROD-0001"])
            assert b_tpl1 is not None
            self.assertEqual(b_tpl1.harness.cat_l1, "Template")
            self.assertEqual(b_tpl1.harness.dwg_no, "TPL/PROD-0001")

            b_tpl2 = repo.load_bundle(tpl_ids["TPL/PROD-0002"])
            assert b_tpl2 is not None
            self.assertEqual(b_tpl2.harness.cat_l1, "Template")
            self.assertEqual(b_tpl2.harness.dwg_no, "TPL/PROD-0002")

            # Next template number is TPL-0003 (< 1000), while standard/custom starts at DWG-1000
            self.assertEqual(repo.next_template_drawing_number(), "TPL/PROD-0004")
            self.assertEqual(repo.next_drawing_number(), "STD/PROD-1000")

            # Verify template bundle converts cleanly into a valid draft via template_bundle_to_draft
            from studio.views.builder_draft import draft_to_bundle, template_bundle_to_draft

            tpl_draft = template_bundle_to_draft(
                b_tpl2,
                dwg_no=repo.next_drawing_number(),
                rev="A",
                cat_l1="Standard",
                cat_l2="Prod",
            )
            tpl_draft["title"] = "Bench RS-232 Extension"
            tpl_draft["length_m"] = 1.25
            cloned_bundle = draft_to_bundle(tpl_draft, repo)
            self.assertEqual(cloned_bundle.harness.dwg_no, "STD/PROD-1000")
            self.assertEqual(cloned_bundle.harness.cat_l1, "Standard")
            self.assertEqual(cloned_bundle.harness.title, "Bench RS-232 Extension")
            self.assertAlmostEqual(cloned_bundle.harness.length_m, 1.25)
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
                ok_empty = ctrl.builder_tab.create_new_harness(cat_l1="Standard", cat_l2="Dev", length_m=0.35)
                self.assertTrue(ok_empty)
                self.assertEqual(len(repo.list_harnesses()), count_before)

                # 5 & 6: Populating from template populates builder without creating a table row yet
                ok_tpl = ctrl.builder_tab.create_new_harness(template_id=tpl_ids["TPL/PROD-0001"])
                self.assertTrue(ok_tpl)
                self.assertEqual(len(repo.list_harnesses()), count_before)

                # 7 & 8: Saving current builder data creates a new drawing and infers title/rev when blank
                saved_hid = ctrl.builder_tab.save_builder_as_new_drawing()
                self.assertIsNotNone(saved_hid)
                self.assertEqual(len(repo.list_harnesses()), count_before + 1)
                newest = repo.list_harnesses()[0]
                self.assertEqual(newest.dwg_no, "STD/PROD-1000")
                self.assertEqual(newest.cat_l1, "Standard")
                self.assertTrue(bool(newest.title))
                self.assertTrue(bool(newest.rev))
                nb = repo.load_bundle(int(newest.id))
                assert nb is not None
                self.assertEqual([ep.designator for ep in nb.endpoints], ["X1", "X2", "X3", "X4", "X5", "X6"])

                # Verify draft mutations (add connector, add wire, auto-map) stay in draft until saved
                ctrl.builder_tab.create_new_harness(cat_l1="Standard", cat_l2="Prod", length_m=0.75)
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



    def test_role_cli_flag_and_tab_builder(self) -> None:
        import ast
        from pathlib import Path

        app_src = (Path(__file__).resolve().parent.parent / "app.py").read_text(encoding="utf-8")
        tabs_src = (Path(__file__).resolve().parent.parent / "studio" / "views" / "tabs.py").read_text(encoding="utf-8")
        tree = ast.parse(app_src)
        func_names = {node.name for node in ast.walk(tree) if isinstance(node, ast.FunctionDef)}
        self.assertIn("parse_cli_args", func_names)
        self.assertIn("get_app_role", func_names)
        self.assertIn("--role", app_src)
        self.assertNotIn("--readonly-harnesses", app_src)
        self.assertIn('role: str = "admin"', tabs_src)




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
                cables=[HarnessCable(harness_id=1, cable_key="W1", wire_id=wid_path, length_m=0.5, wirecount=2, sort_order=1)],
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
                cables=[HarnessCable(harness_id=1, cable_key="W1", wire_id=wid_blob, length_m=0.5, wirecount=2, sort_order=1)],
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
            REPORTS_DIR,
            add_signal_to_group,
            ensure_catalog_tables,
            load_signal_groups,
            upsert_signal_group,
        )

        # Default paths point to current working directory (./) when env vars are unset
        self.assertEqual(REPORTS_DIR, Path("."))
        self.assertEqual(DEFAULT_DB_PATH, Path("./harness_studio.db"))

        with tempfile.TemporaryDirectory() as tmp:
            db_file = Path(tmp) / "clean_slate.db"
            ensure_catalog_tables(db_file)
            HarnessRepository(db_file)

            with sqlite3.connect(str(db_file)) as conn:
                conn_cols = {r[1] for r in conn.execute("PRAGMA table_info(connectors)").fetchall()}
                wire_cols = {r[1] for r in conn.execute("PRAGMA table_info(wires)").fetchall()}
                h_cols = {r[1] for r in conn.execute("PRAGMA table_info(harnesses)").fetchall()}
                tables = {r[0] for r in conn.execute("SELECT name FROM sqlite_master WHERE type='table'").fetchall()}

            for img_col in ("image_path", "image_blob", "image_mime"):
                self.assertIn(img_col, conn_cols)
                self.assertIn(img_col, wire_cols)
                self.assertIn(img_col, h_cols)
            self.assertNotIn("harness_endpoint_loops", tables)

            # ensure_catalog_tables() does not implicitly seed starter data
            self.assertEqual(load_signal_groups(db_file, kind="role"), [])
            self.assertEqual(load_signal_groups(db_file, kind="builder"), [])

            gid = upsert_signal_group(db_file, name="Custom Role", max_current_a=10.0, kind="role")
            add_signal_to_group(db_file, group_id=gid, signal_name="CUSTOM_AUX_1", typical_current_a=0.5)

            ensure_catalog_tables(db_file)
            groups_after = load_signal_groups(db_file, kind="role")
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



    def test_resistor_dialog_save_and_remove_do_not_use_deleted_dialog(self):
        import sys
        from unittest import mock
        from nicegui_stubs import DummyElem, install_nicegui_stubs

        install_nicegui_stubs()
        ui_mod = sys.modules["nicegui"].ui

        with tempfile.TemporaryDirectory() as tmp:
            db_file = Path(tmp) / "res_dlg_reg.db"
            bootstrap_all(db_file)

            buttons: list[DummyElem] = []
            inputs: list[DummyElem] = []
            numbers: list[DummyElem] = []
            orig_btn = ui_mod.button
            orig_inp = ui_mod.input
            orig_num = ui_mod.number

            def _rec_btn(*a, **kw):
                el = orig_btn(*a, **kw)
                buttons.append(el)
                return el

            def _rec_inp(*a, **kw):
                el = orig_inp(*a, **kw)
                inputs.append(el)
                return el

            def _rec_num(*a, **kw):
                el = orig_num(*a, **kw)
                numbers.append(el)
                return el

            import app as app_mod

            ui_mod.button = _rec_btn
            ui_mod.input = _rec_inp
            ui_mod.number = _rec_num
            try:
                with mock.patch.object(app_mod, "DEFAULT_DB_PATH", db_file):
                    ctrl = app_mod.main_page()
                    # Click "+ R" inside pin_table_container's slot context (reproduces NiceGUI #3028)
                    add_r_btn = next(b for b in buttons if b.text == "+ R" and not b.deleted)
                    inputs.clear()
                    numbers.clear()
                    buttons.clear()
                    add_r_btn.click()

                    ohm_el = next(i for i in inputs if "Resistance" in str(getattr(i, "label", "")))
                    pn_el = next(i for i in inputs if "Part Number" in str(getattr(i, "label", "")))
                    pwr_el = next(n for n in numbers if "Power Rating" in str(getattr(n, "label", "")))
                    ohm_el.value = "120"
                    pwr_el.value = 0.25
                    pn_el.value = "RC0603FR-07120RL"

                    orig_hid = int(ctrl.state.harness_id)
                    save_r_btn = next(b for b in buttons if b.text == "Save Resistor")
                    save_r_btn.click()

                    # Staged in draft ONLY — original drawing in SQLite must NOT be mutated!
                    self.assertIsInstance(ctrl.state.draft_harness, dict)
                    self.assertEqual(ctrl.state.draft_harness["connections"][0]["resistor_ohm"], 120.0)
                    self.assertEqual(ctrl.state.draft_harness["connections"][0]["resistor_pn"], "RC0603FR-07120RL")
                    orig_db = ctrl.repo.load_bundle(orig_hid)
                    assert orig_db is not None
                    self.assertIsNone(orig_db.connections[0].resistor_ohm)

                    # Open again via the resistor badge and remove it from the draft
                    edit_r_btn = next(b for b in buttons if "120 Ω" in b.text and not b.deleted)
                    buttons.clear()
                    edit_r_btn.click()
                    rm_r_btn = next(b for b in buttons if b.text == "Remove Resistor")
                    rm_r_btn.click()

                    self.assertIsNone(ctrl.state.draft_harness["connections"][0]["resistor_ohm"])
                    self.assertEqual(ctrl.state.draft_harness["connections"][0]["resistor_pn"], "")
            finally:
                ui_mod.button = orig_btn
                ui_mod.input = orig_inp
                ui_mod.number = orig_num



    def test_quick_add_select_options_update_does_not_recurse_under_nicegui_choice_semantics(self):
        """Reproduce NiceGUI ChoiceElement._update_options -> value change -> handler dispatch without RecursionError."""
        import sys
        import types
        from unittest import mock
        from nicegui_stubs import DummyElem, install_nicegui_stubs

        install_nicegui_stubs()
        ui_mod = sys.modules["nicegui"].ui

        class ReactiveChoiceElem(DummyElem):
            """Faithfully mimics NiceGUI ChoiceElement: setting .value fires on_value_change and .update() validates against _values."""

            def __init__(self, options=None, value=None, **_kw) -> None:
                self._val = value
                self._values = list(options.keys()) if isinstance(options, dict) else list(options or [])
                super().__init__(value=value, options=options if options is not None else [])
                for k, v in _kw.items():
                    setattr(self, k, v)

            @property
            def value(self):
                return self._val

            @value.setter
            def value(self, new_val) -> None:
                if self._val == new_val:
                    return
                self._val = new_val
                self.update()
                evt = types.SimpleNamespace(value=new_val)
                for cb in list(self._change_cbs):
                    cb(evt)

            def _update_options(self) -> None:
                self._values = list(self.options.keys()) if isinstance(self.options, dict) else list(self.options)
                if not getattr(self, "multiple", False) and self._val is not None and self._val not in self._values:
                    self.value = None

            def update(self) -> None:
                self._check_not_deleted()
                self._update_options()

            def set_options(self, options, *, value=None) -> None:
                self.options = options
                self._values = list(options.keys()) if isinstance(options, dict) else list(options)
                if value is not None:
                    self.value = value
                else:
                    self.update()

        created_selects: list[ReactiveChoiceElem] = []
        orig_select = ui_mod.select

        def _reactive_select(options=None, value=None, **_kw):
            el = ReactiveChoiceElem(options=options, value=value, **_kw)
            created_selects.append(el)
            return el

        with tempfile.TemporaryDirectory() as tmp:
            db_file = Path(tmp) / "qa_choice_reg.db"
            bootstrap_all(db_file)
            import app as app_mod

            ui_mod.select = _reactive_select
            try:
                with mock.patch.object(app_mod, "DEFAULT_DB_PATH", db_file):
                    ctrl = app_mod.main_page()
                    qa_fe = next(s for s in created_selects if getattr(s, "label", "") == "From")
                    qa_te = next(s for s in created_selects if getattr(s, "label", "") == "To")
                    qa_ck = next(s for s in created_selects if getattr(s, "label", "") == "Cable")

                    # Mutate Quick-Add From/To/Cable across valid endpoints and Direct/Loop — must never recurse!
                    qa_fe.value = "X2"
                    qa_te.value = ""
                    qa_ck.value = ""
                    qa_te.value = "X1"
                    # Switch to a brand new empty draft (single endpoint) and trigger sync
                    ctrl.builder_tab.create_new_harness()
                    ctrl.builder_tab.add_extra_endpoint()
                    self.assertEqual(qa_fe.value, "X1")
                    self.assertIn(qa_te.value, ("", "X1"))
            finally:
                ui_mod.select = orig_select



    def test_v162_regression_suite_form_reload_endpoint_delete_direct_svg_and_admin_kind_isolation(self):
        """Regression tests for v162 bug fixes across builder, admin, viewer, diagram, and repo."""
        import sys
        import xml.etree.ElementTree as ET
        from unittest import mock
        from nicegui_stubs import DummyElem, install_nicegui_stubs
        from studio.catalog import load_signal_groups
        from studio.diagram import render_harness_diagram_svg
        from studio.harness import (
            EndpointRole,
            Harness,
            HarnessBundle,
            HarnessConnection,
            HarnessEndpoint,
        )
        from studio.views.builder_draft import next_pin_token

        # 1. next_pin_token stays strictly within valid_pins (never returns out-of-range "5")
        self.assertEqual(next_pin_token("4", ["1", "2", "3", "4"]), "4")
        self.assertEqual(next_pin_token("2", ["1", "2", "3", "4"]), "3")

        with tempfile.TemporaryDirectory() as tmp:
            db_file = Path(tmp) / "v162_reg.db"
            res = bootstrap_all(db_file)
            repo = HarnessRepository(db_file)
            conns_map, wires_map = load_catalog_maps(db_file)



            # 3. Direct inter-connector wire (cable_key="") places X2 in column 2, not column 0
            first_cid = next(iter(conns_map))
            dir_bundle = HarnessBundle(
                harness=Harness(id=99, dwg_no="STD/PROD-1999", title="Direct Resistor Wire", rev="A"),
                endpoints=[
                    HarnessEndpoint(id=1, harness_id=99, designator="X1", connector_id=first_cid, role=EndpointRole.SOURCE, sort_order=1),
                    HarnessEndpoint(id=2, harness_id=99, designator="X2", connector_id=first_cid, role=EndpointRole.ENDPOINT, sort_order=2),
                ],
                connections=[
                    HarnessConnection(
                        id=1, harness_id=99, seq=1, signal_name="SENSE",
                        from_endpoint="X1", from_pin="1", cable_key="", cable_core="", to_endpoint="X2", to_pin="1",
                        resistor_ohm=1000.0, resistor_tol_pct=1.0, resistor_power_w=0.25, resistor_pn="R-1K",
                    )
                ],
            )
            svg_dir = render_harness_diagram_svg(dir_bundle, conns_map, wires_map)
            root_dir = ET.fromstring(svg_dir)
            self.assertTrue(root_dir.tag.endswith("svg"))
            self.assertIn('data-designator="X1" data-col="0"', svg_dir)
            self.assertIn('data-designator="X2" data-col="2"', svg_dir)
            self.assertIn('class="resistor-symbol"', svg_dir)

            # 4. Reactive reload_form_fields preserves TPL-0001 Rev A without clobbering, and open_active_in_builder clears draft
            install_nicegui_stubs()
            ui_mod = sys.modules["nicegui"].ui
            import types

            class ReactiveSelect(DummyElem):
                def __init__(self, options=None, value=None, **_kw) -> None:
                    self._val = value
                    self._values = list(options.keys()) if isinstance(options, dict) else list(options or [])
                    super().__init__(value=value, options=options if options is not None else [])
                    for k, v in _kw.items():
                        setattr(self, k, v)

                @property
                def value(self):
                    return self._val

                @value.setter
                def value(self, new_val) -> None:
                    if self._val == new_val:
                        return
                    self._val = new_val
                    evt = types.SimpleNamespace(value=new_val)
                    for cb in list(self._change_cbs):
                        cb(evt)

                def set_options(self, options, *, value=None) -> None:
                    self.options = options
                    self._values = list(options.keys()) if isinstance(options, dict) else list(options)
                    if value is not None:
                        self.value = value

            orig_select = ui_mod.select
            orig_button = ui_mod.button
            orig_input = ui_mod.input
            created_selects: list[ReactiveSelect] = []
            created_buttons: list[DummyElem] = []
            created_inputs: list[DummyElem] = []

            def _rec_sel(options=None, value=None, **_kw):
                el = ReactiveSelect(options=options, value=value, **_kw)
                created_selects.append(el)
                return el

            def _rec_btn(*a, **kw):
                el = orig_button(*a, **kw)
                created_buttons.append(el)
                return el

            def _rec_inp(*a, **kw):
                el = orig_input(*a, **kw)
                created_inputs.append(el)
                return el

            import app as app_mod

            ui_mod.select = _rec_sel
            ui_mod.button = _rec_btn
            ui_mod.input = _rec_inp
            try:
                with mock.patch.object(app_mod, "DEFAULT_DB_PATH", db_file):
                    ctrl = app_mod.main_page()
                    # TPL-0003 is loaded initially (id=3) — verify Rev A was NOT clobbered to T0
                    self.assertEqual(ctrl.state.dwg_no, "TPL/PROD-0003")
                    self.assertEqual(ctrl.state.rev, "A")

                    # Start a draft, then open_active_in_builder() must stage a clean draft copy of TPL-0002
                    ctrl.builder_tab.create_new_harness()
                    self.assertIsNotNone(ctrl.state.draft_harness)
                    ctrl.harnesses_tab.table.selected = [{"id": int(res["templates"]["TPL/PROD-0002"])}]
                    ctrl.builder_tab.open_active_in_builder()
                    self.assertIsInstance(ctrl.state.draft_harness, dict)
                    self.assertEqual(ctrl.state.draft_harness["source_harness_id"], int(res["templates"]["TPL/PROD-0002"]))
                    self.assertFalse(ctrl.state.draft_harness["dirty"])
                    self.assertEqual(ctrl.state.dwg_no, "TPL/PROD-0002")
                    self.assertEqual(ctrl.state.rev, "A")

                    # 5. Admin Signal Groups: deleting Builder "Power Rails" must NOT delete SSOT Role "Power Rails"
                    kind_sel = next(s for s in created_selects if getattr(s, "label", "") == "Group Type")
                    existing_sel = next(s for s in created_selects if getattr(s, "label", "") == "Active Group")
                    kind_sel.value = "builder"
                    existing_sel.value = "Power Rails"
                    del_grp_btn = next(b for b in created_buttons if b.text == "Delete Group")
                    del_grp_btn.click()

                    role_names = [g["name"] for g in load_signal_groups(db_file, kind="role")]
                    builder_names = [g["name"] for g in load_signal_groups(db_file, kind="builder")]
                    self.assertIn("Power Rails", role_names)
                    self.assertNotIn("Power Rails", builder_names)

                    # Saving a new builder group keeps it selected in existing_sel
                    grp_name_inp = next(i for i in created_inputs if getattr(i, "label", "") == "Group Name")
                    grp_name_inp.value = "High Voltage"
                    save_grp_btn = next(b for b in created_buttons if b.text == "Save Group")
                    save_grp_btn.click()
                    self.assertEqual(existing_sel.value, "High Voltage")

                    # 6. HarnessesTab clear_filters clears graph links/loops and refreshes cleanly once
                    ctrl.harnesses_tab._node_graph_links.append(("1", "2"))
                    ctrl.harnesses_tab._node_graph_loops.append(("3", "4"))
                    ctrl.harnesses_tab.clear_filters()
                    self.assertEqual(ctrl.harnesses_tab._node_graph_links, [])
                    self.assertEqual(ctrl.harnesses_tab._node_graph_loops, [])
            finally:
                ui_mod.select = orig_select
                ui_mod.button = orig_button
                ui_mod.input = orig_input



    def test_builder_never_mutates_existing_drawing_and_commits_draft_to_new_revision_or_revert(self):
        """Opening a saved drawing in Tab 2 stages a draft; edits never alter SQLite until explicit Save."""
        import sys
        from unittest import mock
        from nicegui_stubs import install_nicegui_stubs

        install_nicegui_stubs()
        with tempfile.TemporaryDirectory() as tmp:
            db_file = Path(tmp) / "draft_isolation.db"
            res = bootstrap_all(db_file)
            repo = HarnessRepository(db_file)
            tpl2_id = int(res["templates"]["TPL/PROD-0002"])

            orig_before = repo.load_bundle(tpl2_id)
            assert orig_before is not None
            orig_ep_count = len(orig_before.endpoints)
            orig_cab_count = len(orig_before.cables)
            orig_conn_count = len(orig_before.connections)

            import app as app_mod

            with mock.patch.object(app_mod, "DEFAULT_DB_PATH", db_file):
                ctrl = app_mod.main_page()
                self.assertTrue(ctrl.builder_tab.load_harness_as_draft(tpl2_id))
                self.assertEqual(ctrl.state.draft_harness["source_harness_id"], tpl2_id)
                self.assertFalse(ctrl.state.draft_harness["dirty"])

                # Perform heavy builder edits: add endpoint, add cable, add loop, add resistor
                ctrl.builder_tab.add_extra_endpoint()
                ctrl.builder_tab.add_cable()
                self.assertTrue(ctrl.builder_tab.add_loop_row(endpoint="X1", pin_a="4", pin_b="6", signal_name="DTR_DSR"))
                self.assertTrue(
                    ctrl.builder_tab.set_row_resistor(
                        1, resistor_ohm="120", resistor_tol_pct=1.0, resistor_power_w=0.25, resistor_pn="RC0603FR-07120RL"
                    )
                )
                self.assertTrue(ctrl.state.draft_harness["dirty"])

                # Original drawing in SQLite MUST remain 100% untouched!
                orig_during = repo.load_bundle(tpl2_id)
                assert orig_during is not None
                self.assertEqual(len(orig_during.endpoints), orig_ep_count)
                self.assertEqual(len(orig_during.cables), orig_cab_count)
                self.assertEqual(len(orig_during.connections), orig_conn_count)
                self.assertIsNone(orig_during.connections[0].resistor_ohm)

                # Save as New Revision commits ALL staged edits to a NEW revision while keeping original untouched
                rev_id = ctrl.builder_tab.commit_new_revision()
                self.assertIsNotNone(rev_id)
                self.assertNotEqual(rev_id, tpl2_id)

                orig_after = repo.load_bundle(tpl2_id)
                rev_bundle = repo.load_bundle(int(rev_id))
                assert orig_after is not None and rev_bundle is not None
                # Original still untouched
                self.assertEqual(len(orig_after.endpoints), orig_ep_count)
                self.assertEqual(len(orig_after.connections), orig_conn_count)
                self.assertIsNone(orig_after.connections[0].resistor_ohm)
                # New revision has all staged edits!
                self.assertEqual(len(rev_bundle.endpoints), orig_ep_count + 1)
                self.assertEqual(len(rev_bundle.cables), orig_cab_count + 1)
                self.assertEqual(len(rev_bundle.connections), orig_conn_count + 1)
                self.assertEqual(rev_bundle.connections[0].resistor_ohm, 120.0)
                self.assertEqual(rev_bundle.connections[0].resistor_pn, "RC0603FR-07120RL")
                self.assertTrue(any(c.is_loop and c.from_pin == "4" and c.to_pin == "6" for c in rev_bundle.connections))

                # Further edits + Revert discard unsaved changes cleanly
                ctrl.builder_tab.add_extra_endpoint()
                self.assertEqual(len(ctrl.state.draft_harness["endpoints"]), orig_ep_count + 2)
                self.assertTrue(ctrl.builder_tab.discard_draft_changes())
                self.assertEqual(len(ctrl.state.draft_harness["endpoints"]), orig_ep_count + 1)
                self.assertFalse(ctrl.state.draft_harness["dirty"])



    def test_ui_download_artifacts_from_harnesses_tab_and_builder_draft(self):
        import io
        import zipfile
        from unittest import mock
        from nicegui_stubs import install_nicegui_stubs

        install_nicegui_stubs()
        with tempfile.TemporaryDirectory() as tmp:
            db_file = Path(tmp) / "ui_zip.db"
            res = bootstrap_all(db_file)
            tpl1_id = int(res["templates"]["TPL/PROD-0001"])

            import app as app_mod

            with mock.patch.object(app_mod, "DEFAULT_DB_PATH", db_file):
                ctrl = app_mod.main_page()
                # Tab 1: download_selected_artifacts returns canonical /reports/artifacts_*.zip URL
                url = ctrl.harnesses_tab.download_selected_artifacts(tpl1_id)
                self.assertIsNotNone(url)
                self.assertIn(f"/reports/artifacts_{tpl1_id}_TPL_PROD-0001_", str(url))

                # Tab 2: unsaved draft edits are included in Export ZIP without modifying SQLite
                self.assertTrue(ctrl.builder_tab.load_harness_as_draft(tpl1_id))
                ctrl.builder_tab.add_loop_row(endpoint="X1", pin_a="1", pin_b="2", signal_name="DRAFT_LOOP")
                exported = ctrl.builder_tab.download_draft_artifacts_zip()
                self.assertIsNotNone(exported)
                assert exported is not None
                zname, zbytes = exported
                self.assertTrue(zname.startswith("artifacts_draft_"))
                with zipfile.ZipFile(io.BytesIO(zbytes), "r") as zf:
                    names = zf.namelist()
                    self.assertTrue(any(n.endswith("_diagram.svg") for n in names))
                    self.assertTrue(any(n.endswith("_bom.csv") for n in names))
                    atr_entry = next(n for n in names if n.endswith("_atr.html"))
                    atr_txt = zf.read(atr_entry).decode("utf-8")
                    self.assertIn("DRAFT EXPORT", atr_txt)
                    self.assertIn("DRAFT_LOOP", atr_txt)



    def test_alphabetic_revision_naming_for_templates_and_legacy_rows(self):
        from unittest import mock
        from nicegui_stubs import install_nicegui_stubs
        from studio.harness import Harness, next_revision_label, normalize_alpha_revision

        self.assertEqual(normalize_alpha_revision("a"), "A")
        self.assertEqual(normalize_alpha_revision("T0"), "A")
        self.assertEqual(normalize_alpha_revision("1"), "A")
        self.assertEqual(next_revision_label("A"), "B")
        self.assertEqual(next_revision_label("Z"), "AA")
        self.assertEqual(next_revision_label("T0"), "B")
        self.assertEqual(next_revision_label("T1"), "B")

        install_nicegui_stubs()
        with tempfile.TemporaryDirectory() as tmp:
            db_file = Path(tmp) / "alpha_revs.db"
            res = bootstrap_all(db_file)
            repo = HarnessRepository(db_file)

            # Bootstrapped templates are TPL/PROD-0001..0003 at rev A
            self.assertEqual(sorted(res["templates"].keys()), ["TPL/PROD-0001", "TPL/PROD-0002", "TPL/PROD-0003"])
            tpl1_id = int(res["templates"]["TPL/PROD-0001"])
            b1 = repo.load_bundle(tpl1_id)
            assert b1 is not None
            self.assertEqual((b1.harness.dwg_no, b1.harness.rev), ("TPL/PROD-0001", "A"))

            # Legacy DB compatibility: TPL-0009 (rev A) and TPL/PROD-0008-RT0 (rev T0) both step cleanly to B
            repo.upsert_harness(Harness(dwg_no="TPL-0009", title="Legacy Template", rev="A", cat_l1="Template", cat_l2="Prod"))
            self.assertEqual(repo.next_revision_for_base("TPL/PROD-0009", "A"), "B")
            repo.upsert_harness(Harness(dwg_no="TPL/PROD-0008-RT0", title="Legacy T0", rev="T0", cat_l1="Template", cat_l2="Prod"))
            self.assertEqual(repo.next_revision_for_base("TPL/PROD-0008", "T0"), "B")

            # Builder UI: new Template saves as TPL/PROD-0004 (Rev A), then revises to -RB and -RC (never -RT0/-RT1)
            import app as app_mod

            with mock.patch.object(app_mod, "DEFAULT_DB_PATH", db_file):
                ctrl = app_mod.main_page()
                ctrl.builder_tab.create_new_harness(cat_l1="Template", cat_l2="Prod")
                self.assertEqual(ctrl.state.dwg_no, "TPL/PROD-0004")
                self.assertEqual(ctrl.state.rev, "A")

                new_tpl_id = ctrl.builder_tab.save_builder_as_new_drawing()
                assert new_tpl_id is not None
                saved_tpl = repo.load_bundle(int(new_tpl_id))
                assert saved_tpl is not None
                self.assertEqual((saved_tpl.harness.dwg_no, saved_tpl.harness.rev), ("TPL/PROD-0004", "A"))

                rev_b_id = ctrl.builder_tab.commit_new_revision()
                assert rev_b_id is not None
                rev_b = repo.load_bundle(int(rev_b_id))
                assert rev_b is not None
                self.assertEqual((rev_b.harness.dwg_no, rev_b.harness.rev), ("TPL/PROD-0004-RB", "B"))

                rev_c_id = ctrl.builder_tab.commit_new_revision()
                assert rev_c_id is not None
                rev_c = repo.load_bundle(int(rev_c_id))
                assert rev_c is not None
                self.assertEqual((rev_c.harness.dwg_no, rev_c.harness.rev), ("TPL/PROD-0004-RC", "C"))


if __name__ == "__main__":
    unittest.main()
