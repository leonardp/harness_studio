import sqlite3
import tempfile
from pathlib import Path
import unittest

from studio.catalog import ensure_catalog_tables, load_catalog_maps, upsert_connector, upsert_wire
from studio.diagram import render_harness_diagram_svg
from studio.harness import (
    ConnectorSpec,
    EndpointRole,
    Harness,
    HarnessBundle,
    HarnessCable,
    HarnessConnection,
    HarnessEndpoint,
    HarnessRepository,
    HarnessStatus,
    WireSpec,
    normalize_signal_label,
)
from studio.report_service import clear_report_cache, render_harness_reports_html
from studio.reports import (
    AWG_AREA_MM2,
    DEFAULT_LOOP_MAX_RESISTANCE_OHM,
    DEFAULT_MIN_INSULATION_MOHM,
    _build_signal_group_reference,
    _parse_gauge_area_mm2,
    build_collapsed_isolation_rows,
    build_continuity_test_rows,
    compute_max_resistance_ohm,
    render_continuity_html_form,
    render_manufacturing_overview_html,
)


class TestContinuityAcceptanceReport(unittest.TestCase):
    def test_html_atr_generated_with_rows_and_diagram(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            db_file = Path(tmp) / "cont_catalog.db"
            ensure_catalog_tables(db_file)
            with sqlite3.connect(str(db_file)) as conn:
                c_id = upsert_connector(conn, "CONN-3P", "3-Pin Connector", "Molex KK 254", "female", ["1", "2", "3"])
                w_id = upsert_wire(conn, "WIRE-3C", "3-Core 0.25mm2", "0.25 mm2", "Multi-core", ["BN", "BU", "BK"])
                conn.commit()
            repo = HarnessRepository(db_file)
            hid = repo.upsert_harness(
                Harness(
                    dwg_no="DWG-200",
                    title="Control Cable",
                    rev="B",
                    cat_l1="Custom",
                    cat_l2="Testing",
                    length_m=0.80,
                )
            )
            repo.upsert_endpoint(HarnessEndpoint(harness_id=hid, designator="X1", connector_id=c_id, role=EndpointRole.SOURCE, sort_order=1))
            repo.upsert_endpoint(HarnessEndpoint(harness_id=hid, designator="X2", connector_id=c_id, role=EndpointRole.ENDPOINT, sort_order=2))
            repo.upsert_cable(HarnessCable(harness_id=hid, cable_key="W1", wire_id=w_id, length_m=0.80, sort_order=1))
            repo.replace_connections(
                hid,
                [
                    HarnessConnection(hid, i, "X1", str(i), str(i), "", "W1", "X2", str(i))
                    for i in range(1, 4)
                ],
            )

            conns_map, wires_map = load_catalog_maps(db_file)
            bundle = repo.load_bundle(hid)
            assert bundle is not None

            rows = build_continuity_test_rows(bundle, conns_map, wires_map)
            self.assertEqual(len(rows), 3)

            html_txt = render_continuity_html_form(bundle, conns_map, wires_map, diagram_svg="<svg><rect/></svg>")
            self.assertIn("DWG-200", html_txt)
            self.assertIn("Harness Wiring Drawing", html_txt)
            self.assertIn("<svg><rect/></svg>", html_txt)
            self.assertIn("50 M&Omega; @ 50 V", html_txt)
            self.assertNotIn("Active Test Nets", html_txt)

    def test_gauge_parsing_and_resistance_threshold(self) -> None:
        self.assertAlmostEqual(_parse_gauge_area_mm2("0.25 mm2") or 0.0, 0.25, places=6)
        r_max = compute_max_resistance_ohm(1.0, "0.25 mm2", base_max_ohm=0.1)
        self.assertGreater(r_max, 0.1)
        for awg in ("AWG 10", "AWG 12", "AWG 14", "AWG 30"):
            self.assertIn(awg, AWG_AREA_MM2)
        r_14 = compute_max_resistance_ohm(10.0, "14 AWG")
        r_30 = compute_max_resistance_ohm(10.0, "30 AWG")
        self.assertGreater(r_30, 1.0)
        self.assertLess(r_14, r_30)

    def test_collapsed_net_isolation_rows_deduplicate_daisy_chains(self) -> None:
        c1 = ConnectorSpec(id=1, name="KK254", conn_type="Molex KK 254", subtype="female", pin_count=2, rated_current_a=3.0)
        w1 = WireSpec(id=1, name="2x0.25", gauge="0.25 mm2", colors=["BK", "RD"])
        bundle = HarnessBundle(
            harness=Harness(id=1, dwg_no="DWG-ISO-1", title="Daisy Chain", rev="A", length_m=0.5),
            endpoints=[
                HarnessEndpoint(id=1, harness_id=1, designator="X1", connector_id=1, role=EndpointRole.SOURCE, sort_order=1),
                HarnessEndpoint(id=2, harness_id=1, designator="X2", connector_id=1, role=EndpointRole.BRANCH, sort_order=2),
                HarnessEndpoint(id=3, harness_id=1, designator="X3", connector_id=1, role=EndpointRole.ENDPOINT, sort_order=3),
            ],
            cables=[
                HarnessCable(id=1, harness_id=1, cable_key="W1", wire_id=1, length_m=0.25),
                HarnessCable(id=2, harness_id=1, cable_key="W2", wire_id=1, length_m=0.25),
            ],
            connections=[
                HarnessConnection(id=1, harness_id=1, seq=1, signal_name="GND", from_endpoint="X1", from_pin="1", cable_key="W1", cable_core="1", to_endpoint="X2", to_pin="1"),
                HarnessConnection(id=2, harness_id=1, seq=2, signal_name="GND", from_endpoint="X2", from_pin="1", cable_key="W2", cable_core="1", to_endpoint="X3", to_pin="1"),
                HarnessConnection(id=3, harness_id=1, seq=3, signal_name="+5V", from_endpoint="X1", from_pin="2", cable_key="W1", cable_core="2", to_endpoint="X2", to_pin="2"),
                HarnessConnection(id=4, harness_id=1, seq=4, signal_name="+5V", from_endpoint="X2", from_pin="2", cable_key="W2", cable_core="2", to_endpoint="X3", to_pin="2"),
            ],
        )
        iso_rows = build_collapsed_isolation_rows(bundle, {1: c1}, {1: w1})
        self.assertEqual(len(iso_rows), 2)
        self.assertEqual([r["signal"] for r in iso_rows], ["GND", "+5V"])
        self.assertEqual(iso_rows[0]["net_nodes"], "X1:1, X2:1, X3:1")
        self.assertEqual(iso_rows[1]["net_nodes"], "X1:2, X2:2, X3:2")

        html_form = render_continuity_html_form(bundle, {1: c1}, {1: w1})
        self.assertIn("Collapsed Nets — 1-to-All-Others", html_form)
        self.assertIn("X1:1, X2:1, X3:1", html_form)

    def test_signal_label_normalization_in_diagram_and_reports(self) -> None:
        self.assertEqual(normalize_signal_label("  CAN_H / CAN_L / CAN_H "), "CAN_H/CAN_L")
        self.assertEqual(normalize_signal_label("   "), "")

        c1 = ConnectorSpec(id=1, name="Conn1", conn_type="Molex", subtype="KK", pin_count=2, pins=["1", "2"])
        c2 = ConnectorSpec(id=2, name="Conn2", conn_type="Molex", subtype="KK", pin_count=2, pins=["1", "2"])
        w1 = WireSpec(id=1, name="Wire1", gauge="22 AWG", wire_type="Multi-core", colors=["RD", "BK"])
        bundle = HarnessBundle(
            harness=Harness(id=10, dwg_no="DWG-1010", rev="A", title="Signal Norm Test", length_m=0.5),
            endpoints=[
                HarnessEndpoint(id=1, harness_id=10, designator="X1", connector_id=1, sort_order=1),
                HarnessEndpoint(id=2, harness_id=10, designator="X2", connector_id=2, sort_order=2),
            ],
            cables=[HarnessCable(id=1, harness_id=10, cable_key="W1", wire_id=1, length_m=0.5, sort_order=1)],
            connections=[
                HarnessConnection(
                    id=1,
                    harness_id=10,
                    seq=1,
                    signal_name=" CAN_H / CAN_H ",
                    from_endpoint="X1",
                    from_pin="1",
                    cable_key="W1",
                    cable_core="1",
                    to_endpoint="X2",
                    to_pin="1",
                )
            ],
        )
        svg = render_harness_diagram_svg(bundle, {1: c1, 2: c2}, {1: w1})
        self.assertIn("CAN_H", svg)

        rows = build_continuity_test_rows(bundle, {1: c1, 2: c2}, {1: w1})
        self.assertEqual(rows[0]["signal"], "CAN_H")

        mfg_html = render_manufacturing_overview_html(bundle, {1: c1, 2: c2}, {1: w1})
        self.assertIn("<strong>CAN_H</strong>", mfg_html)

    def test_loop_continuity_and_union_find_isolation_collapsing(self) -> None:
        c1 = ConnectorSpec(id=1, part_number="C-DE9", name="DE-9", conn_type="D-Sub", subtype="female", pin_count=9, pins=[str(i) for i in range(1, 10)])
        w1 = WireSpec(id=1, part_number="W-3C", name="3-Core", gauge="0.25 mm2", wire_type="Multi-core", colors=["WH", "BN", "GN"])

        bundle = HarnessBundle(
            harness=Harness(id=20, dwg_no="DWG-LOOP-1", title="Bridged + Standalone Loop", rev="A", length_m=0.5),
            endpoints=[
                HarnessEndpoint(id=1, harness_id=20, designator="X1", connector_id=1, role=EndpointRole.SOURCE, sort_order=1),
                HarnessEndpoint(id=2, harness_id=20, designator="X2", connector_id=1, role=EndpointRole.ENDPOINT, sort_order=2),
            ],
            cables=[HarnessCable(id=1, harness_id=20, cable_key="W1", wire_id=1, length_m=0.5, sort_order=1)],
            connections=[
                HarnessConnection(id=1, harness_id=20, seq=1, signal_name="PWR_A", from_endpoint="X1", from_pin="1", cable_key="W1", cable_core="1", to_endpoint="X2", to_pin="1"),
                HarnessConnection(id=2, harness_id=20, seq=2, signal_name="PWR_B", from_endpoint="X1", from_pin="2", cable_key="W1", cable_core="2", to_endpoint="X2", to_pin="2"),
                HarnessConnection(id=3, harness_id=20, seq=3, signal_name="PWR_TIE", from_endpoint="X1", from_pin="1", cable_key="", cable_core="", to_endpoint="X1", to_pin="2"),
                HarnessConnection(id=4, harness_id=20, seq=4, signal_name="DTR_DSR", from_endpoint="X1", from_pin="4", cable_key="", cable_core="", to_endpoint="X1", to_pin="6"),
            ],
        )

        cont_rows = build_continuity_test_rows(bundle, {1: c1}, {1: w1})
        self.assertEqual(len(cont_rows), 4)
        loop_rows = [r for r in cont_rows if r["test_type"] == "LOOP CONTINUITY"]
        self.assertEqual(len(loop_rows), 2)
        self.assertEqual(loop_rows[0]["max_resistance_ohm"], f"{DEFAULT_LOOP_MAX_RESISTANCE_OHM:.4f}")
        self.assertEqual(loop_rows[1]["from_pin"], "X1:4")
        self.assertEqual(loop_rows[1]["to_pin"], "X1:6")

        iso_rows = build_collapsed_isolation_rows(bundle, {1: c1}, {1: w1})
        self.assertEqual(len(iso_rows), 2)
        self.assertIn("X1:1", iso_rows[0]["net_nodes"])
        self.assertIn("X2:2", iso_rows[0]["net_nodes"])
        self.assertEqual(iso_rows[0]["isolation_check"], "ALL_OTHER_NETS")
        self.assertIn("X1:4", iso_rows[1]["net_nodes"])
        self.assertIn("X1:6", iso_rows[1]["net_nodes"])

        mfg_html = render_manufacturing_overview_html(bundle, {1: c1}, {1: w1})
        self.assertIn("DTR_DSR", mfg_html)
        self.assertIn("LOOP", mfg_html)

        plug = HarnessBundle(
            harness=Harness(id=21, dwg_no="DWG-LOOP-PLUG", title="Pure Loopback Plug", rev="A", length_m=0.05),
            endpoints=[HarnessEndpoint(id=1, harness_id=21, designator="X1", connector_id=1, role=EndpointRole.SOURCE, sort_order=1)],
            connections=[
                HarnessConnection(id=1, harness_id=21, seq=1, signal_name="DTR_DSR", from_endpoint="X1", from_pin="4", cable_key="", cable_core="", to_endpoint="X1", to_pin="6"),
                HarnessConnection(id=2, harness_id=21, seq=2, signal_name="RTS_CTS", from_endpoint="X1", from_pin="7", cable_key="", cable_core="", to_endpoint="X1", to_pin="8"),
            ],
        )
        plug_cont = build_continuity_test_rows(plug, {1: c1}, {1: w1})
        plug_iso = build_collapsed_isolation_rows(plug, {1: c1}, {1: w1})
        self.assertEqual(len(plug_cont), 2)
        self.assertEqual(len(plug_iso), 2)
        self.assertTrue(all(r["isolation_check"] == "ALL_OTHER_NETS" for r in plug_iso))


    def test_resistor_atr_window_isolation_safety_bom_and_svg(self) -> None:
        import xml.etree.ElementTree as ET

        c1 = ConnectorSpec(id=1, part_number="C-DE9", name="DE-9", conn_type="D-Sub", subtype="female", pin_count=9, pins=[str(i) for i in range(1, 10)])
        w1 = WireSpec(id=1, part_number="W-3C", name="3-Core", gauge="0.25 mm2", wire_type="Multi-core", colors=["WH", "BN", "GN"])

        bundle = HarnessBundle(
            harness=Harness(id=30, dwg_no="DWG-RES-1", title="CAN + Series Resistor", rev="A", length_m=0.5),
            endpoints=[
                HarnessEndpoint(id=1, harness_id=30, designator="X1", connector_id=1, role=EndpointRole.SOURCE, sort_order=1),
                HarnessEndpoint(id=2, harness_id=30, designator="X2", connector_id=1, role=EndpointRole.ENDPOINT, sort_order=2),
            ],
            cables=[HarnessCable(id=1, harness_id=30, cable_key="W1", wire_id=1, length_m=0.5, sort_order=1)],
            connections=[
                # Plain wire CAN_H (pin 1) & CAN_L (pin 2)
                HarnessConnection(id=1, harness_id=30, seq=1, signal_name="CAN_H", from_endpoint="X1", from_pin="1", cable_key="W1", cable_core="1", to_endpoint="X2", to_pin="1"),
                HarnessConnection(id=2, harness_id=30, seq=2, signal_name="CAN_L", from_endpoint="X1", from_pin="2", cable_key="W1", cable_core="2", to_endpoint="X2", to_pin="2"),
                # 120 Ohm 1% 0.25W terminating loop resistor across X2:1 <-> X2:2
                HarnessConnection(
                    id=3, harness_id=30, seq=3, signal_name="CAN_TERM",
                    from_endpoint="X2", from_pin="1", cable_key="", cable_core="", to_endpoint="X2", to_pin="2",
                    resistor_ohm=120.0, resistor_tol_pct=1.0, resistor_power_w=0.25, resistor_pn="RC0603FR-07120RL",
                ),
                # Series 4.7 kOhm 1% 0.25W resistor on pin 3
                HarnessConnection(
                    id=4, harness_id=30, seq=4, signal_name="SENSE",
                    from_endpoint="X1", from_pin="3", cable_key="W1", cable_core="3", to_endpoint="X2", to_pin="3",
                    resistor_ohm=4700.0, resistor_tol_pct=1.0, resistor_power_w=0.25, resistor_pn="RC0603FR-074K7L",
                ),
            ],
        )

        rows = build_continuity_test_rows(bundle, {1: c1}, {1: w1})
        self.assertEqual(len(rows), 4)
        self.assertEqual(rows[0]["test_type"], "CONTINUITY")
        self.assertEqual(rows[0]["min_resistance_ohm"], "0.0000")
        self.assertEqual(rows[2]["test_type"], "LOOP RESISTANCE")
        self.assertAlmostEqual(float(rows[2]["min_resistance_ohm"]), 118.8, places=2)
        self.assertGreater(float(rows[2]["max_resistance_ohm"]), 121.2)
        self.assertEqual(rows[3]["test_type"], "RESISTANCE CHECK")
        self.assertAlmostEqual(float(rows[3]["min_resistance_ohm"]), 4653.0, places=1)
        self.assertGreater(float(rows[3]["max_resistance_ohm"]), 4747.0)

        # HTML ATR includes Min R column, data-min-r, and two-sided evalRow check
        atr_html = render_continuity_html_form(bundle, {1: c1}, {1: w1})
        self.assertIn("Min R</th>", atr_html)
        self.assertIn("4.65 kΩ", atr_html)
        self.assertIn("118.8 Ω", atr_html)
        self.assertIn('data-min-r="118.8000"', atr_html)
        self.assertIn("val >= minR && val <= maxR", atr_html)

        # Isolation collapses CAN_H + CAN_L + terminator into 1 DC-coupled net, separate from SENSE net
        iso_rows = build_collapsed_isolation_rows(bundle, {1: c1}, {1: w1})
        self.assertEqual(len(iso_rows), 2)
        self.assertIn("X1:1", iso_rows[0]["net_nodes"])
        self.assertIn("X2:2", iso_rows[0]["net_nodes"])
        self.assertIn("[DC-coupled via resistor]", iso_rows[0]["net_nodes"])
        self.assertIn("X1:3", iso_rows[1]["net_nodes"])
        self.assertIn("X2:3", iso_rows[1]["net_nodes"])

        # Manufacturing Overview BOM rolls up both resistors with PNs, specs & power ratings
        mfg_html = render_manufacturing_overview_html(bundle, {1: c1}, {1: w1})
        self.assertIn("RC0603FR-07120RL", mfg_html)
        self.assertIn("RC0603FR-074K7L", mfg_html)
        self.assertIn("Resistor (Loop/Term)", mfg_html)
        self.assertIn("Resistor (Series)", mfg_html)
        self.assertIn("0.25 W", mfg_html)

        # Topological SVG draws valid XML with resistor symbols on both wire and loop
        svg = render_harness_diagram_svg(bundle, {1: c1}, {1: w1})
        root = ET.fromstring(svg)
        self.assertTrue(root.tag.endswith("svg"))
        self.assertEqual(svg.count('class="resistor-symbol"'), 2)
        self.assertIn("120 Ω ±1%", svg)
        self.assertIn("4.7 kΩ ±1%", svg)


    def test_bom_csv_export_and_report_artifact_download_buttons(self) -> None:
        import csv
        import io
        from studio.reports import build_bom_rows, render_bom_csv

        c1 = ConnectorSpec(id=1, part_number="C-DE9", name="DE-9", conn_type="D-Sub", subtype="female", pin_count=9, pins=[str(i) for i in range(1, 10)], rated_current_a=3.0)
        w1 = WireSpec(id=1, part_number="W-3C", name="3-Core", gauge="0.25 mm2", wire_type="Multi-core", colors=["WH", "BN", "GN"], rated_current_a=2.5)
        bundle = HarnessBundle(
            harness=Harness(id=42, dwg_no="STD-PROD-1042", title="Artifact Test Harness", rev="A", length_m=0.75),
            endpoints=[
                HarnessEndpoint(id=1, harness_id=42, designator="X1", connector_id=1, role=EndpointRole.SOURCE, sort_order=1),
                HarnessEndpoint(id=2, harness_id=42, designator="X2", connector_id=1, role=EndpointRole.ENDPOINT, sort_order=2),
            ],
            cables=[HarnessCable(id=1, harness_id=42, cable_key="W1", wire_id=1, length_m=0.75, sort_order=1)],
            connections=[
                HarnessConnection(
                    id=1, harness_id=42, seq=1, signal_name="CAN_TERM",
                    from_endpoint="X2", from_pin="1", cable_key="", cable_core="", to_endpoint="X2", to_pin="2",
                    resistor_ohm=120.0, resistor_tol_pct=1.0, resistor_power_w=0.25, resistor_pn="RC0603FR-07120RL",
                ),
            ],
        )

        bom_rows = build_bom_rows(bundle, {1: c1}, {1: w1})
        self.assertEqual(len(bom_rows), 4)  # X1, X2, W1, R1
        csv_txt = render_bom_csv(bundle, {1: c1}, {1: w1})
        parsed = list(csv.DictReader(io.StringIO(csv_txt)))
        self.assertEqual(len(parsed), 4)
        self.assertEqual(parsed[2]["Qty / Len"], "0.750 m (±0.075 m)")
        self.assertEqual(parsed[3]["Part Number"], "RC0603FR-07120RL")
        self.assertEqual(parsed[3]["Category"], "Resistor (Loop/Term)")

        svg = render_harness_diagram_svg(bundle, {1: c1}, {1: w1})
        atr_html = render_continuity_html_form(bundle, {1: c1}, {1: w1}, diagram_svg=svg)
        mfg_html = render_manufacturing_overview_html(bundle, {1: c1}, {1: w1}, diagram_svg=svg)

        expected_zip_url = "/reports/artifacts_42_STD-PROD-1042_A.zip"
        self.assertIn(expected_zip_url, atr_html)
        self.assertIn("Download Artifacts (.zip)", atr_html)
        self.assertIn(expected_zip_url, mfg_html)
        self.assertIn("Download Artifacts (.zip)", mfg_html)
        self.assertIn("Download SVG", mfg_html)

        # Draft previews omit the saved-ID server ZIP link
        draft_atr = render_continuity_html_form(bundle, {1: c1}, {1: w1}, diagram_svg=svg, draft_banner_text="DRAFT")
        self.assertNotIn("Download Artifacts (.zip)", draft_atr)


    def test_markdown_notes_render_in_manufacturing_overview_and_atr_and_escape_html(self) -> None:
        from studio.reports import render_markdown_html

        md_notes = (
            "## Assembly Steps\n\n"
            "Use **heat-shrink** on `CAN_H` and *twist* CAN_H / CAN_L pairs.\n\n"
            "- [x] Crimp contacts\n"
            "- [ ] Verify ~~old spec~~ [datasheet](https://example.com/spec)\n\n"
            "1. Torque backshell\n"
            "2. Apply label\n\n"
            "> Keep away from `<script>alert(1)</script>` hot surfaces.\n\n"
            "| Pin | Note |\n"
            "| --- | --- |\n"
            "| 1 | CAN_H |\n\n"
            "```\n"
            "pin1 -> pin7\n"
            "```"
        )
        rendered = render_markdown_html(md_notes)
        self.assertIn("<h2>Assembly Steps</h2>", rendered)
        self.assertIn("<strong>heat-shrink</strong>", rendered)
        self.assertIn("<code>CAN_H</code>", rendered)
        self.assertIn("<em>twist</em>", rendered)
        # Underscores inside signal identifiers (CAN_H, CAN_L) must NOT be turned into <em>
        self.assertIn("CAN_H / CAN_L", rendered)
        self.assertNotIn("<em>H", rendered)
        self.assertIn("<s>old spec</s>", rendered)
        self.assertIn('href="https://example.com/spec" target="_blank" rel="noopener noreferrer"', rendered)
        self.assertIn('type="checkbox" class="task-list-item-checkbox" checked disabled', rendered)
        self.assertIn("<ol>", rendered)
        self.assertIn("<li>Torque backshell</li>", rendered)
        self.assertIn("<li>Apply label</li>", rendered)
        self.assertIn("<blockquote>", rendered)
        self.assertIn("<table>", rendered)
        self.assertIn("<th>Pin</th>", rendered)
        self.assertIn("<td>CAN_H</td>", rendered)
        self.assertIn("<pre><code>pin1 -&gt; pin7\n</code></pre>", rendered)
        # XSS safety: raw script tag must stay escaped, unsafe/protocol-relative links & remote/script imgs stripped
        self.assertNotIn("<script>", rendered)
        self.assertIn("&lt;script&gt;alert(1)&lt;/script&gt;", rendered)
        self.assertNotIn("<a ", render_markdown_html("[bad](javascript:alert(1))"))
        self.assertNotIn("<a ", render_markdown_html("[bad](&#106;avascript:alert(1))"))
        self.assertNotIn("<a ", render_markdown_html("[bad](data:text/html,<script>alert(1)</script>)"))
        self.assertNotIn('href="//evil.com', render_markdown_html("[phish](//evil.com/login)"))
        img_out = render_markdown_html(
            "![xss](javascript:alert(1))\n\n"
            "![tracker](https://evil.com/px.png)\n\n"
            "![local](/reports/photo_1.img)"
        )
        self.assertNotIn("javascript:", img_out)
        self.assertNotIn("evil.com/px.png", img_out)
        self.assertIn("xss", img_out)
        self.assertIn("tracker", img_out)
        self.assertIn('<img ', img_out)
        self.assertIn('src="/reports/photo_1.img"', img_out)

        conns_map = {1: ConnectorSpec(id=1, part_number="CONN-2P", name="2-Pin", conn_type="Header", subtype="female", pin_count=2, pins=["1", "2"])}
        wires_map = {1: WireSpec(id=1, part_number="WIRE-2C", name="2-Core", gauge="0.25 mm2", wire_type="Multi-core", colors=["RD", "BK"])}
        bundle = HarnessBundle(
            harness=Harness(dwg_no="STD-PROD-1050", rev="A", title="MD Notes Test", length_m=0.5, tol_m=0.02, notes=md_notes),
            endpoints=[
                HarnessEndpoint(id=1, harness_id=1, designator="X1", connector_id=1, role=EndpointRole.SOURCE, sort_order=1),
                HarnessEndpoint(id=2, harness_id=1, designator="X2", connector_id=1, role=EndpointRole.ENDPOINT, sort_order=2),
            ],
            cables=[HarnessCable(id=1, harness_id=1, cable_key="W1", wire_id=1, length_m=0.5, sort_order=1)],
            connections=[
                HarnessConnection(harness_id=1, seq=1, signal_name="CAN_H", from_endpoint="X1", from_pin="1", cable_key="W1", cable_core="1", to_endpoint="X2", to_pin="1"),
            ],
        )

        mfg_html = render_manufacturing_overview_html(bundle, conns_map, wires_map)
        self.assertIn('<div class="md-notes">', mfg_html)
        self.assertIn("<h2>Assembly Steps</h2>", mfg_html)
        self.assertIn("<strong>heat-shrink</strong>", mfg_html)
        self.assertNotIn("**heat-shrink**", mfg_html)
        self.assertNotIn("<script>alert(1)</script>", mfg_html)
        self.assertIn("Classification", mfg_html)
        self.assertIn("Nominal Length &amp; Tolerance", mfg_html)
        self.assertNotIn("Max Rated Current", mfg_html)
        self.assertNotIn("Endpoints / Cables / Nets / Loops", mfg_html)

        atr_html = render_continuity_html_form(bundle, conns_map, wires_map, include_script=False)
        self.assertIn('<div class="md-notes">', atr_html)
        self.assertIn("<h2>Assembly Steps</h2>", atr_html)
        self.assertIn("<strong>heat-shrink</strong>", atr_html)



    def test_dmm_resistance_formatting_right_aligned_inputs_and_50mohm_50v_isolation(self) -> None:
        from studio.reports import (
            DEFAULT_INSULATION_TEST_VOLTAGE_V,
            DEFAULT_MIN_INSULATION_MOHM,
            format_dmm_resistance,
        )

        self.assertEqual(DEFAULT_MIN_INSULATION_MOHM, 50)
        self.assertEqual(DEFAULT_INSULATION_TEST_VOLTAGE_V, 50)
        self.assertEqual(format_dmm_resistance(0.0), "0.00 Ω")
        self.assertEqual(format_dmm_resistance(0.0684), "0.07 Ω")
        self.assertEqual(format_dmm_resistance(118.8), "118.8 Ω")
        self.assertEqual(format_dmm_resistance(47_120.0), "47.12 kΩ")
        self.assertEqual(format_dmm_resistance(1_050_000.0), "1.05 MΩ")

        c1 = ConnectorSpec(id=1, name="4P", conn_type="Header", subtype="female", pin_count=4, rated_current_a=3.0)
        w1 = WireSpec(id=1, name="4x0.25", gauge="0.25 mm2", colors=["BK", "RD", "YE", "BU"])
        bundle = HarnessBundle(
            harness=Harness(id=1, dwg_no="STD-PROD-1060", title="DMM Test", rev="A", length_m=0.5),
            endpoints=[
                HarnessEndpoint(id=1, harness_id=1, designator="X1", connector_id=1, role=EndpointRole.SOURCE, sort_order=1),
                HarnessEndpoint(id=2, harness_id=1, designator="X2", connector_id=1, role=EndpointRole.ENDPOINT, sort_order=2),
            ],
            cables=[HarnessCable(id=1, harness_id=1, cable_key="W1", wire_id=1, length_m=0.5, sort_order=1)],
            connections=[
                HarnessConnection(
                    id=1, harness_id=1, seq=1, signal_name="SIG_47K",
                    from_endpoint="X1", from_pin="1", cable_key="W1", cable_core="1", to_endpoint="X2", to_pin="1",
                    resistor_ohm=47_120.0, resistor_tol_pct=1.0, resistor_power_w=0.25, resistor_pn="RC0603-47K1",
                ),
            ],
        )
        rows = build_continuity_test_rows(bundle, {1: c1}, {1: w1})
        self.assertEqual(rows[0]["min_resistance_dmm"], "46.65 kΩ")
        self.assertEqual(rows[0]["max_resistance_dmm"], "47.59 kΩ")
        self.assertEqual(rows[0]["dmm_unit"], "kΩ")
        self.assertEqual(rows[0]["dmm_mult"], "1000")

        atr_html = render_continuity_html_form(bundle, {1: c1}, {1: w1})
        self.assertIn("46.65 kΩ", atr_html)
        self.assertIn("47.59 kΩ", atr_html)
        self.assertIn("50 M&Omega; @ 50 V", atr_html)
        self.assertIn('<td class="num"><input type="text" inputmode="decimal" name="meas_r_1" class="inp-r"', atr_html)
        self.assertIn('<td class="num"><input type="number" step="0.1" min="0" name="meas_iso_1" class="inp-iso"', atr_html)
        self.assertIn("parseDmmResistance", atr_html)
        self.assertIn("evalIsoRow", atr_html)



    def test_manufacturing_overview_bom_and_wire_schedule_show_cut_length_and_10pct_tolerance(self) -> None:
        from studio.reports import build_bom_rows, format_cut_length_with_tol, render_bom_csv

        self.assertEqual(format_cut_length_with_tol(0.5), "0.500 m (±0.050 m)")
        self.assertEqual(format_cut_length_with_tol(1.25), "1.250 m (±0.125 m)")

        c1 = ConnectorSpec(id=1, part_number="C-2P", name="2-Pin", conn_type="Header", subtype="female", pin_count=2, rated_current_a=3.0)
        w1 = WireSpec(id=1, part_number="W-2C", name="2-Core", gauge="0.25 mm2", wire_type="Multi-core", colors=["RD", "BK"], rated_current_a=2.5)
        bundle = HarnessBundle(
            harness=Harness(id=7, dwg_no="STD-PROD-1070", title="Dual Length Harness", rev="A", length_m=1.25, tol_m=0.125),
            endpoints=[
                HarnessEndpoint(id=1, harness_id=7, designator="X1", connector_id=1, role=EndpointRole.SOURCE, sort_order=1),
                HarnessEndpoint(id=2, harness_id=7, designator="X2", connector_id=1, role=EndpointRole.ENDPOINT, sort_order=2),
                HarnessEndpoint(id=3, harness_id=7, designator="X3", connector_id=1, role=EndpointRole.ENDPOINT, sort_order=3),
            ],
            cables=[
                HarnessCable(id=1, harness_id=7, cable_key="W1", wire_id=1, length_m=0.50, sort_order=1),
                HarnessCable(id=2, harness_id=7, cable_key="W2", wire_id=1, length_m=1.25, sort_order=2),
            ],
            connections=[
                HarnessConnection(id=1, harness_id=7, seq=1, signal_name="SIG_A", from_endpoint="X1", from_pin="1", cable_key="W1", cable_core="1", to_endpoint="X2", to_pin="1"),
                HarnessConnection(id=2, harness_id=7, seq=2, signal_name="SIG_B", from_endpoint="X1", from_pin="2", cable_key="W2", cable_core="2", to_endpoint="X3", to_pin="2"),
            ],
        )

        bom_rows = build_bom_rows(bundle, {1: c1}, {1: w1})
        bom_by_ref = {b["ref"]: b for b in bom_rows}
        self.assertEqual(bom_by_ref["W1"]["qty"], "0.500 m (±0.050 m)")
        self.assertEqual(bom_by_ref["W2"]["qty"], "1.250 m (±0.125 m)")

        csv_txt = render_bom_csv(bundle, {1: c1}, {1: w1})
        self.assertIn("0.500 m (±0.050 m)", csv_txt)
        self.assertIn("1.250 m (±0.125 m)", csv_txt)

        mfg_html = render_manufacturing_overview_html(bundle, {1: c1}, {1: w1})
        self.assertIn("Qty / Cut Len (&plusmn;10%)", mfg_html)
        self.assertIn("Cut Length (&plusmn;10%)", mfg_html)
        # Appears in both BOM table and Wire & Net Routing Schedule (2 times each)
        self.assertEqual(mfg_html.count("0.500 m (±0.050 m)"), 2)
        self.assertEqual(mfg_html.count("1.250 m (±0.125 m)"), 2)

    def test_atr_pending_default_verdict_and_js_resistance_parser(self) -> None:
        import json
        import re
        import shutil
        import subprocess

        c1 = ConnectorSpec(id=1, name="2P", conn_type="Header", subtype="female", pin_count=2, pins=["1", "2"])
        w1 = WireSpec(id=1, name="2x0.25", gauge="0.25 mm2", colors=["BK", "RD"])
        bundle = HarnessBundle(
            harness=Harness(id=1, dwg_no="STD-PROD-1080", title="Pending Default Test", rev="A", length_m=0.5),
            endpoints=[
                HarnessEndpoint(id=1, harness_id=1, designator="X1", connector_id=1, role=EndpointRole.SOURCE, sort_order=1),
                HarnessEndpoint(id=2, harness_id=1, designator="X2", connector_id=1, role=EndpointRole.ENDPOINT, sort_order=2),
            ],
            cables=[HarnessCable(id=1, harness_id=1, cable_key="W1", wire_id=1, length_m=0.5, sort_order=1)],
            connections=[
                HarnessConnection(id=1, harness_id=1, seq=1, signal_name="SIG_OK", from_endpoint="X1", from_pin="1", cable_key="W1", cable_core="1", to_endpoint="X2", to_pin="1"),
                # Invalid pin "9" triggers validation FAIL
                HarnessConnection(id=2, harness_id=1, seq=2, signal_name="SIG_BAD", from_endpoint="X1", from_pin="9", cable_key="W1", cable_core="2", to_endpoint="X2", to_pin="2"),
            ],
        )

        cont_rows = build_continuity_test_rows(bundle, {1: c1}, {1: w1})
        self.assertEqual(cont_rows[0]["verdict"], "PENDING")
        self.assertTrue(cont_rows[1]["verdict"].startswith("FAIL"))

        iso_rows = build_collapsed_isolation_rows(bundle, {1: c1}, {1: w1})
        self.assertEqual(iso_rows[0]["verdict"], "PENDING")
        self.assertTrue(iso_rows[1]["verdict"].startswith("FAIL"))

        atr_html = render_continuity_html_form(bundle, {1: c1}, {1: w1})
        self.assertNotIn("HOLD", atr_html)
        self.assertIn('<option value="PENDING" selected>PENDING</option>', atr_html)
        self.assertIn('<option value="FAIL" selected>FAIL</option>', atr_html)
        self.assertNotIn('<option value="PASS" selected>', atr_html)

        # Verify embedded JS behavior directly when node is available
        node_bin = shutil.which("node")
        if node_bin:
            m_script = re.search(r"<script>(.*?)</script>", atr_html, flags=re.DOTALL)
            self.assertIsNotNone(m_script)
            assert m_script is not None
            js_probe = (
                m_script.group(1)
                + r"""
const res = {
  m_100: parseDmmResistance('100m', 1),
  m_ohm: parseDmmResistance('100 mΩ', 1),
  m_infix: parseDmmResistance('4m7', 1),
  M_1: parseDmmResistance('1M', 1),
  M_ohm: parseDmmResistance('1.5 MΩ', 1),
  M_infix: parseDmmResistance('4M7', 1),
  k_infix: parseDmmResistance('4k7', 1),
  bare_k: parseDmmResistance('47.1', 1000),
  ohm_word: parseDmmResistance('120 ohm', 1000),
  dot08: parseDmmResistance('.08', 1),
  ol: parseDmmResistance('OL', 1) === Infinity,
  olDot: parseDmmResistance('O.L.', 1) === Infinity,
  openWord: parseDmmResistance('OPEN', 1) === Infinity,
};
function makeRow(dataset) {
  const classes = new Set(dataset.defaultVerdict === 'FAIL' ? ['row-fail'] : []);
  const sel = { value: dataset.defaultVerdict || 'PENDING' };
  const tr = {
    dataset,
    querySelector: () => sel,
    classList: {
      toggle: (cls, force) => { if (force) classes.add(cls); else classes.delete(cls); },
      has: (cls) => classes.has(cls),
    },
  };
  return { tr, sel, classes };
}
const r1 = makeRow({ minR: '0', maxR: '0.1', defaultMult: '1', defaultVerdict: 'PENDING' });
evalRow({ value: '.08', closest: () => r1.tr });
const afterDotPass = { v: r1.sel.value, fail: r1.classes.has('row-fail') };
evalRow({ value: 'OL', closest: () => r1.tr });
const afterOlFail = { v: r1.sel.value, fail: r1.classes.has('row-fail') };
evalRow({ value: '50m', closest: () => r1.tr });
const afterPass = { v: r1.sel.value, fail: r1.classes.has('row-fail') };
evalRow({ value: 'garbage', closest: () => r1.tr });
const afterGarbageReset = { v: r1.sel.value, fail: r1.classes.has('row-fail') };
evalRow({ value: '0.5', closest: () => r1.tr });
const afterFail = { v: r1.sel.value, fail: r1.classes.has('row-fail') };
evalRow({ value: '', closest: () => r1.tr });
const afterClear = { v: r1.sel.value, fail: r1.classes.has('row-fail') };

const i1 = makeRow({ minIso: '50', defaultVerdict: 'PENDING' });
evalIsoRow({ value: '20', closest: () => i1.tr });
const isoFail = { v: i1.sel.value, fail: i1.classes.has('row-fail') };
evalIsoRow({ value: 'bad_txt', closest: () => i1.tr });
const isoBadReset = { v: i1.sel.value, fail: i1.classes.has('row-fail') };
evalIsoRow({ value: '', closest: () => i1.tr });
const isoClear = { v: i1.sel.value, fail: i1.classes.has('row-fail') };

console.log(JSON.stringify({ res, afterDotPass, afterOlFail, afterPass, afterGarbageReset, afterFail, afterClear, isoFail, isoBadReset, isoClear }));
"""
            )
            proc = subprocess.run([node_bin, "-e", js_probe], check=True, capture_output=True, text=True)
            data = json.loads(proc.stdout)
            self.assertAlmostEqual(data["res"]["m_100"], 0.1, places=6)
            self.assertAlmostEqual(data["res"]["m_ohm"], 0.1, places=6)
            self.assertAlmostEqual(data["res"]["m_infix"], 0.0047, places=6)
            self.assertAlmostEqual(data["res"]["M_1"], 1_000_000.0, places=3)
            self.assertAlmostEqual(data["res"]["M_ohm"], 1_500_000.0, places=3)
            self.assertAlmostEqual(data["res"]["M_infix"], 4_700_000.0, places=3)
            self.assertAlmostEqual(data["res"]["k_infix"], 4700.0, places=3)
            self.assertAlmostEqual(data["res"]["bare_k"], 47_100.0, places=3)
            self.assertAlmostEqual(data["res"]["ohm_word"], 120.0, places=3)
            self.assertAlmostEqual(data["res"]["dot08"], 0.08, places=6)
            self.assertTrue(data["res"]["ol"])
            self.assertTrue(data["res"]["olDot"])
            self.assertTrue(data["res"]["openWord"])
            self.assertEqual(data["afterDotPass"], {"v": "PASS", "fail": False})
            self.assertEqual(data["afterOlFail"], {"v": "FAIL", "fail": True})
            self.assertEqual(data["afterPass"], {"v": "PASS", "fail": False})
            self.assertEqual(data["afterGarbageReset"], {"v": "PENDING", "fail": False})
            self.assertEqual(data["afterFail"], {"v": "FAIL", "fail": True})
            self.assertEqual(data["afterClear"], {"v": "PENDING", "fail": False})
            self.assertEqual(data["isoFail"], {"v": "FAIL", "fail": True})
            self.assertEqual(data["isoBadReset"], {"v": "PENDING", "fail": False})
            self.assertEqual(data["isoClear"], {"v": "PENDING", "fail": False})

    def test_signal_group_reference_series_min_rating_and_loop_formatting(self) -> None:
        c_lo = ConnectorSpec(id=1, part_number="C-3A", name="3A Conn", conn_type="Molex", subtype="female", pin_count=2, pins=["1", "2"], rated_current_a=3.0)
        c_hi = ConnectorSpec(id=2, part_number="C-32A", name="32A Banana", conn_type="Banana", subtype="male", pin_count=2, pins=["1", "2"], rated_current_a=32.0)
        w1 = WireSpec(id=1, part_number="W-1A", name="1A Wire", gauge="0.25 mm2", wire_type="Multi-core", colors=["BN", "BU", "BK"], rated_current_a=1.0)
        bundle = HarnessBundle(
            harness=Harness(id=1, dwg_no="STD-PROD-1002", title="Min Rating & Loop Ref", rev="A"),
            endpoints=[
                HarnessEndpoint(id=1, harness_id=1, designator="X1", connector_id=1, role=EndpointRole.SOURCE),
                HarnessEndpoint(id=2, harness_id=1, designator="X2", connector_id=2, role=EndpointRole.ENDPOINT),
            ],
            cables=[HarnessCable(id=1, harness_id=1, cable_key="W1", wire_id=1, length_m=0.5)],
            connections=[
                HarnessConnection(id=1, harness_id=1, seq=1, signal_name="SIG_A/SPARE", from_endpoint="X1", from_pin="1", cable_key="W1", cable_core="2", to_endpoint="X2", to_pin="1"),
                HarnessConnection(id=2, harness_id=1, seq=2, signal_name="CAN_H / CAN_L", from_endpoint="X1", from_pin="1", cable_key="", cable_core="", to_endpoint="X1", to_pin="2"),
            ],
        )
        atr_html = render_continuity_html_form(bundle, {1: c_lo, 2: c_hi}, {1: w1}, include_script=False)
        self.assertIn("Multi-Role / Signal Group Reference", atr_html)
        self.assertIn(">1 A<", atr_html)
        self.assertNotIn(">32 A<", atr_html)

        sig_rows = _build_signal_group_reference(bundle, {1: c_lo, 2: c_hi}, {1: w1})
        loop_row = next(r for r in sig_rows if "CAN_H" in r["primary_label"])
        self.assertNotIn(" -> : -> ", loop_row["net"])
        self.assertIn("LOOP", loop_row["net"])

    def test_report_cache_invalidates_on_catalog_edits(self) -> None:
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

        c1_new = ConnectorSpec(id=1, part_number="PN-NEW", name="New Name", conn_type="D-Sub", subtype="male", pin_count=2, pins=["1", "2"])
        w1_new = WireSpec(id=1, part_number="W-NEW", name="New Wire", gauge="0.50 mm2", wire_type="Multi-core", colors=["BN", "BU"])
        _atr2, mfg2 = render_harness_reports_html(bundle, {1: c1_new}, {1: w1_new})
        self.assertIn("PN-NEW", mfg2)
        self.assertIn("W-NEW", mfg2)
        self.assertNotIn("PN-OLD", mfg2)


if __name__ == "__main__":
    unittest.main()
