"""Regression tests covering confirmed bugs across harness repo, reports, diagram, catalog, and UI."""

from __future__ import annotations

import sqlite3
import tempfile
import unittest
from pathlib import Path
from unittest import mock

from studio.catalog import (
    add_signal_to_group,
    ensure_catalog_tables,
    load_catalog_maps,
    normalize_pin_labels,
    upsert_connector,
    upsert_wire,
)
from studio.diagram import render_harness_diagram_svg
from studio.harness import (
    ConnectorSpec,
    EndpointRole,
    Harness,
    HarnessBundle,
    HarnessCable,
    HarnessConnection,
    HarnessEndpoint,
    HarnessImage,
    HarnessRepository,
    HarnessStatus,
    ValidationCode,
    WireSpec,
    harness_slug,
    probe_image_dimensions,
    validate_harness_bundle,
)
from studio.report_service import (
    _ARTIFACT_ZIP_RE,
    clear_report_cache,
    register_api_and_report_routes,
    render_harness_reports_html,
)
from studio.reports import render_continuity_html_form
from studio.views.builder_draft import (
    bundle_to_draft,
    physical_cores_for_cable,
    reindex_draft_connections,
)


class TestBugRegressions(unittest.TestCase):
    def test_harness_slug_sanitizes_traversal_and_unsafe_chars(self) -> None:
        self.assertEqual(harness_slug("STD-PROD-1000", "A"), "STD-PROD-1000_A")
        slug = harness_slug('../DWG/123 "bad";', "A")
        self.assertNotIn("/", slug)
        self.assertNotIn("..", slug)
        self.assertNotIn('"', slug)
        self.assertNotIn(";", slug)
        self.assertIsNone(_ARTIFACT_ZIP_RE.match('artifacts_1_foo"bar.zip'))
        self.assertIsNotNone(_ARTIFACT_ZIP_RE.match(f"artifacts_1_{slug}.zip"))

    def test_probe_image_dimensions_never_reads_local_filesystem(self) -> None:
        import struct

        png_bytes = b"\x89PNG\r\n\x1a\n" + b"\x00\x00\x00\rIHDR" + struct.pack(">II", 64, 32) + b"\x08\x02\x00\x00\x00"
        with tempfile.TemporaryDirectory() as tmp:
            fp = Path(tmp) / "secret.png"
            fp.write_bytes(png_bytes)
            self.assertIsNone(probe_image_dimensions(None, str(fp)))
            self.assertEqual(probe_image_dimensions(png_bytes, ""), (64.0, 32.0))

    def test_validate_harness_bundle_empty_from_pin_and_unknown_connector(self) -> None:
        c1 = ConnectorSpec(id=1, name="2P", conn_type="Header", subtype="female", pin_count=2, pins=["1", "2"])
        bundle = HarnessBundle(
            harness=Harness(dwg_no="STD-PROD-1001", title="Val Test", rev="A"),
            endpoints=[
                HarnessEndpoint(harness_id=1, designator="X1", connector_id=999, role=EndpointRole.SOURCE),
                HarnessEndpoint(harness_id=1, designator="X2", connector_id=1, role=EndpointRole.ENDPOINT),
            ],
            connections=[
                # X1 has unknown connector_id=999 -> should emit MISSING_ENDPOINT, NOT spurious PIN_OUT_OF_RANGE
                HarnessConnection(harness_id=1, seq=1, from_endpoint="X1", from_pin="1", to_endpoint="X2", to_pin="1"),
                # X2 has empty from_pin -> should emit PIN_OUT_OF_RANGE
                HarnessConnection(harness_id=1, seq=2, from_endpoint="X2", from_pin="", to_endpoint="X2", to_pin="2"),
            ],
        )
        issues = validate_harness_bundle(bundle, {1: c1})
        codes_by_seq = [(i.seq, i.code) for i in issues]
        self.assertIn((None, ValidationCode.MISSING_ENDPOINT), codes_by_seq)
        self.assertNotIn((1, ValidationCode.PIN_OUT_OF_RANGE), codes_by_seq)
        self.assertIn((2, ValidationCode.PIN_OUT_OF_RANGE), codes_by_seq)

    def test_atomic_create_bundle_rollback_and_strict_no_overwrite(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            db = Path(tmp) / "atomic.db"
            ensure_catalog_tables(db)
            with sqlite3.connect(str(db)) as conn:
                cid = upsert_connector(conn, "C-1", "Conn", "D-Sub", "male", ["1", "2"])
                wid = upsert_wire(conn, "W-1", "Wire", "0.25 mm2", "Multi-core", ["RD", "BK"])
                conn.commit()
            repo = HarnessRepository(db)

            # Invalid connector_id=9999 must roll back the entire harness insert
            with self.assertRaises(sqlite3.IntegrityError):
                repo.create_bundle(
                    Harness(dwg_no="STD-PROD-1000", title="Broken", rev="A"),
                    endpoints=[
                        HarnessEndpoint(harness_id=0, designator="X1", connector_id=cid),
                        HarnessEndpoint(harness_id=0, designator="X2", connector_id=9999),
                    ],
                    cables=[HarnessCable(harness_id=0, cable_key="W1", wire_id=wid)],
                    connections=[],
                )
            self.assertEqual(repo.list_harnesses(), [])

            # Valid create + duplicate dwg_no rejection (never silently overwrites)
            hid1, dwg1, rev1 = repo.create_bundle(
                Harness(dwg_no="STD-PROD-1000", title="Original", rev="A"),
                endpoints=[HarnessEndpoint(harness_id=0, designator="X1", connector_id=cid)],
                cables=[HarnessCable(harness_id=0, cable_key="W1", wire_id=wid)],
                connections=[],
            )
            self.assertEqual((dwg1, rev1), ("STD-PROD-1000", "A"))
            with self.assertRaises(ValueError):
                repo.create_bundle(
                    Harness(dwg_no="STD-PROD-1000", title="Overwrite Attempt", rev="A"),
                    endpoints=[],
                    cables=[],
                    connections=[],
                )
            loaded = repo.load_bundle(hid1)
            assert loaded is not None
            self.assertEqual(loaded.harness.title, "Original")

            # append_harness_images preserves concurrent uploads
            repo.append_harness_images(hid1, [HarnessImage(harness_id=hid1, image_blob=b"\x89PNG\r\n\x1a\n1", image_mime="image/png", image_path="a.png")])
            repo.append_harness_images(hid1, [HarnessImage(harness_id=hid1, image_blob=b"\x89PNG\r\n\x1a\n2", image_mime="image/png", image_path="b.png")])
            imgs = repo.list_harness_images(hid1)
            self.assertEqual([i.image_path for i in imgs], ["a.png", "b.png"])

    def test_catalog_missing_id_and_invalid_signal_group_and_custom_pins(self) -> None:
        self.assertEqual(normalize_pin_labels(["T", "R", "S", "T"], 4), ["T", "R", "S"])
        self.assertEqual(normalize_pin_labels([], 3), ["1", "2", "3"])

        with tempfile.TemporaryDirectory() as tmp:
            db = Path(tmp) / "cat.db"
            ensure_catalog_tables(db)
            with sqlite3.connect(str(db)) as conn:
                with self.assertRaises(ValueError):
                    upsert_connector(conn, "C-X", "Missing", "D-Sub", "male", ["1"], connector_id=999)
                with self.assertRaises(ValueError):
                    upsert_wire(conn, "W-X", "Missing", "0.25 mm2", "Single", ["BK"], wire_id=999)
            with self.assertRaises(ValueError):
                add_signal_to_group(db, group_id=9999, signal_name="ORPHAN_SIG", typical_current_a=0.5)

    def test_report_cache_invalidates_on_catalog_edits_and_svg_sandbox_headers(self) -> None:
        clear_report_cache()
        c1 = ConnectorSpec(id=1, part_number="PN-OLD", name="Old Name", conn_type="D-Sub", subtype="male", pin_count=2, pins=["1", "2"])
        w1 = WireSpec(id=1, part_number="W-OLD", name="Old Wire", gauge="0.25 mm2", wire_type="Multi-core", colors=["BN", "BU"])
        bundle = HarnessBundle(
            harness=Harness(id=1, dwg_no="STD-PROD-1000", title="Cache Test", rev="A", status=HarnessStatus.RELEASED),
            endpoints=[
                HarnessEndpoint(id=1, harness_id=1, designator="X1", connector_id=1, role=EndpointRole.SOURCE),
                HarnessEndpoint(id=2, harness_id=1, designator="X2", connector_id=1, role=EndpointRole.ENDPOINT),
            ],
            cables=[HarnessCable(id=1, harness_id=1, cable_key="W1", wire_id=1, length_m=0.5)],
            connections=[
                HarnessConnection(id=1, harness_id=1, seq=1, signal_name="SIG", from_endpoint="X1", from_pin="1", cable_key="W1", cable_core="2", to_endpoint="X2", to_pin="1"),
            ],
        )
        _atr1, mfg1 = render_harness_reports_html(bundle, {1: c1}, {1: w1})
        self.assertIn("PN-OLD", mfg1)
        self.assertIn("W-OLD", mfg1)

        # Updating connector/wire part number & name must miss the stale cache entry
        c1_new = ConnectorSpec(id=1, part_number="PN-NEW", name="New Name", conn_type="D-Sub", subtype="male", pin_count=2, pins=["1", "2"])
        w1_new = WireSpec(id=1, part_number="W-NEW", name="New Wire", gauge="0.50 mm2", wire_type="Multi-core", colors=["BN", "BU"])
        _atr2, mfg2 = render_harness_reports_html(bundle, {1: c1_new}, {1: w1_new})
        self.assertIn("PN-NEW", mfg2)
        self.assertIn("W-NEW", mfg2)
        self.assertNotIn("PN-OLD", mfg2)

        # SVG photo route must include nosniff + CSP sandbox
        with tempfile.TemporaryDirectory() as tmp:
            db = Path(tmp) / "svg_hdr.db"
            ensure_catalog_tables(db)
            repo = HarnessRepository(db)
            hid = repo.upsert_harness(Harness(dwg_no="STD-PROD-1001", title="SVG Photo", rev="A", status=HarnessStatus.RELEASED))
            repo.replace_harness_images(
                hid,
                [HarnessImage(harness_id=hid, image_blob=b"<svg><script>alert(1)</script></svg>", image_mime="image/svg+xml", image_path="evil.svg")],
            )
            routes: dict[str, object] = {}

            class _FakeApp:
                def get(self, path):
                    def _dec(fn):
                        routes[("GET", path)] = fn
                        return fn
                    return _dec

                def post(self, path):
                    def _dec(fn):
                        routes[("POST", path)] = fn
                        return fn
                    return _dec

            fake_app = _FakeApp()
            register_api_and_report_routes(fake_app, lambda: db, role_provider=lambda: "viewer")
            serve_fn = routes[("GET", "/reports/{filename}")]
            resp = serve_fn(f"photo_{hid}.img")
            self.assertEqual(resp.headers.get("x-content-type-options"), "nosniff")
            self.assertEqual(resp.headers.get("content-security-policy"), "sandbox")

    def test_diagram_numeric_blue_core_keeps_bu_label_and_series_rating_uses_min(self) -> None:
        c_lo = ConnectorSpec(id=1, part_number="C-3A", name="3A Conn", conn_type="Molex", subtype="female", pin_count=2, pins=["1", "2"], rated_current_a=3.0)
        c_hi = ConnectorSpec(id=2, part_number="C-32A", name="32A Banana", conn_type="Banana", subtype="male", pin_count=2, pins=["1", "2"], rated_current_a=32.0)
        w1 = WireSpec(id=1, part_number="W-1A", name="1A Wire", gauge="0.25 mm2", wire_type="Multi-core", colors=["BN", "BU", "BK"], rated_current_a=1.0)
        bundle = HarnessBundle(
            harness=Harness(id=1, dwg_no="STD-PROD-1002", title="Blue & Min Rating", rev="A"),
            endpoints=[
                HarnessEndpoint(id=1, harness_id=1, designator="X1", connector_id=1, role=EndpointRole.SOURCE),
                HarnessEndpoint(id=2, harness_id=1, designator="X2", connector_id=2, role=EndpointRole.ENDPOINT),
            ],
            cables=[HarnessCable(id=1, harness_id=1, cable_key="W1", wire_id=1, length_m=0.5)],
            connections=[
                HarnessConnection(id=1, harness_id=1, seq=1, signal_name="SIG_A/SPARE", from_endpoint="X1", from_pin="1", cable_key="W1", cable_core="2", to_endpoint="X2", to_pin="1"),
            ],
        )
        svg = render_harness_diagram_svg(bundle, {1: c_lo, 2: c_hi}, {1: w1})
        self.assertIn(">BU</text>", svg)

        atr_html = render_continuity_html_form(bundle, {1: c_lo, 2: c_hi}, {1: w1}, include_script=False)
        self.assertIn("Multi-Role / Signal Group Reference", atr_html)
        self.assertIn(">1 A<", atr_html)
        self.assertNotIn(">32 A<", atr_html)

    def test_physical_cores_for_cable_and_reindex_draft_connections_unique_ids(self) -> None:
        w = WireSpec(id=1, name="4C", gauge="0.25 mm2", colors=["BN", "WH", "BU", "BK"], has_shield=True)
        bundle = HarnessBundle(
            harness=Harness(id=1, dwg_no="STD-PROD-1003", title="Cores", rev="A"),
            cables=[HarnessCable(id=1, harness_id=1, cable_key="W1", wire_id=1)],
            connections=[
                HarnessConnection(id=-1, harness_id=1, seq=1, from_endpoint="X1", from_pin="1", to_endpoint="X2", to_pin="1"),
                HarnessConnection(id=-2, harness_id=1, seq=2, from_endpoint="X1", from_pin="2", to_endpoint="X2", to_pin="2"),
                HarnessConnection(id=-3, harness_id=1, seq=3, from_endpoint="X1", from_pin="3", to_endpoint="X2", to_pin="3"),
            ],
        )
        self.assertEqual(physical_cores_for_cable(bundle, "W1", {1: w}, current_token="4"), ["1", "2", "3", "4"])
        self.assertEqual(physical_cores_for_cable(bundle, "W1", {1: w}, current_token="BN"), ["BN", "WH", "BU", "BK"])

        draft = bundle_to_draft(bundle)
        # Delete row 1, add a new row, reindex -> IDs must all stay unique (-1, -2, -3)
        draft.bundle.connections.pop(0)
        reindex_draft_connections(draft)
        draft.bundle.connections.append(
            HarnessConnection(harness_id=1, seq=3, from_endpoint="X1", from_pin="4", to_endpoint="X2", to_pin="4")
        )
        reindex_draft_connections(draft)
        ids = [cn.id for cn in draft.bundle.connections]
        self.assertEqual(ids, [-1, -2, -3])

    def test_ui_endpoint_rename_cable_delete_notes_clear_type_rev_and_save_as_new(self) -> None:
        import sys
        from nicegui_stubs import DummyElem, install_nicegui_stubs

        install_nicegui_stubs()
        import app as app_mod

        with tempfile.TemporaryDirectory() as tmp:
            db = Path(tmp) / "ui_reg.db"
            ensure_catalog_tables(db)
            with sqlite3.connect(str(db)) as conn:
                cid = upsert_connector(conn, "CONN-1", "Conn 1", "D-Sub", "male", ["1", "2", "3"])
                wid = upsert_wire(conn, "WIRE-1", "Wire 1", "0.25 mm2", "Multi-core", ["BN", "BU", "BK"])
                conn.commit()
            repo = HarnessRepository(db)
            hid, _dwg, _rev = repo.create_bundle(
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

            created_inputs: list[DummyElem] = []
            created_buttons: list[DummyElem] = []
            orig_input = sys.modules["nicegui"].ui.input
            orig_btn = sys.modules["nicegui"].ui.button

            def _track_input(*a, **kw):
                el = orig_input(*a, **kw)
                created_inputs.append(el)
                return el

            def _track_btn(*a, **kw):
                el = orig_btn(*a, **kw)
                created_buttons.append(el)
                return el

            with (
                mock.patch.object(app_mod, "DEFAULT_DB_PATH", db),
                mock.patch.object(app_mod, "get_app_role", return_value="admin"),
                mock.patch.object(sys.modules["nicegui"].ui, "input", side_effect=_track_input),
                mock.patch.object(sys.modules["nicegui"].ui, "button", side_effect=_track_btn),
            ):
                ctrl = app_mod.main_page()
                assert ctrl.builder_tab is not None
                assert ctrl.builder_tab.view is not None
                assert ctrl.admin_tabs is not None
                assert ctrl.admin_tabs.catalog_view is not None
                b_view = ctrl.builder_tab.view
                c_view = ctrl.admin_tabs.catalog_view

                # 1. Endpoint rename must update connections referencing X1 -> J1
                x1_inps = [e for e in created_inputs if getattr(e, "placeholder", None) == "X1" and e.value == "X1"]
                self.assertTrue(x1_inps)
                x1_inp = x1_inps[-1]
                x1_inp.value = "J1"
                x1_inp.emit("blur")
                assert ctrl.state.draft_harness is not None
                self.assertEqual(ctrl.state.draft_harness.bundle.endpoints[0].designator, "J1")
                self.assertEqual(ctrl.state.draft_harness.bundle.connections[0].from_endpoint, "J1")

                # 2. Removing the only cable must succeed and clear connection cable_key/cable_core
                del_w1_btns = [b for b in created_buttons if getattr(b, "icon", None) == "close" and not b.deleted]
                removed = False
                for b in reversed(del_w1_btns):
                    if b._on_click is not None and "W1" in str(getattr(b._on_click, "__defaults__", ())):
                        b.click()
                        removed = True
                        break
                self.assertTrue(removed)
                self.assertEqual(ctrl.state.draft_harness.bundle.cables, [])
                self.assertEqual(ctrl.state.draft_harness.bundle.connections[0].cable_key, "")
                self.assertEqual(ctrl.state.draft_harness.bundle.connections[0].cable_core, "")

                # 3. Clearing notes and changing Type to Custom before Save as New Revision:
                #    - Notes should save as "" (not revert to "Initial note")
                #    - New Custom drawing number should start at Rev A (CC-PROD-1000-RA), not skip to RB
                b_view.notes_editor.value = ""
                b_view.cat1_sel.value = "Custom"
                new_rev_hid = ctrl.builder_tab.commit_new_revision()
                self.assertIsNotNone(new_rev_hid)
                assert new_rev_hid is not None
                saved_rev = repo.load_bundle(new_rev_hid)
                assert saved_rev is not None
                self.assertEqual(saved_rev.harness.notes, "")
                self.assertEqual(saved_rev.harness.dwg_no, "CC-PROD-1000-RA")
                self.assertEqual(saved_rev.harness.rev, "A")

                # 4. Change status updates loaded draft's status immediately
                ctrl.harnesses_tab.change_harness_status(HarnessStatus.RELEASED, new_rev_hid)
                self.assertEqual(ctrl.state.draft_harness.bundle.harness.status, HarnessStatus.RELEASED)

                # 5. Admin Save as New with unchanged Part Number must NOT overwrite existing connector
                c_view.comp_conn_pn.value = "CONN-1"
                c_view.comp_conn_name.value = "Should Not Overwrite"
                ctrl.admin_tabs.save_connector(as_new=True)
                conns_map, _ = load_catalog_maps(db)
                self.assertEqual(conns_map[cid].name, "Conn 1")

    def test_dedup_helpers_catalog_delete_and_diagram_collapsed_nets(self) -> None:
        from studio.catalog import catalog_connection, delete_connector, delete_wire
        from studio.harness import build_electrical_nets, normalize_int_ids

        # Shared ID normalization helper
        self.assertEqual(normalize_int_ids(["3", 1, "3", -2, 0, True, "bad", 2]), [3, 1, 2])
        self.assertEqual(normalize_int_ids("7"), [7])
        self.assertEqual(normalize_int_ids(None), [])
        self.assertEqual(normalize_int_ids([0, -1, 2], positive_only=False), [0, -1, 2])

        with tempfile.TemporaryDirectory() as tmp:
            db = Path(tmp) / "dedup.db"
            ensure_catalog_tables(db)
            repo = HarnessRepository(db)
            with catalog_connection(db) as conn:
                c_used = upsert_connector(conn, "C-USED", "Used Conn", "D-Sub", "male", ["1", "2", "3"])
                c_free = upsert_connector(conn, "C-FREE", "Free Conn", "D-Sub", "male", ["1", "2"])
                w_used = upsert_wire(conn, "W-USED", "Used Wire", "0.25 mm2", "Multi-core", ["BN", "BU"])
                w_free = upsert_wire(conn, "W-FREE", "Free Wire", "0.25 mm2", "Multi-core", ["BN"])

            hid, _dwg, _rev = repo.create_bundle(
                Harness(id=None, dwg_no="SC-PROD-2000-RA", title="Collapsed Net Test", rev="A"),
                endpoints=[
                    HarnessEndpoint(id=None, harness_id=0, designator="X1", connector_id=c_used, role=EndpointRole.SOURCE, sort_order=1),
                    HarnessEndpoint(id=None, harness_id=0, designator="X2", connector_id=c_used, role=EndpointRole.ENDPOINT, sort_order=2),
                ],
                cables=[HarnessCable(id=None, harness_id=0, cable_key="W1", wire_id=w_used, sort_order=1)],
                connections=[
                    HarnessConnection(
                        id=None, harness_id=0, seq=1,
                        from_endpoint="X1", from_pin="1", cable_key="W1", cable_core="1",
                        to_endpoint="X2", to_pin="1", signal_name="SIG_A",
                    ),
                    HarnessConnection(
                        id=None, harness_id=0, seq=2,
                        from_endpoint="X1", from_pin="2", cable_key="W1", cable_core="2",
                        to_endpoint="X2", to_pin="2", signal_name="SIG_A",
                    ),
                    HarnessConnection(
                        id=None, harness_id=0, seq=3,
                        from_endpoint="X1", from_pin="1", cable_key="", cable_core="",
                        to_endpoint="X1", to_pin="2", signal_name="SIG_A",
                    ),
                ],
            )

            # Catalog delete helpers enforce referential checks and delete unreferenced items cleanly
            with self.assertRaises(ValueError):
                delete_connector(db, c_used)
            with self.assertRaises(ValueError):
                delete_wire(db, w_used)
            delete_connector(db, c_free)
            delete_wire(db, w_free)
            conns_map, wires_map = load_catalog_maps(db)
            self.assertNotIn(c_free, conns_map)
            self.assertNotIn(w_free, wires_map)

            # Diagram "Nets:" matches build_electrical_nets(bundle) (1 collapsed net, not 2 rows)
            bundle = repo.load_bundle(hid)
            assert bundle is not None
            self.assertEqual(len(build_electrical_nets(bundle)), 1)
            svg = render_harness_diagram_svg(bundle, conns_map, wires_map)
            self.assertIn("Nets: 1 · Loops: 1", svg)

    def test_schema_ddl_caching_external_link_env_and_capabilities(self) -> None:
        import os
        from unittest import mock
        from studio.catalog import clear_catalog_schema_cache, save_connector, save_wire
        from studio.harness import (
            HARNESS_EXTERNAL_LINK_BASE_URL_ENV,
            clear_harness_schema_cache,
            resolve_external_link,
        )
        from studio.state import RoleCapabilities

        # Dedicated catalog delete capability
        self.assertFalse(RoleCapabilities.for_role("viewer").can_delete_catalog)
        self.assertFalse(RoleCapabilities.for_role("editor").can_delete_catalog)
        self.assertTrue(RoleCapabilities.for_role("admin").can_delete_catalog)

        # Configurable external link base URL
        with mock.patch.dict(os.environ, {HARNESS_EXTERNAL_LINK_BASE_URL_ENV: "https://plm.acme.internal/docs/"}):
            self.assertEqual(
                resolve_external_link("STD-PROD-1000"),
                "https://plm.acme.internal/docs/STD-PROD-1000",
            )

        # Schema DDL caching skips redundant DDL on same DB file and re-runs after unlink/recreate
        with tempfile.TemporaryDirectory() as tmp:
            db = Path(tmp) / "cached.db"
            clear_harness_schema_cache()
            clear_catalog_schema_cache()

            cid = save_connector(db, "C-SAVE-1", "Saved Conn", "D-Sub", "male", ["1", "2"])
            wid = save_wire(db, "W-SAVE-1", "Saved Wire", "0.25 mm2", "Multi-core", ["BN", "BU"])
            self.assertGreater(cid, 0)
            self.assertGreater(wid, 0)

            with mock.patch("studio.catalog.catalog_connection", side_effect=AssertionError("DDL should be cached")):
                ensure_catalog_tables(db)

            HarnessRepository(db)
            with mock.patch("studio.harness.sqlite_transaction", side_effect=AssertionError("Schema DDL should be cached")):
                HarnessRepository(db)

            # Replacing the file (new inode) must automatically re-run DDL
            db.unlink()
            ensure_catalog_tables(db)
            repo2 = HarnessRepository(db)
            self.assertEqual(repo2.list_harnesses(), [])


if __name__ == "__main__":
    unittest.main()
