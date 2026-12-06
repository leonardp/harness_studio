"""Tests for Tab 1 (Harnesses) & Tab 2 (Harness Builder) UI workflows and DraftHarness staging."""

import tempfile
from pathlib import Path
import unittest

from bootstrap import bootstrap_all
from studio.catalog import load_catalog_maps
from studio.harness import HarnessRepository


class TestBuilderAndHarnessesUI(unittest.TestCase):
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
                    from studio.harness import DraftHarness
                    self.assertIsInstance(ctrl.state.draft_harness, DraftHarness)
                    self.assertEqual(ctrl.state.draft_harness.bundle.connections[0].resistor_ohm, 120.0)
                    self.assertEqual(ctrl.state.draft_harness.bundle.connections[0].resistor_pn, "RC0603FR-07120RL")
                    orig_db = ctrl.repo.load_bundle(orig_hid)
                    assert orig_db is not None
                    self.assertIsNone(orig_db.connections[0].resistor_ohm)

                    # Open again via the resistor badge and remove it from the draft
                    edit_r_btn = next(b for b in buttons if "120 Ω" in b.text and not b.deleted)
                    buttons.clear()
                    edit_r_btn.click()
                    rm_r_btn = next(b for b in buttons if b.text == "Remove Resistor")
                    rm_r_btn.click()

                    self.assertIsNone(ctrl.state.draft_harness.bundle.connections[0].resistor_ohm)
                    self.assertEqual(ctrl.state.draft_harness.bundle.connections[0].resistor_pn, "")
            finally:
                ui_mod.button = orig_btn
                ui_mod.input = orig_inp
                ui_mod.number = orig_num

    def test_quick_add_select_options_update_does_not_recurse_under_nicegui_choice_semantics(self):
        """Reproduce NiceGUI ChoiceElement._update_options -> value change -> handler dispatch without RecursionError."""
        import sys
        from unittest import mock
        from nicegui_stubs import ReactiveSelect, install_nicegui_stubs

        install_nicegui_stubs()
        ui_mod = sys.modules["nicegui"].ui

        created_selects: list[ReactiveSelect] = []
        orig_select = ui_mod.select

        def _reactive_select(options=None, value=None, **_kw):
            el = ReactiveSelect(options=options, value=value, validate_on_update=True, **_kw)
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

    def test_builder_form_reload_direct_svg_and_clear_filters(self):
        """Verify pin clamping, direct-wire SVG layout, reactive form reload, signal group creation, and filter reset."""
        import sys
        import xml.etree.ElementTree as ET
        from unittest import mock
        from nicegui_stubs import DummyElem, ReactiveSelect, install_nicegui_stubs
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
            db_file = Path(tmp) / "builder_reg.db"
            res = bootstrap_all(db_file)
            repo = HarnessRepository(db_file)
            conns_map, wires_map = load_catalog_maps(db_file)

            # 2. Direct inter-connector wire (cable_key="") places X2 in column 2, not column 0
            first_cid = next(iter(conns_map))
            dir_bundle = HarnessBundle(
                harness=Harness(id=99, dwg_no="STD-PROD-1999", title="Direct Resistor Wire", rev="A"),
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

            # 3. Reactive reload_form_fields preserves template Rev A without clobbering, and open_active_in_builder stages a clean draft
            install_nicegui_stubs()
            ui_mod = sys.modules["nicegui"].ui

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
                    # TPL-PROD-0003 is loaded initially (id=3) with Rev A
                    self.assertEqual(ctrl.state.dwg_no, "TPL-PROD-0003")
                    self.assertEqual(ctrl.state.rev, "A")

                    # Start a draft, then open_active_in_builder() must stage a clean draft copy of TPL-PROD-0002
                    ctrl.builder_tab.create_new_harness()
                    self.assertIsNotNone(ctrl.state.draft_harness)
                    ctrl.harnesses_tab.table.selected = [{"id": int(res["templates"]["TPL-PROD-0002"])}]
                    ctrl.builder_tab.open_active_in_builder()
                    from studio.harness import DraftHarness
                    self.assertIsInstance(ctrl.state.draft_harness, DraftHarness)
                    self.assertEqual(ctrl.state.draft_harness.source_harness_id, int(res["templates"]["TPL-PROD-0002"]))
                    self.assertFalse(ctrl.state.draft_harness.dirty)
                    self.assertEqual(ctrl.state.dwg_no, "TPL-PROD-0002")
                    self.assertEqual(ctrl.state.rev, "A")

                    # 4. Admin Signals tab: creating a new group adds it cleanly and selects it for editing
                    grp_name_inp = next(i for i in created_inputs if getattr(i, "label", "") == "Group Name")
                    grp_name_inp.value = "High Voltage"
                    save_grp_btn = next(b for b in created_buttons if b.text == "Create Group")
                    save_grp_btn.click()
                    self.assertIn("High Voltage", [g["name"] for g in load_signal_groups(db_file)])
                    self.assertIsNotNone(ctrl.state.editing_group_id)

                    # 5. HarnessesTab clear_filters clears graph links/loops and refreshes cleanly once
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
            tpl2_id = int(res["templates"]["TPL-PROD-0002"])

            orig_before = repo.load_bundle(tpl2_id)
            assert orig_before is not None
            orig_ep_count = len(orig_before.endpoints)
            orig_cab_count = len(orig_before.cables)
            orig_conn_count = len(orig_before.connections)

            import app as app_mod

            with mock.patch.object(app_mod, "DEFAULT_DB_PATH", db_file):
                ctrl = app_mod.main_page()
                self.assertTrue(ctrl.builder_tab.load_harness_as_draft(tpl2_id))
                self.assertEqual(ctrl.state.draft_harness.source_harness_id, tpl2_id)
                self.assertFalse(ctrl.state.draft_harness.dirty)

                # Perform heavy builder edits: add endpoint, add cable, add loop, add resistor
                ctrl.builder_tab.add_extra_endpoint()
                ctrl.builder_tab.add_cable()
                self.assertTrue(ctrl.builder_tab.add_loop_row(endpoint="X1", pin_a="4", pin_b="6", signal_name="DTR_DSR"))
                self.assertTrue(
                    ctrl.builder_tab.set_row_resistor(
                        1, resistor_ohm="120", resistor_tol_pct=1.0, resistor_power_w=0.25, resistor_pn="RC0603FR-07120RL"
                    )
                )
                self.assertTrue(ctrl.state.draft_harness.dirty)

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
                self.assertEqual(len(ctrl.state.draft_harness.bundle.endpoints), orig_ep_count + 2)
                self.assertTrue(ctrl.builder_tab.discard_draft_changes())
                self.assertEqual(len(ctrl.state.draft_harness.bundle.endpoints), orig_ep_count + 1)
                self.assertFalse(ctrl.state.draft_harness.dirty)

    def test_ui_export_zip_from_builder_draft(self):
        import io
        import zipfile
        from unittest import mock
        from nicegui_stubs import install_nicegui_stubs

        install_nicegui_stubs()
        with tempfile.TemporaryDirectory() as tmp:
            db_file = Path(tmp) / "ui_zip.db"
            res = bootstrap_all(db_file)
            tpl1_id = int(res["templates"]["TPL-PROD-0001"])

            import app as app_mod

            with mock.patch.object(app_mod, "DEFAULT_DB_PATH", db_file):
                ctrl = app_mod.main_page()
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

    def test_alphabetic_revision_naming_for_templates_and_drawings(self):
        from unittest import mock
        from nicegui_stubs import install_nicegui_stubs
        from studio.harness import Harness, next_revision_label, normalize_alpha_revision

        self.assertEqual(normalize_alpha_revision("a"), "A")
        self.assertEqual(normalize_alpha_revision("1"), "A")
        self.assertEqual(next_revision_label("A"), "B")
        self.assertEqual(next_revision_label("Z"), "AA")

        install_nicegui_stubs()
        with tempfile.TemporaryDirectory() as tmp:
            db_file = Path(tmp) / "alpha_revs.db"
            res = bootstrap_all(db_file)
            repo = HarnessRepository(db_file)

            # Bootstrapped templates are TPL-PROD-0001..0003 at rev A
            self.assertEqual(sorted(res["templates"].keys()), ["TPL-PROD-0001", "TPL-PROD-0002", "TPL-PROD-0003"])
            tpl1_id = int(res["templates"]["TPL-PROD-0001"])
            b1 = repo.load_bundle(tpl1_id)
            assert b1 is not None
            self.assertEqual((b1.harness.dwg_no, b1.harness.rev), ("TPL-PROD-0001", "A"))

            repo.upsert_harness(Harness(dwg_no="TPL-PROD-0009", title="Canonical Template", rev="A", cat_l1="Template", cat_l2="Production"))
            self.assertEqual(repo.next_revision_for_base("TPL-PROD-0009", "A"), "B")

            # Builder UI: new Template saves as TPL-PROD-0004 (Rev A), then revises to -RB and -RC
            import app as app_mod

            with mock.patch.object(app_mod, "DEFAULT_DB_PATH", db_file):
                ctrl = app_mod.main_page()
                ctrl.builder_tab.create_new_harness(cat_l1="Template", cat_l2="Production")
                self.assertEqual(ctrl.state.dwg_no, "TPL-PROD-0004")
                self.assertEqual(ctrl.state.rev, "A")

                new_tpl_id = ctrl.builder_tab.save_builder_as_new_drawing()
                assert new_tpl_id is not None
                saved_tpl = repo.load_bundle(int(new_tpl_id))
                assert saved_tpl is not None
                self.assertEqual((saved_tpl.harness.dwg_no, saved_tpl.harness.rev), ("TPL-PROD-0004", "A"))

                rev_b_id = ctrl.builder_tab.commit_new_revision()
                assert rev_b_id is not None
                rev_b = repo.load_bundle(int(rev_b_id))
                assert rev_b is not None
                self.assertEqual((rev_b.harness.dwg_no, rev_b.harness.rev), ("TPL-PROD-0004-RB", "B"))

                rev_c_id = ctrl.builder_tab.commit_new_revision()
                assert rev_c_id is not None
                rev_c = repo.load_bundle(int(rev_c_id))
                assert rev_c is not None
                self.assertEqual((rev_c.harness.dwg_no, rev_c.harness.rev), ("TPL-PROD-0004-RC", "C"))

    def test_harnesses_tab_filter_by_single_and_multiple_connectors(self):
        from unittest import mock
        from nicegui_stubs import install_nicegui_stubs

        install_nicegui_stubs()
        with tempfile.TemporaryDirectory() as tmp:
            db_file = Path(tmp) / "conn_filter.db"
            res = bootstrap_all(db_file)
            repo = HarnessRepository(db_file)
            conns_map, _wires = load_catalog_maps(db_file)
            cid_by_pn = {c.part_number: cid for cid, c in conns_map.items()}

            de9_m = cid_by_pn["CONN-DE9-M"]
            de9_f = cid_by_pn["CONN-DE9-F"]
            banana_rd = cid_by_pn["CONN-BANANA-4MM-RD"]
            kk254_f = cid_by_pn["CONN-KK254-4F"]

            # Repository single-query connector_ids_by_harness check
            by_h = repo.connector_ids_by_harness()
            self.assertEqual(by_h[int(res["templates"]["TPL-PROD-0001"])], {kk254_f})
            self.assertEqual(by_h[int(res["templates"]["TPL-PROD-0002"])], {de9_m, de9_f})
            self.assertIn(banana_rd, by_h[int(res["templates"]["TPL-PROD-0003"])])

            import app as app_mod

            with mock.patch.object(app_mod, "DEFAULT_DB_PATH", db_file):
                ctrl = app_mod.main_page()
                ht = ctrl.harnesses_tab
                self.assertEqual({r["dwg_no"] for r in ht.table.rows}, {"TPL-PROD-0001", "TPL-PROD-0002", "TPL-PROD-0003"})

                # Single connector filter: DE-9 Male matches TPL-PROD-0002 and TPL-PROD-0003
                ht.f_conn_sel.value = [de9_m]
                ht.refresh()
                self.assertEqual({r["dwg_no"] for r in ht.table.rows}, {"TPL-PROD-0002", "TPL-PROD-0003"})

                # Multi-connector filter (AND): DE-9 Male + Red Banana narrows to TPL-PROD-0003 only
                ht.f_conn_sel.value = [de9_m, banana_rd]
                ht.refresh()
                self.assertEqual([r["dwg_no"] for r in ht.table.rows], ["TPL-PROD-0003"])

                # Disjoint connectors return no rows
                ht.f_conn_sel.value = [de9_m, kk254_f]
                ht.refresh()
                self.assertEqual(ht.table.rows, [])

                # clear_filters resets f_conn_sel and restores all rows
                ht.clear_filters()
                self.assertEqual(ht.f_conn_sel.value, [])
                self.assertEqual(len(ht.table.rows), 3)

    def test_newest_revisions_toggle_no_auto_switch_on_row_click_and_catalog_column_order(self):
        import sys
        import types
        from unittest import mock
        from nicegui_stubs import install_nicegui_stubs
        from studio.harness import Harness, filter_newest_revisions

        # Unit check for filter_newest_revisions (including TPL-PROD-0001 vs -RB and Z vs AA)
        h_list = [
            Harness(id=5, dwg_no="STD-PROD-1000-RAA", title="AA", rev="AA"),
            Harness(id=4, dwg_no="STD-PROD-1000-RZ", title="Z", rev="Z"),
            Harness(id=3, dwg_no="TPL-PROD-0001-RB", title="TPL B", rev="B"),
            Harness(id=2, dwg_no="TPL-PROD-0001", title="TPL A", rev="A"),
            Harness(id=1, dwg_no="STD-PROD-1001", title="Solo", rev="A"),
        ]
        newest = filter_newest_revisions(h_list)
        self.assertEqual([h.dwg_no for h in newest], ["STD-PROD-1000-RAA", "TPL-PROD-0001-RB", "STD-PROD-1001"])

        install_nicegui_stubs()
        ui_mod = sys.modules["nicegui"].ui
        created_tables = []
        created_tabs = []
        orig_table = ui_mod.table
        orig_tabs = ui_mod.tabs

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

        def _cap_tabs(*a, **kw):
            el = orig_tabs(*a, **kw)
            created_tabs.append(el)
            return el

        with tempfile.TemporaryDirectory() as tmp:
            db_file = Path(tmp) / "v178_ui.db"
            res = bootstrap_all(db_file)
            repo = HarnessRepository(db_file)
            tpl1_id = int(res["templates"]["TPL-PROD-0001"])
            tpl2_id = int(res["templates"]["TPL-PROD-0002"])

            # Create Rev B and Rev C of TPL-PROD-0001
            repo.upsert_harness(Harness(dwg_no="TPL-PROD-0001-RB", title="Daisy Rev B", rev="B", cat_l1="Template", cat_l2="Production"))
            repo.upsert_harness(Harness(dwg_no="TPL-PROD-0001-RC", title="Daisy Rev C", rev="C", cat_l1="Template", cat_l2="Production"))

            import app as app_mod

            ui_mod.table = _cap_table
            ui_mod.tabs = _cap_tabs
            try:
                with mock.patch.object(app_mod, "DEFAULT_DB_PATH", db_file):
                    ctrl = app_mod.main_page()
                    ht = ctrl.harnesses_tab
                    top_tabs_el = created_tabs[0]
                    initial_tab = top_tabs_el.value

                    # By default, all 5 rows (including Rev A, B, C of TPL-PROD-0001) are shown
                    self.assertEqual(len(ht.table.rows), 5)

                    # Toggle "Newest revisions only" ON -> only Rev C for TPL-PROD-0001 plus TPL-PROD-0002 & 0003
                    ht.newest_rev_sw.value = True
                    ht.refresh()
                    shown_dwgs = {r["dwg_no"] for r in ht.table.rows}
                    self.assertEqual(shown_dwgs, {"TPL-PROD-0001-RC", "TPL-PROD-0002", "TPL-PROD-0003"})

                    # clear_filters resets the toggle and shows all 5 rows again
                    ht.clear_filters()
                    self.assertFalse(ht.newest_rev_sw.value)
                    self.assertEqual(len(ht.table.rows), 5)

                    # Clicking a row in Tab 1 selects that harness but does NOT switch to Builder tab
                    row_click_cb = ht.table._events.get("row-click")
                    self.assertIsNotNone(row_click_cb)
                    row_click_cb(types.SimpleNamespace(args={"row": {"id": tpl2_id}}))
                    self.assertEqual(ctrl.state.harness_id, tpl2_id)
                    self.assertEqual(top_tabs_el.value, initial_tab)

                    # Tab 3 (Connectors) and Tab 4 (Wires) tables put Name first and PN/Alt PN last
                    conn_tbl = next(t for t in created_tables if any(c["name"] == "conn_type" for c in t.columns))
                    wire_tbl = next(t for t in created_tables if any(c["name"] == "gauge" for c in t.columns))
                    conn_col_names = [c["name"] for c in conn_tbl.columns]
                    wire_col_names = [c["name"] for c in wire_tbl.columns]
                    self.assertEqual(conn_col_names[0], "name")
                    self.assertEqual(conn_col_names[-2:], ["part_number", "alt_part_numbers_str"])
                    self.assertEqual(wire_col_names[0], "name")
                    self.assertEqual(wire_col_names[-2:], ["part_number", "alt_part_numbers_str"])
                    self.assertNotEqual(tpl1_id, tpl2_id)
            finally:
                ui_mod.table = orig_table
                ui_mod.tabs = orig_tabs

    def test_clearing_signal_on_template_clears_labels_in_preview_and_saved_drawing(self):
        import sys
        import types
        from unittest import mock
        from nicegui_stubs import install_nicegui_stubs
        from studio.diagram import render_harness_diagram_svg
        from studio.harness import pin_signal_lookup
        from studio.report_service import store_draft_preview

        install_nicegui_stubs()
        ui_mod = sys.modules["nicegui"].ui
        created_selects = []
        orig_select = ui_mod.select

        def _cap_select(*a, **kw):
            el = orig_select(*a, **kw)
            created_selects.append(el)
            return el

        with tempfile.TemporaryDirectory() as tmp:
            db_file = Path(tmp) / "clear_sig_tpl.db"
            res = bootstrap_all(db_file)
            repo = HarnessRepository(db_file)
            conns_map, wires_map = load_catalog_maps(db_file)
            tpl3_id = int(res["templates"]["TPL-PROD-0003"])
            tpl1_id = int(res["templates"]["TPL-PROD-0001"])

            import app as app_mod

            ui_mod.select = _cap_select
            try:
                with mock.patch.object(app_mod, "DEFAULT_DB_PATH", db_file):
                    ctrl = app_mod.main_page()
                    created_selects.clear()
                    self.assertTrue(ctrl.builder_tab.create_new_harness(template_id=tpl3_id))
                    derived_init = pin_signal_lookup(ctrl.state.draft_harness.bundle)
                    self.assertEqual(derived_init[("X1", "1")], "CAN_H")
                    self.assertEqual(derived_init[("X4", "7")], "CAN_H")

                    sig_sel_can_h = next(
                        s for s in created_selects
                        if getattr(s, "label", "") == "Signal" and s.value == ["CAN_H"]
                    )
                    sig_sel_can_h.value = None
                    for cb in sig_sel_can_h._change_cbs:
                        cb(types.SimpleNamespace(value=None))

                    self.assertEqual(ctrl.state.draft_harness.bundle.connections[0].signal_name, "")
                    derived_after = pin_signal_lookup(ctrl.state.draft_harness.bundle)
                    self.assertNotIn(("X1", "1"), derived_after)
                    self.assertNotIn(("X4", "7"), derived_after)
                    self.assertEqual(derived_after[("X1", "2")], "CAN_L")

                    preview_bundle = ctrl.state.draft_harness.bundle
                    svg_out = render_harness_diagram_svg(preview_bundle, conns_map, wires_map)
                    self.assertNotIn("CAN_H", svg_out)
                    self.assertIn("CAN_L", svg_out)

                    _url, html_txt = store_draft_preview(
                        preview_bundle, conns_map, wires_map, kind="mfg", banner_text="DRAFT"
                    )
                    self.assertNotIn(">CAN_H<", html_txt)
                    self.assertIn(">CAN_L<", html_txt)

                    new_hid = ctrl.builder_tab.save_builder_as_new_drawing()
                    assert new_hid is not None
                    saved_b = repo.load_bundle(int(new_hid))
                    assert saved_b is not None
                    saved_svg = render_harness_diagram_svg(saved_b, conns_map, wires_map)
                    self.assertNotIn("CAN_H", saved_svg)
                    self.assertIn("CAN_L", saved_svg)

                    created_selects.clear()
                    self.assertTrue(ctrl.builder_tab.create_new_harness(template_id=tpl1_id))
                    sig_sel_gnd_1 = next(
                        s for s in created_selects
                        if getattr(s, "label", "") == "Signal" and s.value == ["GND"]
                    )
                    sig_sel_gnd_1.value = []
                    for cb in sig_sel_gnd_1._change_cbs:
                        cb(types.SimpleNamespace(value=[]))
                    daisy_derived = pin_signal_lookup(ctrl.state.draft_harness.bundle)
                    self.assertNotIn(("X1", "1"), daisy_derived)
                    self.assertEqual(daisy_derived[("X2", "1")], "GND")
            finally:
                ui_mod.select = orig_select

    def test_independent_wire_lengths_overall_length_and_10pct_default_tolerance(self):
        import sys
        import types
        from unittest import mock
        from nicegui_stubs import install_nicegui_stubs
        from studio.harness import default_length_tolerance_m

        self.assertAlmostEqual(default_length_tolerance_m(0.50), 0.05)
        self.assertAlmostEqual(default_length_tolerance_m(1.20), 0.12)

        install_nicegui_stubs()
        ui_mod = sys.modules["nicegui"].ui
        created_numbers = []
        orig_number = ui_mod.number

        def _cap_number(*a, **kw):
            el = orig_number(*a, **kw)
            created_numbers.append(el)
            return el

        with tempfile.TemporaryDirectory() as tmp:
            db_file = Path(tmp) / "wire_lengths.db"
            res = bootstrap_all(db_file)
            repo = HarnessRepository(db_file)
            tpl2_id = int(res["templates"]["TPL-PROD-0002"])

            # Bootstrapped templates use 10% length tolerance
            b2 = repo.load_bundle(tpl2_id)
            assert b2 is not None
            self.assertAlmostEqual(b2.harness.length_m, 0.50)
            self.assertAlmostEqual(b2.harness.tol_m, 0.05)

            import app as app_mod

            ui_mod.number = _cap_number
            try:
                with mock.patch.object(app_mod, "DEFAULT_DB_PATH", db_file):
                    ctrl = app_mod.main_page()
                    overall_len_inp = next(n for n in created_numbers if getattr(n, "label", "") == "Overall Length (m)")
                    self.assertTrue(ctrl.builder_tab.create_new_harness(template_id=tpl2_id))
                    ctrl.builder_tab.add_cable()
                    wire_len_inputs = [n for n in created_numbers if getattr(n, "label", "") == "Length (m)" and not n.deleted]
                    self.assertEqual(len(wire_len_inputs), 2)
                    w1_len_inp, w2_len_inp = wire_len_inputs

                    # Edit W1 and W2 independently (including consecutive edits on W2); inputs stay alive (no rebuild/focus loss)
                    w1_len_inp.value = 0.35
                    for cb in w1_len_inp._change_cbs:
                        cb(types.SimpleNamespace(value=0.35))
                    w2_len_inp.value = 1.50
                    for cb in w2_len_inp._change_cbs:
                        cb(types.SimpleNamespace(value=1.50))
                    w2_len_inp.value = 1.80
                    for cb in w2_len_inp._change_cbs:
                        cb(types.SimpleNamespace(value=1.80))

                    self.assertFalse(w1_len_inp.deleted)
                    self.assertFalse(w2_len_inp.deleted)
                    # Overall length remains independent (0.50 m) when individual wire lengths change
                    self.assertAlmostEqual(ctrl.state.draft_harness.bundle.harness.length_m, 0.50)
                    self.assertAlmostEqual(ctrl.state.draft_harness.bundle.harness.tol_m, 0.05)

                    # Edit Overall Length independently -> updates default 10% tolerance without altering W1/W2 lengths
                    overall_len_inp.value = 1.20
                    for cb in overall_len_inp._change_cbs:
                        cb(types.SimpleNamespace(value=1.20))
                    self.assertAlmostEqual(ctrl.state.draft_harness.bundle.harness.length_m, 1.20)
                    self.assertAlmostEqual(ctrl.state.draft_harness.bundle.harness.tol_m, 0.12)

                    # Save as new drawing persists all three independent lengths + 10% tolerance
                    new_hid = ctrl.builder_tab.save_builder_as_new_drawing()
                    assert new_hid is not None
                    saved = repo.load_bundle(int(new_hid))
                    assert saved is not None
                    self.assertAlmostEqual(saved.harness.length_m, 1.20)
                    self.assertAlmostEqual(saved.harness.tol_m, 0.12)
                    cab_lens = {c.cable_key: c.length_m for c in saved.cables}
                    self.assertAlmostEqual(cab_lens["W1"], 0.35)
                    self.assertAlmostEqual(cab_lens["W2"], 1.80)
            finally:
                ui_mod.number = orig_number

    def test_builder_hide_unconnected_pins_toggle_updates_draft_preview_and_saved_revision(self):
        import sys
        import types
        from unittest import mock
        from nicegui_stubs import install_nicegui_stubs

        install_nicegui_stubs()
        ui_mod = sys.modules["nicegui"].ui
        created_switches = []
        orig_switch = ui_mod.switch

        def _cap_switch(*a, **kw):
            el = orig_switch(*a, **kw)
            created_switches.append(el)
            return el

        with tempfile.TemporaryDirectory() as tmp:
            db_file = Path(tmp) / "builder_hide_nc.db"
            res = bootstrap_all(db_file)
            repo = HarnessRepository(db_file)
            tpl3_id = int(res["templates"]["TPL-PROD-0003"])

            import app as app_mod

            ui_mod.switch = _cap_switch
            try:
                with mock.patch.object(app_mod, "DEFAULT_DB_PATH", db_file):
                    ctrl = app_mod.main_page()
                    hide_sw = next(s for s in created_switches if getattr(s, "text", "") == "Hide unconnected pins")
                    self.assertFalse(hide_sw.value)

                    self.assertTrue(ctrl.builder_tab.create_new_harness(template_id=tpl3_id))
                    self.assertFalse(ctrl.state.draft_harness.bundle.harness.hide_unconnected_pins)

                    # Toggle switch ON -> marks draft dirty and sets draft flag
                    hide_sw.value = True
                    for cb in hide_sw._change_cbs:
                        cb(types.SimpleNamespace(value=True))
                    self.assertTrue(ctrl.state.draft_harness.bundle.harness.hide_unconnected_pins)
                    self.assertTrue(ctrl.state.draft_harness.dirty)

                    # Save as new drawing -> persists flag in SQLite
                    new_hid = ctrl.builder_tab.save_builder_as_new_drawing()
                    assert new_hid is not None
                    saved = repo.load_bundle(int(new_hid))
                    assert saved is not None
                    self.assertTrue(saved.harness.hide_unconnected_pins)

                    # Re-loading the saved drawing restores switch state and carries into next revision
                    self.assertTrue(ctrl.builder_tab.load_harness_as_draft(int(new_hid)))
                    self.assertTrue(hide_sw.value)
                    rev_b_id = ctrl.builder_tab.commit_new_revision()
                    assert rev_b_id is not None
                    rev_b = repo.load_bundle(int(rev_b_id))
                    assert rev_b is not None
                    self.assertTrue(rev_b.harness.hide_unconnected_pins)
            finally:
                ui_mod.switch = orig_switch

    def test_legacy_pn_field_tab1_searchable_column_order_and_hyphen_only_drawing_numbers(self):
        import sys
        import types
        from unittest import mock
        from nicegui_stubs import install_nicegui_stubs
        from studio.diagram import render_harness_diagram_svg
        from studio.reports import render_continuity_html_form, render_manufacturing_overview_html

        install_nicegui_stubs()
        ui_mod = sys.modules["nicegui"].ui
        created_inputs = []
        orig_input = ui_mod.input

        def _cap_input(*a, **kw):
            el = orig_input(*a, **kw)
            created_inputs.append(el)
            return el

        with tempfile.TemporaryDirectory() as tmp:
            db_file = Path(tmp) / "legacy_pn.db"
            res = bootstrap_all(db_file)
            repo = HarnessRepository(db_file)
            conns_map, wires_map = load_catalog_maps(db_file)

            # All generated drawing numbers use '-' only (never '/')
            for dwg in (
                repo.next_drawing_number(cat_l1="Standard", cat_l2="Production"),
                repo.next_drawing_number(cat_l1="Custom", cat_l2="Development"),
                repo.next_template_drawing_number(cat_l2="Testing"),
            ):
                self.assertNotIn("/", dwg)
                self.assertIn("-", dwg)

            tpl2_id = int(res["templates"]["TPL-PROD-0002"])

            import app as app_mod

            ui_mod.input = _cap_input
            try:
                with mock.patch.object(app_mod, "DEFAULT_DB_PATH", db_file):
                    ctrl = app_mod.main_page()
                    ht = ctrl.harnesses_tab

                    # Tab 1 column order: Status is leftmost, Legacy No is strictly between Title and Drawing / Rev
                    col_names = [c["name"] for c in ht.table.columns]
                    self.assertEqual(col_names[:4], ["status", "title", "legacy_pn", "dwg_rev"])

                    # Create a new harness from template and assign a legacy part/drawing number
                    self.assertTrue(ctrl.builder_tab.create_new_harness(template_id=tpl2_id))
                    legacy_inp = next(
                        i for i in created_inputs
                        if getattr(i, "label", "") == "Legacy Part / Drawing No"
                    )
                    self.assertEqual(legacy_inp.value, "")
                    legacy_inp.value = "OLD-HARN-7788"
                    for cb in legacy_inp._change_cbs:
                        cb(types.SimpleNamespace(value="OLD-HARN-7788"))

                    new_hid = ctrl.builder_tab.save_builder_as_new_drawing()
                    assert new_hid is not None
                    saved = repo.load_bundle(int(new_hid))
                    assert saved is not None
                    self.assertEqual(saved.harness.dwg_no, "STD-PROD-1000")
                    self.assertNotIn("/", saved.harness.dwg_no)
                    self.assertEqual(saved.harness.legacy_pn, "OLD-HARN-7788")

                    # Committing a new revision preserves legacy_pn
                    self.assertTrue(ctrl.builder_tab.load_harness_as_draft(int(new_hid)))
                    self.assertEqual(legacy_inp.value, "OLD-HARN-7788")
                    rev_b_id = ctrl.builder_tab.commit_new_revision()
                    assert rev_b_id is not None
                    rev_b = repo.load_bundle(int(rev_b_id))
                    assert rev_b is not None
                    self.assertEqual(rev_b.harness.dwg_no, "STD-PROD-1000-RB")
                    self.assertEqual(rev_b.harness.legacy_pn, "OLD-HARN-7788")

                    # Tab 1 Legacy No filter narrows rows accurately and clears via clear_filters()
                    ht.f_legacy_inp.value = "7788"
                    ht.refresh()
                    self.assertEqual(
                        {r["dwg_no"] for r in ht.table.rows},
                        {"STD-PROD-1000", "STD-PROD-1000-RB"},
                    )
                    self.assertTrue(all(r["legacy_pn"] == "OLD-HARN-7788" for r in ht.table.rows))

                    ht.f_legacy_inp.value = "NO-SUCH-LEGACY"
                    ht.refresh()
                    self.assertEqual(ht.table.rows, [])

                    ht.clear_filters()
                    self.assertEqual(ht.f_legacy_inp.value, "")
                    self.assertEqual(len(ht.table.rows), 5)

                    # Reports & SVG diagram display the legacy number
                    svg_out = render_harness_diagram_svg(saved, conns_map, wires_map)
                    self.assertIn("[Legacy: OLD-HARN-7788]", svg_out)
                    mfg_html = render_manufacturing_overview_html(saved, conns_map, wires_map, diagram_svg=svg_out)
                    atr_html = render_continuity_html_form(saved, conns_map, wires_map, diagram_svg=svg_out)
                    self.assertIn("OLD-HARN-7788", mfg_html)
                    self.assertIn("OLD-HARN-7788", atr_html)

                    # Verify Tab 1 Length column label and compact width
                    len_col = next(c for c in ht.table.columns if c["name"] == "length_m")
                    self.assertEqual(len_col["label"], "Length")
                    self.assertIn("max-width: 72px", len_col.get("style", ""))
                    self.assertIn("max-width: 72px", len_col.get("headerStyle", ""))


            finally:
                ui_mod.input = orig_input

    def test_external_link_field_base_url_resolution_and_tab1_column_replaces_artifacts(self):
        import sys
        import types
        from unittest import mock
        from nicegui_stubs import install_nicegui_stubs
        from studio.harness import DEFAULT_EXTERNAL_LINK_BASE_URL, resolve_external_link

        # Base URL resolution for relative paths, leading slashes, absolute URLs, empty & unsafe schemes
        self.assertEqual(resolve_external_link(""), "")
        self.assertEqual(resolve_external_link("   "), "")
        self.assertEqual(
            resolve_external_link("STD-PROD-1000"),
            f"{DEFAULT_EXTERNAL_LINK_BASE_URL.rstrip('/')}/STD-PROD-1000",
        )
        self.assertEqual(
            resolve_external_link("/cab/42"),
            f"{DEFAULT_EXTERNAL_LINK_BASE_URL.rstrip('/')}/cab/42",
        )
        self.assertEqual(
            resolve_external_link("https://wiki.internal/harness/99"),
            "https://wiki.internal/harness/99",
        )
        self.assertEqual(resolve_external_link("javascript:alert(1)"), "")

        install_nicegui_stubs()
        ui_mod = sys.modules["nicegui"].ui
        created_inputs = []
        orig_input = ui_mod.input

        def _cap_input(*a, **kw):
            el = orig_input(*a, **kw)
            created_inputs.append(el)
            return el

        with tempfile.TemporaryDirectory() as tmp:
            db_file = Path(tmp) / "ext_link.db"
            res = bootstrap_all(db_file)
            repo = HarnessRepository(db_file)
            tpl2_id = int(res["templates"]["TPL-PROD-0002"])

            import app as app_mod

            ui_mod.input = _cap_input
            try:
                with mock.patch.object(app_mod, "DEFAULT_DB_PATH", db_file):
                    ctrl = app_mod.main_page()
                    ht = ctrl.harnesses_tab

                    # Tab 1 shows Link column instead of Artifacts column
                    col_names = [c["name"] for c in ht.table.columns]
                    self.assertNotIn("artifacts_url", col_names)
                    self.assertEqual(col_names[-1], "external_link_url")
                    link_col = next(c for c in ht.table.columns if c["name"] == "external_link_url")
                    self.assertEqual(link_col["label"], "Link")

                    # Create from template -> Link starts empty
                    self.assertTrue(ctrl.builder_tab.create_new_harness(template_id=tpl2_id))
                    link_inp = next(i for i in created_inputs if getattr(i, "label", "") == "Link")
                    self.assertEqual(link_inp.value, "")

                    # Enter relative path -> resolves against DEFAULT_EXTERNAL_LINK_BASE_URL on Tab 1
                    link_inp.value = "drawings/STD-PROD-1000"
                    for cb in link_inp._change_cbs:
                        cb(types.SimpleNamespace(value="drawings/STD-PROD-1000"))
                    new_hid = ctrl.builder_tab.save_builder_as_new_drawing()
                    assert new_hid is not None
                    saved = repo.load_bundle(int(new_hid))
                    assert saved is not None
                    self.assertEqual(saved.harness.external_link, "drawings/STD-PROD-1000")

                    ht.refresh()
                    row_a = next(r for r in ht.table.rows if r["id"] == int(new_hid))
                    self.assertEqual(
                        row_a["external_link_url"],
                        f"{DEFAULT_EXTERNAL_LINK_BASE_URL.rstrip('/')}/drawings/STD-PROD-1000",
                    )

                    # Revision carries external_link forward; full https URL is preserved verbatim
                    self.assertTrue(ctrl.builder_tab.load_harness_as_draft(int(new_hid)))
                    self.assertEqual(link_inp.value, "drawings/STD-PROD-1000")
                    rev_b_id = ctrl.builder_tab.commit_new_revision()
                    assert rev_b_id is not None
                    rev_b = repo.load_bundle(int(rev_b_id))
                    assert rev_b is not None
                    self.assertEqual(rev_b.harness.external_link, "drawings/STD-PROD-1000")

                    # Empty link renders empty URL on template rows
                    tpl_row = next(r for r in ht.table.rows if r["id"] == tpl2_id)
                    self.assertEqual(tpl_row["external_link_url"], "")
            finally:
                ui_mod.input = orig_input


if __name__ == "__main__":
    unittest.main()
