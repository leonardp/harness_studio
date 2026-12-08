"""Regression tests for SVG report generation, wire builder editing, and simplified harness wire rows."""

from __future__ import annotations

from pathlib import Path
import sqlite3
import tempfile
import unittest

from studio.catalog import ensure_catalog_tables, load_catalog_maps, upsert_connector, upsert_wire
from studio.diagram import render_harness_diagram_svg as generate_harness_diagram_svg
from studio.reports import render_continuity_html_form
from studio.harness import EndpointRole, Harness, HarnessCable, HarnessConnection, HarnessEndpoint, HarnessRepository
from nicegui_stubs import install_nicegui_stubs as _install_nicegui_stubs


class TestSvgWireBuilderAndHarnessWires(unittest.TestCase):
    def setUp(self) -> None:
        _install_nicegui_stubs()
        self.tmp = tempfile.TemporaryDirectory()
        self.db_path = Path(self.tmp.name) / "svg_wire_edit.db"
        ensure_catalog_tables(self.db_path)

    def tearDown(self) -> None:
        self.tmp.cleanup()

    def test_generate_harness_diagram_svg_and_html_report(self) -> None:
        with sqlite3.connect(str(self.db_path)) as conn:
            c1 = upsert_connector(conn, "C-2P", "2-Pin Header", "Header", "male", ["1", "2"])
            w1 = upsert_wire(conn, "W-2C", "2-Core Wire", "0.25 mm2", "Multi-core", ["BN", "BU"])
            conn.commit()
        repo = HarnessRepository(self.db_path)
        hid = repo.upsert_harness(Harness(dwg_no="DWG-2001", rev="A", title="SVG Test Harness"))
        repo.upsert_endpoint(
            HarnessEndpoint(harness_id=hid, designator="X1", connector_id=c1, role=EndpointRole.SOURCE, sort_order=1),
        )
        repo.upsert_cable(HarnessCable(harness_id=hid, cable_key="W1", wire_id=w1, sort_order=1))
        repo.replace_connections(
            hid,
            [
                HarnessConnection(
                    harness_id=hid,
                    seq=1,
                    signal_name="VCC_24V",
                    from_endpoint="X1",
                    from_pin="1",
                    cable_key="W1",
                    cable_core="1",
                    to_endpoint="",
                    to_pin="",
                )
            ],
        )
        bundle = repo.load_bundle(hid)
        assert bundle is not None
        svg = generate_harness_diagram_svg(bundle)
        self.assertIn("<svg", svg)
        self.assertIn("VCC_24V", svg)
        html = render_continuity_html_form(bundle, diagram_svg=svg)
        self.assertIn("VCC_24V", html)
        self.assertIn("<svg", html)

    def test_topological_svg_handles_templates_loops_and_cycles_valid_xml(self) -> None:
        import xml.etree.ElementTree as ET
        from bootstrap import bootstrap_all
        from studio.diagram import render_harness_diagram_svg
        from studio.harness import HarnessConnection

        with tempfile.TemporaryDirectory() as tmp:
            db_file = Path(tmp) / "topo_svg.db"
            res = bootstrap_all(db_file)
            repo = HarnessRepository(db_file)
            conns_map, wires_map = load_catalog_maps(db_file)

            for tpl_id in res["templates"].values():
                b = repo.load_bundle(int(tpl_id))
                assert b is not None
                svg = render_harness_diagram_svg(b, conns_map, wires_map)
                root = ET.fromstring(svg)
                self.assertTrue(root.tag.endswith("svg"))

            tpl2_id = int(res["templates"]["TPL-PROD-0002"])
            b2 = repo.load_bundle(tpl2_id)
            assert b2 is not None
            w_id = b2.cables[0].wire_id
            repo.upsert_cable(HarnessCable(tpl2_id, "W2", w_id, 0.5, sort_order=2))
            conns = list(b2.connections)
            conns.extend(
                [
                    HarnessConnection(
                        harness_id=tpl2_id,
                        seq=len(conns) + 1,
                        signal_name="DTR-DSR",
                        from_endpoint="X1",
                        from_pin="4",
                        cable_key="",
                        cable_core="",
                        to_endpoint="X1",
                        to_pin="6",
                    ),
                    HarnessConnection(
                        harness_id=tpl2_id,
                        seq=len(conns) + 2,
                        signal_name="RTS-CTS",
                        from_endpoint="X2",
                        from_pin="7",
                        cable_key="",
                        cable_core="",
                        to_endpoint="X2",
                        to_pin="8",
                    ),
                    HarnessConnection(
                        harness_id=tpl2_id,
                        seq=len(conns) + 3,
                        signal_name="FEEDBACK",
                        from_endpoint="X2",
                        from_pin="9",
                        cable_key="W2",
                        cable_core="1",
                        to_endpoint="X1",
                        to_pin="9",
                    ),
                ]
            )
            repo.replace_connections(tpl2_id, conns)
            b2_cyc = repo.load_bundle(tpl2_id)
            assert b2_cyc is not None
            svg_cyc = render_harness_diagram_svg(b2_cyc, conns_map, wires_map)
            root_cyc = ET.fromstring(svg_cyc)
            self.assertTrue(root_cyc.tag.endswith("svg"))
            self.assertIn('class="connector-loop"', svg_cyc)
            self.assertIn("DTR-DSR", svg_cyc)
            self.assertIn("RTS-CTS", svg_cyc)


    def test_wide_daisy_chain_folds_into_printable_bands_and_report_has_print_css(self) -> None:
        import re
        import xml.etree.ElementTree as ET
        from bootstrap import bootstrap_all
        from studio.diagram import render_harness_diagram_svg
        from studio.reports import render_manufacturing_overview_html

        with tempfile.TemporaryDirectory() as tmp:
            db_file = Path(tmp) / "folded_svg.db"
            res = bootstrap_all(db_file)
            repo = HarnessRepository(db_file)
            conns_map, wires_map = load_catalog_maps(db_file)

            b1 = repo.load_bundle(int(res["templates"]["TPL-PROD-0001"]))
            assert b1 is not None
            svg1 = render_harness_diagram_svg(b1, conns_map, wires_map)
            root = ET.fromstring(svg1)
            self.assertTrue(root.tag.endswith("svg"))

            m = re.search(r'viewBox="0 0 (\d+) (\d+)"', svg1)
            self.assertIsNotNone(m)
            assert m is not None
            w_px, h_px = int(m.group(1)), int(m.group(2))
            # Folded width stays compact for A4 printing (was 3018 px unfolded!)
            self.assertLessEqual(w_px, 1300)
            self.assertGreater(h_px, 400)
            self.assertIn('class="connector-continuation"', svg1)
            self.assertIn("3 folded rows", svg1)
            self.assertIn('data-designator="X1" data-col="0" data-band="0"', svg1)
            self.assertIn('data-designator="X6" data-col="10" data-band="2"', svg1)

            mfg_html = render_manufacturing_overview_html(b1, conns_map, wires_map, diagram_svg=svg1)
            self.assertIn("@page { margin: 12mm; }", mfg_html)
            self.assertIn("break-inside: avoid", mfg_html)


    def test_cross_band_folded_wires_stay_in_bounds_and_avoid_node_overlap(self) -> None:
        import re
        import xml.etree.ElementTree as ET
        from bootstrap import bootstrap_all
        from studio.diagram import render_harness_diagram_svg
        from studio.harness import HarnessConnection

        with tempfile.TemporaryDirectory() as tmp:
            db_file = Path(tmp) / "cross_band_svg.db"
            res = bootstrap_all(db_file)
            repo = HarnessRepository(db_file)
            conns_map, wires_map = load_catalog_maps(db_file)

            tpl1_id = int(res["templates"]["TPL-PROD-0001"])
            b1 = repo.load_bundle(tpl1_id)
            assert b1 is not None
            wid = b1.cables[0].wire_id
            repo.upsert_cable(HarnessCable(tpl1_id, "W6", wid, 0.5, sort_order=6))
            conns = list(b1.connections)
            s0 = len(conns) + 1
            conns.extend(
                [
                    HarnessConnection(tpl1_id, s0, "X1", "1", "1", "CROSS_A", "W6", "X6", "1"),
                    HarnessConnection(
                        tpl1_id, s0 + 1, "X1", "2", "2", "CROSS_B", "W6", "X6", "2",
                        resistor_ohm=120.0, resistor_tol_pct=1.0, resistor_power_w=0.25, resistor_pn="R120",
                    ),
                    HarnessConnection(tpl1_id, s0 + 2, "X3", "3", "", "X3_TO_X6", "", "X6", "3"),
                    HarnessConnection(tpl1_id, s0 + 3, "X6", "4", "", "FB_X6_X1", "", "X1", "4"),
                    HarnessConnection(tpl1_id, s0 + 4, "X1", "3", "", "LP_X1", "", "X1", "4"),
                    HarnessConnection(tpl1_id, s0 + 5, "X6", "1", "", "LP_X6", "", "X6", "2"),
                ]
            )
            repo.replace_connections(tpl1_id, conns)
            b1_cross = repo.load_bundle(tpl1_id)
            assert b1_cross is not None

            svg = render_harness_diagram_svg(b1_cross, conns_map, wires_map)
            root = ET.fromstring(svg)
            vb = [float(v) for v in root.attrib["viewBox"].split()]
            cw, ch = vb[2], vb[3]
            ns = {"s": "http://www.w3.org/2000/svg"}

            node_boxes = []
            for g in root.findall(".//s:g", ns):
                if g.attrib.get("class", "") in ("connector-node", "cable-node", "connector-continuation"):
                    r = g.find("s:rect", ns)
                    if r is not None:
                        rx, ry, rw, rh = float(r.attrib["x"]), float(r.attrib["y"]), float(r.attrib["width"]), float(r.attrib["height"])
                        node_boxes.append((rx, ry, rx + rw, ry + rh))

            num_re = re.compile(r"([MLC])\s*([^MLC]+)")
            cross_paths = []
            for p in root.findall(".//s:path", ns):
                pts = []
                for _cmd, body in num_re.findall(p.attrib["d"]):
                    nums = [float(n) for n in re.findall(r"-?\d+(?:\.\d+)?", body)]
                    for i in range(0, len(nums) - 1, 2):
                        px, py = nums[i], nums[i + 1]
                        self.assertGreaterEqual(px, 0.0)
                        self.assertLessEqual(px, cw)
                        self.assertGreaterEqual(py, 0.0)
                        self.assertLessEqual(py, ch)
                        pts.append((px, py))
                if p.attrib.get("class") == "cross-band-wire":
                    cross_paths.append(tuple(pts))
                    for seg_i in (2, 3, 4):
                        ax, ay = pts[seg_i]
                        bx, by = pts[seg_i + 1]
                        xlo, xhi = min(ax, bx), max(ax, bx)
                        ylo, yhi = min(ay, by), max(ay, by)
                        for nx1, ny1, nx2, ny2 in node_boxes:
                            overlaps = xhi > nx1 + 0.5 and xlo < nx2 - 0.5 and yhi > ny1 + 0.5 and ylo < ny2 - 0.5
                            self.assertFalse(overlaps, f"Cross-band segment {(ax, ay)}->{(bx, by)} overlaps node {(nx1, ny1, nx2, ny2)}")

            for t in root.findall(".//s:text", ns):
                tx, ty = float(t.attrib["x"]), float(t.attrib["y"])
                self.assertGreaterEqual(tx, 0.0)
                self.assertLessEqual(tx, cw)
                self.assertGreaterEqual(ty, 0.0)
                self.assertLessEqual(ty, ch)

            uniq_cross = list(dict.fromkeys(cross_paths))
            self.assertEqual(len(uniq_cross), 4)
            bus_xs = [pts[3][0] for pts in uniq_cross]
            self.assertEqual(len(bus_xs), len(set(bus_xs)))
            # Verify no old out-of-bounds text stubs remain
            self.assertNotIn("→ X6:", svg)



    def test_hide_unconnected_pins_omits_nc_pins_preserves_loops_stubs_and_persists(self) -> None:
        import xml.etree.ElementTree as ET
        from studio.diagram import render_harness_diagram_svg
        from studio.report_service import clear_report_cache, render_harness_reports_html

        with tempfile.TemporaryDirectory() as tmp:
            db_file = Path(tmp) / "hide_nc.db"
            ensure_catalog_tables(db_file)
            with sqlite3.connect(str(db_file)) as conn:
                c9 = upsert_connector(conn, "C-DE9", "DE-9", "D-Sub", "male", [str(i) for i in range(1, 10)], has_case=True)
                w2 = upsert_wire(conn, "W-2C", "2-Core", "0.25 mm2", "Multi-core", ["RD", "BK"])
                conn.commit()

            repo = HarnessRepository(db_file)
            hid = repo.upsert_harness(
                Harness(dwg_no="STD-PROD-1200", title="Sparse DE-9", rev="A", hide_unconnected_pins=False)
            )
            repo.upsert_endpoint(HarnessEndpoint(harness_id=hid, designator="X1", connector_id=c9, role=EndpointRole.SOURCE, sort_order=1))
            repo.upsert_endpoint(HarnessEndpoint(harness_id=hid, designator="X2", connector_id=c9, role=EndpointRole.ENDPOINT, sort_order=2))
            repo.upsert_endpoint(HarnessEndpoint(harness_id=hid, designator="X3", connector_id=c9, role=EndpointRole.ENDPOINT, sort_order=3))
            repo.upsert_cable(HarnessCable(harness_id=hid, cable_key="W1", wire_id=w2, length_m=0.5, sort_order=1))
            repo.replace_connections(
                hid,
                [
                    HarnessConnection(harness_id=hid, seq=1, signal_name="CAN_H", from_endpoint="X1", from_pin="1", cable_key="W1", cable_core="1", to_endpoint="X2", to_pin="7"),
                    # Stub on X1:2
                    HarnessConnection(harness_id=hid, seq=2, signal_name="STUB_SIG", from_endpoint="X1", from_pin="2", cable_key="W1", cable_core="2", to_endpoint="", to_pin=""),
                    # Loop on X2:4 <-> X2:6
                    HarnessConnection(harness_id=hid, seq=3, signal_name="LOOP", from_endpoint="X2", from_pin="4", cable_key="", cable_core="", to_endpoint="X2", to_pin="6"),
                ],
            )
            conns_map, wires_map = load_catalog_maps(db_file)
            bundle = repo.load_bundle(hid)
            assert bundle is not None
            self.assertFalse(bundle.harness.hide_unconnected_pins)

            def _pin_texts_by_designator(svg_str: str) -> dict[str, list[str]]:
                root = ET.fromstring(svg_str)
                ns = {"s": "http://www.w3.org/2000/svg"}
                out: dict[str, list[str]] = {}
                for g in root.findall(".//s:g[@class='connector-node']", ns):
                    des = g.attrib["data-designator"]
                    # Pin tokens are monospace font-weight="700" texts inside the connector node
                    pins = [
                        (t.text or "").strip()
                        for t in g.findall("s:text", ns)
                        if t.attrib.get("font-family") == "monospace" and t.attrib.get("font-weight") == "700"
                    ]
                    out[des] = pins
                return out

            # Default (hide_unconnected_pins=False): all 9 pins + CASE rendered on every connector, no hidden-pin note
            svg_all = render_harness_diagram_svg(bundle, conns_map, wires_map)
            pins_all = _pin_texts_by_designator(svg_all)
            self.assertEqual(pins_all["X1"], [str(i) for i in range(1, 10)] + ["CASE"])
            self.assertEqual(pins_all["X2"], [str(i) for i in range(1, 10)] + ["CASE"])
            self.assertNotIn("/10 pins", svg_all)

            # Persist hide_unconnected_pins=True and reload
            bundle.harness.hide_unconnected_pins = True
            repo.upsert_harness(bundle.harness)
            reloaded = repo.load_bundle(hid)
            assert reloaded is not None
            self.assertTrue(reloaded.harness.hide_unconnected_pins)

            svg_compact = render_harness_diagram_svg(reloaded, conns_map, wires_map)
            pins_compact = _pin_texts_by_designator(svg_compact)
            # X1 has pin 1 (wire) and pin 2 (stub) only -> header shows '2/10 pins'
            self.assertEqual(pins_compact["X1"], ["1", "2"])
            self.assertIn(">2/10 pins<", svg_compact)
            # X2 has pins 4, 6 (loop) and 7 (wire) in natural order -> header shows '3/10 pins'
            self.assertEqual(pins_compact["X2"], ["4", "6", "7"])
            self.assertIn(">3/10 pins<", svg_compact)
            # X3 has zero active connections -> falls back safely to full connector pins (no '10/10 pins' clutter)
            self.assertEqual(pins_compact["X3"], [str(i) for i in range(1, 10)] + ["CASE"])
            self.assertNotIn(">10/10 pins<", svg_compact)

            # Report cache invalidates when hide_unconnected_pins toggles
            clear_report_cache()
            _atr1, mfg1 = render_harness_reports_html(reloaded, conns_map, wires_map)
            reloaded.harness.hide_unconnected_pins = False
            _atr2, mfg2 = render_harness_reports_html(reloaded, conns_map, wires_map)
            self.assertNotEqual(mfg1, mfg2)

    def test_probe_image_dimensions_never_reads_local_filesystem(self) -> None:
        import struct
        from studio.harness import probe_image_dimensions

        png_bytes = b"\x89PNG\r\n\x1a\n" + b"\x00\x00\x00\rIHDR" + struct.pack(">II", 64, 32) + b"\x08\x02\x00\x00\x00"
        with tempfile.TemporaryDirectory() as tmp:
            fp = Path(tmp) / "secret.png"
            fp.write_bytes(png_bytes)
            self.assertIsNone(probe_image_dimensions(None, str(fp)))
            self.assertEqual(probe_image_dimensions(png_bytes, ""), (64.0, 32.0))

    def test_numeric_blue_core_bu_label_and_collapsed_net_header_count(self) -> None:
        from studio.harness import ConnectorSpec, HarnessBundle, WireSpec, build_electrical_nets

        c1 = ConnectorSpec(id=1, part_number="C-2P", name="2P Conn", conn_type="Molex", subtype="female", pin_count=2, pins=["1", "2"])
        w1 = WireSpec(id=1, part_number="W-3C", name="3C Wire", gauge="0.25 mm2", wire_type="Multi-core", colors=["BN", "BU", "BK"])
        bundle = HarnessBundle(
            harness=Harness(id=1, dwg_no="SC-PROD-2000-RA", title="Blue & Collapsed Nets", rev="A"),
            endpoints=[
                HarnessEndpoint(id=1, harness_id=1, designator="X1", connector_id=1, role=EndpointRole.SOURCE, sort_order=1),
                HarnessEndpoint(id=2, harness_id=1, designator="X2", connector_id=1, role=EndpointRole.ENDPOINT, sort_order=2),
            ],
            cables=[HarnessCable(id=1, harness_id=1, cable_key="W1", wire_id=1, length_m=0.5, sort_order=1)],
            connections=[
                HarnessConnection(id=1, harness_id=1, seq=1, signal_name="SIG_A", from_endpoint="X1", from_pin="1", cable_key="W1", cable_core="1", to_endpoint="X2", to_pin="1"),
                HarnessConnection(id=2, harness_id=1, seq=2, signal_name="SIG_A", from_endpoint="X1", from_pin="2", cable_key="W1", cable_core="2", to_endpoint="X2", to_pin="2"),
                HarnessConnection(id=3, harness_id=1, seq=3, signal_name="SIG_A", from_endpoint="X1", from_pin="1", cable_key="", cable_core="", to_endpoint="X1", to_pin="2"),
            ],
        )
        self.assertEqual(len(build_electrical_nets(bundle)), 1)
        svg = generate_harness_diagram_svg(bundle, {1: c1}, {1: w1})
        self.assertIn(">BU</text>", svg)
        self.assertIn("Nets: 1 · Loops: 1", svg)

    def test_per_drawing_diagram_renderer_disabled_pluggable_and_legacy_migration(self) -> None:
        import io
        import zipfile
        from studio.diagram import (
            list_diagram_renderers,
            register_diagram_renderer,
            render_harness_diagram_svg,
            unregister_diagram_renderer,
        )
        from studio.harness import DEFAULT_DIAGRAM_RENDERER, DISABLED_DIAGRAM_RENDERER
        from studio.report_service import (
            build_harness_artifact_zip_bytes,
            clear_report_cache,
            render_harness_reports_html,
        )

        self.assertEqual(
            list_diagram_renderers(),
            {DEFAULT_DIAGRAM_RENDERER: "Built-in SVG (Default)", DISABLED_DIAGRAM_RENDERER: "Disabled (None)"},
        )
        with self.assertRaises(ValueError):
            register_diagram_renderer("", "Invalid", lambda *_: "")
        with self.assertRaises(ValueError):
            register_diagram_renderer("disabled", "Alias", lambda *_: "")
        with self.assertRaises(ValueError):
            register_diagram_renderer(DISABLED_DIAGRAM_RENDERER, "Override None", lambda *_: "<svg/>")
        with self.assertRaises(TypeError):
            register_diagram_renderer("not_callable", "Bad", None)  # type: ignore[arg-type]
        with self.assertRaises(ValueError):
            unregister_diagram_renderer("")
        with self.assertRaises(ValueError):
            unregister_diagram_renderer(DEFAULT_DIAGRAM_RENDERER)

        with tempfile.TemporaryDirectory() as tmp:
            # 1. Legacy SQLite DB missing diagram_renderer column auto-migrates cleanly on open
            legacy_db = Path(tmp) / "legacy.db"
            ensure_catalog_tables(legacy_db)
            with sqlite3.connect(str(legacy_db)) as conn:
                conn.execute(
                    """
                    CREATE TABLE harnesses (
                        id INTEGER PRIMARY KEY AUTOINCREMENT,
                        dwg_no TEXT NOT NULL UNIQUE,
                        title TEXT NOT NULL,
                        rev TEXT NOT NULL DEFAULT 'A',
                        status TEXT NOT NULL DEFAULT 'draft',
                        legacy_pn TEXT NOT NULL DEFAULT '',
                        external_link TEXT NOT NULL DEFAULT '',
                        cat_l1 TEXT NOT NULL DEFAULT 'Standard',
                        cat_l2 TEXT NOT NULL DEFAULT 'Production',
                        length_m REAL NOT NULL DEFAULT 0.50,
                        tol_m REAL NOT NULL DEFAULT 0.05,
                        notes TEXT NOT NULL DEFAULT '',
                        hide_unconnected_pins INTEGER NOT NULL DEFAULT 0,
                        updated_at TEXT NOT NULL DEFAULT (datetime('now'))
                    )
                    """
                )
                conn.execute("INSERT INTO harnesses (dwg_no, title) VALUES ('STD-PROD-1000', 'Legacy Harness')")
                conn.commit()

            legacy_repo = HarnessRepository(legacy_db)
            legacy_loaded = legacy_repo.list_harnesses()
            self.assertEqual(len(legacy_loaded), 1)
            self.assertEqual(legacy_loaded[0].diagram_renderer, DEFAULT_DIAGRAM_RENDERER)

            # 2. Builtin vs Disabled ('none') rendering across SVG, ATR, Overview, cache, and ZIP
            db = Path(tmp) / "renderers.db"
            ensure_catalog_tables(db)
            with sqlite3.connect(str(db)) as conn:
                cid = upsert_connector(conn, "C-2P", "2P Header", "Molex", "male", ["1", "2"])
                wid = upsert_wire(conn, "W-2C", "2C Cable", "0.25 mm2", "Multi-core", ["RD", "BK"])
                conn.commit()
            repo = HarnessRepository(db)
            hid, _, _ = repo.create_bundle(
                Harness(dwg_no="STD-PROD-1000", title="Renderer Test", rev="A"),
                endpoints=[
                    HarnessEndpoint(0, "X1", cid, EndpointRole.SOURCE, 1),
                    HarnessEndpoint(0, "X2", cid, EndpointRole.ENDPOINT, 2),
                ],
                cables=[HarnessCable(0, "W1", wid, 0.5, 1)],
                connections=[HarnessConnection(0, 1, "X1", "1", "1", "SIG1", "W1", "X2", "1")],
            )
            conns_map, wires_map = load_catalog_maps(db)
            bundle = repo.load_bundle(hid)
            assert bundle is not None

            clear_report_cache()
            self.assertIn("<svg", render_harness_diagram_svg(bundle, conns_map, wires_map))
            atr_on, mfg_on = render_harness_reports_html(bundle, conns_map, wires_map)
            self.assertIn("Harness Wiring Drawing", atr_on)
            self.assertIn("Harness Wiring Drawing", mfg_on)
            self.assertIn("Download SVG", mfg_on)
            _, zip_on = build_harness_artifact_zip_bytes(bundle, conns_map, wires_map)
            with zipfile.ZipFile(io.BytesIO(zip_on), "r") as zf:
                self.assertTrue(any(n.endswith("_diagram.svg") for n in zf.namelist()))

            # Switch drawing to Disabled ('none'), persist, and verify clean omission + cache invalidation
            bundle.harness.diagram_renderer = DISABLED_DIAGRAM_RENDERER
            repo.upsert_harness(bundle.harness)
            reloaded = repo.load_bundle(hid)
            assert reloaded is not None
            self.assertEqual(reloaded.harness.diagram_renderer, DISABLED_DIAGRAM_RENDERER)
            self.assertEqual(render_harness_diagram_svg(reloaded, conns_map, wires_map), "")
            atr_off, mfg_off = render_harness_reports_html(reloaded, conns_map, wires_map)
            self.assertNotIn("Harness Wiring Drawing", atr_off)
            self.assertNotIn("Harness Wiring Drawing", mfg_off)
            self.assertNotIn("Download SVG", mfg_off)
            _, zip_off = build_harness_artifact_zip_bytes(reloaded, conns_map, wires_map)
            with zipfile.ZipFile(io.BytesIO(zip_off), "r") as zf:
                names_off = zf.namelist()
                self.assertFalse(any(n.endswith("_diagram.svg") for n in names_off))
                self.assertTrue(any(n.endswith("_manufacturing_overview.html") for n in names_off))
                self.assertTrue(any(n.endswith("_atr.html") for n in names_off))

            # 3. Pluggable custom renderer works end-to-end; monotonic version defeats id() ABA reuse
            register_diagram_renderer(
                "custom_test",
                "Custom Test SVG",
                lambda b, _c, _w: f'<svg data-custom="1"><text>{b.harness.dwg_no}</text></svg>',
            )
            try:
                self.assertIn("custom_test", list_diagram_renderers())
                reloaded.harness.diagram_renderer = "custom_test"
                repo.upsert_harness(reloaded.harness)
                custom_b = repo.load_bundle(hid)
                assert custom_b is not None
                self.assertEqual(custom_b.harness.diagram_renderer, "custom_test")
                atr_c, mfg_c = render_harness_reports_html(custom_b, conns_map, wires_map)
                self.assertIn('data-custom="1"', atr_c)
                self.assertIn('data-custom="1"', mfg_c)

                # Unregister + re-register under the same key (CPython may reuse the freed lambda address)
                self.assertTrue(unregister_diagram_renderer("custom_test"))
                register_diagram_renderer(
                    "custom_test",
                    "Custom Test SVG v2",
                    lambda b, _c, _w: f'<svg data-custom="2"><text>{b.harness.dwg_no}</text></svg>',
                )
                atr_c2, mfg_c2 = render_harness_reports_html(custom_b, conns_map, wires_map)
                self.assertIn('data-custom="2"', atr_c2)
                self.assertIn('data-custom="2"', mfg_c2)
                self.assertNotIn('data-custom="1"', mfg_c2)

                # Non-SVG HTML renderer embeds cleanly in reports without a dead Download SVG button or corrupt .svg
                register_diagram_renderer(
                    "custom_test",
                    "Custom Image HTML",
                    lambda b, _c, _w: '<img data-custom="img" src="data:image/png;base64,AA==" alt="diagram"/>',
                )
                _atr_img, mfg_img = render_harness_reports_html(custom_b, conns_map, wires_map)
                self.assertIn('data-custom="img"', mfg_img)
                self.assertNotIn("Download SVG", mfg_img)
                _, zip_img = build_harness_artifact_zip_bytes(custom_b, conns_map, wires_map)
                with zipfile.ZipFile(io.BytesIO(zip_img), "r") as zf:
                    self.assertFalse(any(n.endswith("_diagram.svg") for n in zf.namelist()))

                # Custom renderer returning None coerces cleanly to empty string
                register_diagram_renderer("custom_test", "None Return", lambda *_: None)  # type: ignore[arg-type,return-value]
                self.assertEqual(render_harness_diagram_svg(custom_b, conns_map, wires_map), "")
            finally:
                self.assertTrue(unregister_diagram_renderer("custom_test"))

            # After unregistering, report cache falls back to built-in SVG automatically (no stale custom output)
            _atr_fb, mfg_fb = render_harness_reports_html(custom_b, conns_map, wires_map)
            self.assertNotIn('data-custom="2"', mfg_fb)
            self.assertIn("<svg", mfg_fb)

            # Unregistered key falls back cleanly to built-in SVG
            reloaded.harness.diagram_renderer = "removed_plugin"
            self.assertIn("<svg", render_harness_diagram_svg(reloaded, conns_map, wires_map))


if __name__ == "__main__":
    unittest.main()
