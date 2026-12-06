"""Tests for role isolation (viewer/editor/admin), drawing pictures, and admin-only delete."""

from __future__ import annotations

import base64
import os
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from studio.catalog import ensure_catalog_tables, load_catalog_maps
from studio.harness import Harness, HarnessImage, HarnessRepository
from nicegui_stubs import install_nicegui_stubs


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
        app_mod = self.app_mod
        os.environ.pop(app_mod.APP_ROLE_ENV, None)
        app_mod._APP_ROLE_CLI = None
        app_mod._CLI_PORT = None
        app_mod._CLI_HOST = None
        app_mod._CLI_RELOAD = False
        self.tmp_dir.cleanup()

    def test_cli_role_and_port_parsing(self) -> None:
        app_mod = self.app_mod
        role, rem = app_mod.parse_cli_args(["--role", "editor", "--port", "8082", "--host", "127.0.0.1"])
        self.assertEqual(role, "editor")
        self.assertEqual(rem, [])
        self.assertEqual(app_mod.get_app_role(), "editor")
        self.assertEqual(app_mod._CLI_PORT, 8082)
        self.assertEqual(app_mod._CLI_HOST, "127.0.0.1")

        role_v, rem_v = app_mod.parse_cli_args(["--role=viewer", "--port", "8081"])
        self.assertEqual(role_v, "viewer")
        self.assertEqual(rem_v, [])
        self.assertEqual(app_mod.get_app_role(), "viewer")
        self.assertEqual(app_mod._CLI_PORT, 8081)

        role_a, rem_a = app_mod.parse_cli_args(["--role", "admin", "--port", "8083"])
        self.assertEqual(role_a, "admin")
        self.assertEqual(rem_a, [])
        self.assertEqual(app_mod.get_app_role(), "admin")
        self.assertEqual(app_mod._CLI_PORT, 8083)


    def test_console_entrypoints_and_flake_manifest_parity(self) -> None:
        import re as _re
        app_mod = self.app_mod
        calls: list[dict[str, object]] = []

        def _fake_run(**kwargs):
            calls.append(kwargs)

        with patch.object(app_mod.ui, "run", side_effect=_fake_run):
            app_mod.main_viewer(["--port", "8081"])
            self.assertEqual(app_mod.get_app_role(), "viewer")
            self.assertEqual(calls[-1]["port"], 8081)
            self.assertEqual(calls[-1]["title"], "Harness Studio (Viewer)")

            app_mod.main_editor(["--port", "8082"])
            self.assertEqual(app_mod.get_app_role(), "editor")
            self.assertEqual(calls[-1]["port"], 8082)

            app_mod.main_admin(["--port", "8083"])
            self.assertEqual(app_mod.get_app_role(), "admin")
            self.assertEqual(calls[-1]["port"], 8083)

            # Explicit --role on CLI overrides the wrapper default
            app_mod.main_viewer(["--role", "editor", "--port", "8090"])
            self.assertEqual(app_mod.get_app_role(), "editor")
            self.assertEqual(calls[-1]["port"], 8090)

        root = Path(__file__).resolve().parent.parent
        pyproject_src = (root / "pyproject.toml").read_text(encoding="utf-8")
        flake_src = (root / "flake.nix").read_text(encoding="utf-8")
        script_bins = set(_re.findall(r"^(harness-studio[a-z-]*)\s*=", pyproject_src, flags=_re.MULTILINE))
        flake_bins = set(_re.findall(r'mkApp\s+"(harness-studio[a-z-]*)"', flake_src))
        self.assertEqual(
            script_bins,
            {
                "harness-studio",
                "harness-studio-viewer",
                "harness-studio-editor",
                "harness-studio-admin",
                "harness-studio-bootstrap",
                "harness-studio-search",
            },
        )
        self.assertEqual(flake_bins, script_bins)

    def _render_page_for_role(self, role: str):
        app_mod = self.app_mod
        app_mod._APP_ROLE_CLI = role
        os.environ[app_mod.APP_ROLE_ENV] = role

        buttons: list[str] = []
        tabs: list[str] = []
        input_labels: list[str] = []
        orig_tab = app_mod.ui.tab
        orig_btn = app_mod.ui.button
        orig_inp = app_mod.ui.input

        def _tab(label="", *args, **kwargs):
            tabs.append(str(label))
            return orig_tab(label, *args, **kwargs)

        def _btn(label="", *args, **kwargs):
            buttons.append(str(label))
            return orig_btn(label, *args, **kwargs)

        def _inp(*args, **kwargs):
            lbl = kwargs.get("label") or (args[0] if args and isinstance(args[0], str) else "")
            if lbl:
                input_labels.append(str(lbl))
            return orig_inp(*args, **kwargs)

        with (
            patch.object(app_mod, "DEFAULT_DB_PATH", self.db_path),
            patch.object(app_mod.ui, "tab", side_effect=_tab),
            patch.object(app_mod.ui, "button", side_effect=_btn),
            patch.object(app_mod.ui, "input", side_effect=_inp),
        ):
            ctrl = app_mod.main_page()
            return ctrl, tabs, buttons, input_labels

    def test_role_permissions_strict_isolation_and_delete_enforcement(self) -> None:
        v_ctrl, v_tabs, v_btns, v_inputs = self._render_page_for_role("viewer")
        self.assertEqual(v_tabs, [])
        self.assertIsNone(v_ctrl.builder_tab)
        self.assertIsNone(v_ctrl.admin_tabs)
        self.assertIn("Pin A", v_inputs)
        self.assertIn("Pin B", v_inputs)
        self.assertNotIn("X1", v_inputs)
        self.assertNotIn("X2", v_inputs)
        self.assertNotIn("Rev", v_inputs)
        self.assertNotIn("View Picture", v_btns)
        self.assertNotIn("Download Artifacts", v_btns)
        self.assertNotIn("Attach Image", v_btns)
        self.assertNotIn("Change Status", v_btns)
        self.assertNotIn("Delete Drawing / Template", v_btns)
        self.assertFalse(v_ctrl.delete_harness_by_id(self.hid_dwg))
        self.assertIsNotNone(self.repo.load_bundle(self.hid_dwg))

        e_ctrl, e_tabs, e_btns, _ = self._render_page_for_role("editor")
        self.assertEqual(
            e_tabs,
            ["1. Harnesses", "2. Harness Builder", "3. Connectors", "4. Wires", "5. Signals"],
        )
        self.assertIsNotNone(e_ctrl.builder_tab)
        self.assertIsNotNone(e_ctrl.admin_tabs)
        self.assertNotIn("View Picture", e_btns)
        self.assertNotIn("Download Artifacts", e_btns)
        self.assertIn("Attach Image", e_btns)
        self.assertIn("Change Status", e_btns)
        self.assertIn("Create Connector", e_btns)
        self.assertIn("Create Wire Spec", e_btns)
        self.assertIn("Create Group", e_btns)
        self.assertIn("Create Signal", e_btns)
        self.assertNotIn("Delete Drawing / Template", e_btns)
        self.assertNotIn("Delete", e_btns)
        self.assertNotIn("Delete Group", e_btns)
        self.assertNotIn("Delete Signal", e_btns)
        self.assertNotIn("Edit in Builder", e_btns)
        self.assertFalse(e_ctrl.delete_harness_by_id(self.hid_dwg))
        self.assertIsNotNone(self.repo.load_bundle(self.hid_dwg))

        a_ctrl, a_tabs, a_btns, _ = self._render_page_for_role("admin")
        self.assertEqual(len(a_tabs), 5)
        self.assertIsNotNone(a_ctrl.builder_tab)
        self.assertIsNotNone(a_ctrl.admin_tabs)
        self.assertNotIn("View Picture", a_btns)
        self.assertNotIn("Download Artifacts", a_btns)
        self.assertIn("Attach Image", a_btns)
        self.assertIn("Change Status", a_btns)
        self.assertIn("Delete Drawing / Template", a_btns)
        self.assertTrue(a_ctrl.delete_harness_by_id(self.hid_tpl))
        self.assertIsNone(self.repo.load_bundle(self.hid_tpl))
        self.assertTrue(a_ctrl.delete_harness_by_id(self.hid_dwg))
        self.assertIsNone(self.repo.load_bundle(self.hid_dwg))


    def test_multiple_harness_images_captions_revisions_reports_and_zip(self) -> None:
        import asyncio
        import io
        import types
        import zipfile
        from studio.report_service import build_harness_artifact_zip_bytes, render_harness_reports_html

        png_1 = base64.b64decode(
            "iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAQAAAC1HAwCAAAAC0lEQVR42mNk+A8AAQUBAScY42YAAAAASUVORK5CYII="
        )
        png_2 = png_1 + b"\x00"
        svg_3 = b'<svg xmlns="http://www.w3.org/2000/svg" width="10" height="10"><rect width="10" height="10" fill="red"/></svg>'

        saved = self.repo.replace_harness_images(
            self.hid_dwg,
            [
                HarnessImage(self.hid_dwg, png_1, "image/png", "overview.png", caption="Full harness view"),
                HarnessImage(self.hid_dwg, png_2, "image/png", "x1_closeup.png", caption="X1 pinout"),
                HarnessImage(self.hid_dwg, svg_3, "image/svg+xml", "label.svg", caption="Cable label"),
            ],
        )
        self.assertEqual(len(saved), 3)

        # list_harnesses reports image_count == 3 directly from harness_images
        listed = next(h for h in self.repo.list_harnesses() if h.id == self.hid_dwg)
        self.assertEqual(listed.image_count, 3)

        bundle = self.repo.load_bundle(self.hid_dwg)
        assert bundle is not None
        self.assertEqual(len(bundle.images), 3)
        self.assertEqual([i.caption for i in bundle.images], ["Full harness view", "X1 pinout", "Cable label"])

        # Manufacturing Overview renders multi-image grid with all 3 photos & captions
        conns, wires = load_catalog_maps(self.db_path)
        _atr, mfg_html = render_harness_reports_html(bundle, conns, wires)
        self.assertIn("Attached Drawing Pictures / Reference Photos (3)", mfg_html)
        self.assertIn('class="photo-grid"', mfg_html)
        self.assertIn("Full harness view (overview.png)", mfg_html)
        self.assertIn("X1 pinout (x1_closeup.png)", mfg_html)
        self.assertIn("Cable label (label.svg)", mfg_html)

        # Artifact ZIP contains numbered photo files for multi-image harnesses
        _zname, zbytes = build_harness_artifact_zip_bytes(bundle, conns, wires)
        with zipfile.ZipFile(io.BytesIO(zbytes), "r") as zf:
            names = sorted(zf.namelist())
            self.assertIn("STD-PROD-1001_A_photo_01.png", names)
            self.assertIn("STD-PROD-1001_A_photo_02.png", names)
            self.assertIn("STD-PROD-1001_A_photo_03.svg", names)
            self.assertEqual(zf.read("STD-PROD-1001_A_photo_01.png"), png_1)
            self.assertEqual(zf.read("STD-PROD-1001_A_photo_02.png"), png_2)
            self.assertEqual(zf.read("STD-PROD-1001_A_photo_03.svg"), svg_3)

        # Committing a new revision through Builder carries ALL 3 images and captions forward
        e_ctrl, _tabs, _btns, _inps = self._render_page_for_role("editor")
        assert e_ctrl.builder_tab is not None
        self.assertTrue(e_ctrl.builder_tab.load_harness_as_draft(self.hid_dwg))
        rev_b_id = e_ctrl.builder_tab.commit_new_revision()
        self.assertIsNotNone(rev_b_id)
        rev_b = self.repo.load_bundle(int(rev_b_id))
        assert rev_b is not None
        self.assertEqual(len(rev_b.images), 3)
        self.assertEqual([i.image_blob for i in rev_b.images], [png_1, png_2, svg_3])
        self.assertEqual([i.caption for i in rev_b.images], ["Full harness view", "X1 pinout", "Cable label"])

        # HarnessesTab multi-upload modal: upload 2nd image via UI callback & save
        app_mod = self.app_mod
        app_mod._APP_ROLE_CLI = "editor"
        os.environ[app_mod.APP_ROLE_ENV] = "editor"
        uploaded_cbs = []
        created_btns = []
        orig_upload = app_mod.ui.upload
        orig_btn = app_mod.ui.button

        def _cap_upload(*a, **kw):
            if "on_upload" in kw:
                uploaded_cbs.append(kw["on_upload"])
            return orig_upload(*a, **kw)

        def _cap_btn(*a, **kw):
            el = orig_btn(*a, **kw)
            created_btns.append(el)
            return el

        with (
            patch.object(app_mod, "DEFAULT_DB_PATH", self.db_path),
            patch.object(app_mod.ui, "upload", side_effect=_cap_upload),
            patch.object(app_mod.ui, "button", side_effect=_cap_btn),
        ):
            ctrl = app_mod.main_page()
            # Table row reflects image_count == 3 for hid_dwg
            row_dwg = next(r for r in ctrl.harnesses_tab.table.rows if r["id"] == self.hid_dwg)
            self.assertEqual(row_dwg["image_count"], 3)

            # Open attach modal on hid_tpl (0 images), upload two images, then click Save Images
            uploaded_cbs.clear()
            created_btns.clear()
            ctrl.harnesses_tab.open_image_attach_modal(self.hid_tpl)
            self.assertEqual(len(uploaded_cbs), 1)
            asyncio.run(uploaded_cbs[0](types.SimpleNamespace(name="img1.png", type="image/png", content=png_1)))
            asyncio.run(uploaded_cbs[0](types.SimpleNamespace(name="img2.png", type="image/png", content=png_2)))
            save_btn = next(b for b in created_btns if b.text == "Save Images" and not b.deleted)
            save_btn.click()

            tpl_reloaded = self.repo.load_bundle(self.hid_tpl)
            assert tpl_reloaded is not None
            self.assertEqual(len(tpl_reloaded.images), 2)
            self.assertEqual([i.image_path for i in tpl_reloaded.images], ["img1.png", "img2.png"])

            # Open gallery viewer modal cleanly
            ctrl.harnesses_tab.open_image_viewer_modal(self.hid_tpl)


    def test_headless_run_kwargs_upload_cap_fk_delete_guard_and_audit_logs(self) -> None:
        import asyncio
        import logging
        import sqlite3
        import types
        from studio.catalog import catalog_connection, upsert_connector
        from studio.harness import EndpointRole, HarnessEndpoint
        from studio.state import MAX_IMAGE_UPLOAD_BYTES, check_upload_size

        app_mod = self.app_mod

        # Headless production defaults: show=False, reload=False unless --reload passed
        app_mod.parse_cli_args(["--role", "editor", "--port", "8082", "--host", "127.0.0.1"])
        kw_prod = app_mod.build_run_kwargs()
        self.assertFalse(kw_prod["show"])
        self.assertFalse(kw_prod["reload"])
        self.assertEqual(kw_prod["port"], 8082)
        self.assertEqual(kw_prod["host"], "127.0.0.1")

        app_mod.parse_cli_args(["--role", "admin", "--reload"])
        kw_dev = app_mod.build_run_kwargs()
        self.assertFalse(kw_dev["show"])
        self.assertTrue(kw_dev["reload"])

        # Upload size cap helper
        self.assertIsNone(check_upload_size(b"x" * 1024))
        oversized_err = check_upload_size(b"x" * (MAX_IMAGE_UPLOAD_BYTES + 1))
        self.assertIsNotNone(oversized_err)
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
        app_mod._APP_ROLE_CLI = "admin"
        os.environ[app_mod.APP_ROLE_ENV] = "admin"
        uploaded_cbs = []
        orig_upload = app_mod.ui.upload

        def _cap_upload(*a, **kw):
            if "on_upload" in kw:
                uploaded_cbs.append((kw["on_upload"], kw.get("max_file_size")))
            return orig_upload(*a, **kw)

        with (
            patch.object(app_mod, "DEFAULT_DB_PATH", self.db_path),
            patch.object(app_mod.ui, "upload", side_effect=_cap_upload),
        ):
            ctrl = app_mod.main_page()
            uploaded_cbs.clear()
            ctrl.harnesses_tab.open_image_attach_modal(self.hid_tpl)
            self.assertEqual(len(uploaded_cbs), 1)
            cb_fn, max_sz = uploaded_cbs[0]
            self.assertEqual(max_sz, MAX_IMAGE_UPLOAD_BYTES)
            asyncio.run(cb_fn(types.SimpleNamespace(name="huge.png", type="image/png", content=b"0" * (MAX_IMAGE_UPLOAD_BYTES + 10))))
            tpl_after = self.repo.load_bundle(self.hid_tpl)
            assert tpl_after is not None
            self.assertEqual(tpl_after.images, [])

            with self.assertLogs("harness_studio", level=logging.INFO) as cm:
                self.assertTrue(ctrl.delete_harness_by_id(self.hid_tpl))
            self.assertTrue(any("harness.deleted" in line for line in cm.output))


    def test_editor_is_add_only_while_admin_can_update_and_delete(self) -> None:
        import asyncio
        import types
        from studio.catalog import (
            add_signal_to_group,
            catalog_connection,
            load_signal_definitions,
            load_signal_groups,
            upsert_connector,
            upsert_signal_group,
            upsert_wire,
        )

        # Seed existing connector, wire, group, signal, and harness image
        with catalog_connection(self.db_path) as conn:
            cid = upsert_connector(conn, "CONN-EX-1", "Existing Conn", "Header", "male", ["1", "2"])
            wid = upsert_wire(conn, "WIRE-EX-1", "Existing Wire", "0.25 mm2", "Single", ["RD"])
        gid = upsert_signal_group(self.db_path, "Existing Group", max_current_a=10.0)
        add_signal_to_group(self.db_path, gid, "SIG_EX", typical_current_a=1.0)

        png_1 = base64.b64decode(
            "iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAQAAAC1HAwCAAAAC0lEQVR42mNk+A8AAQUBAScY42YAAAAASUVORK5CYII="
        )
        png_2 = png_1 + b"\x00"
        self.repo.replace_harness_images(
            self.hid_dwg,
            [HarnessImage(self.hid_dwg, png_1, "image/png", "orig.png", caption="Original")],
        )

        # Catalog backend allow_update=False blocks updates on existing PN/group/signal
        with catalog_connection(self.db_path) as conn:
            with self.assertRaises(ValueError):
                upsert_connector(conn, "CONN-EX-1", "Hack", "Header", "male", ["1", "2"], allow_update=False)
            with self.assertRaises(ValueError):
                upsert_connector(conn, "CONN-NEW-1", "Hack", "Header", "male", ["1", "2"], connector_id=cid, allow_update=False)
            with self.assertRaises(ValueError):
                upsert_wire(conn, "WIRE-EX-1", "Hack", "0.5 mm2", "Single", ["BK"], allow_update=False)
            with self.assertRaises(ValueError):
                upsert_wire(conn, "WIRE-NEW-1", "Hack", "0.5 mm2", "Single", ["BK"], wire_id=wid, allow_update=False)

        with self.assertRaises(ValueError):
            upsert_signal_group(self.db_path, "Existing Group", max_current_a=20.0, allow_update=False)
        with self.assertRaises(ValueError):
            upsert_signal_group(self.db_path, "Renamed", max_current_a=20.0, group_id=gid, allow_update=False)
        with self.assertRaises(ValueError):
            add_signal_to_group(self.db_path, gid, "SIG_EX", typical_current_a=2.0, allow_update=False)

        # Editor CAN add a brand-new group, brand-new multi-group signal, and append a new harness image
        gid2 = upsert_signal_group(self.db_path, "Editor Added Group", max_current_a=15.0, allow_update=False)
        add_signal_to_group(self.db_path, None, "SIG_MULTI", typical_current_a=2.0, group_ids=[gid, gid2], allow_update=False)
        sigs = {s["signal_name"]: s for s in load_signal_definitions(self.db_path)}
        self.assertEqual(sigs["SIG_MULTI"]["group_names"], ["Existing Group", "Editor Added Group"])

        # In Editor UI, image modal shows no Remove All and preserves existing image while appending new upload
        app_mod = self.app_mod
        app_mod._APP_ROLE_CLI = "editor"
        os.environ[app_mod.APP_ROLE_ENV] = "editor"
        uploaded_cbs = []
        created_btns = []
        orig_upload = app_mod.ui.upload
        orig_btn = app_mod.ui.button

        def _cap_upload(*a, **kw):
            if "on_upload" in kw:
                uploaded_cbs.append(kw["on_upload"])
            return orig_upload(*a, **kw)

        def _cap_btn(*a, **kw):
            el = orig_btn(*a, **kw)
            created_btns.append(el)
            return el

        with (
            patch.object(app_mod, "DEFAULT_DB_PATH", self.db_path),
            patch.object(app_mod.ui, "upload", side_effect=_cap_upload),
            patch.object(app_mod.ui, "button", side_effect=_cap_btn),
        ):
            ctrl = app_mod.main_page()
            uploaded_cbs.clear()
            created_btns.clear()
            ctrl.harnesses_tab.open_image_attach_modal(self.hid_dwg)
            self.assertNotIn("Remove All", [b.text for b in created_btns if not b.deleted])
            asyncio.run(uploaded_cbs[0](types.SimpleNamespace(name="added_by_editor.png", type="image/png", content=png_2)))
            save_btn = next(b for b in created_btns if b.text == "Save Images" and not b.deleted)
            save_btn.click()

            b_after = self.repo.load_bundle(self.hid_dwg)
            assert b_after is not None
            self.assertEqual([i.image_path for i in b_after.images], ["orig.png", "added_by_editor.png"])
            self.assertEqual(b_after.images[0].caption, "Original")

            self.assertEqual(len(load_signal_groups(self.db_path)), 2)



    def test_post_save_status_workflow_and_strict_viewer_released_isolation(self) -> None:
        import sqlite3
        from studio.catalog import upsert_connector, upsert_wire
        from studio.diagram import render_harness_diagram_svg
        from studio.harness import (
            EndpointRole,
            HarnessCable,
            HarnessConnection,
            HarnessEndpoint,
            HarnessStatus,
            artifact_bundle_filename_for_harness,
            report_filenames_for_harness,
        )
        from studio.report_service import render_artifact_zip_by_filename, render_report_by_filename, store_draft_preview
        from studio.reports import render_continuity_html_form, render_manufacturing_overview_html
        from studio.search import search_compatible_harnesses_payload

        with sqlite3.connect(str(self.db_path)) as conn:
            c1 = upsert_connector(conn, "C-2P", "2-Pin", "Header", "male", ["1", "2"])
            w1 = upsert_wire(conn, "W-2C", "2-Core", "0.25 mm2", "Multi-core", ["RD", "BK"])
            conn.commit()
        for hid in (self.hid_dwg, self.hid_tpl):
            self.repo.upsert_endpoint(HarnessEndpoint(hid, "X1", c1, EndpointRole.SOURCE, 1))
            self.repo.upsert_endpoint(HarnessEndpoint(hid, "X2", c1, EndpointRole.ENDPOINT, 2))
            self.repo.upsert_cable(HarnessCable(hid, "W1", w1, 0.5, 1))
            self.repo.replace_connections(
                hid,
                [HarnessConnection(harness_id=hid, seq=1, signal_name="SIG1", from_endpoint="X1", from_pin="1", cable_key="W1", cable_core="1", to_endpoint="X2", to_pin="1")],
            )

        hid_rev_b = self.repo.upsert_harness(
            Harness(dwg_no="STD-PROD-1001-RB", title="Main Sensor Harness Rev B", rev="B", status=HarnessStatus.DRAFT)
        )
        hid_review = self.repo.upsert_harness(
            Harness(dwg_no="STD-PROD-1002", title="Review Harness", rev="A", status=HarnessStatus.REVIEW)
        )
        hid_rejected = self.repo.upsert_harness(
            Harness(dwg_no="STD-PROD-1003", title="Rejected Harness", rev="A", status=HarnessStatus.REJECTED)
        )
        for hid in (hid_rev_b, hid_review, hid_rejected):
            self.repo.upsert_endpoint(HarnessEndpoint(hid, "X1", c1, EndpointRole.SOURCE, 1))
            self.repo.upsert_endpoint(HarnessEndpoint(hid, "X2", c1, EndpointRole.ENDPOINT, 2))
            self.repo.upsert_cable(HarnessCable(hid, "W1", w1, 0.5, 1))
            self.repo.replace_connections(
                hid,
                [HarnessConnection(harness_id=hid, seq=1, signal_name="SIG1", from_endpoint="X1", from_pin="1", cable_key="W1", cable_core="1", to_endpoint="X2", to_pin="1")],
            )

        # Default newly created drawing starts in DRAFT
        self.assertEqual(self.repo.load_bundle(self.hid_dwg).harness.status, HarnessStatus.DRAFT)

        # Editor can change status freely post-save
        e_ctrl, _tabs, _btns, _inps = self._render_page_for_role("editor")
        self.assertIn("status", [c["name"] for c in e_ctrl.harnesses_tab.table.columns])
        self.assertIsNotNone(e_ctrl.harnesses_tab.f_status_sel)
        self.assertTrue(e_ctrl.harnesses_tab.change_harness_status("review", self.hid_dwg))
        self.assertEqual(self.repo.load_bundle(self.hid_dwg).harness.status, HarnessStatus.REVIEW)
        self.assertTrue(e_ctrl.harnesses_tab.change_harness_status(HarnessStatus.RELEASED, self.hid_dwg))
        self.assertEqual(self.repo.load_bundle(self.hid_dwg).harness.status, HarnessStatus.RELEASED)
        self.assertFalse(e_ctrl.harnesses_tab.change_harness_status("bogus_status", self.hid_dwg))

        # Admin can also mark a template released — Viewer MUST still never see templates
        a_ctrl, _tabs, _btns, _inps = self._render_page_for_role("admin")
        self.assertTrue(a_ctrl.harnesses_tab.change_harness_status("released", self.hid_tpl))
        self.assertEqual(self.repo.load_bundle(self.hid_tpl).harness.status, HarnessStatus.RELEASED)

        # Status filter works for Admin/Editor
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

        # Viewer: cannot change status, sees NO templates, NO draft/review/rejected, ONLY released non-templates
        v_ctrl, _tabs, _btns, _inps = self._render_page_for_role("viewer")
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

        # Viewer bundle resolution blocks non-released and template drawings
        self.assertIsNotNone(v_ht._resolve_selected_bundle(self.hid_dwg))
        self.assertIsNone(v_ht._resolve_selected_bundle(hid_review))
        self.assertIsNone(v_ht._resolve_selected_bundle(self.hid_tpl))

        # Search API: admin/editor sees all matching drawings; viewer (released_only=True) sees ONLY STD-PROD-1001
        resp_all = search_compatible_harnesses_payload(self.repo, {"pairs": [["1", "1"]]})
        self.assertGreaterEqual(len(resp_all["matches"]), 5)
        resp_viewer = search_compatible_harnesses_payload(self.repo, {"pairs": [["1", "1"]]}, released_only=True)
        self.assertEqual([m["dwg_no"] for m in resp_viewer["matches"]], ["STD-PROD-1001"])
        self.assertEqual(resp_viewer["matches"][0]["status"], "released")

        # On-demand HTML reports, in-memory draft previews & ZIP bundles enforce released_only for viewer
        conns_pre, wires_pre = load_catalog_maps(self.db_path)
        preview_url, _ = store_draft_preview(
            self.repo.load_bundle(self.hid_dwg), conns_pre, wires_pre, kind="mfg", banner_text="DRAFT"
        )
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
        self.assertIsNone(render_report_by_filename(self.db_path, atr_rev, released_only=True))
        self.assertIsNone(render_artifact_zip_by_filename(self.db_path, zip_rev, released_only=True))
        self.assertIsNone(render_report_by_filename(self.db_path, atr_tpl, released_only=True))
        self.assertIsNone(render_artifact_zip_by_filename(self.db_path, zip_tpl, released_only=True))
        self.assertIsNone(render_report_by_filename(self.db_path, preview_fname, released_only=True))
        self.assertIsNotNone(render_report_by_filename(self.db_path, preview_fname, released_only=False))

        # Reports & SVG headers reflect status and stamp status banners only on non-released drawings
        conns, wires = load_catalog_maps(self.db_path)
        b_rel = self.repo.load_bundle(self.hid_dwg)
        b_rej = self.repo.load_bundle(hid_rejected)
        b_rev = self.repo.load_bundle(hid_review)
        assert b_rel and b_rej and b_rev

        svg_rel = render_harness_diagram_svg(b_rel, conns, wires)
        self.assertIn("Status: RELEASED", svg_rel)
        mfg_rel_html = render_manufacturing_overview_html(b_rel, conns, wires, diagram_svg=svg_rel)
        self.assertIn("RELEASED", mfg_rel_html)
        self.assertNotIn("NOT RELEASED FOR PRODUCTION", mfg_rel_html)
        self.assertNotIn("DO NOT BUILD", mfg_rel_html)

        atr_rej_html = render_continuity_html_form(b_rej, conns, wires)
        self.assertIn("STATUS: REJECTED — DO NOT BUILD", atr_rej_html)
        mfg_rev_html = render_manufacturing_overview_html(b_rev, conns, wires)
        self.assertIn("STATUS: IN REVIEW — NOT RELEASED FOR PRODUCTION", mfg_rev_html)

        # Primary image tooltip endpoint: serves first image, updates on reorder, enforces viewer isolation
        from studio.report_service import render_primary_image_by_filename

        png_a = base64.b64decode(
            "iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAQAAAC1HAwCAAAAC0lEQVR42mNk+A8AAQUBAScY42YAAAAASUVORK5CYII="
        )
        png_b = base64.b64decode(
            "iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAYAAAAfFcSJAAAADUlEQVR42mP8z8BQDwAEhQGAhKmMIQAAAABJRU5ErkJggg=="
        )
        self.repo.replace_harness_images(
            self.hid_dwg,
            [
                HarnessImage(self.hid_dwg, png_a, "image/png", "first.png"),
                HarnessImage(self.hid_dwg, png_b, "image/png", "second.png"),
            ],
        )
        self.repo.replace_harness_images(
            hid_review,
            [HarnessImage(hid_review, png_b, "image/png", "review_only.png")],
        )
        self.repo.replace_harness_images(
            self.hid_tpl,
            [HarnessImage(self.hid_tpl, png_b, "image/png", "tpl_only.png")],
        )

        # Serves first image for released drawing (viewer + editor/admin), blocks review & template for viewer
        self.assertEqual(
            render_primary_image_by_filename(self.db_path, f"photo_{self.hid_dwg}.img", released_only=True),
            (png_a, "image/png"),
        )
        self.assertIsNone(render_primary_image_by_filename(self.db_path, f"photo_{hid_review}.img", released_only=True))
        self.assertIsNone(render_primary_image_by_filename(self.db_path, f"photo_{self.hid_tpl}.img", released_only=True))
        self.assertEqual(
            render_primary_image_by_filename(self.db_path, f"photo_{hid_review}.img", released_only=False),
            (png_b, "image/png"),
        )

        # Tab 1 row exposes thumb_url only when images exist; Status column is leftmost for editor/admin
        e_ctrl.harnesses_tab.refresh()
        self.assertEqual(e_ctrl.harnesses_tab.table.columns[0]["name"], "status")
        row_with_img = next(r for r in e_ctrl.harnesses_tab.table.rows if r["id"] == self.hid_dwg)
        row_no_img = next(r for r in e_ctrl.harnesses_tab.table.rows if r["id"] == hid_rejected)
        self.assertTrue(row_with_img["thumb_url"].startswith(f"/reports/photo_{self.hid_dwg}.img"))
        self.assertEqual(row_no_img["thumb_url"], "")




if __name__ == "__main__":
    unittest.main()
