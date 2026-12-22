"""Tests for Tab 1 (Harnesses) & Tab 2 (Harness Builder) UI workflows and DraftHarness staging."""

from __future__ import annotations

import io
import sqlite3
import tempfile
import types
import unittest
import xml.etree.ElementTree as ET
import zipfile
from pathlib import Path

from nicegui_stubs import find_button, fire_change, open_studio, walk_elems
from studio.catalog import (
    ensure_catalog_tables,
    load_catalog_maps,
    load_signal_groups,
    upsert_connector,
    upsert_wire,
)
from studio.diagram import render_harness_diagram_svg
from studio.harness import (
    DEFAULT_EXTERNAL_LINK_BASE_URL,
    DraftHarness,
    EndpointRole,
    Harness,
    HarnessBundle,
    HarnessCable,
    HarnessConnection,
    HarnessEndpoint,
    HarnessRepository,
    HarnessStatus,
    WireSpec,
    default_length_tolerance_m,
    filter_newest_revisions,
    next_revision_label,
    normalize_alpha_revision,
    pin_signal_lookup,
    resolve_external_link,
)
from studio.report_service import store_draft_preview
from studio.reports import render_continuity_html_form, render_manufacturing_overview_html
from studio.views.builder_draft import (
    bundle_to_draft,
    next_pin_token,
    physical_cores_for_cable,
    reindex_draft_connections,
)


class TestBuilderAndHarnessesUI(unittest.TestCase):
    def test_resistor_dialog_save_and_remove_do_not_use_deleted_dialog(self) -> None:
        with open_studio(bootstrap=True) as (ctrl, _db, _res):
            assert ctrl.builder_tab is not None and ctrl.builder_tab.view is not None
            pt_view = ctrl.builder_tab.view.pin_table.view
            assert pt_view is not None

            # Click "+ R" inside pin_table_container's slot context (NiceGUI #3028)
            add_r_btn = find_button(pt_view.pin_table_container, "+ R")
            self.assertIsNotNone(add_r_btn)
            assert add_r_btn is not None
            add_r_btn.click()

            dlg_elems = walk_elems(pt_view.resistor_dlg)
            next(e for e in dlg_elems if "Resistance" in str(getattr(e, "label", ""))).value = "120"
            next(e for e in dlg_elems if "Power Rating" in str(getattr(e, "label", ""))).value = 0.25
            next(e for e in dlg_elems if "Part Number" in str(getattr(e, "label", ""))).value = "RC0603FR-07120RL"

            orig_hid = int(ctrl.state.harness_id)
            save_r_btn = find_button(pt_view.resistor_dlg, "Save Resistor")
            assert save_r_btn is not None
            save_r_btn.click()

            # Staged in draft ONLY — original drawing in SQLite must NOT be mutated
            self.assertIsInstance(ctrl.state.draft_harness, DraftHarness)
            self.assertEqual(ctrl.state.draft_harness.bundle.connections[0].resistor_ohm, 120.0)
            self.assertEqual(ctrl.state.draft_harness.bundle.connections[0].resistor_pn, "RC0603FR-07120RL")
            orig_db = ctrl.repo.load_bundle(orig_hid)
            assert orig_db is not None
            self.assertIsNone(orig_db.connections[0].resistor_ohm)

            # Re-open via resistor badge and remove it from the draft
            edit_r_btn = next(
                e for e in walk_elems(pt_view.pin_table_container)
                if "120 Ω" in e.text and e._on_click is not None
            )
            edit_r_btn.click()
            rm_r_btn = find_button(pt_view.resistor_dlg, "Remove Resistor")
            assert rm_r_btn is not None
            rm_r_btn.click()

            self.assertIsNone(ctrl.state.draft_harness.bundle.connections[0].resistor_ohm)
            self.assertEqual(ctrl.state.draft_harness.bundle.connections[0].resistor_pn, "")

    def test_quick_add_select_options_update_does_not_recurse_under_nicegui_choice_semantics(self) -> None:
        """Reproduce NiceGUI ChoiceElement._update_options -> value change -> handler dispatch without RecursionError."""
        with open_studio(bootstrap=True, validate_select=True) as (ctrl, _db, _res):
            assert ctrl.builder_tab is not None and ctrl.builder_tab.view is not None
            pt_view = ctrl.builder_tab.view.pin_table.view
            assert pt_view is not None

            pt_view.qa_fe.value = "X2"
            pt_view.qa_te.value = ""
            pt_view.qa_ck.value = ""
            pt_view.qa_te.value = "X1"
            ctrl.builder_tab.create_new_harness()
            ctrl.builder_tab.add_extra_endpoint()
            self.assertEqual(pt_view.qa_fe.value, "X1")
            self.assertIn(pt_view.qa_te.value, ("", "X1"))

    def test_builder_form_reload_direct_svg_and_clear_filters(self) -> None:
        """Verify pin clamping, direct-wire SVG layout, reactive form reload, signal group creation, and filter reset."""
        self.assertEqual(next_pin_token("4", ["1", "2", "3", "4"]), "4")
        self.assertEqual(next_pin_token("2", ["1", "2", "3", "4"]), "3")

        with open_studio(bootstrap=True, reactive_select=True) as (ctrl, db_file, res):
            conns_map, wires_map = load_catalog_maps(db_file)

            # Direct inter-connector wire (cable_key="") places X2 in column 2, not column 0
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
            self.assertTrue(ET.fromstring(svg_dir).tag.endswith("svg"))
            self.assertIn('data-designator="X1" data-col="0"', svg_dir)
            self.assertIn('data-designator="X2" data-col="2"', svg_dir)
            self.assertIn('class="resistor-symbol"', svg_dir)

            # Reactive reload preserves TPL-PROD-0003 Rev A, and open_active_in_builder stages a clean draft
            self.assertEqual((ctrl.state.dwg_no, ctrl.state.rev), ("TPL-PROD-0003", "A"))
            ctrl.builder_tab.create_new_harness()
            self.assertIsNotNone(ctrl.state.draft_harness)
            tpl2_id = int(res["templates"]["TPL-PROD-0002"])
            ctrl.harnesses_tab.table.selected = [{"id": tpl2_id}]
            ctrl.builder_tab.open_active_in_builder()
            self.assertIsInstance(ctrl.state.draft_harness, DraftHarness)
            self.assertEqual(ctrl.state.draft_harness.source_harness_id, tpl2_id)
            self.assertFalse(ctrl.state.draft_harness.dirty)
            self.assertEqual((ctrl.state.dwg_no, ctrl.state.rev), ("TPL-PROD-0002", "A"))

            # Admin Signals tab: creating a new group adds it cleanly and selects it for editing
            assert ctrl.admin_tabs is not None and ctrl.admin_tabs.signals_view is not None
            sig_view = ctrl.admin_tabs.signals_view
            sig_view.grp_name_inp.value = "High Voltage"
            sig_view.save_grp_btn.click()
            self.assertIn("High Voltage", [g["name"] for g in load_signal_groups(db_file)])
            self.assertIsNotNone(ctrl.state.editing_group_id)

            # HarnessesTab clear_filters clears graph links/loops
            ctrl.harnesses_tab._node_graph_links.append(("1", "2"))
            ctrl.harnesses_tab._node_graph_loops.append(("3", "4"))
            ctrl.harnesses_tab.clear_filters()
            self.assertEqual(ctrl.harnesses_tab._node_graph_links, [])
            self.assertEqual(ctrl.harnesses_tab._node_graph_loops, [])

    def test_builder_never_mutates_existing_drawing_and_commits_draft_to_new_revision_or_revert(self) -> None:
        """Opening a saved drawing in Tab 2 stages a draft; edits never alter SQLite until explicit Save."""
        with open_studio(bootstrap=True) as (ctrl, db_file, res):
            repo = HarnessRepository(db_file)
            tpl2_id = int(res["templates"]["TPL-PROD-0002"])
            orig_before = repo.load_bundle(tpl2_id)
            assert orig_before is not None
            orig_ep_count = len(orig_before.endpoints)
            orig_cab_count = len(orig_before.cables)
            orig_conn_count = len(orig_before.connections)

            self.assertTrue(ctrl.builder_tab.load_harness_as_draft(tpl2_id))
            self.assertEqual(ctrl.state.draft_harness.source_harness_id, tpl2_id)
            self.assertFalse(ctrl.state.draft_harness.dirty)

            ctrl.builder_tab.add_extra_endpoint()
            ctrl.builder_tab.add_cable()
            self.assertTrue(ctrl.builder_tab.add_loop_row(endpoint="X1", pin_a="4", pin_b="6", signal_name="DTR_DSR"))
            self.assertTrue(
                ctrl.builder_tab.set_row_resistor(
                    1, resistor_ohm="120", resistor_tol_pct=1.0, resistor_power_w=0.25, resistor_pn="RC0603FR-07120RL"
                )
            )
            self.assertTrue(ctrl.state.draft_harness.dirty)

            # Original drawing in SQLite MUST remain untouched
            orig_during = repo.load_bundle(tpl2_id)
            assert orig_during is not None
            self.assertEqual(
                (len(orig_during.endpoints), len(orig_during.cables), len(orig_during.connections), orig_during.connections[0].resistor_ohm),
                (orig_ep_count, orig_cab_count, orig_conn_count, None),
            )

            rev_id = ctrl.builder_tab.commit_new_revision()
            self.assertIsNotNone(rev_id)
            self.assertNotEqual(rev_id, tpl2_id)

            orig_after = repo.load_bundle(tpl2_id)
            rev_bundle = repo.load_bundle(int(rev_id))
            assert orig_after is not None and rev_bundle is not None
            self.assertEqual((len(orig_after.endpoints), len(orig_after.connections), orig_after.connections[0].resistor_ohm), (orig_ep_count, orig_conn_count, None))
            self.assertEqual((len(rev_bundle.endpoints), len(rev_bundle.cables), len(rev_bundle.connections)), (orig_ep_count + 1, orig_cab_count + 1, orig_conn_count + 1))
            self.assertEqual((rev_bundle.connections[0].resistor_ohm, rev_bundle.connections[0].resistor_pn), (120.0, "RC0603FR-07120RL"))
            self.assertTrue(any(c.is_loop and c.from_pin == "4" and c.to_pin == "6" for c in rev_bundle.connections))

            # Further edits + Revert discard unsaved changes cleanly
            ctrl.builder_tab.add_extra_endpoint()
            self.assertEqual(len(ctrl.state.draft_harness.bundle.endpoints), orig_ep_count + 2)
            self.assertTrue(ctrl.builder_tab.discard_draft_changes())
            self.assertEqual(len(ctrl.state.draft_harness.bundle.endpoints), orig_ep_count + 1)
            self.assertFalse(ctrl.state.draft_harness.dirty)

    def test_ui_export_zip_from_builder_draft(self) -> None:
        with open_studio(bootstrap=True) as (ctrl, _db, res):
            tpl1_id = int(res["templates"]["TPL-PROD-0001"])
            self.assertTrue(ctrl.builder_tab.load_harness_as_draft(tpl1_id))
            ctrl.builder_tab.add_loop_row(endpoint="X1", pin_a="1", pin_b="2", signal_name="DRAFT_LOOP")
            exported = ctrl.builder_tab.download_draft_artifacts_zip()
            assert exported is not None
            zname, zbytes = exported
            self.assertTrue(zname.startswith("artifacts_draft_"))
            with zipfile.ZipFile(io.BytesIO(zbytes), "r") as zf:
                names = zf.namelist()
                self.assertTrue(any(n.endswith("_diagram.svg") for n in names))
                self.assertTrue(any(n.endswith("_bom.csv") for n in names))
                atr_txt = zf.read(next(n for n in names if n.endswith("_atr.html"))).decode("utf-8")
                self.assertIn("DRAFT EXPORT", atr_txt)
                self.assertIn("DRAFT_LOOP", atr_txt)

    def test_alphabetic_revision_naming_for_templates_and_drawings(self) -> None:
        self.assertEqual((normalize_alpha_revision("a"), normalize_alpha_revision("1")), ("A", "A"))
        self.assertEqual((next_revision_label("A"), next_revision_label("Z")), ("B", "AA"))

        with open_studio(bootstrap=True) as (ctrl, db_file, res):
            repo = HarnessRepository(db_file)
            self.assertEqual(sorted(res["templates"].keys()), ["TPL-PROD-0001", "TPL-PROD-0002", "TPL-PROD-0003"])
            b1 = repo.load_bundle(int(res["templates"]["TPL-PROD-0001"]))
            assert b1 is not None
            self.assertEqual((b1.harness.dwg_no, b1.harness.rev), ("TPL-PROD-0001", "A"))

            repo.upsert_harness(Harness(dwg_no="TPL-PROD-0009", title="Canonical Template", rev="A", cat_l1="Template", cat_l2="Production"))
            self.assertEqual(repo.next_revision_for_base("TPL-PROD-0009", "A"), "B")

            ctrl.builder_tab.create_new_harness(cat_l1="Template", cat_l2="Production")
            self.assertEqual((ctrl.state.dwg_no, ctrl.state.rev), ("TPL-PROD-0004", "A"))

            for expected, action in (
                (("TPL-PROD-0004", "A"), ctrl.builder_tab.save_builder_as_new_drawing),
                (("TPL-PROD-0004-RB", "B"), ctrl.builder_tab.commit_new_revision),
                (("TPL-PROD-0004-RC", "C"), ctrl.builder_tab.commit_new_revision),
            ):
                hid = action()
                assert hid is not None
                b = repo.load_bundle(int(hid))
                assert b is not None
                self.assertEqual((b.harness.dwg_no, b.harness.rev), expected)

    def test_harnesses_tab_filter_by_single_and_multiple_connectors(self) -> None:
        with open_studio(bootstrap=True) as (ctrl, db_file, res):
            repo = HarnessRepository(db_file)
            conns_map, _ = load_catalog_maps(db_file)
            cid_by_pn = {c.part_number: cid for cid, c in conns_map.items()}
            de9_m, de9_f = cid_by_pn["CONN-DE9-M"], cid_by_pn["CONN-DE9-F"]
            banana_rd, kk254_f = cid_by_pn["CONN-BANANA-4MM-RD"], cid_by_pn["CONN-KK254-4F"]

            by_h = repo.connector_ids_by_harness()
            self.assertEqual(by_h[int(res["templates"]["TPL-PROD-0001"])], {kk254_f})
            self.assertEqual(by_h[int(res["templates"]["TPL-PROD-0002"])], {de9_m, de9_f})
            self.assertIn(banana_rd, by_h[int(res["templates"]["TPL-PROD-0003"])])

            ht = ctrl.harnesses_tab
            self.assertEqual({r["dwg_no"] for r in ht.table.rows}, {"TPL-PROD-0001", "TPL-PROD-0002", "TPL-PROD-0003"})

            ht.f_conn_sel.value = [de9_m]
            ht.refresh()
            self.assertEqual({r["dwg_no"] for r in ht.table.rows}, {"TPL-PROD-0002", "TPL-PROD-0003"})

            ht.f_conn_sel.value = [de9_m, banana_rd]
            ht.refresh()
            self.assertEqual([r["dwg_no"] for r in ht.table.rows], ["TPL-PROD-0003"])

            ht.f_conn_sel.value = [de9_m, kk254_f]
            ht.refresh()
            self.assertEqual(ht.table.rows, [])

            ht.clear_filters()
            self.assertEqual((ht.f_conn_sel.value, len(ht.table.rows)), ([], 3))

    def test_newest_revisions_toggle_no_auto_switch_on_row_click_and_catalog_column_order(self) -> None:
        h_list = [
            Harness(id=5, dwg_no="STD-PROD-1000-RAA", title="AA", rev="AA"),
            Harness(id=4, dwg_no="STD-PROD-1000-RZ", title="Z", rev="Z"),
            Harness(id=3, dwg_no="TPL-PROD-0001-RB", title="TPL B", rev="B"),
            Harness(id=2, dwg_no="TPL-PROD-0001", title="TPL A", rev="A"),
            Harness(id=1, dwg_no="STD-PROD-1001", title="Solo", rev="A"),
        ]
        self.assertEqual([h.dwg_no for h in filter_newest_revisions(h_list)], ["STD-PROD-1000-RAA", "TPL-PROD-0001-RB", "STD-PROD-1001"])

        with open_studio(bootstrap=True) as (ctrl, db_file, res):
            repo = HarnessRepository(db_file)
            tpl2_id = int(res["templates"]["TPL-PROD-0002"])
            repo.upsert_harness(Harness(dwg_no="TPL-PROD-0001-RB", title="Daisy Rev B", rev="B", cat_l1="Template", cat_l2="Production"))
            repo.upsert_harness(Harness(dwg_no="TPL-PROD-0001-RC", title="Daisy Rev C", rev="C", cat_l1="Template", cat_l2="Production"))

            ht = ctrl.harnesses_tab
            ht.refresh()
            assert ctrl.builder_tab is not None and ctrl.builder_tab.view is not None
            assert ctrl.admin_tabs is not None and ctrl.admin_tabs.catalog_view is not None
            initial_tab = ctrl.builder_tab.view.top_tabs.value
            self.assertEqual(len(ht.table.rows), 5)

            ht.newest_rev_sw.value = True
            ht.refresh()
            self.assertEqual({r["dwg_no"] for r in ht.table.rows}, {"TPL-PROD-0001-RC", "TPL-PROD-0002", "TPL-PROD-0003"})

            ht.clear_filters()
            self.assertFalse(ht.newest_rev_sw.value)
            self.assertEqual(len(ht.table.rows), 5)

            self.assertIn("row-click", ht.table._events)
            ht.table.emit("row-click", types.SimpleNamespace(args={"row": {"id": tpl2_id}}))
            self.assertEqual(ctrl.state.harness_id, tpl2_id)
            self.assertEqual(ctrl.builder_tab.view.top_tabs.value, initial_tab)

            for tbl in (ctrl.admin_tabs.catalog_view.conn_table, ctrl.admin_tabs.catalog_view.wire_table):
                cols = [c["name"] for c in tbl.columns]
                self.assertEqual(cols[0], "name")
                self.assertEqual(cols[-2:], ["part_number", "alt_part_numbers_str"])

    def test_clearing_signal_on_template_clears_labels_in_preview_and_saved_drawing(self) -> None:
        with open_studio(bootstrap=True) as (ctrl, db_file, res):
            repo = HarnessRepository(db_file)
            conns_map, wires_map = load_catalog_maps(db_file)
            assert ctrl.builder_tab is not None and ctrl.builder_tab.view is not None
            pt_view = ctrl.builder_tab.view.pin_table.view
            assert pt_view is not None

            self.assertTrue(ctrl.builder_tab.create_new_harness(template_id=int(res["templates"]["TPL-PROD-0003"])))
            derived_init = pin_signal_lookup(ctrl.state.draft_harness.bundle)
            self.assertEqual((derived_init[("X1", "1")], derived_init[("X4", "7")]), ("CAN_H", "CAN_H"))

            sig_sel_can_h = next(
                el for el in walk_elems(pt_view.pin_table_container)
                if getattr(el, "label", "") == "Signal" and el.value == ["CAN_H"]
            )
            fire_change(sig_sel_can_h, None)

            self.assertEqual(ctrl.state.draft_harness.bundle.connections[0].signal_name, "")
            derived_after = pin_signal_lookup(ctrl.state.draft_harness.bundle)
            self.assertNotIn(("X1", "1"), derived_after)
            self.assertNotIn(("X4", "7"), derived_after)
            self.assertEqual(derived_after[("X1", "2")], "CAN_L")

            preview_bundle = ctrl.state.draft_harness.bundle
            svg_out = render_harness_diagram_svg(preview_bundle, conns_map, wires_map)
            self.assertNotIn("CAN_H", svg_out)
            self.assertIn("CAN_L", svg_out)

            _url, html_txt = store_draft_preview(preview_bundle, conns_map, wires_map, kind="mfg", banner_text="DRAFT")
            self.assertNotIn(">CAN_H<", html_txt)
            self.assertIn(">CAN_L<", html_txt)

            new_hid = ctrl.builder_tab.save_builder_as_new_drawing()
            assert new_hid is not None
            saved_b = repo.load_bundle(int(new_hid))
            assert saved_b is not None
            saved_svg = render_harness_diagram_svg(saved_b, conns_map, wires_map)
            self.assertNotIn("CAN_H", saved_svg)
            self.assertIn("CAN_L", saved_svg)

            self.assertTrue(ctrl.builder_tab.create_new_harness(template_id=int(res["templates"]["TPL-PROD-0001"])))
            sig_sel_gnd = next(
                el for el in walk_elems(pt_view.pin_table_container)
                if getattr(el, "label", "") == "Signal" and el.value == ["GND"]
            )
            fire_change(sig_sel_gnd, [])
            daisy_derived = pin_signal_lookup(ctrl.state.draft_harness.bundle)
            self.assertNotIn(("X1", "1"), daisy_derived)
            self.assertEqual(daisy_derived[("X2", "1")], "GND")

    def test_independent_wire_lengths_overall_length_and_10pct_default_tolerance(self) -> None:
        self.assertAlmostEqual(default_length_tolerance_m(0.50), 0.05)
        self.assertAlmostEqual(default_length_tolerance_m(1.20), 0.12)

        with open_studio(bootstrap=True) as (ctrl, db_file, res):
            repo = HarnessRepository(db_file)
            tpl2_id = int(res["templates"]["TPL-PROD-0002"])
            b2 = repo.load_bundle(tpl2_id)
            assert b2 is not None
            self.assertAlmostEqual(b2.harness.length_m, 0.50)
            self.assertAlmostEqual(b2.harness.tol_m, 0.05)

            assert ctrl.builder_tab is not None and ctrl.builder_tab.view is not None
            bview = ctrl.builder_tab.view
            self.assertTrue(ctrl.builder_tab.create_new_harness(template_id=tpl2_id))
            ctrl.builder_tab.add_cable()
            wire_len_inputs = [e for e in walk_elems(bview.cables_container) if getattr(e, "label", "") == "Length (m)"]
            self.assertEqual(len(wire_len_inputs), 2)
            w1_len_inp, w2_len_inp = wire_len_inputs

            fire_change(w1_len_inp, 0.35)
            fire_change(w2_len_inp, 1.50)
            fire_change(w2_len_inp, 1.80)
            self.assertFalse(w1_len_inp.deleted or w2_len_inp.deleted)
            self.assertAlmostEqual(ctrl.state.draft_harness.bundle.harness.length_m, 0.50)
            self.assertAlmostEqual(ctrl.state.draft_harness.bundle.harness.tol_m, 0.05)

            fire_change(bview.len_inp, 1.20)
            self.assertAlmostEqual(ctrl.state.draft_harness.bundle.harness.length_m, 1.20)
            self.assertAlmostEqual(ctrl.state.draft_harness.bundle.harness.tol_m, 0.12)

            new_hid = ctrl.builder_tab.save_builder_as_new_drawing()
            assert new_hid is not None
            saved = repo.load_bundle(int(new_hid))
            assert saved is not None
            self.assertAlmostEqual(saved.harness.length_m, 1.20)
            self.assertAlmostEqual(saved.harness.tol_m, 0.12)
            cab_lens = {c.cable_key: c.length_m for c in saved.cables}
            self.assertAlmostEqual(cab_lens["W1"], 0.35)
            self.assertAlmostEqual(cab_lens["W2"], 1.80)

    def test_builder_hide_unconnected_pins_toggle_updates_draft_preview_and_saved_revision(self) -> None:
        with open_studio(bootstrap=True) as (ctrl, db_file, res):
            repo = HarnessRepository(db_file)
            assert ctrl.builder_tab is not None and ctrl.builder_tab.view is not None
            hide_sw = ctrl.builder_tab.view.hide_nc_pins_sw
            self.assertFalse(hide_sw.value)

            self.assertTrue(ctrl.builder_tab.create_new_harness(template_id=int(res["templates"]["TPL-PROD-0003"])))
            self.assertFalse(ctrl.state.draft_harness.bundle.harness.hide_unconnected_pins)

            fire_change(hide_sw, True)
            self.assertTrue(ctrl.state.draft_harness.bundle.harness.hide_unconnected_pins)
            self.assertTrue(ctrl.state.draft_harness.dirty)

            new_hid = ctrl.builder_tab.save_builder_as_new_drawing()
            assert new_hid is not None
            saved = repo.load_bundle(int(new_hid))
            assert saved is not None
            self.assertTrue(saved.harness.hide_unconnected_pins)

            self.assertTrue(ctrl.builder_tab.load_harness_as_draft(int(new_hid)))
            self.assertTrue(hide_sw.value)
            rev_b_id = ctrl.builder_tab.commit_new_revision()
            assert rev_b_id is not None
            rev_b = repo.load_bundle(int(rev_b_id))
            assert rev_b is not None
            self.assertTrue(rev_b.harness.hide_unconnected_pins)

            # Per-drawing diagram renderer selection (builtin default vs Disabled 'none')
            conns_map, wires_map = load_catalog_maps(db_file)
            renderer_sel = ctrl.builder_tab.view.renderer_sel
            self.assertEqual(renderer_sel.value, "builtin")
            fire_change(renderer_sel, "none")
            self.assertEqual(ctrl.state.draft_harness.bundle.harness.diagram_renderer, "none")
            self.assertTrue(ctrl.state.draft_harness.dirty)

            _url_off, prev_off = store_draft_preview(
                ctrl.state.draft_harness.bundle, conns_map, wires_map, kind="mfg", banner_text="DRAFT"
            )
            self.assertNotIn("Harness Wiring Drawing", prev_off)

            disabled_hid = ctrl.builder_tab.save_builder_as_new_drawing()
            assert disabled_hid is not None
            saved_off = repo.load_bundle(int(disabled_hid))
            assert saved_off is not None
            self.assertEqual(saved_off.harness.diagram_renderer, "none")

            self.assertTrue(ctrl.builder_tab.load_harness_as_draft(int(disabled_hid)))
            self.assertEqual(renderer_sel.value, "none")
            disabled_rev_b = ctrl.builder_tab.commit_new_revision()
            assert disabled_rev_b is not None
            reloaded_rev_b = repo.load_bundle(int(disabled_rev_b))
            assert reloaded_rev_b is not None
            self.assertEqual(reloaded_rev_b.harness.diagram_renderer, "none")

            fire_change(renderer_sel, "builtin")
            enabled_rev_c = ctrl.builder_tab.commit_new_revision()
            assert enabled_rev_c is not None
            reloaded_rev_c = repo.load_bundle(int(enabled_rev_c))
            assert reloaded_rev_c is not None
            self.assertEqual(reloaded_rev_c.harness.diagram_renderer, "builtin")

            # Opening a drawing saved with an unavailable plugin renderer preserves its key instead of clobbering it
            reloaded_rev_c.harness.diagram_renderer = "wireviz"
            repo.upsert_harness(reloaded_rev_c.harness)
            self.assertTrue(ctrl.builder_tab.load_harness_as_draft(int(enabled_rev_c)))
            self.assertEqual(renderer_sel.value, "wireviz")
            self.assertIn("wireviz", renderer_sel.options)
            preserved_rev_d = ctrl.builder_tab.commit_new_revision()
            assert preserved_rev_d is not None
            self.assertEqual(repo.load_bundle(int(preserved_rev_d)).harness.diagram_renderer, "wireviz")

            # Refreshing an empty builder state clears stale unavailable plugin options
            ctrl.state.draft_harness = None
            ctrl.state.harness_id = None
            ctrl.builder_tab.refresh_all(reload_form_fields=True)
            self.assertEqual(renderer_sel.value, "builtin")
            self.assertNotIn("wireviz", renderer_sel.options)

    def test_legacy_pn_field_tab1_searchable_column_order_and_hyphen_only_drawing_numbers(self) -> None:
        with open_studio(bootstrap=True) as (ctrl, db_file, res):
            repo = HarnessRepository(db_file)
            conns_map, wires_map = load_catalog_maps(db_file)
            for dwg in (
                repo.next_drawing_number(cat_l1="Standard", cat_l2="Production"),
                repo.next_drawing_number(cat_l1="Custom", cat_l2="Development"),
                repo.next_template_drawing_number(cat_l2="Testing"),
            ):
                self.assertNotIn("/", dwg)
                self.assertIn("-", dwg)

            ht = ctrl.harnesses_tab
            assert ctrl.builder_tab is not None and ctrl.builder_tab.view is not None
            self.assertEqual([c["name"] for c in ht.table.columns][:4], ["status", "title", "legacy_pn", "dwg_rev"])

            self.assertTrue(ctrl.builder_tab.create_new_harness(template_id=int(res["templates"]["TPL-PROD-0002"])))
            legacy_inp = ctrl.builder_tab.view.legacy_pn_inp
            self.assertEqual(legacy_inp.value, "")
            fire_change(legacy_inp, "OLD-HARN-7788")

            new_hid = ctrl.builder_tab.save_builder_as_new_drawing()
            assert new_hid is not None
            saved = repo.load_bundle(int(new_hid))
            assert saved is not None
            self.assertEqual((saved.harness.dwg_no, saved.harness.legacy_pn), ("STD-PROD-1000", "OLD-HARN-7788"))

            self.assertTrue(ctrl.builder_tab.load_harness_as_draft(int(new_hid)))
            self.assertEqual(legacy_inp.value, "OLD-HARN-7788")
            rev_b_id = ctrl.builder_tab.commit_new_revision()
            assert rev_b_id is not None
            rev_b = repo.load_bundle(int(rev_b_id))
            assert rev_b is not None
            self.assertEqual((rev_b.harness.dwg_no, rev_b.harness.legacy_pn), ("STD-PROD-1000-RB", "OLD-HARN-7788"))

            ht.f_legacy_inp.value = "7788"
            ht.refresh()
            self.assertEqual({r["dwg_no"] for r in ht.table.rows}, {"STD-PROD-1000", "STD-PROD-1000-RB"})
            self.assertTrue(all(r["legacy_pn"] == "OLD-HARN-7788" for r in ht.table.rows))

            ht.f_legacy_inp.value = "NO-SUCH-LEGACY"
            ht.refresh()
            self.assertEqual(ht.table.rows, [])

            ht.clear_filters()
            self.assertEqual((ht.f_legacy_inp.value, len(ht.table.rows)), ("", 5))

            svg_out = render_harness_diagram_svg(saved, conns_map, wires_map)
            self.assertIn("[Legacy: OLD-HARN-7788]", svg_out)
            self.assertIn("OLD-HARN-7788", render_manufacturing_overview_html(saved, conns_map, wires_map, diagram_svg=svg_out))
            self.assertIn("OLD-HARN-7788", render_continuity_html_form(saved, conns_map, wires_map, diagram_svg=svg_out))

            len_col = next(c for c in ht.table.columns if c["name"] == "length_m")
            self.assertEqual(len_col["label"], "Length")
            self.assertIn("max-width: 72px", len_col.get("style", ""))
            self.assertIn("max-width: 72px", len_col.get("headerStyle", ""))

    def test_external_link_field_base_url_resolution_and_tab1_column_replaces_artifacts(self) -> None:
        base = DEFAULT_EXTERNAL_LINK_BASE_URL.rstrip("/")
        self.assertEqual(resolve_external_link(""), "")
        self.assertEqual(resolve_external_link("   "), "")
        self.assertEqual(resolve_external_link("STD-PROD-1000"), f"{base}/STD-PROD-1000")
        self.assertEqual(resolve_external_link("/cab/42"), f"{base}/cab/42")
        self.assertEqual(resolve_external_link("https://wiki.internal/harness/99"), "https://wiki.internal/harness/99")
        self.assertEqual(resolve_external_link("javascript:alert(1)"), "")

        with open_studio(bootstrap=True) as (ctrl, db_file, res):
            repo = HarnessRepository(db_file)
            tpl2_id = int(res["templates"]["TPL-PROD-0002"])
            ht = ctrl.harnesses_tab
            assert ctrl.builder_tab is not None and ctrl.builder_tab.view is not None

            col_names = [c["name"] for c in ht.table.columns]
            self.assertNotIn("artifacts_url", col_names)
            self.assertEqual(col_names[-1], "external_link_url")
            self.assertEqual(next(c for c in ht.table.columns if c["name"] == "external_link_url")["label"], "Link")

            self.assertTrue(ctrl.builder_tab.create_new_harness(template_id=tpl2_id))
            link_inp = ctrl.builder_tab.view.external_link_inp
            self.assertEqual(link_inp.value, "")
            fire_change(link_inp, "drawings/STD-PROD-1000")

            new_hid = ctrl.builder_tab.save_builder_as_new_drawing()
            assert new_hid is not None
            saved = repo.load_bundle(int(new_hid))
            assert saved is not None
            self.assertEqual(saved.harness.external_link, "drawings/STD-PROD-1000")

            ht.refresh()
            row_a = next(r for r in ht.table.rows if r["id"] == int(new_hid))
            self.assertEqual(row_a["external_link_url"], f"{base}/drawings/STD-PROD-1000")

            self.assertTrue(ctrl.builder_tab.load_harness_as_draft(int(new_hid)))
            self.assertEqual(link_inp.value, "drawings/STD-PROD-1000")
            rev_b_id = ctrl.builder_tab.commit_new_revision()
            assert rev_b_id is not None
            rev_b = repo.load_bundle(int(rev_b_id))
            assert rev_b is not None
            self.assertEqual(rev_b.harness.external_link, "drawings/STD-PROD-1000")
            self.assertEqual(next(r for r in ht.table.rows if r["id"] == tpl2_id)["external_link_url"], "")

    def test_physical_cores_for_cable_and_reindex_draft_connections_unique_ids(self) -> None:
        from studio.views.builder_draft import core_options_for_cable

        w = WireSpec(id=1, name="4C", gauge="0.25 mm2", colors=["BN", "WH", "BK", "BK"], has_shield=True)
        bundle = HarnessBundle(
            harness=Harness(id=1, dwg_no="STD-PROD-1003", title="Cores", rev="A"),
            cables=[HarnessCable(id=1, harness_id=1, cable_key="W1", wire_id=1)],
            connections=[
                HarnessConnection(id=-1, harness_id=1, seq=1, from_endpoint="X1", from_pin="1", to_endpoint="X2", to_pin="1"),
                HarnessConnection(id=-2, harness_id=1, seq=2, from_endpoint="X1", from_pin="2", to_endpoint="X2", to_pin="2"),
                HarnessConnection(id=-3, harness_id=1, seq=3, from_endpoint="X1", from_pin="3", to_endpoint="X2", to_pin="3"),
            ],
        )
        self.assertEqual(physical_cores_for_cable(bundle, "W1", {1: w}), ["1", "2", "3", "4"])
        self.assertEqual(
            core_options_for_cable(bundle, "W1", {1: w}),
            {"1": "1 (BN)", "2": "2 (WH)", "3": "3 (BK)", "4": "4 (BK)", "SHLD": "SHLD"},
        )

        draft = bundle_to_draft(bundle)
        draft.bundle.connections.pop(0)
        reindex_draft_connections(draft)
        draft.bundle.connections.append(
            HarnessConnection(harness_id=1, seq=3, from_endpoint="X1", from_pin="4", to_endpoint="X2", to_pin="4")
        )
        reindex_draft_connections(draft)
        self.assertEqual([cn.id for cn in draft.bundle.connections], [-1, -2, -3])

    def test_ui_endpoint_rename_cable_delete_notes_clear_type_rev_and_save_as_new(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            db = Path(tmp) / "ui_reg.db"
            ensure_catalog_tables(db)
            with sqlite3.connect(str(db)) as conn:
                cid = upsert_connector(conn, "CONN-1", "Conn 1", "D-Sub", "male", 3)
                wid = upsert_wire(conn, "WIRE-1", "Wire 1", "0.25 mm2", "Multi-core", ["BN", "BU", "BK"])
                conn.commit()
            repo = HarnessRepository(db)
            repo.create_bundle(
                Harness(dwg_no="STD-PROD-1000", title="Rename & Rev Test", rev="A", notes="Initial note"),
                endpoints=[
                    HarnessEndpoint(harness_id=0, designator="X1", connector_id=cid, role=EndpointRole.SOURCE, sort_order=1),
                    HarnessEndpoint(harness_id=0, designator="X2", connector_id=cid, role=EndpointRole.ENDPOINT, sort_order=2),
                ],
                cables=[HarnessCable(harness_id=0, cable_key="W1", wire_id=wid, length_m=0.5, sort_order=1)],
                connections=[
                    HarnessConnection(harness_id=0, seq=1, signal_name="SIG1", from_endpoint="X1", from_pin="1", cable_key="W1", cable_core="1", to_endpoint="X2", to_pin="1"),
                ],
            )

            with open_studio(db, role="admin") as (ctrl, _, _):
                assert ctrl.builder_tab is not None and ctrl.builder_tab.view is not None
                assert ctrl.admin_tabs is not None and ctrl.admin_tabs.catalog_view is not None
                b_view, c_view = ctrl.builder_tab.view, ctrl.admin_tabs.catalog_view
                assert b_view.pin_table.view is not None

                # Quick-Add and inline Core selects strictly show canonical 1..N keys with color labels (never inject non-canonical tokens)
                expected_core_opts = {"1": "1 (BN)", "2": "2 (BU)", "3": "3 (BK)"}
                self.assertEqual(b_view.pin_table.view.qa_cc.options, expected_core_opts)
                inline_cc_sel = next(
                    e for e in walk_elems(b_view.pin_table.view.pin_table_container)
                    if getattr(e, "_kind", None) == "select" and e.options == expected_core_opts
                )
                self.assertEqual(inline_cc_sel.value, "1")

                # Non-canonical core values (e.g. 'RD' or 'BK') are never injected as separate list items; select clamps strictly to '1'
                assert ctrl.state.draft_harness is not None
                ctrl.state.draft_harness.bundle.connections[0].cable_core = "BK"
                b_view.refresh_all(reload_form_fields=False)
                clamped_cc_sel = next(
                    e for e in walk_elems(b_view.pin_table.view.pin_table_container)
                    if getattr(e, "_kind", None) == "select" and e.options == expected_core_opts
                )
                self.assertEqual(clamped_cc_sel.value, "1")
                self.assertNotIn("BK", clamped_cc_sel.options)
                ctrl.state.draft_harness.bundle.connections[0].cable_core = "1"
                b_view.refresh_all(reload_form_fields=False)

                # Endpoint rename updates connections referencing X1 -> J1
                x1_inp = next(e for e in walk_elems(b_view.endpoints_container) if getattr(e, "placeholder", None) == "X1")
                x1_inp.value = "J1"
                x1_inp.emit("blur")
                assert ctrl.state.draft_harness is not None
                self.assertEqual(ctrl.state.draft_harness.bundle.endpoints[0].designator, "J1")
                self.assertEqual(ctrl.state.draft_harness.bundle.connections[0].from_endpoint, "J1")

                # Removing the only cable succeeds and clears connection cable_key/cable_core
                del_w1_btn = next(e for e in walk_elems(b_view.cables_container) if getattr(e, "icon", None) == "close" and e._on_click is not None)
                del_w1_btn.click()
                self.assertEqual(ctrl.state.draft_harness.bundle.cables, [])
                self.assertEqual((ctrl.state.draft_harness.bundle.connections[0].cable_key, ctrl.state.draft_harness.bundle.connections[0].cable_core), ("", ""))

                # Clearing notes & changing Type to Custom saves empty notes and allocates lowest unused number (CC-PROD-1001)
                b_view.notes_editor.value = ""
                b_view.cat1_sel.value = "Custom"
                new_rev_hid = ctrl.builder_tab.commit_new_revision()
                assert new_rev_hid is not None
                saved_rev = repo.load_bundle(new_rev_hid)
                assert saved_rev is not None
                self.assertEqual((saved_rev.harness.notes, saved_rev.harness.dwg_no, saved_rev.harness.rev), ("", "CC-PROD-1001", "A"))

                # Change status updates loaded draft's status immediately
                ctrl.harnesses_tab.change_harness_status(HarnessStatus.RELEASED, new_rev_hid)
                self.assertEqual(ctrl.state.draft_harness.bundle.harness.status, HarnessStatus.RELEASED)

                # Admin Save as New with unchanged Part Number must NOT overwrite existing connector
                c_view.comp_conn_pn.value = "CONN-1"
                c_view.comp_conn_name.value = "Should Not Overwrite"
                ctrl.admin_tabs.save_connector(as_new=True)
                self.assertEqual(load_catalog_maps(db)[0][cid].name, "Conn 1")

    def test_builder_type_stage_change_matches_committed_revision(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            db = Path(tmp) / "rev_sync.db"
            ensure_catalog_tables(db)
            with sqlite3.connect(str(db)) as conn:
                cid = upsert_connector(conn, "C-1", "Conn 1", "D-Sub", "male", 2)
                wid = upsert_wire(conn, "W-1", "Wire 1", "0.25 mm2", "Multi-core", ["RD", "BK"])
                conn.commit()
            repo = HarnessRepository(db)
            repo.create_bundle(
                Harness(dwg_no="STD-PROD-1000-RA", title="Rev A", rev="A", cat_l1="Standard", cat_l2="Production"),
                endpoints=[HarnessEndpoint(harness_id=0, designator="X1", connector_id=cid)],
                cables=[HarnessCable(harness_id=0, cable_key="W1", wire_id=wid)],
                connections=[],
            )
            hid_b, _, _ = repo.create_bundle(
                Harness(dwg_no="STD-PROD-1000-RB", title="Rev B", rev="B", cat_l1="Standard", cat_l2="Production"),
                endpoints=[HarnessEndpoint(harness_id=0, designator="X1", connector_id=cid)],
                cables=[HarnessCable(harness_id=0, cable_key="W1", wire_id=wid)],
                connections=[],
            )
            hid_high, _, _ = repo.create_bundle(
                Harness(dwg_no="STD-PROD-1005", title="High Numbered", rev="A", cat_l1="Standard", cat_l2="Production"),
                endpoints=[HarnessEndpoint(harness_id=0, designator="X1", connector_id=cid)],
                cables=[HarnessCable(harness_id=0, cable_key="W1", wire_id=wid)],
                connections=[],
            )

            with open_studio(db) as (ctrl, _, _):
                assert ctrl.builder_tab is not None and ctrl.builder_tab.view is not None
                bview = ctrl.builder_tab.view
                self.assertTrue(ctrl.builder_tab.load_harness_as_draft(hid_b))

                # Switch Standard -> Template -> Standard restores STD-PROD-1000-RB
                bview.cat1_sel.value = "Template"
                bview._on_builder_type_stage_change()
                self.assertEqual((ctrl.state.dwg_no, ctrl.state.rev), ("TPL-PROD-0001", "A"))
                bview.cat1_sel.value = "Standard"
                bview._on_builder_type_stage_change()
                self.assertEqual((ctrl.state.dwg_no, ctrl.state.rev), ("STD-PROD-1000-RB", "B"))

                # Switch Stage Production -> Development allocates lowest unused 1001 (not 1000 or 1006)
                bview.cat2_sel.value = "Development"
                bview._on_builder_type_stage_change()
                self.assertEqual((ctrl.state.dwg_no, ctrl.state.rev), ("STD-DEV-1001", "A"))
                new_id = ctrl.builder_tab.commit_new_revision()
                assert new_id is not None
                saved = repo.load_bundle(new_id)
                assert saved is not None
                self.assertEqual((saved.harness.dwg_no, saved.harness.rev), ("STD-DEV-1001", "A"))

                # Opening high-numbered STD-PROD-1005 and saving a new drawing fills gap at 1002 (never skips to 1006)
                self.assertTrue(ctrl.builder_tab.load_harness_as_draft(hid_high))
                new_from_high = ctrl.builder_tab.save_builder_as_new_drawing()
                assert new_from_high is not None
                saved_from_high = repo.load_bundle(new_from_high)
                assert saved_from_high is not None
                self.assertEqual((saved_from_high.harness.dwg_no, saved_from_high.harness.rev), ("STD-PROD-1002", "A"))

                # Changing Type on STD-PROD-1005 allocates lowest unused 1003 (never copies 1005 into CC-PROD-1005)
                self.assertTrue(ctrl.builder_tab.load_harness_as_draft(hid_high))
                bview.cat1_sel.value = "Custom"
                bview._on_builder_type_stage_change()
                self.assertEqual((ctrl.state.dwg_no, ctrl.state.rev), ("CC-PROD-1003", "A"))
                custom_from_high = ctrl.builder_tab.commit_new_revision()
                assert custom_from_high is not None
                saved_custom = repo.load_bundle(custom_from_high)
                assert saved_custom is not None
                self.assertEqual((saved_custom.harness.dwg_no, saved_custom.harness.rev), ("CC-PROD-1003", "A"))

                # Keeping Type/Stage unchanged on STD-PROD-1005 still increments its own revision to STD-PROD-1005-RB
                self.assertTrue(ctrl.builder_tab.load_harness_as_draft(hid_high))
                high_rev_b = ctrl.builder_tab.commit_new_revision()
                assert high_rev_b is not None
                saved_high_b = repo.load_bundle(high_rev_b)
                assert saved_high_b is not None
                self.assertEqual((saved_high_b.harness.dwg_no, saved_high_b.harness.rev), ("STD-PROD-1005-RB", "B"))

    def test_tab1_row_click_and_unrelated_delete_do_not_clobber_builder_draft(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            db = Path(tmp) / "decoupled.db"
            ensure_catalog_tables(db)
            repo = HarnessRepository(db)
            hid_a = repo.upsert_harness(Harness(dwg_no="STD-PROD-1000-RA", title="Harness A", rev="A"))
            hid_b = repo.upsert_harness(Harness(dwg_no="STD-PROD-1001-RA", title="Harness B", rev="A"))
            hid_c = repo.upsert_harness(Harness(dwg_no="STD-PROD-1002-RA", title="Harness C", rev="A"))

            with open_studio(db) as (ctrl, _, _):
                assert ctrl.builder_tab is not None and ctrl.builder_tab.view is not None
                bview = ctrl.builder_tab.view

                self.assertTrue(ctrl.builder_tab.load_harness_as_draft(hid_a))
                bview.title_inp.value = "Unsaved Draft Edit"
                bview._on_meta_field_edit()
                assert ctrl.state.draft_harness is not None
                self.assertTrue(ctrl.state.draft_harness.dirty)

                # Clicking Row B selects B in Tab 1 WITHOUT overwriting Tab 2's active draft
                ctrl.harnesses_tab.table.emit("row-click", types.SimpleNamespace(args={"row": {"id": hid_b}}))
                self.assertEqual(ctrl.state.harness_id, hid_b)
                self.assertEqual([r["id"] for r in ctrl.harnesses_tab.table.selected], [hid_b])
                self.assertEqual((ctrl.state.draft_harness.source_harness_id, ctrl.state.draft_harness.bundle.harness.title, ctrl.state.draft_harness.dirty), (hid_a, "Unsaved Draft Edit", True))

                # Deleting unrelated Harness C in Tab 1 preserves Tab 2's active draft
                self.assertTrue(ctrl.harnesses_tab.delete_harness_by_id(hid_c))
                self.assertEqual((ctrl.state.draft_harness.source_harness_id, ctrl.state.draft_harness.bundle.harness.title, ctrl.state.draft_harness.dirty), (hid_a, "Unsaved Draft Edit", True))

                # Clicking Open in Builder explicitly loads selected Row B into Tab 2
                ctrl.builder_tab.open_active_in_builder()
                self.assertEqual((ctrl.state.draft_harness.source_harness_id, ctrl.state.draft_harness.bundle.harness.title, ctrl.state.draft_harness.dirty), (hid_b, "Harness B", False))


if __name__ == "__main__":
    unittest.main()
