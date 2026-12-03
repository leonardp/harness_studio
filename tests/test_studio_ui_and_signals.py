"""Tests for main_page(), SQLite signal groups, UI state reset, and report reference tables."""

from __future__ import annotations

from pathlib import Path
import sqlite3
import sys
import tempfile
import unittest
from unittest import mock

from studio.catalog import (
    add_signal_to_group,
    delete_signal_definition,
    delete_signal_group,
    ensure_catalog_tables,
    load_catalog_maps,
    load_signal_groups,
    normalize_numeric_pins,
    update_signal_definition,
    upsert_connector,
    upsert_signal_group,
    upsert_wire,
)
from studio.reports import render_continuity_html_form
from studio.harness import (
    EndpointRole,
    Harness,
    HarnessBundle,
    HarnessCable,
    HarnessConnection,
    HarnessEndpoint,
    HarnessRepository,
)


from nicegui_stubs import DummyElem as _DummyElem, install_nicegui_stubs as _install_nicegui_stubs


class TestMainPageAndSignalGroups(unittest.TestCase):
    def setUp(self) -> None:
        _install_nicegui_stubs()
        self.tmp = tempfile.TemporaryDirectory()
        self.db_path = Path(self.tmp.name) / "test_harness.db"
        ensure_catalog_tables(self.db_path)
        with sqlite3.connect(str(self.db_path)) as conn:
            cid = upsert_connector(
                conn,
                "CONN-TEST-4F",
                "Test 4-Pin Connector",
                "Molex KK 254",
                "female",
                ["1", "2", "3", "4"],
                rated_current_a=3.5,
            )
            wid = upsert_wire(
                conn,
                "WIRE-TEST-4C",
                "Test 4-Core Cable",
                "0.25 mm2",
                "Multi-core",
                ["BN", "WH", "BU", "BK"],
                rated_current_a=2.5,
            )
            conn.commit()
        repo = HarnessRepository(self.db_path)
        hid = repo.upsert_harness(Harness(dwg_no="DWG-1001", title="Manual Test Harness", rev="A", cat_l1="Standard", cat_l2="Prod", length_m=0.5))
        repo.upsert_endpoint(HarnessEndpoint(harness_id=hid, designator="X1", connector_id=cid, role=EndpointRole.SOURCE, sort_order=1), pin_nums=["1", "2", "3", "4"])
        repo.upsert_endpoint(HarnessEndpoint(harness_id=hid, designator="X2", connector_id=cid, role=EndpointRole.ENDPOINT, sort_order=2), pin_nums=["1", "2", "3", "4"])
        repo.upsert_cable(HarnessCable(harness_id=hid, cable_key="W1", wire_id=wid, length_m=0.5, sort_order=1))
        repo.replace_connections_1to1(hid, 4, cable_key="W1", from_endpoint="X1", to_endpoint="X2")

    def tearDown(self) -> None:
        self.tmp.cleanup()

    def test_pin_normalization_and_current_rating_persistence(self) -> None:
        self.assertEqual(normalize_numeric_pins(["1", "2", "3"], 3), ["1", "2", "3"])
        self.assertEqual(normalize_numeric_pins([], 3), ["1", "2", "3"])
        conns, wires = load_catalog_maps(self.db_path)
        c = next(iter(conns.values()))
        w = next(iter(wires.values()))
        self.assertAlmostEqual(c.rated_current_a, 3.5)
        self.assertAlmostEqual(w.rated_current_a, 2.5)

    def test_signal_group_lifecycle_and_report_reference_table(self) -> None:
        gid = upsert_signal_group(
            self.db_path,
            name="Servo Drive",
            max_current_a=30.0,
            description="3-phase servo motor lines",
            signals=["M_U", "M_V"],
        )
        sid = add_signal_to_group(self.db_path, gid, "M_W", typical_current_a=15.0, notes="Phase W")
        update_signal_definition(self.db_path, sid, "M_W_OUT", typical_current_a=16.5, notes="Updated Phase W")

        groups = load_signal_groups(self.db_path)
        servo_grp = next((g for g in groups if g["name"] == "Servo Drive"), None)
        self.assertIsNotNone(servo_grp)
        assert servo_grp is not None
        self.assertEqual([s["signal_name"] for s in servo_grp["signals"]], ["M_U", "M_V", "M_W_OUT"])
        self.assertAlmostEqual(servo_grp["signals"][-1]["typical_current_a"], 16.5)

        delete_signal_definition(self.db_path, sid)
        groups_after_sig_del = load_signal_groups(self.db_path)
        servo_grp_after = next(g for g in groups_after_sig_del if g["name"] == "Servo Drive")
        self.assertEqual([s["signal_name"] for s in servo_grp_after["signals"]], ["M_U", "M_V"])

        delete_signal_group(self.db_path, gid)
        self.assertFalse(any(g["name"] == "Servo Drive" for g in load_signal_groups(self.db_path)))

        conns_map, wires_map = load_catalog_maps(self.db_path)
        cid = next(iter(conns_map))
        wid = next(iter(wires_map))
        bundle = HarnessBundle(
            harness=Harness(dwg_no="DWG-9001", rev="A", title="Multi-Role Harness", length_m=1.5, tol_m=0.02),
            endpoints=[
                HarnessEndpoint(harness_id=1, designator="X1", connector_id=cid),
                HarnessEndpoint(harness_id=1, designator="X2", connector_id=cid),
            ],
            cables=[HarnessCable(harness_id=1, cable_key="W1", wire_id=wid)],
            connections=[
                HarnessConnection(
                    harness_id=1,
                    seq=1,
                    from_endpoint="X1",
                    from_pin="1",
                    cable_key="W1",
                    cable_core="1",
                    to_endpoint="X2",
                    to_pin="1",
                    signal_name="CAN_H/SPARE_A",
                )
            ],
        )
        html_doc = render_continuity_html_form(bundle, conns_map, wires_map, include_script=False)
        self.assertIn("Multi-Role / Signal Group Reference", html_doc)
        self.assertIn("CAN_H/SPARE_A", html_doc)
        self.assertIn("CAN_H, SPARE_A", html_doc)

    def test_create_edit_and_copy_connector_and_wire_in_ui(self) -> None:
        import app as app_mod

        created_inputs: list[_DummyElem] = []
        created_numbers: list[_DummyElem] = []
        orig_input = app_mod.ui.input
        orig_number = app_mod.ui.number

        def _track_input(*a, **kw):
            el = orig_input(*a, **kw)
            created_inputs.append(el)
            return el

        def _track_number(*a, **kw):
            el = orig_number(*a, **kw)
            created_numbers.append(el)
            return el

        with (
            mock.patch.object(app_mod, "DEFAULT_DB_PATH", self.db_path),
            mock.patch.object(app_mod.ui, "input", side_effect=_track_input),
            mock.patch.object(app_mod.ui, "number", side_effect=_track_number),
        ):
            ctrl = app_mod.main_page()
            conn_pn = next(e for e in created_inputs if getattr(e, "placeholder", None) == "e.g. CONN-DE9-M")
            conn_alt = next(e for e in created_inputs if "AMP-1734248-1" in str(getattr(e, "placeholder", "")))
            conn_name = next(e for e in created_inputs if getattr(e, "placeholder", None) == "e.g. D-Sub DE-9 Male")
            conn_pins_cnt = next(e for e in created_numbers if e.value == 4)
            conn_cur_a = next(e for e in created_numbers if getattr(e, "label", "") == "Rated Current (A)")

            wire_pn = next(e for e in created_inputs if getattr(e, "placeholder", None) == "e.g. WIRE-4C-0.25")
            wire_alt = next(e for e in created_inputs if "LAPP-0026101" in str(getattr(e, "placeholder", "")))
            wire_name = next(e for e in created_inputs if getattr(e, "placeholder", None) == "e.g. 4-Core Sensor Cable")

            # 1. Create new connector
            ctrl.admin_tabs.start_new_connector()
            conn_pn.value = "CONN-NEW-99"
            conn_alt.value = "ALT-99A, ALT-99B"
            conn_name.value = "New 6-Pin Plug"
            conn_pins_cnt.value = "6"
            conn_cur_a.value = "7.5"
            ctrl.admin_tabs.save_connector(as_new=False)

            conns_map, _ = load_catalog_maps(self.db_path)
            created_c = next(c for c in conns_map.values() if c.part_number == "CONN-NEW-99")
            self.assertEqual(created_c.pin_count, 6)
            self.assertAlmostEqual(created_c.rated_current_a, 7.5)
            self.assertEqual(created_c.alt_part_numbers, ["ALT-99A", "ALT-99B"])

            # 2. Edit existing connector in place
            conn_name.value = "Updated 6-Pin Plug"
            ctrl.admin_tabs.save_connector(as_new=False)
            conns_map, _ = load_catalog_maps(self.db_path)
            self.assertEqual(conns_map[created_c.id].name, "Updated 6-Pin Plug")

            # 3. Save as new copy
            conn_pn.value = "CONN-NEW-100"
            ctrl.admin_tabs.save_connector(as_new=True)
            conns_map, _ = load_catalog_maps(self.db_path)
            self.assertIn("CONN-NEW-99", {c.part_number for c in conns_map.values()})
            self.assertIn("CONN-NEW-100", {c.part_number for c in conns_map.values()})

            # 4. Create & edit wire spec
            ctrl.admin_tabs.start_new_wire()
            wire_pn.value = "WIRE-NEW-55"
            wire_alt.value = "W-ALT-55"
            wire_name.value = "New Shielded Quad"
            ctrl.admin_tabs.save_wire(as_new=False)

            _, wires_map = load_catalog_maps(self.db_path)
            created_w = next(w for w in wires_map.values() if w.part_number == "WIRE-NEW-55")
            self.assertEqual(created_w.alt_part_numbers, ["W-ALT-55"])

            wire_name.value = "Updated Shielded Quad"
            ctrl.admin_tabs.save_wire(as_new=False)
            _, wires_map = load_catalog_maps(self.db_path)
            self.assertEqual(wires_map[created_w.id].name, "Updated Shielded Quad")


    def test_reassign_signal_between_groups_enforces_current_limit(self) -> None:
        from studio.catalog import update_signal_definition

        g_hi = upsert_signal_group(self.db_path, "Power", max_current_a=20.0)
        g_lo = upsert_signal_group(self.db_path, "Logic", max_current_a=1.0)
        sid = add_signal_to_group(self.db_path, g_hi, "MOTOR_V", typical_current_a=5.0)

        with self.assertRaises(ValueError):
            update_signal_definition(self.db_path, sid, "MOTOR_V", typical_current_a=5.0, group_id=g_lo)

        update_signal_definition(self.db_path, sid, "MOTOR_EN", typical_current_a=0.5, group_id=g_lo)
        grps = {g["name"]: [s["signal_name"] for s in g["signals"]] for g in load_signal_groups(self.db_path)}
        self.assertEqual(grps["Power"], [])
        self.assertEqual(grps["Logic"], ["MOTOR_EN"])

    def test_top_tabs_has_five_unified_admin_tabs(self) -> None:
        from studio.views.tabs import AppTabs, build_top_tabs

        class _Col:
            def __enter__(self):
                return self
            def __exit__(self, *_a):
                return False
            def classes(self, *_a, **_kw):
                return self

        class _TabElem:
            def __init__(self, text: str = "") -> None:
                self.text = text
            def classes(self, *_a, **_kw):
                return self
            def props(self, *_a, **_kw):
                return self

        created_tabs: list[str] = []

        def _fake_tab(label: str = "", **_kw):
            created_tabs.append(label)
            return _TabElem(label)

        with mock.patch.object(
            sys.modules["nicegui"].ui,
            "tabs",
            side_effect=lambda *_a, **_kw: _Col(),
        ), mock.patch.object(
            sys.modules["nicegui"].ui,
            "tab",
            side_effect=_fake_tab,
        ):
            _tabs_bar, tabs = build_top_tabs(_Col())

        self.assertIsInstance(tabs, AppTabs)
        self.assertEqual(
            created_tabs,
            ["1. Harnesses", "2. Harness Builder", "3. Connectors", "4. Wires", "5. Signals"],
        )
        self.assertIn("Connectors", tabs.connectors.text)
        self.assertIn("Wires", tabs.wires.text)
        self.assertIn("Signals", tabs.signals.text)

    def test_manufacturing_overview_html_includes_ratings_drawing_and_bom(self) -> None:
        from studio.reports import render_manufacturing_overview_html
        from studio.harness import (
            HarnessBundle,
            Harness,
            HarnessEndpoint,
            HarnessCable,
            HarnessConnection,
            EndpointRole,
            ConnectorSpec,
            WireSpec,
        )

        cspec1 = ConnectorSpec(id=100, part_number="CONN-J1", name="Host Plug", conn_type="Molex", subtype="male", pin_count=4, rated_current_a=5.0)
        cspec2 = ConnectorSpec(id=101, part_number="CONN-J2", name="Device Plug", conn_type="Molex", subtype="female", pin_count=4, rated_current_a=3.0)
        wspec1 = WireSpec(id=200, part_number="WIRE-W1", name="2C Power", gauge="0.5 mm2", wire_type="Multi-core", wirecount=2, rated_current_a=4.5)

        bundle = HarnessBundle(
            harness=Harness(
                id=1,
                dwg_no="DWG-MFG-01",
                title="Servo & CAN Harness",
                rev="A",
                length_m=1.5,
                tol_m=0.02,
                notes="Route away from heat source",
            ),
            endpoints=[
                HarnessEndpoint(id=10, harness_id=1, designator="J1", role=EndpointRole.SOURCE, connector_id=100, sort_order=1),
                HarnessEndpoint(id=11, harness_id=1, designator="J2", role=EndpointRole.ENDPOINT, connector_id=101, sort_order=2),
            ],
            cables=[
                HarnessCable(id=20, harness_id=1, cable_key="W1", wire_id=200, length_m=1.5, sort_order=1),
            ],
            connections=[
                HarnessConnection(
                    id=30,
                    harness_id=1,
                    seq=1,
                    signal_name="PWR_24V",
                    from_endpoint="J1",
                    from_pin="1",
                    cable_key="W1",
                    cable_core="1",
                    to_endpoint="J2",
                    to_pin="1",
                ),
            ],
        )
        html_out = render_manufacturing_overview_html(
            bundle,
            connectors_by_id={100: cspec1, 101: cspec2},
            wires_by_id={200: wspec1},
            diagram_svg="<svg><text>Diagram</text></svg>",
        )
        self.assertIn("DWG-MFG-01", html_out)
        self.assertIn("Bill of Materials (BOM)", html_out)
        self.assertIn("PWR_24V", html_out)
        self.assertIn("5 A", html_out)
        self.assertIn("4.5 A", html_out)
        self.assertIn("<svg><text>Diagram</text></svg>", html_out)

    def test_unified_drawing_rev_formatting_and_readonly_field(self) -> None:
        import re as _re
        from studio.harness import format_drawing_rev_label
        self.assertEqual(format_drawing_rev_label("STD/PROD-1000", "A"), "STD/PROD-1000-RA")
        self.assertEqual(format_drawing_rev_label("STD/PROD-1000-RB", "B"), "STD/PROD-1000-RB")
        self.assertEqual(format_drawing_rev_label("TPL/PROD-0001", "A"), "TPL/PROD-0001-RA")
        self.assertNotIn("(Rev ", format_drawing_rev_label("STD/PROD-1000", "A"))
        app_src = (Path(__file__).resolve().parent.parent / "studio" / "views" / "builder_tab.py").read_text(encoding="utf-8")
        self.assertIn('dwg_rev_inp = ui.input("Drawing / Rev")', app_src)
        self.assertIn("readonly", app_src)
        self.assertIsNone(_re.search(r"\b(dwg_inp|rev_inp)\b", app_src))





    def test_async_upload_coroutine_read_handled(self) -> None:
        import asyncio
        import types
        import app as app_mod

        captured: dict[str, object] = {}
        orig_upload = sys.modules["nicegui"].ui.upload

        def _capture_upload(*a, **kw):
            el = orig_upload(*a, **kw)
            if "on_upload" in kw:
                captured[kw.get("label", "upload")] = kw["on_upload"]
            return el

        sys.modules["nicegui"].ui.upload = _capture_upload
        try:
            with mock.patch.object(app_mod, "DEFAULT_DB_PATH", self.db_path):
                app_mod.main_page()
        finally:
            sys.modules["nicegui"].ui.upload = orig_upload

        async def _coro_bytes():
            return b"\x89PNG\r\n\x1a\nfake-png-data"

        fake_file = types.SimpleNamespace(name="de9.png", content_type="image/png", read=_coro_bytes)
        fake_event = types.SimpleNamespace(file=fake_file)
        cb = captured.get("Upload Connector Image")
        self.assertIsNotNone(cb)
        asyncio.run(cb(fake_event))



    def test_unified_signals_tab_groups_signals_filtering_and_row_selection(self) -> None:
        import sys
        import types
        from bootstrap import bootstrap_all

        with tempfile.TemporaryDirectory() as tmp:
            db_file = Path(tmp) / "signals_nav.db"
            bootstrap_all(db_file)

            ui_mod = sys.modules["nicegui"].ui
            created_tables = []
            created_inputs = []
            created_selects = []
            orig_table = ui_mod.table
            orig_input = ui_mod.input
            orig_select = ui_mod.select

            def _cap_table(*a, **kw):
                el = orig_table(*a, **kw)
                el._events = {}
                orig_on = el.on

                def _rec_on(ev_name, handler, *_oa, **_okw):
                    el._events[ev_name] = handler
                    return orig_on(ev_name, handler, *_oa, **_okw)

                el.on = _rec_on
                created_tables.append(el)
                return el

            def _cap_input(*a, **kw):
                el = orig_input(*a, **kw)
                created_inputs.append(el)
                return el

            def _cap_select(*a, **kw):
                el = orig_select(*a, **kw)
                created_selects.append(el)
                return el

            import app as app_mod

            ui_mod.table = _cap_table
            ui_mod.input = _cap_input
            ui_mod.select = _cap_select
            try:
                with mock.patch.object(app_mod, "DEFAULT_DB_PATH", db_file):
                    ctrl = app_mod.main_page()

                    # Locate unified Tab 5 Signal Groups table & Signals table
                    grp_tbl = next(t for t in created_tables if any(c["name"] == "signal_count" for c in t.columns))
                    sig_tbl = next(t for t in created_tables if any(c["name"] == "signal_name" for c in t.columns))

                    self.assertEqual(len(grp_tbl.rows), 6)
                    total_sigs = len(sig_tbl.rows)
                    self.assertEqual(total_sigs, 18)

                    # Click a group row -> loads into Group editor
                    picked_grp = grp_tbl.rows[0]
                    grp_tbl._events["row-click"](types.SimpleNamespace(args={"row": {"id": picked_grp["id"]}}))
                    self.assertEqual(ctrl.state.editing_group_id, picked_grp["id"])
                    grp_name_inp = next(i for i in created_inputs if getattr(i, "label", "") == "Group Name")
                    self.assertEqual(grp_name_inp.value, picked_grp["name"])

                    # Test adding a signal into MULTIPLE groups and deleting one group preserves the shared signal
                    from studio.catalog import add_signal_to_group, delete_signal_group, load_signal_definitions, upsert_signal_group
                    g_can = upsert_signal_group(db_file, "CAN Bus", max_current_a=2.0, description="CAN lines")
                    g_sig_a = next(r["id"] for r in grp_tbl.rows if r["name"] == "Signal A")
                    add_signal_to_group(db_file, None, "CAN_SHARED", typical_current_a=0.5, group_ids=[g_sig_a, g_can])
                    all_defs = {s["signal_name"]: s for s in load_signal_definitions(db_file)}
                    self.assertEqual(all_defs["CAN_SHARED"]["group_names"], ["Signal A", "CAN Bus"])
                    delete_signal_group(db_file, g_can)
                    all_defs_after = {s["signal_name"]: s for s in load_signal_definitions(db_file)}
                    self.assertIn("CAN_SHARED", all_defs_after)
                    self.assertEqual(all_defs_after["CAN_SHARED"]["group_names"], ["Signal A"])
                    delete_signal_definition(db_file, int(all_defs_after["CAN_SHARED"]["id"]))
                    ctrl.admin_tabs.refresh_catalog_ui()

                    # Search signals narrows to CAN_H / CAN_L
                    sig_search = next(i for i in created_inputs if getattr(i, "label", "") == "Search Signals")
                    sig_search.value = "can_"
                    for cb in sig_search._change_cbs:
                        cb(types.SimpleNamespace(value="can_"))
                    self.assertEqual({r["signal_name"] for r in sig_tbl.rows}, {"CAN_H", "CAN_L"})

                    # Filter by group == "Sensors & I/O"
                    sig_search.value = ""
                    for cb in sig_search._change_cbs:
                        cb(types.SimpleNamespace(value=""))
                    grp_filt = next(s for s in created_selects if getattr(s, "label", "") == "Filter Group")
                    grp_filt.value = "Sensors & I/O"
                    for cb in grp_filt._change_cbs:
                        cb(types.SimpleNamespace(value="Sensors & I/O"))
                    self.assertEqual(
                        {r["signal_name"] for r in sig_tbl.rows},
                        {"ENC_A", "ENC_B", "ENC_Z", "I_SENSE", "V_SENSE", "LIM_SW"},
                    )

                    # Clicking a signal row loads it into the Signal editor
                    picked_sig = sig_tbl.rows[0]
                    sig_tbl._events["row-click"](types.SimpleNamespace(args={"row": {"id": picked_sig["id"]}}))
                    self.assertEqual(ctrl.state.editing_signal_id, picked_sig["id"])
                    sig_name_inp = next(i for i in created_inputs if getattr(i, "label", "") == "Signal Name")
                    self.assertEqual(sig_name_inp.value, picked_sig["signal_name"])

                    # Inline delete_signal removes the signal and clears the editor
                    sig_tbl._events["delete_signal"](types.SimpleNamespace(args={"id": picked_sig["id"]}))
                    self.assertIsNone(ctrl.state.editing_signal_id)
                    ctrl.admin_tabs.clear_filters()
                    self.assertEqual(len(sig_tbl.rows), total_sigs - 1)
            finally:
                ui_mod.table = orig_table
                ui_mod.input = orig_input
                ui_mod.select = orig_select


if __name__ == "__main__":
    unittest.main()
