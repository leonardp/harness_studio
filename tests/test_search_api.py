"""Tests for canonical pin-pair compatibility search, on-demand reports, and search client."""

from __future__ import annotations

from pathlib import Path
import sqlite3
import tempfile
import unittest

from bootstrap import bootstrap_all
from studio.catalog import ensure_catalog_tables, upsert_connector, upsert_wire
from studio.harness import (
    EndpointRole,
    Harness,
    HarnessCable,
    HarnessConnection,
    HarnessEndpoint,
    HarnessImage,
    HarnessRepository,
)
from studio.search import (
    PinPairSearchRequest,
    build_pin_pair_graph_svg,
    canonical_pin_pair,
    filter_harnesses_by_pin_spec,
    find_compatible_harnesses_by_pairs,
    search_compatible_harnesses_payload,
)
from studio.report_service import clear_report_cache, register_api_and_report_routes, render_report_by_filename, store_draft_preview


class TestHarnessSearchApi(unittest.TestCase):
    def setUp(self) -> None:
        self.tmp = tempfile.TemporaryDirectory()
        self.db_path = Path(self.tmp.name) / "search_api.db"
        ensure_catalog_tables(self.db_path)
        self.repo = HarnessRepository(self.db_path)

        with sqlite3.connect(str(self.db_path)) as conn:
            self.cid = upsert_connector(conn, "CONN-4P", "4-Pin", "Generic", "male", ["1", "2", "3", "4"])
            self.wid = upsert_wire(conn, "WIRE-4C", "4-Core", "0.25 mm2", "Multi-core", ["BN", "WH", "BU", "BK"])
            conn.commit()

        self.hid_a = self.repo.upsert_harness(Harness(dwg_no="DWG-2001", title="Forward Jumper", rev="A"))
        self.repo.upsert_endpoint(HarnessEndpoint(self.hid_a, "X1", self.cid, EndpointRole.SOURCE, 1))
        self.repo.upsert_endpoint(HarnessEndpoint(self.hid_a, "X2", self.cid, EndpointRole.ENDPOINT, 2))
        self.repo.upsert_cable(HarnessCable(self.hid_a, "W1", self.wid, 0.5, sort_order=1))
        self.repo.replace_connections(
            self.hid_a,
            [
                HarnessConnection(self.hid_a, 1, "X1", "1", "1", "SIG1", "W1", "X2", "1"),
                HarnessConnection(self.hid_a, 2, "X1", "2", "2", "SIG2", "W1", "X2", "4"),
            ],
        )

        self.hid_b = self.repo.upsert_harness(Harness(dwg_no="DWG-2002", title="Reverse Jumper", rev="A"))
        self.repo.upsert_endpoint(HarnessEndpoint(self.hid_b, "J9", self.cid, EndpointRole.SOURCE, 1))
        self.repo.upsert_endpoint(HarnessEndpoint(self.hid_b, "J1", self.cid, EndpointRole.ENDPOINT, 2))
        self.repo.upsert_cable(HarnessCable(self.hid_b, "W1", self.wid, 0.5, sort_order=1))
        self.repo.replace_connections(
            self.hid_b,
            [
                HarnessConnection(self.hid_b, 1, "J9", "1", "1", "SIG1", "W1", "J1", "1"),
                HarnessConnection(self.hid_b, 2, "J9", "4", "2", "SIG2", "W1", "J1", "2"),
            ],
        )

    def tearDown(self) -> None:
        self.tmp.cleanup()

    def test_canonical_pin_pair_order_independent(self) -> None:
        self.assertEqual(canonical_pin_pair("2", "4"), ("2", "4"))
        self.assertEqual(canonical_pin_pair("4", "2"), ("2", "4"))
        self.assertIsNone(canonical_pin_pair("1", ""))

    def test_search_ignores_designators_and_direction(self) -> None:
        matches = find_compatible_harnesses_by_pairs(
            self.repo,
            PinPairSearchRequest(pairs=[("1", "1"), ("2", "4")]),
        )
        self.assertEqual({m.dwg_no for m in matches}, {"DWG-2001", "DWG-2002"})

        resp = search_compatible_harnesses_payload(self.repo, {"pairs": [["1", "1"], ["4", "2"]]})
        self.assertEqual({item["dwg_no"] for item in resp["matches"]}, {"DWG-2001", "DWG-2002"})

    def test_filter_harnesses_by_pin_spec_subset_vs_exact(self) -> None:
        harnesses = self.repo.list_harnesses()
        subset_matches, err = filter_harnesses_by_pin_spec(self.repo, harnesses, pins_raw={"1": "1"}, exact=False)
        self.assertIsNone(err)
        self.assertEqual({h.dwg_no for h in subset_matches}, {"DWG-2001", "DWG-2002"})

        exact_single, err2 = filter_harnesses_by_pin_spec(self.repo, harnesses, pins_raw={"1": "1"}, exact=True)
        self.assertIsNone(err2)
        self.assertEqual(exact_single, [])

        exact_full, err3 = filter_harnesses_by_pin_spec(self.repo, harnesses, pins_raw={"1": "1", "2": "4"}, exact=True)
        self.assertIsNone(err3)
        self.assertEqual({h.dwg_no for h in exact_full}, {"DWG-2001", "DWG-2002"})

    def test_pin_pair_graph_svg_renders_without_x1_x2(self) -> None:
        svg = build_pin_pair_graph_svg([("1", "1"), ("2", "4")])
        self.assertIn("<svg", svg)
        self.assertIn("Pin A", svg)
        self.assertIn("Pin B", svg)
        self.assertIn("2↔4", svg)

    def test_on_demand_in_memory_report_and_draft_preview(self) -> None:
        from studio.catalog import load_catalog_maps

        resp = search_compatible_harnesses_payload(self.repo, {"pairs": [["1", "1"]]})
        first = resp["matches"][0]
        atr_fname = Path(first["html_url"]).name
        mfg_fname = Path(first["mfg_url"]).name

        atr_html = render_report_by_filename(self.db_path, atr_fname)
        mfg_html = render_report_by_filename(self.db_path, mfg_fname)
        self.assertIsNotNone(atr_html)
        self.assertIsNotNone(mfg_html)
        self.assertIn("Continuity", atr_html)
        self.assertIn("Manufacturing Overview", mfg_html)

        conns_map, wires_map = load_catalog_maps(self.db_path)
        b = self.repo.load_bundle(self.hid_a)
        assert b is not None
        preview_url, preview_html = store_draft_preview(
            b, conns_map, wires_map, kind="mfg", banner_text="DRAFT PREVIEW"
        )
        preview_fname = Path(preview_url).name
        self.assertEqual(render_report_by_filename(self.db_path, preview_fname), preview_html)
        self.assertIsNone(render_report_by_filename(self.db_path, preview_fname, released_only=True))
        clear_report_cache()
        self.assertIsNone(render_report_by_filename(self.db_path, preview_fname))

    def test_register_routes_is_idempotent(self) -> None:
        from fastapi import FastAPI
        from fastapi.testclient import TestClient

        fapp = FastAPI()
        r1 = register_api_and_report_routes(fapp, lambda: self.db_path)
        r2 = register_api_and_report_routes(fapp, lambda: self.db_path)
        self.assertTrue(r1)
        self.assertFalse(r2)

        client = TestClient(fapp)
        h_resp = client.get("/healthz")
        self.assertEqual(h_resp.status_code, 200)
        self.assertEqual(h_resp.json()["status"], "ok")
        self.assertEqual(h_resp.json()["journal_mode"], "wal")

        s_resp = client.post("/api/harnesses/search", json={"pairs": [["1", "1"]]})
        self.assertEqual(s_resp.status_code, 200)
        self.assertEqual({m["dwg_no"] for m in s_resp.json()["matches"]}, {"DWG-2001", "DWG-2002"})

    def test_dsub9_extension_template_subset_vs_exact_1_to_1(self) -> None:
        with tempfile.TemporaryDirectory() as tmp2:
            db_file = Path(tmp2) / "boot_search.db"
            bootstrap_all(db_file)
            repo2 = HarnessRepository(db_file)
            subset_resp = search_compatible_harnesses_payload(repo2, {"pairs": [["1", "1"]], "exact": False})
            self.assertIn("TPL-PROD-0002", {m["dwg_no"] for m in subset_resp["matches"]})

            exact_resp = search_compatible_harnesses_payload(repo2, {"pairs": [["1", "1"]], "exact": True})
            self.assertNotIn("TPL-PROD-0002", {m["dwg_no"] for m in exact_resp["matches"]})

            all_nine = [[str(i), str(i)] for i in range(1, 10)]
            exact_full = search_compatible_harnesses_payload(repo2, {"pairs": all_nine, "exact": True})
            self.assertEqual([m["dwg_no"] for m in exact_full["matches"]], ["TPL-PROD-0002"])

    def test_search_client_cli_pairs_and_html_links(self) -> None:
        from search_client import build_overview_html, normalize_base_url, parse_cli_pairs

        pairs = parse_cli_pairs(["1:1", "2-4", "3,5"])
        self.assertEqual(pairs, [["1", "1"], ["2", "4"], ["3", "5"]])
        html_out = build_overview_html(
            "http://127.0.0.1:8080",
            pairs,
            False,
            {
                "matches": [
                    {
                        "id": 1,
                        "dwg_no": "DWG-2001",
                        "title": "Forward Jumper",
                        "rev": "A",
                        "html_url": "/reports/continuity_1_DWG-2001_A.html",
                        "mfg_url": "/reports/mfg_overview_1_DWG-2001_A.html",
                        "artifacts_url": "/reports/artifacts_1_DWG-2001_A.zip",
                    }
                ]
            },
        )
        self.assertIn("continuity_1_DWG-2001_A.html", html_out)
        self.assertIn("mfg_overview_1_DWG-2001_A.html", html_out)
        self.assertIn("DWG-2001-RA", html_out)

        self.assertEqual(normalize_base_url("127.0.0.1:8081"), "http://127.0.0.1:8081")
        self.assertEqual(
            normalize_base_url("http://127.0.0.1:8081/api/harnesses/search/"),
            "http://127.0.0.1:8081",
        )
        self.assertEqual(normalize_base_url("https://harnesses.local/app/"), "https://harnesses.local/app")
        with self.assertRaises(ValueError):
            normalize_base_url("")



    def test_search_distinguishes_inter_connector_pairs_from_loops_and_computes_transitive_reachability(self) -> None:
        hid_c = self.repo.upsert_harness(Harness(dwg_no="DWG-2003", title="Wire + Loop Transitive", rev="A"))
        self.repo.upsert_endpoint(HarnessEndpoint(hid_c, "X1", self.cid, EndpointRole.SOURCE, 1))
        self.repo.upsert_endpoint(HarnessEndpoint(hid_c, "X2", self.cid, EndpointRole.ENDPOINT, 2))
        self.repo.upsert_cable(HarnessCable(hid_c, "W1", self.wid, 0.5, sort_order=1))
        self.repo.replace_connections(
            hid_c,
            [
                HarnessConnection(hid_c, 1, "X1", "2", "1", "SIG", "W1", "X2", "2"),
                HarnessConnection(hid_c, 2, "X2", "2", "", "SENSE_TIE", "", "X2", "4"),
            ],
        )

        hid_d = self.repo.upsert_harness(Harness(dwg_no="DWG-2004", title="Pure Loopback Plug", rev="A"))
        self.repo.upsert_endpoint(HarnessEndpoint(hid_d, "X1", self.cid, EndpointRole.SOURCE, 1))
        self.repo.replace_connections(
            hid_d,
            [HarnessConnection(hid_d, 1, "X1", "2", "", "PLUG_LOOP", "", "X1", "4")],
        )

        resp_pair = search_compatible_harnesses_payload(self.repo, {"pairs": [["2", "4"]], "exact": False})
        self.assertEqual({m["dwg_no"] for m in resp_pair["matches"]}, {"DWG-2001", "DWG-2002", "DWG-2003"})

        resp_loop = search_compatible_harnesses_payload(self.repo, {"loops": [["2", "4"]], "exact": False})
        self.assertEqual({m["dwg_no"] for m in resp_loop["matches"]}, {"DWG-2003", "DWG-2004"})

        resp_exact_plug = search_compatible_harnesses_payload(self.repo, {"loops": [["2", "4"]], "exact": True})
        self.assertEqual([m["dwg_no"] for m in resp_exact_plug["matches"]], ["DWG-2004"])

        resp_exact_no_loop = search_compatible_harnesses_payload(self.repo, {"pairs": [["2", "2"]], "exact": True})
        self.assertEqual(resp_exact_no_loop["matches"], [])

        svg = build_pin_pair_graph_svg([("1", "1")], loops=[("2", "4")])
        self.assertIn("#d97706", svg)


    def test_continuity_only_search_ignores_resistive_wires_and_loops(self) -> None:
        hid_r = self.repo.upsert_harness(Harness(dwg_no="DWG-2005", title="Resistive Harness", rev="A"))
        self.repo.upsert_endpoint(HarnessEndpoint(hid_r, "X1", self.cid, EndpointRole.SOURCE, 1))
        self.repo.upsert_endpoint(HarnessEndpoint(hid_r, "X2", self.cid, EndpointRole.ENDPOINT, 2))
        self.repo.upsert_cable(HarnessCable(hid_r, "W1", self.wid, 0.5, sort_order=1))
        self.repo.replace_connections(
            hid_r,
            [
                # Plain wire on 1<->1
                HarnessConnection(hid_r, 1, "X1", "1", "1", "GND", "W1", "X2", "1"),
                # Series 10k resistor on 2<->4 (must NOT match plain continuity 2:4!)
                HarnessConnection(
                    hid_r, 2, "X1", "2", "2", "SENSE", "W1", "X2", "4",
                    resistor_ohm=10_000.0, resistor_tol_pct=1.0, resistor_power_w=0.25, resistor_pn="RC0603FR-0710KL",
                ),
                # Terminating 120 Ohm loop resistor on X2:1<->3 (must NOT match plain continuity loop 1:3 or transitive 1:3!)
                HarnessConnection(
                    hid_r, 3, "X2", "1", "", "TERM", "", "X2", "3",
                    resistor_ohm=120.0, resistor_tol_pct=1.0, resistor_power_w=0.25, resistor_pn="RC0603FR-07120RL",
                ),
            ],
        )

        # Continuity search for 1:1 exact matches DWG-2005 because resistive links are ignored in continuity search
        resp_1_1_exact = search_compatible_harnesses_payload(self.repo, {"pairs": [["1", "1"]], "exact": True})
        self.assertEqual([m["dwg_no"] for m in resp_1_1_exact["matches"]], ["DWG-2005"])

        # Continuity search for 2:4 does NOT match DWG-2005
        resp_2_4 = search_compatible_harnesses_payload(self.repo, {"pairs": [["2", "4"]], "exact": False})
        self.assertNotIn("DWG-2005", {m["dwg_no"] for m in resp_2_4["matches"]})

        # Continuity loop search for 1:3 does NOT match DWG-2005
        resp_loop_1_3 = search_compatible_harnesses_payload(self.repo, {"loops": [["1", "3"]], "exact": False})
        self.assertNotIn("DWG-2005", {m["dwg_no"] for m in resp_loop_1_3["matches"]})


    def test_one_to_n_pin_search_quick_syntax_cli_and_svg(self) -> None:
        from search_client import parse_cli_pairs
        from studio.search import (
            expand_pin_tokens,
            format_quick_pin_spec,
            parse_pin_pairs_spec,
            parse_quick_pin_spec,
        )

        # Token expansion & Quick Syntax parsing/formatting
        self.assertEqual(expand_pin_tokens("2,4..6"), ["2", "4", "5", "6"])
        pairs, loops = parse_quick_pin_spec("1:2,4 3:3 L:7:8")
        self.assertEqual(pairs, [("1", "2"), ("1", "4"), ("3", "3")])
        self.assertEqual(loops, [("7", "8")])
        self.assertEqual(format_quick_pin_spec(pairs, loops), "1:2,4 3:3 L:7:8")

        straight_p, straight_l = parse_quick_pin_spec("1..4")
        self.assertEqual(straight_p, [("1", "1"), ("2", "2"), ("3", "3"), ("4", "4")])
        self.assertEqual(straight_l, [])

        # Dict with list value (1-to-N) in parse_pin_pairs_spec
        self.assertEqual(parse_pin_pairs_spec({"1": ["2", "4"]}), [("1", "2"), ("1", "4")])
        self.assertEqual(parse_cli_pairs(["1:2,4", "3:3"]), [["1", "2"], ["1", "4"], ["3", "3"]])

        # Build a 1-to-N fan-out harness (X1:1 -> X2:2 AND X1:1 -> X2:4)
        hid_fan = self.repo.upsert_harness(Harness(dwg_no="DWG-2010", title="1-to-N Fanout", rev="A"))
        self.repo.upsert_endpoint(HarnessEndpoint(hid_fan, "X1", self.cid, EndpointRole.SOURCE, 1))
        self.repo.upsert_endpoint(HarnessEndpoint(hid_fan, "X2", self.cid, EndpointRole.ENDPOINT, 2))
        self.repo.upsert_cable(HarnessCable(hid_fan, "W1", self.wid, 0.5, sort_order=1))
        self.repo.replace_connections(
            hid_fan,
            [
                HarnessConnection(hid_fan, 1, "X1", "1", "1", "BUS", "W1", "X2", "2"),
                HarnessConnection(hid_fan, 2, "X1", "1", "2", "BUS", "W1", "X2", "4"),
            ],
        )

        # Quick Syntax 1-to-N search matches the fan-out harness
        all_h = self.repo.list_harnesses()
        matched, err = filter_harnesses_by_pin_spec(self.repo, all_h, pins_raw="1:2,4", exact=False)
        self.assertIsNone(err)
        self.assertEqual([h.dwg_no for h in matched], ["DWG-2010"])

        # API payload with 1-to-N list in pins dict
        resp = search_compatible_harnesses_payload(self.repo, {"pairs": [["1", "2"], ["1", "4"]], "exact": False})
        self.assertEqual([m["dwg_no"] for m in resp["matches"]], ["DWG-2010"])

        # SVG renders both 1-to-N fan-out curves
        svg = build_pin_pair_graph_svg([("1", "2"), ("1", "4")], loops=[("2", "4")])
        self.assertIn("1↔2", svg)
        self.assertIn("1↔4", svg)
        self.assertIn("#d97706", svg)


    def test_artifact_zip_bundle_contents_photo_and_search_links(self) -> None:
        import io
        import zipfile
        from search_client import build_overview_html
        from studio.report_service import render_artifact_zip_by_filename

        # Attach a minimal PNG photo to hid_a so the ZIP includes the photo file
        sample_png = (
            b"\x89PNG\r\n\x1a\n"
            b"\x00\x00\x00\rIHDR\x00\x00\x00\x01\x00\x00\x00\x01\x08\x02\x00\x00\x00\x90wS\xde"
            b"\x00\x00\x00\x0cIDATx\x9cc\xf8\xcf\xc0\x00\x00\x03\x01\x01\x00\x18\xdd\x8d\xb0"
            b"\x00\x00\x00\x00IEND\xaeB`\x82"
        )
        self.repo.replace_harness_images(self.hid_a, [HarnessImage(self.hid_a, sample_png, "image/png", "bench.png")])

        resp = search_compatible_harnesses_payload(self.repo, {"pairs": [["1", "1"]]})
        match_a = next(m for m in resp["matches"] if m["id"] == self.hid_a)
        self.assertTrue(match_a["artifacts_url"].startswith("/reports/artifacts_"))
        self.assertTrue(match_a["artifacts_url"].endswith(".zip"))

        zip_fname = Path(match_a["artifacts_url"]).name
        zip_bytes = render_artifact_zip_by_filename(self.db_path, zip_fname)
        self.assertIsNotNone(zip_bytes)
        assert zip_bytes is not None

        with zipfile.ZipFile(io.BytesIO(zip_bytes), "r") as zf:
            names = sorted(zf.namelist())
            self.assertEqual(
                names,
                [
                    "DWG-2001_A_atr.html",
                    "DWG-2001_A_bom.csv",
                    "DWG-2001_A_diagram.svg",
                    "DWG-2001_A_manufacturing_overview.html",
                    "DWG-2001_A_photo.png",
                ],
            )
            self.assertIn("<svg", zf.read("DWG-2001_A_diagram.svg").decode("utf-8"))
            self.assertIn("Manufacturing Overview", zf.read("DWG-2001_A_manufacturing_overview.html").decode("utf-8"))
            self.assertIn("Continuity", zf.read("DWG-2001_A_atr.html").decode("utf-8"))
            self.assertIn("CONN-4P", zf.read("DWG-2001_A_bom.csv").decode("utf-8"))
            self.assertEqual(zf.read("DWG-2001_A_photo.png"), sample_png)

        # Invalid/unknown artifact filenames return None
        self.assertIsNone(render_artifact_zip_by_filename(self.db_path, "../evil.zip"))
        self.assertIsNone(render_artifact_zip_by_filename(self.db_path, "artifacts_99999_NOPE_A.zip"))
        self.assertIsNone(render_artifact_zip_by_filename(self.db_path, "random.zip"))

        # search_client.py HTML includes the artifact .zip download link
        html_out = build_overview_html("http://127.0.0.1:8080", [["1", "1"]], False, resp)
        self.assertIn(zip_fname, html_out)
        self.assertIn("Download .zip", html_out)


    def test_single_connector_perspective_matching_on_split_bundle_and_loops(self) -> None:
        """Queries are evaluated from a single connector's perspective (directed pairs + same-connector loops)."""
        with tempfile.TemporaryDirectory() as tmp2:
            db_file = Path(tmp2) / "perspective.db"
            bootstrap_all(db_file)
            repo2 = HarnessRepository(db_file)
            all_h = repo2.list_harnesses()

            # TPL-0003: X1:1->X4:7, X1:2->X4:2, X1:6->X2:1, X1:7->X3:1
            # 1:6 matches via X2 (and exact=True ALSO matches because X2 itself only has 1:6)
            resp_1_6 = search_compatible_harnesses_payload(repo2, {"pairs": [["1", "6"]], "exact": False})
            m_1_6 = [m for m in resp_1_6["matches"] if m["dwg_no"] == "TPL-PROD-0003"]
            self.assertEqual(len(m_1_6), 1)
            self.assertEqual(m_1_6[0]["matched_connectors"], ["X2"])

            resp_1_6_exact = search_compatible_harnesses_payload(repo2, {"pairs": [["1", "6"]], "exact": True})
            m_1_6_ex = [m for m in resp_1_6_exact["matches"] if m["dwg_no"] == "TPL-PROD-0003"]
            self.assertEqual(len(m_1_6_ex), 1)
            self.assertEqual(m_1_6_ex[0]["matched_connectors"], ["X2"])

            # 6:1 matches via X1 (subset), NOT exact (X1 also has 1:7, 2:2, 7:1)
            resp_6_1 = search_compatible_harnesses_payload(repo2, {"pairs": [["6", "1"]], "exact": False})
            m_6_1 = [m for m in resp_6_1["matches"] if m["dwg_no"] == "TPL-PROD-0003"]
            self.assertEqual(len(m_6_1), 1)
            self.assertEqual(m_6_1[0]["matched_connectors"], ["X1"])

            resp_6_1_exact = search_compatible_harnesses_payload(repo2, {"pairs": [["6", "1"]], "exact": True})
            self.assertNotIn("TPL-PROD-0003", {m["dwg_no"] for m in resp_6_1_exact["matches"]})

            # 1:6 AND 6:1 together MUST NOT match TPL-0003 (no single connector sees both!)
            resp_both = search_compatible_harnesses_payload(repo2, {"pairs": [["1", "6"], ["6", "1"]], "exact": False})
            self.assertNotIn("TPL-PROD-0003", {m["dwg_no"] for m in resp_both["matches"]})

            filtered_both, err_b = filter_harnesses_by_pin_spec(repo2, all_h, pins_raw="1:6 6:1", exact=False)
            self.assertIsNone(err_b)
            self.assertNotIn("TPL-PROD-0003", {h.dwg_no for h in filtered_both})

            # Full X1 perspective matches exact; flipping pin 6 breaks perspective consistency
            resp_x1_full = search_compatible_harnesses_payload(
                repo2,
                {"pairs": [["1", "7"], ["2", "2"], ["6", "1"], ["7", "1"]], "exact": True},
            )
            self.assertEqual([m["dwg_no"] for m in resp_x1_full["matches"]], ["TPL-PROD-0003"])
            self.assertEqual(resp_x1_full["matches"][0]["matched_connectors"], ["X1"])

            resp_x1_flipped = search_compatible_harnesses_payload(
                repo2,
                {"pairs": [["1", "7"], ["2", "2"], ["1", "6"], ["7", "1"]], "exact": False},
            )
            self.assertNotIn("TPL-PROD-0003", {m["dwg_no"] for m in resp_x1_flipped["matches"]})

            # X4 perspective: 7:1 and 2:2 exact match
            resp_x4 = search_compatible_harnesses_payload(
                repo2, {"pairs": [["7", "1"], ["2", "2"]], "exact": True}
            )
            self.assertEqual([m["dwg_no"] for m in resp_x4["matches"]], ["TPL-PROD-0003"])
            self.assertEqual(resp_x4["matches"][0]["matched_connectors"], ["X4"])

        # Same-connector loop constraint:
        # Build harness with X1:2->X2:4 and loop on X2:1<->3 (NOT on X1)
        hid_lp = self.repo.upsert_harness(Harness(dwg_no="DWG-2020", title="Asymmetric Loop", rev="A"))
        self.repo.upsert_endpoint(HarnessEndpoint(hid_lp, "X1", self.cid, EndpointRole.SOURCE, 1))
        self.repo.upsert_endpoint(HarnessEndpoint(hid_lp, "X2", self.cid, EndpointRole.ENDPOINT, 2))
        self.repo.upsert_cable(HarnessCable(hid_lp, "W1", self.wid, 0.5, sort_order=1))
        self.repo.replace_connections(
            hid_lp,
            [
                HarnessConnection(hid_lp, 1, "X1", "2", "1", "SIG", "W1", "X2", "4"),
                HarnessConnection(hid_lp, 2, "X2", "1", "", "LP", "", "X2", "3"),
            ],
        )

        # From X2's perspective: pair is 4:2 and loop is 1:3 -> matches!
        resp_x2_ok = search_compatible_harnesses_payload(
            self.repo, {"pairs": [["4", "2"]], "loops": [["1", "3"]], "exact": True}
        )
        self.assertEqual([m["dwg_no"] for m in resp_x2_ok["matches"]], ["DWG-2020"])
        self.assertEqual(resp_x2_ok["matches"][0]["matched_connectors"], ["X2"])

        # From X1's perspective: pair is 2:4, but loop 1:3 is on X2, NOT X1 -> MUST NOT match!
        resp_x1_mismatch = search_compatible_harnesses_payload(
            self.repo, {"pairs": [["2", "4"]], "loops": [["1", "3"]], "exact": False}
        )
        self.assertNotIn("DWG-2020", {m["dwg_no"] for m in resp_x1_mismatch["matches"]})

        # And DWG-2001 (X1:1->X2:1, X1:2->X2:4) must NOT match 2:4 AND 4:2 simultaneously
        resp_sym = search_compatible_harnesses_payload(self.repo, {"pairs": [["2", "4"], ["4", "2"]], "exact": False})
        self.assertEqual(resp_sym["matches"], [])


    def test_wal_mode_healthcheck_and_lru_report_cache_bound(self) -> None:
        from studio.catalog import catalog_connection, load_catalog_maps
        from studio.report_service import (
            MAX_REPORT_CACHE_ENTRIES,
            _REPORT_HTML_CACHE,
            check_database_health,
            clear_report_cache,
            render_harness_reports_html,
        )

        # WAL mode & foreign keys enabled on both catalog_connection and HarnessRepository.transaction
        with catalog_connection(self.db_path) as conn:
            jm = conn.execute("PRAGMA journal_mode;").fetchone()[0]
            fk = conn.execute("PRAGMA foreign_keys;").fetchone()[0]
            self.assertEqual(str(jm).lower(), "wal")
            self.assertEqual(int(fk), 1)

        with self.repo.transaction() as conn:
            jm_r = conn.execute("PRAGMA journal_mode;").fetchone()[0]
            fk_r = conn.execute("PRAGMA foreign_keys;").fetchone()[0]
            self.assertEqual(str(jm_r).lower(), "wal")
            self.assertEqual(int(fk_r), 1)

        # Health check succeeds on valid SQLite DB and reports WAL mode
        ok, detail = check_database_health(self.db_path)
        self.assertTrue(ok)
        self.assertEqual(detail, "wal")

        # Health check returns False on invalid/non-writable path
        bad_ok, _err = check_database_health(Path(self.tmp.name) / "missing_dir" / "nope.db")
        self.assertFalse(bad_ok)

        # LRU report cache never exceeds MAX_REPORT_CACHE_ENTRIES
        clear_report_cache()
        conns_map, wires_map = load_catalog_maps(self.db_path)
        b = self.repo.load_bundle(self.hid_a)
        assert b is not None
        for idx in range(MAX_REPORT_CACHE_ENTRIES + 8):
            b.harness.notes = f"note-{idx}"
            render_harness_reports_html(b, conns_map, wires_map)
        self.assertEqual(len(_REPORT_HTML_CACHE), MAX_REPORT_CACHE_ENTRIES)
        clear_report_cache()

    def test_search_client_primary_picture_and_released_only_default(self) -> None:
        from unittest import mock
        from fastapi import FastAPI
        from fastapi.testclient import TestClient
        import requests
        import search_client
        from studio.harness import HarnessStatus

        # Token parser separates inline L:a:b loops while parse_cli_pairs rejects loop tokens
        tok_pairs, tok_loops = search_client.parse_cli_tokens(["1:1", "L:3:4"])
        self.assertEqual(tok_pairs, [["1", "1"]])
        self.assertEqual(tok_loops, [["3", "4"]])
        with self.assertRaises(ValueError):
            search_client.parse_cli_pairs(["1:1", "L:3:4"])

        # Empty report URLs render dash rather than base_url + "/"
        html_empty = search_client.build_overview_html(
            "http://127.0.0.1:8080",
            [["1", "1"]],
            False,
            {"released_only": True, "matches": [{"dwg_no": "D1", "rev": "A", "title": "T"}]},
        )
        self.assertNotIn("http://127.0.0.1:8080/", html_empty)
        self.assertIn("scope=Released only", html_empty)

        sample_png = (
            b"\x89PNG\r\n\x1a\n"
            b"\x00\x00\x00\rIHDR\x00\x00\x00\x01\x00\x00\x00\x01\x08\x02\x00\x00\x00\x90wS\xde"
            b"\x00\x00\x00\x0cIDATx\x9cc\xf8\xcf\xc0\x00\x00\x03\x01\x01\x00\x18\xdd\x8d\xb0"
            b"\x00\x00\x00\x00IEND\xaeB`\x82"
        )
        # Mark hid_a as released non-template with a photo + loop 3:4; keep hid_b as draft; add released template
        self.repo.update_harness_status(self.hid_a, HarnessStatus.RELEASED)
        self.repo.replace_harness_images(self.hid_a, [HarnessImage(self.hid_a, sample_png, "image/png", "first.png")])
        b_a = self.repo.load_bundle(self.hid_a)
        assert b_a is not None
        self.repo.replace_connections(
            self.hid_a,
            [
                *b_a.connections,
                HarnessConnection(self.hid_a, len(b_a.connections) + 1, "X1", "3", "", "LOOP34", "", "X1", "4"),
            ],
        )

        hid_tpl = self.repo.upsert_harness(
            Harness(dwg_no="TPL-PROD-0099", title="Released Template", rev="A", cat_l1="Template", status=HarnessStatus.RELEASED)
        )
        self.repo.upsert_endpoint(HarnessEndpoint(hid_tpl, "X1", self.cid, EndpointRole.SOURCE, 1))
        self.repo.upsert_endpoint(HarnessEndpoint(hid_tpl, "X2", self.cid, EndpointRole.ENDPOINT, 2))
        self.repo.upsert_cable(HarnessCable(hid_tpl, "W1", self.wid, 0.5, sort_order=1))
        self.repo.replace_connections(
            hid_tpl,
            [HarnessConnection(hid_tpl, 1, "X1", "1", "1", "SIG1", "W1", "X2", "1")],
        )

        # Route search_client HTTP calls directly into real FastAPI apps (admin + viewer) — no hardcoded fake responses
        admin_app = FastAPI()
        register_api_and_report_routes(admin_app, lambda: self.db_path, role_provider=lambda: "admin")
        admin_client = TestClient(admin_app)

        viewer_app = FastAPI()
        register_api_and_report_routes(viewer_app, lambda: self.db_path, role_provider=lambda: "viewer")
        viewer_client = TestClient(viewer_app)

        sent_payloads: list[dict] = []

        def _make_bridge(client: TestClient):
            def _post(_url, *, json=None, timeout=None):
                sent_payloads.append(dict(json or {}))
                return client.post("/api/harnesses/search", json=json or {})
            return _post

        out_default = Path(self.tmp.name) / "default_out.html"
        out_all = Path(self.tmp.name) / "all_out.html"
        out_loop = Path(self.tmp.name) / "loop_out.html"
        out_viewer_all = Path(self.tmp.name) / "viewer_all_out.html"

        with mock.patch.object(search_client.requests, "post", side_effect=_make_bridge(admin_client)):
            self.assertEqual(search_client.main(["1:1", "-u", "127.0.0.1:8080", "-o", str(out_default)]), 0)
            self.assertEqual(search_client.main(["1:1", "--all", "-u", "127.0.0.1:8080", "-o", str(out_all)]), 0)
            self.assertEqual(search_client.main(["1:1", "L:3:4", "-u", "127.0.0.1:8080", "-o", str(out_loop)]), 0)

        self.assertTrue(sent_payloads[0]["released_only"])
        self.assertFalse(sent_payloads[1]["released_only"])
        self.assertEqual(sent_payloads[2]["loops"], [["3", "4"]])

        default_html = out_default.read_text(encoding="utf-8")
        self.assertIn("scope=Released only", default_html)
        self.assertIn("<th>Picture</th>", default_html)
        self.assertIn(f"<img src='http://127.0.0.1:8080/reports/photo_{self.hid_a}.img", default_html)
        self.assertIn("DWG-2001-RA", default_html)
        self.assertNotIn("DWG-2002-RA", default_html)
        self.assertNotIn("TPL-PROD-0099", default_html)

        all_html = out_all.read_text(encoding="utf-8")
        self.assertIn("scope=All (incl. drafts/templates)", all_html)
        self.assertIn("DWG-2001-RA", all_html)
        self.assertIn("DWG-2002-RA", all_html)
        self.assertIn("TPL-PROD-0099", all_html)
        self.assertIn("—</td>", all_html)

        loop_html = out_loop.read_text(encoding="utf-8")
        self.assertIn("DWG-2001-RA", loop_html)
        self.assertIn("loops=[[&#x27;3&#x27;, &#x27;4&#x27;]]", loop_html)

        # Against a real viewer server, even --all enforces released_only=True AND reports Released only in HTML
        with mock.patch.object(search_client.requests, "post", side_effect=_make_bridge(viewer_client)):
            self.assertEqual(search_client.main(["1:1", "--all", "-u", "127.0.0.1:8081", "-o", str(out_viewer_all)]), 0)
        viewer_html = out_viewer_all.read_text(encoding="utf-8")
        self.assertIn("scope=Released only", viewer_html)
        self.assertIn("DWG-2001-RA", viewer_html)
        self.assertNotIn("DWG-2002-RA", viewer_html)
        self.assertNotIn("TPL-PROD-0099", viewer_html)

        # Network errors exit cleanly with return code 1 instead of raising uncaught tracebacks
        with mock.patch.object(search_client.requests, "post", side_effect=requests.ConnectionError("refused")):
            self.assertEqual(search_client.main(["1:1", "-o", str(out_default)]), 1)


if __name__ == "__main__":
    unittest.main()
