"""Tests for role isolation (viewer/editor/admin), drawing pictures, and admin-only delete."""

from __future__ import annotations

import asyncio
import base64
import io
import logging
import os
from pathlib import Path
import re
import sqlite3
import tempfile
import types
import unittest
from unittest.mock import patch
import zipfile

from fastapi import FastAPI
from fastapi.testclient import TestClient

from nicegui_stubs import find_button, install_nicegui_stubs, open_studio, walk_elems
from studio.catalog import (
    add_signal_to_group,
    catalog_connection,
    ensure_catalog_tables,
    load_catalog_maps,
    load_signal_definitions,
    load_signal_groups,
    save_connector,
    upsert_connector,
    upsert_signal_group,
    upsert_wire,
)
from studio.diagram import render_harness_diagram_svg
from studio.harness import (
    EndpointRole,
    Harness,
    HarnessCable,
    HarnessConnection,
    HarnessEndpoint,
    HarnessImage,
    HarnessRepository,
    HarnessStatus,
    artifact_bundle_filename_for_harness,
    report_filenames_for_harness,
    resolve_image_src,
    validate_uploaded_image,
)
from studio.report_service import (
    build_harness_artifact_zip_bytes,
    register_api_and_report_routes,
    render_artifact_zip_by_filename,
    render_harness_reports_html,
    render_primary_image_by_filename,
    render_report_by_filename,
    store_draft_preview,
)
from studio.reports import render_continuity_html_form, render_manufacturing_overview_html
from studio.search import search_compatible_harnesses_payload
from studio.state import MAX_IMAGE_UPLOAD_BYTES, RoleCapabilities, check_upload_size

_PNG_1 = base64.b64decode("iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAQAAAC1HAwCAAAAC0lEQVR42mNk+A8AAQUBAScY42YAAAAASUVORK5CYII=")
_PNG_2 = base64.b64decode("iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAYAAAAfFcSJAAAADUlEQVR42mP8z8BQDwAEhQGAhKmMIQAAAABJRU5ErkJggg==")


class TestRolesAndHarnessImages(unittest.TestCase):
    def setUp(self) -> None:
        install_nicegui_stubs()
        import app as app_mod

        self.app_mod = app_mod
        self.tmp_dir = tempfile.TemporaryDirectory()
        self.db_path = Path(self.tmp_dir.name) / "test_roles.db"
        ensure_catalog_tables(self.db_path)
        self.repo = HarnessRepository(self.db_path)
        self.hid_dwg = self.repo.upsert_harness(
            Harness(dwg_no="STD-PROD-1001", title="Main Sensor Harness", rev="A", cat_l1="Standard", cat_l2="Production")
        )
        self.hid_tpl = self.repo.upsert_harness(
            Harness(dwg_no="TPL-PROD-0001", title="Base Template", rev="A", cat_l1="Template", cat_l2="Production")
        )

    def tearDown(self) -> None:
        os.environ.pop(self.app_mod.APP_ROLE_ENV, None)
        self.app_mod.reset_app_config()
        self.tmp_dir.cleanup()

    def test_cli_role_and_port_parsing(self) -> None:
        app_mod = self.app_mod
        for argv, exp_role, exp_port, exp_host in (
            (["--role", "editor", "--port", "8082", "--host", "127.0.0.1"], "editor", 8082, "127.0.0.1"),
            (["--role=viewer", "--port", "8081"], "viewer", 8081, None),
            (["--role", "admin", "--port", "8083"], "admin", 8083, None),
        ):
            role, rem = app_mod.parse_cli_args(argv)
            self.assertEqual((role, rem, app_mod.get_app_role(), app_mod.get_app_config().port), (exp_role, [], exp_role, exp_port))
            if exp_host is not None:
                self.assertEqual(app_mod.get_app_config().host, exp_host)

        buf = io.StringIO()
        with patch("sys.stdout", buf), patch.object(app_mod.ui, "run") as m_run:
            app_mod.main(["--help"])
        m_run.assert_not_called()
        self.assertIn("--role", buf.getvalue())

    def test_console_entrypoints_and_flake_manifest_parity(self) -> None:
        app_mod = self.app_mod
        calls: list[dict[str, object]] = []
        with patch.object(app_mod.ui, "run", side_effect=lambda **kw: calls.append(kw)):
            app_mod.main_viewer(["--port", "8081"])
            self.assertEqual((app_mod.get_app_role(), calls[-1]["port"], calls[-1]["title"]), ("viewer", 8081, "Harness Studio (Viewer)"))
            app_mod.main_editor(["--port", "8082"])
            self.assertEqual((app_mod.get_app_role(), calls[-1]["port"]), ("editor", 8082))
            app_mod.main_admin(["--port", "8083"])
            self.assertEqual((app_mod.get_app_role(), calls[-1]["port"]), ("admin", 8083))
            # Explicit --role on CLI overrides the wrapper default
            app_mod.main_viewer(["--role", "editor", "--port", "8090"])
            self.assertEqual((app_mod.get_app_role(), calls[-1]["port"]), ("editor", 8090))

        root = Path(__file__).resolve().parent.parent
        script_bins = set(re.findall(r"^(harness-studio[a-z-]*)\s*=", (root / "pyproject.toml").read_text(encoding="utf-8"), flags=re.MULTILINE))
        flake_bins = set(re.findall(r'mkApp\s+"(harness-studio[a-z-]*)"', (root / "flake.nix").read_text(encoding="utf-8")))
        self.assertEqual(
            script_bins,
            {"harness-studio", "harness-studio-viewer", "harness-studio-editor", "harness-studio-admin", "harness-studio-bootstrap", "harness-studio-search"},
        )
        self.assertEqual(flake_bins, script_bins)

    def _render_page_for_role(self, role: str):
        with open_studio(self.db_path, role=role) as (ctrl, _, _):
            elems = walk_elems(ctrl._page_root)
            tabs = [str(e.text) for e in elems if e._kind == "tab"]
            buttons = [str(e.text) for e in elems if e._kind == "button"]
            inputs = [str(getattr(e, "label", "")) for e in elems if e._kind == "input" and getattr(e, "label", "")]
            return ctrl, tabs, buttons, inputs

    def test_role_permissions_strict_isolation_and_delete_enforcement(self) -> None:
        self.assertFalse(RoleCapabilities.for_role("viewer").can_delete_catalog)
        self.assertFalse(RoleCapabilities.for_role("editor").can_delete_catalog)
        self.assertTrue(RoleCapabilities.for_role("admin").can_delete_catalog)

        # With only drafts in DB, viewer starts with harness_id=None (never selects a draft/template)
        v_ctrl, v_tabs, v_btns, v_inputs = self._render_page_for_role("viewer")
        self.assertEqual((v_ctrl.state.harness_id, v_tabs, v_ctrl.builder_tab, v_ctrl.admin_tabs), (None, [], None, None))
        for tok in ("Pin A", "Pin B"):
            self.assertIn(tok, v_inputs)
        for tok in ("X1", "X2", "Rev"):
            self.assertNotIn(tok, v_inputs)
        for btn in ("View Picture", "Download Artifacts", "Attach Image", "Change Status", "Delete Drawing / Template"):
            self.assertNotIn(btn, v_btns)
        self.assertFalse(v_ctrl.delete_harness_by_id(self.hid_dwg))
        self.assertIsNotNone(self.repo.load_bundle(self.hid_dwg))

        # When a released drawing exists after a draft, viewer initializes harness_id to the released drawing
        hid_rel = self.repo.upsert_harness(Harness(dwg_no="STD-PROD-1099", title="Released Harness", rev="A", status=HarnessStatus.RELEASED))
        v_ctrl_rel, _, _, _ = self._render_page_for_role("viewer")
        self.assertEqual(v_ctrl_rel.state.harness_id, hid_rel)
        self.repo.delete_harness(hid_rel)

        e_ctrl, e_tabs, e_btns, _ = self._render_page_for_role("editor")
        self.assertEqual(e_tabs, ["1. Harnesses", "2. Harness Builder", "3. Connectors", "4. Wires", "5. Signals"])
        self.assertIsNotNone(e_ctrl.builder_tab)
        self.assertIsNotNone(e_ctrl.admin_tabs)
        for btn in ("Attach Image", "Change Status", "Create Connector", "Create Wire Spec", "Create Group", "Create Signal"):
            self.assertIn(btn, e_btns)
        for btn in ("View Picture", "Download Artifacts", "Delete Drawing / Template", "Delete", "Delete Group", "Delete Signal", "Edit in Builder"):
            self.assertNotIn(btn, e_btns)
        self.assertFalse(e_ctrl.delete_harness_by_id(self.hid_dwg))
        self.assertIsNotNone(self.repo.load_bundle(self.hid_dwg))

        a_ctrl, a_tabs, a_btns, _ = self._render_page_for_role("admin")
        self.assertEqual(len(a_tabs), 5)
        self.assertIsNotNone(a_ctrl.builder_tab)
        self.assertIsNotNone(a_ctrl.admin_tabs)
        for btn in ("Attach Image", "Change Status", "Delete Drawing / Template"):
            self.assertIn(btn, a_btns)
        for btn in ("View Picture", "Download Artifacts"):
            self.assertNotIn(btn, a_btns)
        self.assertTrue(a_ctrl.delete_harness_by_id(self.hid_tpl))
        self.assertIsNone(self.repo.load_bundle(self.hid_tpl))
        self.assertTrue(a_ctrl.delete_harness_by_id(self.hid_dwg))
        self.assertIsNone(self.repo.load_bundle(self.hid_dwg))

    def test_multiple_harness_images_captions_revisions_reports_and_zip(self) -> None:
        png_2 = _PNG_1 + b"\x00"
        svg_3 = b'<svg xmlns="http://www.w3.org/2000/svg" width="10" height="10"><rect width="10" height="10" fill="red"/></svg>'

        saved = self.repo.replace_harness_images(
            self.hid_dwg,
            [
                HarnessImage(self.hid_dwg, _PNG_1, "image/png", "overview.png", caption="Full harness view"),
                HarnessImage(self.hid_dwg, png_2, "image/png", "x1_closeup.png", caption="X1 pinout"),
                HarnessImage(self.hid_dwg, svg_3, "image/svg+xml", "label.svg", caption="Cable label"),
            ],
        )
        self.assertEqual(len(saved), 3)
        self.assertEqual(next(h for h in self.repo.list_harnesses() if h.id == self.hid_dwg).image_count, 3)

        bundle = self.repo.load_bundle(self.hid_dwg)
        assert bundle is not None
        self.assertEqual([i.caption for i in bundle.images], ["Full harness view", "X1 pinout", "Cable label"])

        # Manufacturing Overview renders multi-image grid with all 3 photos & captions
        conns, wires = load_catalog_maps(self.db_path)
        _atr, mfg_html = render_harness_reports_html(bundle, conns, wires)
        for tok in ("Attached Drawing Pictures / Reference Photos (3)", 'class="photo-grid"', "Full harness view (overview.png)", "X1 pinout (x1_closeup.png)", "Cable label (label.svg)"):
            self.assertIn(tok, mfg_html)

        # Artifact ZIP contains numbered photo files for multi-image harnesses
        _zname, zbytes = build_harness_artifact_zip_bytes(bundle, conns, wires)
        with zipfile.ZipFile(io.BytesIO(zbytes), "r") as zf:
            for fname, payload in (
                ("STD-PROD-1001_A_photo_01.png", _PNG_1),
                ("STD-PROD-1001_A_photo_02.png", png_2),
                ("STD-PROD-1001_A_photo_03.svg", svg_3),
            ):
                self.assertIn(fname, zf.namelist())
                self.assertEqual(zf.read(fname), payload)

        # Committing a new revision through Builder carries ALL 3 images and captions forward,
        # and HarnessesTab multi-upload modal uploads 2 images via _att_dlg callback & saves
        with open_studio(self.db_path, role="editor") as (ctrl, _, _):
            assert ctrl.builder_tab is not None
            self.assertTrue(ctrl.builder_tab.load_harness_as_draft(self.hid_dwg))
            rev_b_id = ctrl.builder_tab.commit_new_revision()
            assert rev_b_id is not None
            rev_b = self.repo.load_bundle(int(rev_b_id))
            assert rev_b is not None
            self.assertEqual([i.image_blob for i in rev_b.images], [_PNG_1, png_2, svg_3])
            self.assertEqual([i.caption for i in rev_b.images], ["Full harness view", "X1 pinout", "Cable label"])

            row_dwg = next(r for r in ctrl.harnesses_tab.table.rows if r["id"] == self.hid_dwg)
            self.assertEqual(row_dwg["image_count"], 3)

            ctrl.harnesses_tab.open_image_attach_modal(self.hid_tpl)
            up_el = next(e for e in walk_elems(ctrl.harnesses_tab._att_dlg) if hasattr(e, "on_upload"))
            asyncio.run(up_el.on_upload(types.SimpleNamespace(name="img1.png", type="image/png", content=_PNG_1)))
            asyncio.run(up_el.on_upload(types.SimpleNamespace(name="img2.png", type="image/png", content=png_2)))
            save_btn = find_button(ctrl.harnesses_tab._att_dlg, "Save Images")
            assert save_btn is not None
            save_btn.click()

            tpl_reloaded = self.repo.load_bundle(self.hid_tpl)
            assert tpl_reloaded is not None
            self.assertEqual([i.image_path for i in tpl_reloaded.images], ["img1.png", "img2.png"])
            ctrl.harnesses_tab.open_image_viewer_modal(self.hid_tpl)

    def test_headless_run_kwargs_upload_cap_fk_delete_guard_and_audit_logs(self) -> None:
        app_mod = self.app_mod

        # Headless production defaults: show=False, reload=False unless --reload passed
        app_mod.parse_cli_args(["--role", "editor", "--port", "8082", "--host", "127.0.0.1"])
        kw_prod = app_mod.build_run_kwargs()
        self.assertEqual((kw_prod["show"], kw_prod["reload"], kw_prod["port"], kw_prod["host"]), (False, False, 8082, "127.0.0.1"))

        app_mod.parse_cli_args(["--role", "admin", "--reload"])
        kw_dev = app_mod.build_run_kwargs()
        self.assertEqual((kw_dev["show"], kw_dev["reload"]), (False, True))

        # Upload size cap helper
        self.assertIsNone(check_upload_size(b"x" * 1024))
        oversized_err = check_upload_size(b"x" * (MAX_IMAGE_UPLOAD_BYTES + 1))
        assert oversized_err is not None
        self.assertIn("Maximum allowed size", oversized_err)

        # Foreign-key enforcement via catalog_connection prevents deleting a referenced connector
        with catalog_connection(self.db_path) as conn:
            cid = upsert_connector(conn, "CONN-FK-1", "FK Test Conn", "Header", "male", ["1", "2"])
        self.repo.upsert_endpoint(HarnessEndpoint(self.hid_dwg, "X1", cid, EndpointRole.SOURCE, 1))
        with self.assertRaises(sqlite3.IntegrityError):
            with catalog_connection(self.db_path) as conn:
                conn.execute("DELETE FROM connectors WHERE id = ?", (cid,))

        # Oversized upload in HarnessesTab modal is rejected cleanly; delete emits audit log
        with open_studio(self.db_path, role="admin") as (ctrl, _, _):
            ctrl.harnesses_tab.open_image_attach_modal(self.hid_tpl)
            up_el = next(e for e in walk_elems(ctrl.harnesses_tab._att_dlg) if hasattr(e, "on_upload"))
            self.assertEqual(getattr(up_el, "max_file_size", None), MAX_IMAGE_UPLOAD_BYTES)
            asyncio.run(up_el.on_upload(types.SimpleNamespace(name="huge.png", type="image/png", content=b"0" * (MAX_IMAGE_UPLOAD_BYTES + 10))))
            tpl_after = self.repo.load_bundle(self.hid_tpl)
            assert tpl_after is not None
            self.assertEqual(tpl_after.images, [])

            with self.assertLogs("harness_studio", level=logging.INFO) as cm:
                self.assertTrue(ctrl.delete_harness_by_id(self.hid_tpl))
            self.assertTrue(any("harness.deleted" in line for line in cm.output))

    def test_editor_is_add_only_while_admin_can_update_and_delete(self) -> None:
        with catalog_connection(self.db_path) as conn:
            cid = upsert_connector(conn, "CONN-EX-1", "Existing Conn", "Header", "male", ["1", "2"])
            wid = upsert_wire(conn, "WIRE-EX-1", "Existing Wire", "0.25 mm2", "Single", ["RD"])
        gid = upsert_signal_group(self.db_path, "Existing Group", max_current_a=10.0)
        add_signal_to_group(self.db_path, gid, "SIG_EX", typical_current_a=1.0)

        png_2 = _PNG_1 + b"\x00"
        self.repo.replace_harness_images(self.hid_dwg, [HarnessImage(self.hid_dwg, _PNG_1, "image/png", "orig.png", caption="Original")])

        # Catalog backend allow_update=False blocks updates on existing PN/group/signal
        with catalog_connection(self.db_path) as conn:
            for fn in (
                lambda: upsert_connector(conn, "CONN-EX-1", "Hack", "Header", "male", ["1", "2"], allow_update=False),
                lambda: upsert_connector(conn, "CONN-NEW-1", "Hack", "Header", "male", ["1", "2"], connector_id=cid, allow_update=False),
                lambda: upsert_wire(conn, "WIRE-EX-1", "Hack", "0.5 mm2", "Single", ["BK"], allow_update=False),
                lambda: upsert_wire(conn, "WIRE-NEW-1", "Hack", "0.5 mm2", "Single", ["BK"], wire_id=wid, allow_update=False),
            ):
                with self.assertRaises(ValueError):
                    fn()
        for fn in (
            lambda: upsert_signal_group(self.db_path, "Existing Group", max_current_a=20.0, allow_update=False),
            lambda: upsert_signal_group(self.db_path, "Renamed", max_current_a=20.0, group_id=gid, allow_update=False),
            lambda: add_signal_to_group(self.db_path, gid, "SIG_EX", typical_current_a=2.0, allow_update=False),
        ):
            with self.assertRaises(ValueError):
                fn()

        # Editor CAN add a brand-new group, brand-new multi-group signal, and append a new harness image
        gid2 = upsert_signal_group(self.db_path, "Editor Added Group", max_current_a=15.0, allow_update=False)
        add_signal_to_group(self.db_path, None, "SIG_MULTI", typical_current_a=2.0, group_ids=[gid, gid2], allow_update=False)
        sigs = {s["signal_name"]: s for s in load_signal_definitions(self.db_path)}
        self.assertEqual(sigs["SIG_MULTI"]["group_names"], ["Existing Group", "Editor Added Group"])

        # In Editor UI, image modal shows no Remove All and preserves existing image while appending new upload
        with open_studio(self.db_path, role="editor") as (ctrl, _, _):
            ctrl.harnesses_tab.open_image_attach_modal(self.hid_dwg)
            self.assertIsNone(find_button(ctrl.harnesses_tab._att_dlg, "Remove All"))
            up_el = next(e for e in walk_elems(ctrl.harnesses_tab._att_dlg) if hasattr(e, "on_upload"))
            asyncio.run(up_el.on_upload(types.SimpleNamespace(name="added_by_editor.png", type="image/png", content=png_2)))
            save_btn = find_button(ctrl.harnesses_tab._att_dlg, "Save Images")
            assert save_btn is not None
            save_btn.click()

            b_after = self.repo.load_bundle(self.hid_dwg)
            assert b_after is not None
            self.assertEqual([i.image_path for i in b_after.images], ["orig.png", "added_by_editor.png"])
            self.assertEqual(b_after.images[0].caption, "Original")
            self.assertEqual(len(load_signal_groups(self.db_path)), 2)

    def test_post_save_status_workflow_and_strict_viewer_released_isolation(self) -> None:
        with sqlite3.connect(str(self.db_path)) as conn:
            c1 = upsert_connector(conn, "C-2P", "2-Pin", "Header", "male", ["1", "2"])
            w1 = upsert_wire(conn, "W-2C", "2-Core", "0.25 mm2", "Multi-core", ["RD", "BK"])
            conn.commit()
        hid_rev_b = self.repo.upsert_harness(Harness(dwg_no="STD-PROD-1001-RB", title="Main Sensor Harness Rev B", rev="B", status=HarnessStatus.DRAFT))
        hid_review = self.repo.upsert_harness(Harness(dwg_no="STD-PROD-1002", title="Review Harness", rev="A", status=HarnessStatus.REVIEW))
        hid_rejected = self.repo.upsert_harness(Harness(dwg_no="STD-PROD-1003", title="Rejected Harness", rev="A", status=HarnessStatus.REJECTED))
        for hid in (self.hid_dwg, self.hid_tpl, hid_rev_b, hid_review, hid_rejected):
            self.repo.upsert_endpoint(HarnessEndpoint(hid, "X1", c1, EndpointRole.SOURCE, 1))
            self.repo.upsert_endpoint(HarnessEndpoint(hid, "X2", c1, EndpointRole.ENDPOINT, 2))
            self.repo.upsert_cable(HarnessCable(hid, "W1", w1, 0.5, 1))
            self.repo.replace_connections(
                hid,
                [HarnessConnection(harness_id=hid, seq=1, signal_name="SIG1", from_endpoint="X1", from_pin="1", cable_key="W1", cable_core="1", to_endpoint="X2", to_pin="1")],
            )

        # Default newly created drawing starts in DRAFT; Editor can change status freely post-save
        self.assertEqual(self.repo.load_bundle(self.hid_dwg).harness.status, HarnessStatus.DRAFT)
        e_ctrl, *_ = self._render_page_for_role("editor")
        self.assertIn("status", [c["name"] for c in e_ctrl.harnesses_tab.table.columns])
        self.assertIsNotNone(e_ctrl.harnesses_tab.f_status_sel)
        self.assertTrue(e_ctrl.harnesses_tab.change_harness_status("review", self.hid_dwg))
        self.assertEqual(self.repo.load_bundle(self.hid_dwg).harness.status, HarnessStatus.REVIEW)
        self.assertTrue(e_ctrl.harnesses_tab.change_harness_status(HarnessStatus.RELEASED, self.hid_dwg))
        self.assertEqual(self.repo.load_bundle(self.hid_dwg).harness.status, HarnessStatus.RELEASED)
        self.assertFalse(e_ctrl.harnesses_tab.change_harness_status("bogus_status", self.hid_dwg))

        # Admin can mark a template released (Viewer MUST still never see templates) & filter by status
        a_ctrl, *_ = self._render_page_for_role("admin")
        self.assertTrue(a_ctrl.harnesses_tab.change_harness_status("released", self.hid_tpl))
        self.assertEqual(self.repo.load_bundle(self.hid_tpl).harness.status, HarnessStatus.RELEASED)
        a_ctrl.harnesses_tab.f_status_sel.value = "rejected"
        a_ctrl.harnesses_tab.refresh()
        self.assertEqual([r["dwg_no"] for r in a_ctrl.harnesses_tab.table.rows], ["STD-PROD-1003"])
        a_ctrl.harnesses_tab.clear_filters()
        self.assertEqual(a_ctrl.harnesses_tab.f_status_sel.value, "")

        # Committing a new revision from a RELEASED drawing always starts as DRAFT
        assert a_ctrl.builder_tab is not None
        self.assertTrue(a_ctrl.builder_tab.load_harness_as_draft(self.hid_dwg))
        rev_c_id = a_ctrl.builder_tab.commit_new_revision()
        assert rev_c_id is not None
        self.assertEqual(self.repo.load_bundle(int(rev_c_id)).harness.status, HarnessStatus.DRAFT)

        # Viewer: cannot change status, sees NO templates or non-released, ONLY released non-templates
        v_ctrl, *_ = self._render_page_for_role("viewer")
        v_ht = v_ctrl.harnesses_tab
        self.assertFalse(v_ht.change_harness_status("draft", self.hid_dwg))
        self.assertEqual(self.repo.load_bundle(self.hid_dwg).harness.status, HarnessStatus.RELEASED)
        self.assertIsNone(v_ht.f_status_sel)
        self.assertNotIn("status", [c["name"] for c in v_ht.table.columns])
        self.assertEqual([r["dwg_no"] for r in v_ht.table.rows], ["STD-PROD-1001"])

        # Viewer with "Newest revisions only" ON still sees Rev A (released) even though Rev B/C exist as draft
        v_ht.newest_rev_sw.value = True
        v_ht.refresh()
        self.assertEqual([r["dwg_no"] for r in v_ht.table.rows], ["STD-PROD-1001"])
        self.assertIsNotNone(v_ht._resolve_selected_bundle(self.hid_dwg))
        self.assertIsNone(v_ht._resolve_selected_bundle(hid_review))
        self.assertIsNone(v_ht._resolve_selected_bundle(self.hid_tpl))

        # Search API: admin/editor sees all; viewer (released_only=True) sees ONLY STD-PROD-1001
        self.assertGreaterEqual(len(search_compatible_harnesses_payload(self.repo, {"pairs": [["1", "1"]]})["matches"]), 5)
        resp_viewer = search_compatible_harnesses_payload(self.repo, {"pairs": [["1", "1"]]}, released_only=True)
        self.assertEqual([(m["dwg_no"], m["status"]) for m in resp_viewer["matches"]], [("STD-PROD-1001", "released")])

        # On-demand HTML reports, in-memory draft previews & ZIP bundles enforce released_only for viewer
        conns, wires = load_catalog_maps(self.db_path)
        preview_url, _ = store_draft_preview(self.repo.load_bundle(self.hid_dwg), conns, wires, kind="mfg", banner_text="DRAFT")
        preview_fname = Path(preview_url).name

        atr_rel, mfg_rel = report_filenames_for_harness(self.hid_dwg, "STD-PROD-1001", "A")
        zip_rel = artifact_bundle_filename_for_harness(self.hid_dwg, "STD-PROD-1001", "A")
        atr_rev, _ = report_filenames_for_harness(hid_review, "STD-PROD-1002", "A")
        zip_rev = artifact_bundle_filename_for_harness(hid_review, "STD-PROD-1002", "A")
        atr_tpl, _ = report_filenames_for_harness(self.hid_tpl, "TPL-PROD-0001", "A")
        zip_tpl = artifact_bundle_filename_for_harness(self.hid_tpl, "TPL-PROD-0001", "A")

        self.assertIsNotNone(render_report_by_filename(self.db_path, atr_rel, released_only=True))
        self.assertIsNotNone(render_report_by_filename(self.db_path, mfg_rel, released_only=True))
        self.assertIsNotNone(render_artifact_zip_by_filename(self.db_path, zip_rel, released_only=True))
        for fn in (atr_rev, atr_tpl, preview_fname):
            self.assertIsNone(render_report_by_filename(self.db_path, fn, released_only=True))
        for zfn in (zip_rev, zip_tpl):
            self.assertIsNone(render_artifact_zip_by_filename(self.db_path, zfn, released_only=True))
        self.assertIsNotNone(render_report_by_filename(self.db_path, preview_fname, released_only=False))

        # Reports & SVG headers reflect status and stamp status banners only on non-released drawings
        b_rel, b_rej, b_rev = self.repo.load_bundle(self.hid_dwg), self.repo.load_bundle(hid_rejected), self.repo.load_bundle(hid_review)
        assert b_rel and b_rej and b_rev
        svg_rel = render_harness_diagram_svg(b_rel, conns, wires)
        self.assertIn("Status: RELEASED", svg_rel)
        mfg_rel_html = render_manufacturing_overview_html(b_rel, conns, wires, diagram_svg=svg_rel)
        self.assertIn("RELEASED", mfg_rel_html)
        self.assertNotIn("NOT RELEASED FOR PRODUCTION", mfg_rel_html)
        self.assertNotIn("DO NOT BUILD", mfg_rel_html)
        self.assertIn("STATUS: REJECTED — DO NOT BUILD", render_continuity_html_form(b_rej, conns, wires))
        self.assertIn("STATUS: IN REVIEW — NOT RELEASED FOR PRODUCTION", render_manufacturing_overview_html(b_rev, conns, wires))

        # Primary image tooltip endpoint: serves first image, enforces viewer isolation, exposes thumb_url
        self.repo.replace_harness_images(
            self.hid_dwg,
            [HarnessImage(self.hid_dwg, _PNG_1, "image/png", "first.png"), HarnessImage(self.hid_dwg, _PNG_2, "image/png", "second.png")],
        )
        self.repo.replace_harness_images(hid_review, [HarnessImage(hid_review, _PNG_2, "image/png", "review_only.png")])
        self.repo.replace_harness_images(self.hid_tpl, [HarnessImage(self.hid_tpl, _PNG_2, "image/png", "tpl_only.png")])

        self.assertEqual(render_primary_image_by_filename(self.db_path, f"photo_{self.hid_dwg}.img", released_only=True), (_PNG_1, "image/png"))
        self.assertIsNone(render_primary_image_by_filename(self.db_path, f"photo_{hid_review}.img", released_only=True))
        self.assertIsNone(render_primary_image_by_filename(self.db_path, f"photo_{self.hid_tpl}.img", released_only=True))
        self.assertEqual(render_primary_image_by_filename(self.db_path, f"photo_{hid_review}.img", released_only=False), (_PNG_2, "image/png"))

        e_ctrl.harnesses_tab.refresh()
        self.assertEqual(e_ctrl.harnesses_tab.table.columns[0]["name"], "status")
        row_with_img = next(r for r in e_ctrl.harnesses_tab.table.rows if r["id"] == self.hid_dwg)
        row_no_img = next(r for r in e_ctrl.harnesses_tab.table.rows if r["id"] == hid_rejected)
        self.assertTrue(row_with_img["thumb_url"].startswith(f"/reports/photo_{self.hid_dwg}.img"))
        self.assertEqual(row_no_img["thumb_url"], "")

    def test_image_mime_validation_resolve_src_and_photo_endpoint_sandbox(self) -> None:
        tiny_png = b"\x89PNG\r\n\x1a\n" + b"\x00" * 32
        safe_m, err = validate_uploaded_image(b"<html><script>alert(1)</script></html>", "text/html")
        self.assertIsNone(safe_m)
        self.assertIsNotNone(err)
        self.assertEqual(validate_uploaded_image(tiny_png, "text/html"), ("image/png", None))

        for bad_src in ("javascript:alert(1)", "  JaVaScRiPt:alert(1)", "vbscript:msgbox(1)", "file:///etc/passwd", "data:text/html;base64,PHNjcmlwdD4="):
            self.assertEqual(resolve_image_src(bad_src), "")
        self.assertTrue(resolve_image_src("data:image/png;base64,iVBORw0KGgo=").startswith("data:image/png;base64,"))
        self.assertEqual(resolve_image_src("/assets/conn.png"), "/assets/conn.png")

        hid_html = self.repo.upsert_harness(Harness(dwg_no="STD-PROD-1900", title="Legacy HTML Photo", rev="A", status=HarnessStatus.RELEASED))
        hid_svg = self.repo.upsert_harness(Harness(dwg_no="STD-PROD-1901", title="SVG Photo", rev="A", status=HarnessStatus.RELEASED))
        hid_png = self.repo.upsert_harness(Harness(dwg_no="STD-PROD-1902", title="PNG Photo", rev="A", status=HarnessStatus.RELEASED))

        # Repository & catalog write APIs must reject text/html payloads
        with self.assertRaises(ValueError):
            self.repo.replace_harness_images(
                hid_html, [HarnessImage(harness_id=hid_html, image_blob=b"<html><script>alert(1)</script></html>", image_mime="text/html", image_path="p.html")]
            )
        with self.assertRaises(ValueError):
            save_connector(
                self.db_path, "PN-HTML", "Evil Conn", "D-Sub", "male", ["1", "2"],
                image_blob=b"<html><script>alert(1)</script></html>", image_mime="text/html",
            )

        # Simulate a legacy DB row with malicious MIME alongside valid SVG and PNG rows
        with sqlite3.connect(str(self.db_path)) as conn:
            conn.execute(
                "INSERT INTO harness_images (harness_id, image_path, image_mime, image_blob, caption, sort_order) VALUES (?, ?, ?, ?, ?, ?)",
                (hid_html, "evil.html", "text/html", b"<html><script>alert(1)</script></html>", "", 1),
            )
            conn.commit()
        self.repo.replace_harness_images(hid_svg, [HarnessImage(harness_id=hid_svg, image_blob=b"<svg><script>alert(1)</script></svg>", image_mime="image/svg+xml", image_path="evil.svg")])
        self.repo.replace_harness_images(hid_png, [HarnessImage(harness_id=hid_png, image_blob=tiny_png, image_mime="image/png", image_path="ok.png")])

        fapp = FastAPI()
        register_api_and_report_routes(fapp, lambda: self.db_path, role_provider=lambda: "viewer")
        client = TestClient(fapp)

        for hid, expected_ct in ((hid_html, "application/octet-stream"), (hid_svg, "image/svg+xml"), (hid_png, "image/png")):
            r = client.get(f"/reports/photo_{hid}.img")
            self.assertEqual((r.status_code, r.headers.get("content-type"), r.headers.get("content-security-policy"), r.headers.get("x-content-type-options")), (200, expected_ct, "sandbox", "nosniff"))


if __name__ == "__main__":
    unittest.main()
