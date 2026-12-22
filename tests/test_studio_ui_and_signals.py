"""Tests for main_page(), SQLite signal groups, catalog UI, and report reference tables."""

from __future__ import annotations

import asyncio
from pathlib import Path
import sqlite3
import tempfile
import types
import unittest
from unittest import mock

from nicegui_stubs import collect_texts, find_button, fire_change, open_studio, walk_elems
from studio.catalog import (
    add_signal_to_group,
    delete_connector,
    delete_signal_definition,
    delete_signal_group,
    delete_wire,
    ensure_catalog_tables,
    load_catalog_maps,
    load_connector,
    load_signal_definitions,
    load_signal_groups,
    load_wire,
    normalize_pin_labels,
    save_connector,
    save_wire,
    update_signal_definition,
    upsert_connector,
    upsert_signal_group,
    upsert_wire,
)
from studio.harness import (
    ConnectorSpec,
    EndpointRole,
    Harness,
    HarnessBundle,
    HarnessCable,
    HarnessConnection,
    HarnessEndpoint,
    HarnessRepository,
    WireSpec,
    format_drawing_rev_label,
)
from studio.reports import render_continuity_html_form, render_manufacturing_overview_html


class TestMainPageAndSignalGroups(unittest.TestCase):
    def setUp(self) -> None:
        self.tmp = tempfile.TemporaryDirectory()
        self.db_path = Path(self.tmp.name) / "test_harness.db"
        ensure_catalog_tables(self.db_path)
        with sqlite3.connect(str(self.db_path)) as conn:
            cid = upsert_connector(conn, "CONN-TEST-4F", "Test 4-Pin Connector", "Molex KK 254", "female", ["1", "2", "3", "4"], rated_current_a=3.5)
            wid = upsert_wire(conn, "WIRE-TEST-4C", "Test 4-Core Cable", "0.25 mm2", "Multi-core", ["BN", "WH", "BU", "BK"], rated_current_a=2.5)
            conn.commit()
        repo = HarnessRepository(self.db_path)
        hid = repo.upsert_harness(Harness(dwg_no="DWG-1001", title="Manual Test Harness", rev="A", cat_l1="Standard", cat_l2="Production", length_m=0.5))
        repo.upsert_endpoint(HarnessEndpoint(harness_id=hid, designator="X1", connector_id=cid, role=EndpointRole.SOURCE, sort_order=1))
        repo.upsert_endpoint(HarnessEndpoint(harness_id=hid, designator="X2", connector_id=cid, role=EndpointRole.ENDPOINT, sort_order=2))
        repo.upsert_cable(HarnessCable(harness_id=hid, cable_key="W1", wire_id=wid, length_m=0.5, sort_order=1))
        repo.replace_connections(hid, [HarnessConnection(hid, i, "X1", str(i), str(i), "", "W1", "X2", str(i)) for i in range(1, 5)])

    def tearDown(self) -> None:
        self.tmp.cleanup()

    def test_pin_normalization_and_current_rating_persistence(self) -> None:
        self.assertEqual(normalize_pin_labels(["1", "2", "3"], 3), ["1", "2", "3"])
        self.assertEqual(normalize_pin_labels(["T", "R", "S", "T"], 4), ["T", "R", "S"])
        self.assertEqual(normalize_pin_labels([], 3), ["1", "2", "3"])
        conns, wires = load_catalog_maps(self.db_path)
        self.assertAlmostEqual(next(iter(conns.values())).rated_current_a, 3.5)
        self.assertAlmostEqual(next(iter(wires.values())).rated_current_a, 2.5)

    def test_signal_group_lifecycle_and_report_reference_table(self) -> None:
        gid = upsert_signal_group(self.db_path, name="Servo Drive", max_current_a=30.0, description="3-phase servo motor lines", signals=["M_U", "M_V"])
        sid = add_signal_to_group(self.db_path, gid, "M_W", typical_current_a=15.0, notes="Phase W")
        update_signal_definition(self.db_path, sid, "M_W_OUT", typical_current_a=16.5, notes="Updated Phase W")

        servo_grp = next((g for g in load_signal_groups(self.db_path) if g["name"] == "Servo Drive"), None)
        self.assertIsNotNone(servo_grp)
        assert servo_grp is not None
        self.assertEqual([s["signal_name"] for s in servo_grp["signals"]], ["M_U", "M_V", "M_W_OUT"])
        self.assertAlmostEqual(servo_grp["signals"][-1]["typical_current_a"], 16.5)

        delete_signal_definition(self.db_path, sid)
        servo_after = next(g for g in load_signal_groups(self.db_path) if g["name"] == "Servo Drive")
        self.assertEqual([s["signal_name"] for s in servo_after["signals"]], ["M_U", "M_V"])

        delete_signal_group(self.db_path, gid)
        self.assertFalse(any(g["name"] == "Servo Drive" for g in load_signal_groups(self.db_path)))

        conns_map, wires_map = load_catalog_maps(self.db_path)
        cid, wid = next(iter(conns_map)), next(iter(wires_map))
        bundle = HarnessBundle(
            harness=Harness(dwg_no="DWG-9001", rev="A", title="Multi-Role Harness", length_m=1.5, tol_m=0.02),
            endpoints=[
                HarnessEndpoint(harness_id=1, designator="X1", connector_id=cid),
                HarnessEndpoint(harness_id=1, designator="X2", connector_id=cid),
            ],
            cables=[HarnessCable(harness_id=1, cable_key="W1", wire_id=wid)],
            connections=[
                HarnessConnection(
                    harness_id=1, seq=1, from_endpoint="X1", from_pin="1",
                    cable_key="W1", cable_core="1", to_endpoint="X2", to_pin="1", signal_name="CAN_H/SPARE_A",
                )
            ],
        )
        html_doc = render_continuity_html_form(bundle, conns_map, wires_map, include_script=False)
        self.assertIn("Multi-Role / Signal Group Reference", html_doc)
        self.assertIn("CAN_H/SPARE_A", html_doc)
        self.assertIn("CAN_H, SPARE_A", html_doc)

    def test_create_edit_and_copy_connector_and_wire_in_ui(self) -> None:
        with open_studio(self.db_path) as (ctrl, _, _):
            assert ctrl.admin_tabs is not None and ctrl.admin_tabs.catalog_view is not None
            cat_view = ctrl.admin_tabs.catalog_view

            # 1. Create new connector
            ctrl.admin_tabs.start_new_connector()
            cat_view.comp_conn_pn.value = "CONN-NEW-99"
            cat_view.comp_conn_alt_pn.value = "ALT-99A, ALT-99B"
            cat_view.comp_conn_name.value = "New 6-Pin Plug"
            cat_view.comp_conn_pins_cnt.value = "6"
            cat_view.comp_conn_cur_a.value = "7.5"
            ctrl.admin_tabs.save_connector(as_new=False)

            conns_map, _ = load_catalog_maps(self.db_path)
            created_c = next(c for c in conns_map.values() if c.part_number == "CONN-NEW-99")
            self.assertEqual((created_c.pin_count, created_c.alt_part_numbers), (6, ["ALT-99A", "ALT-99B"]))
            self.assertAlmostEqual(created_c.rated_current_a, 7.5)

            # 2. Edit existing connector in place
            cat_view.comp_conn_name.value = "Updated 6-Pin Plug"
            ctrl.admin_tabs.save_connector(as_new=False)
            self.assertEqual(load_catalog_maps(self.db_path)[0][created_c.id].name, "Updated 6-Pin Plug")

            # 3. Save as new copy
            cat_view.comp_conn_pn.value = "CONN-NEW-100"
            ctrl.admin_tabs.save_connector(as_new=True)
            conn_pns = {c.part_number for c in load_catalog_maps(self.db_path)[0].values()}
            self.assertTrue({"CONN-NEW-99", "CONN-NEW-100"}.issubset(conn_pns))

            # 4. Create & edit wire spec
            ctrl.admin_tabs.start_new_wire()
            cat_view.comp_wire_pn.value = "WIRE-NEW-55"
            cat_view.comp_wire_alt_pn.value = "W-ALT-55"
            cat_view.comp_wire_name.value = "New Shielded Quad"
            ctrl.admin_tabs.save_wire(as_new=False)

            created_w = next(w for w in load_catalog_maps(self.db_path)[1].values() if w.part_number == "WIRE-NEW-55")
            self.assertEqual(created_w.alt_part_numbers, ["W-ALT-55"])

            cat_view.comp_wire_name.value = "Updated Shielded Quad"
            ctrl.admin_tabs.save_wire(as_new=False)
            self.assertEqual(load_catalog_maps(self.db_path)[1][created_w.id].name, "Updated Shielded Quad")

    def test_reassign_signal_between_groups_enforces_current_limit(self) -> None:
        g_hi = upsert_signal_group(self.db_path, "Power", max_current_a=20.0)
        g_lo = upsert_signal_group(self.db_path, "Logic", max_current_a=1.0)
        sid = add_signal_to_group(self.db_path, g_hi, "MOTOR_V", typical_current_a=5.0)

        with self.assertRaises(ValueError):
            update_signal_definition(self.db_path, sid, "MOTOR_V", typical_current_a=5.0, group_id=g_lo)

        update_signal_definition(self.db_path, sid, "MOTOR_EN", typical_current_a=0.5, group_id=g_lo)
        grps = {g["name"]: [s["signal_name"] for s in g["signals"]] for g in load_signal_groups(self.db_path)}
        self.assertEqual((grps["Power"], grps["Logic"]), ([], ["MOTOR_EN"]))

    def test_manufacturing_overview_html_includes_ratings_drawing_and_bom(self) -> None:
        cspec1 = ConnectorSpec(id=100, part_number="CONN-J1", name="Host Plug", conn_type="Molex", subtype="male", pin_count=4, rated_current_a=5.0)
        cspec2 = ConnectorSpec(id=101, part_number="CONN-J2", name="Device Plug", conn_type="Molex", subtype="female", pin_count=4, rated_current_a=3.0)
        wspec1 = WireSpec(id=200, part_number="WIRE-W1", name="2C Power", gauge="0.5 mm2", wire_type="Multi-core", colors=["RD", "BK"], rated_current_a=4.5)

        bundle = HarnessBundle(
            harness=Harness(id=1, dwg_no="DWG-MFG-01", title="Servo & CAN Harness", rev="A", length_m=1.5, tol_m=0.02, notes="Route away from heat source"),
            endpoints=[
                HarnessEndpoint(id=10, harness_id=1, designator="J1", role=EndpointRole.SOURCE, connector_id=100, sort_order=1),
                HarnessEndpoint(id=11, harness_id=1, designator="J2", role=EndpointRole.ENDPOINT, connector_id=101, sort_order=2),
            ],
            cables=[HarnessCable(id=20, harness_id=1, cable_key="W1", wire_id=200, length_m=1.5, sort_order=1)],
            connections=[
                HarnessConnection(
                    id=30, harness_id=1, seq=1, signal_name="PWR_24V",
                    from_endpoint="J1", from_pin="1", cable_key="W1", cable_core="1", to_endpoint="J2", to_pin="1",
                ),
            ],
        )
        html_out = render_manufacturing_overview_html(
            bundle,
            connectors_by_id={100: cspec1, 101: cspec2},
            wires_by_id={200: wspec1},
            diagram_svg="<svg><text>Diagram</text></svg>",
        )
        for token in ("DWG-MFG-01", "Bill of Materials (BOM)", "PWR_24V", "5 A", "4.5 A", "<svg><text>Diagram</text></svg>"):
            self.assertIn(token, html_out)

    def test_unified_drawing_rev_formatting(self) -> None:
        self.assertEqual(format_drawing_rev_label("STD-PROD-1000", "A"), "STD-PROD-1000-RA")
        self.assertEqual(format_drawing_rev_label("STD-PROD-1000-RB", "B"), "STD-PROD-1000-RB")
        self.assertEqual(format_drawing_rev_label("TPL-PROD-0001", "A"), "TPL-PROD-0001-RA")
        self.assertNotIn("(Rev ", format_drawing_rev_label("STD-PROD-1000", "A"))

    def test_async_upload_coroutine_read_handled_and_rejects_non_images(self) -> None:
        with open_studio(self.db_path) as (ctrl, _, _):
            assert ctrl.admin_tabs is not None and ctrl.admin_tabs.catalog_view is not None
            cat_view = ctrl.admin_tabs.catalog_view
            upload_el = next(
                (el for el in walk_elems(cat_view.conn_builder_card) if getattr(el, "label", "") == "Upload Connector Image"),
                None,
            )
            self.assertIsNotNone(upload_el)
            assert upload_el is not None and callable(getattr(upload_el, "on_upload", None))
            cb = upload_el.on_upload

            # Non-image HTML payload is rejected and leaves state empty
            asyncio.run(cb(types.SimpleNamespace(name="evil.html", type="text/html", content=b"<html><script>alert(1)</script></html>")))
            self.assertEqual((ctrl.state.conn_img_blob, ctrl.state.conn_img_mime), (b"", ""))

            # Valid PNG provided via async file.read() coroutine is accepted and stored in session state
            png_payload = b"\x89PNG\r\n\x1a\n" + b"\x00" * 16

            async def _coro_bytes():
                return png_payload

            fake_file = types.SimpleNamespace(name="de9.png", content_type="image/png", read=_coro_bytes)
            asyncio.run(cb(types.SimpleNamespace(file=fake_file)))
            self.assertEqual((ctrl.state.conn_img_blob, ctrl.state.conn_img_mime, cat_view.comp_conn_img.value), (png_payload, "image/png", "de9.png"))

    def test_unified_signals_tab_groups_signals_filtering_and_row_selection(self) -> None:
        with open_studio(bootstrap=True) as (ctrl, db_file, _):
            assert ctrl.admin_tabs is not None and ctrl.admin_tabs.signals_view is not None
            sig_view = ctrl.admin_tabs.signals_view
            grp_tbl, sig_tbl = sig_view.grp_table, sig_view.sig_table

            self.assertEqual((len(grp_tbl.rows), len(sig_tbl.rows)), (6, 18))
            total_sigs = len(sig_tbl.rows)

            # Click a group row -> loads into Group editor
            picked_grp = grp_tbl.rows[0]
            grp_tbl.emit("row-click", types.SimpleNamespace(args={"row": {"id": picked_grp["id"]}}))
            self.assertEqual((ctrl.state.editing_group_id, sig_view.grp_name_inp.value), (picked_grp["id"], picked_grp["name"]))

            # Adding a signal into MULTIPLE groups and deleting one group preserves the shared signal
            g_can = upsert_signal_group(db_file, "CAN Bus", max_current_a=2.0, description="CAN lines")
            g_sig_a = next(r["id"] for r in grp_tbl.rows if r["name"] == "Signal A")
            add_signal_to_group(db_file, None, "CAN_SHARED", typical_current_a=0.5, group_ids=[g_sig_a, g_can])
            self.assertEqual({s["signal_name"]: s for s in load_signal_definitions(db_file)}["CAN_SHARED"]["group_names"], ["Signal A", "CAN Bus"])
            delete_signal_group(db_file, g_can)
            all_defs_after = {s["signal_name"]: s for s in load_signal_definitions(db_file)}
            self.assertIn("CAN_SHARED", all_defs_after)
            self.assertEqual(all_defs_after["CAN_SHARED"]["group_names"], ["Signal A"])
            delete_signal_definition(db_file, int(all_defs_after["CAN_SHARED"]["id"]))
            ctrl.admin_tabs.refresh_catalog_ui()

            # Search signals narrows to CAN_H / CAN_L
            fire_change(sig_view.sig_search_inp, "can_")
            self.assertEqual({r["signal_name"] for r in sig_tbl.rows}, {"CAN_H", "CAN_L"})

            # Filter by group == "Sensors & I/O"
            fire_change(sig_view.sig_search_inp, "")
            fire_change(sig_view.sig_grp_filter_sel, "Sensors & I/O")
            self.assertEqual({r["signal_name"] for r in sig_tbl.rows}, {"ENC_A", "ENC_B", "ENC_Z", "I_SENSE", "V_SENSE", "LIM_SW"})

            # Clicking a signal row loads it into the Signal editor
            picked_sig = sig_tbl.rows[0]
            sig_tbl.emit("row-click", types.SimpleNamespace(args={"row": {"id": picked_sig["id"]}}))
            self.assertEqual((ctrl.state.editing_signal_id, sig_view.sig_name_inp.value), (picked_sig["id"], picked_sig["signal_name"]))

            # Inline delete_signal opens confirmation modal (does NOT delete immediately)
            sig_tbl.emit("delete_signal", types.SimpleNamespace(args={"id": picked_sig["id"]}))
            self.assertEqual(ctrl.state.editing_signal_id, picked_sig["id"])

            confirm_btn = find_button(sig_view._del_dlg, "Delete Signal")
            self.assertIsNotNone(confirm_btn)
            assert confirm_btn is not None
            confirm_btn.click()

            self.assertIsNone(ctrl.state.editing_signal_id)
            ctrl.admin_tabs.clear_filters()
            self.assertEqual(len(sig_tbl.rows), total_sigs - 1)

    def test_catalog_pin_count_edit_reclick_revert_delete_guards_and_lazy_blobs(self) -> None:
        tiny_png = b"\x89PNG\r\n\x1a\n" + b"\x00" * 32
        with tempfile.TemporaryDirectory() as tmp:
            # 1. Catalog-only DB (without harness tables): create/delete + missing ID validation
            cat_only_db = Path(tmp) / "catalog_only.db"
            ensure_catalog_tables(cat_only_db)
            with sqlite3.connect(str(cat_only_db)) as conn:
                with self.assertRaises(ValueError):
                    upsert_connector(conn, "C-X", "Missing", "D-Sub", "male", ["1"], connector_id=999)
                with self.assertRaises(ValueError):
                    upsert_wire(conn, "W-X", "Missing", "0.25 mm2", "Single", ["BK"], wire_id=999)
            solo_cid = save_connector(cat_only_db, "CAT-C1", "Solo Conn", "Header", "male", ["1", "2"])
            solo_wid = save_wire(cat_only_db, "CAT-W1", "Solo Wire", "0.25 mm2", "Hookup", ["RD"])
            delete_connector(cat_only_db, solo_cid)
            delete_wire(cat_only_db, solo_wid)
            self.assertEqual(load_catalog_maps(cat_only_db), ({}, {}))

            # 2. Full DB: lazy blobs, Pin Count edit, custom pins, persisted modal PN, re-click revert, ref-delete guard
            db = Path(tmp) / "cat_v2.db"
            ensure_catalog_tables(db)
            cid_std = save_connector(db, "PN-4P", "Standard 4P", "Molex", "female", ["1", "2", "3", "4"], image_blob=tiny_png, image_mime="image/png")
            cid_custom = save_connector(db, "PN-TRS", "TRS Jack", "Audio", "male", ["T", "R", "S"])
            wid = save_wire(db, "WIRE-2C", "2C Cable", "0.25 mm2", "Multi-core", ["RD", "BK"], image_blob=tiny_png, image_mime="image/png")

            conns_nb, wires_nb = load_catalog_maps(db, include_blobs=False)
            self.assertEqual((conns_nb[cid_std].image_blob, wires_nb[wid].image_blob), (b"", b""))
            loaded_c, loaded_w = load_connector(db, cid_std), load_wire(db, wid)
            assert loaded_c is not None and loaded_w is not None
            self.assertEqual((loaded_c.image_blob, loaded_w.image_blob), (tiny_png, tiny_png))

            repo = HarnessRepository(db)
            repo.create_bundle(
                Harness(dwg_no="STD-PROD-2000", title="Ref Harness", rev="A"),
                endpoints=[HarnessEndpoint(harness_id=0, designator="X1", connector_id=cid_custom)],
                cables=[HarnessCable(harness_id=0, cable_key="W1", wire_id=wid)],
                connections=[],
            )
            with self.assertRaises(ValueError):
                delete_connector(db, cid_custom)
            with self.assertRaises(ValueError):
                delete_wire(db, wid)

            with open_studio(db) as (ctrl, _, _):
                assert ctrl.admin_tabs is not None and ctrl.admin_tabs.catalog_view is not None
                cat_view = ctrl.admin_tabs.catalog_view

                # Tab 3 uses Pin Count only (1..N) with no separate Pin Labels input or column
                self.assertFalse(hasattr(cat_view, "comp_conn_pins_csv"))
                self.assertNotIn("pins_str", [col["name"] for col in cat_view.conn_table.columns])
                cat_view._populate_connector_editor(cid_std)
                self.assertEqual(cat_view.comp_conn_pins_cnt.value, 4)
                cat_view.comp_conn_pins_cnt.value = 6
                cat_view.save_connector()
                updated_c = load_connector(db, cid_std)
                assert updated_c is not None
                self.assertEqual((updated_c.pin_count, updated_c.pins), (6, ["1", "2", "3", "4", "5", "6"]))

                # Existing custom-pin connectors still load with their pin count and save canonically as 1..N
                cat_view._populate_connector_editor(cid_custom)
                self.assertEqual(cat_view.comp_conn_pins_cnt.value, 3)
                cat_view.save_connector()
                updated_custom = load_connector(db, cid_custom)
                assert updated_custom is not None
                self.assertEqual(updated_custom.pins, ["1", "2", "3"])

                # Delete confirmation shows persisted DB PN, not unsaved typed input
                cat_view._populate_connector_editor(cid_std)
                cat_view.comp_conn_pn.value = "UNSAVED-TYPED-PN"
                cat_view._confirm_delete_selected_connector()
                modal_txt = " ".join(collect_texts(cat_view._del_dlg))
                self.assertIn("PN-4P", modal_txt)
                self.assertNotIn("UNSAVED-TYPED-PN", modal_txt)

                # Re-clicking same row after dedup window reloads & reverts unsaved edits
                cat_view.comp_conn_pn.value = "UNSAVED-AGAIN"
                with mock.patch("studio.state.time.monotonic", side_effect=[100.0, 100.05, 101.0]):
                    cat_view._on_conn_select(types.SimpleNamespace(args={"row": {"id": cid_std}}))
                    self.assertEqual(cat_view.comp_conn_pn.value, "PN-4P")
                    cat_view.comp_conn_pn.value = "STILL-DIRTY"
                    cat_view._on_conn_select(types.SimpleNamespace(args={"row": {"id": cid_std}}))
                    self.assertEqual(cat_view.comp_conn_pn.value, "STILL-DIRTY")
                    cat_view._on_conn_select(types.SimpleNamespace(args={"row": {"id": cid_std}}))
                    self.assertEqual(cat_view.comp_conn_pn.value, "PN-4P")

    def test_signals_group_delete_modal_cascade_reset_and_current_invariants(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            db = Path(tmp) / "sig_v2.db"
            ensure_catalog_tables(db)
            with self.assertRaises(ValueError):
                add_signal_to_group(db, group_id=9999, signal_name="ORPHAN_SIG", typical_current_a=0.5)

            g_temp = upsert_signal_group(db, "TempGroup", max_current_a=5.0, description="Temporary")
            g_low = upsert_signal_group(db, "LowCurrent", max_current_a=1.0, description="Low I")
            s_temp_id = add_signal_to_group(db, g_temp, "TEMP_SIG", typical_current_a=4.0)

            with self.assertRaises(ValueError):
                upsert_signal_group(db, "TempGroup", max_current_a=2.0, group_id=g_temp)
            with self.assertRaises(ValueError):
                upsert_signal_group(db, "LowCurrent", max_current_a=1.0, group_id=g_low, signals=["TEMP_SIG"])

            HarnessRepository(db)
            with open_studio(db) as (ctrl, _, _):
                assert ctrl.admin_tabs is not None and ctrl.admin_tabs.signals_view is not None
                sig_view = ctrl.admin_tabs.signals_view

                # Clearing all groups in _save_signal must NOT silently assign group[0]
                sig_view._clear_signal_editor()
                sig_view.sig_name_inp.value = "ORPHAN_SIG"
                sig_view.sig_grps_sel.value = []
                sig_view._save_signal()
                self.assertNotIn("ORPHAN_SIG", {s["signal_name"] for s in load_signal_definitions(db)})

                # Select TEMP_SIG, trigger group delete -> opens confirmation modal (not yet deleted)
                sig_view.sig_table.emit("row-click", types.SimpleNamespace(args={"row": {"id": s_temp_id}}))
                self.assertEqual(ctrl.state.editing_signal_id, s_temp_id)

                sig_view.grp_table.emit("delete_group", types.SimpleNamespace(args={"id": g_temp}))
                self.assertEqual(ctrl.state.editing_signal_id, s_temp_id)
                self.assertIn("TEMP_SIG", {s["signal_name"] for s in load_signal_definitions(db)})
                self.assertIn("TempGroup", " ".join(collect_texts(sig_view._del_dlg)))

                confirm_btn = find_button(sig_view._del_dlg, "Delete Group")
                self.assertIsNotNone(confirm_btn)
                assert confirm_btn is not None
                confirm_btn.click()

                # Cascade-pruned signal must clear stale editing_signal_id and reset editor chrome
                self.assertNotIn("TEMP_SIG", {s["signal_name"] for s in load_signal_definitions(db)})
                self.assertIsNone(ctrl.state.editing_signal_id)
                self.assertEqual((sig_view.sig_edit_badge.text, sig_view.save_sig_btn.text), ("New Signal", "Create Signal"))


if __name__ == "__main__":
    unittest.main()
