import os
import sqlite3
import tempfile
from pathlib import Path
import unittest
from unittest import mock

from studio.catalog import (
    clear_catalog_schema_cache,
    ensure_catalog_tables,
    load_catalog_maps,
    save_connector,
    save_wire,
    upsert_connector,
    upsert_wire,
)
from studio.harness import (
    HARNESS_EXTERNAL_LINK_BASE_URL_ENV,
    ConnectorSpec,
    EndpointRole,
    Harness,
    HarnessBundle,
    HarnessCable,
    HarnessConnection,
    HarnessEndpoint,
    HarnessImage,
    HarnessRepository,
    ValidationCode,
    clear_harness_schema_cache,
    format_resistance_ohm,
    format_resistor_summary,
    harness_slug,
    normalize_int_ids,
    parse_resistance_ohm,
    pin_signal_lookup,
    resolve_external_link,
    validate_harness_bundle,
)
from studio.report_service import _ARTIFACT_ZIP_RE


def _setup_sample_db(db_file: Path) -> tuple[HarnessRepository, int, dict, dict]:
    ensure_catalog_tables(db_file)
    with sqlite3.connect(str(db_file)) as conn:
        c1_id = upsert_connector(conn, "CONN-3P-F", "3-Pin Female", "Molex KK 254", "female", ["1", "2", "3"])
        c2_id = upsert_connector(conn, "CONN-3P-M", "3-Pin Male", "Molex KK 254", "male", ["1", "2", "3"])
        w_id = upsert_wire(conn, "WIRE-3C-025", "3-Core 0.25mm2", "0.25 mm2", "Multi-core", ["BN", "BU", "BK"])
        conn.commit()

    repo = HarnessRepository(db_file)
    hid = repo.upsert_harness(
        Harness(
            dwg_no="DWG-100",
            title="Sensor Lead",
            rev="A",
            cat_l1="Standard",
            cat_l2="Production",
            length_m=0.50,
            tol_m=0.02,
            notes="Test harness",
        )
    )
    repo.upsert_endpoint(
        HarnessEndpoint(harness_id=hid, designator="X1", connector_id=c1_id, role=EndpointRole.SOURCE, sort_order=1),
    )
    repo.upsert_endpoint(
        HarnessEndpoint(harness_id=hid, designator="X2", connector_id=c2_id, role=EndpointRole.ENDPOINT, sort_order=2),
    )
    repo.upsert_cable(HarnessCable(harness_id=hid, cable_key="W1", wire_id=w_id, length_m=0.50, sort_order=1))
    repo.replace_connections(
        hid,
        [
            HarnessConnection(hid, 1, "X1", "1", "1", "VCC_24V", "W1", "X2", "1"),
            HarnessConnection(hid, 2, "X1", "2", "2", "GND", "W1", "X2", "2"),
            HarnessConnection(hid, 3, "X1", "3", "3", "SIG_OUT", "W1", "X2", "3"),
        ],
    )

    conns_map, wires_map = load_catalog_maps(db_file)
    return repo, hid, conns_map, wires_map


class TestHarnessRepository(unittest.TestCase):
    def test_create_validate_and_load_harness(self):
        with tempfile.TemporaryDirectory() as tmp:
            repo, hid, conns_map, wires_map = _setup_sample_db(Path(tmp) / "catalog.db")
            bundle = repo.load_bundle(hid)
            self.assertIsNotNone(bundle)
            assert bundle is not None

            issues = validate_harness_bundle(bundle, conns_map, wires_map)
            self.assertEqual(issues, [])
            self.assertEqual(pin_signal_lookup(bundle)[("X1", "1")], "VCC_24V")
            self.assertEqual(harness_slug("STD-PROD-1001", "A"), "STD-PROD-1001_A")
            unsafe_slug = harness_slug('../DWG/123 "bad";', "A")
            for forbidden in ("/", "..", '"', ";"):
                self.assertNotIn(forbidden, unsafe_slug)
            self.assertIsNone(_ARTIFACT_ZIP_RE.match('artifacts_1_foo"bar.zip'))
            self.assertIsNotNone(_ARTIFACT_ZIP_RE.match(f"artifacts_1_{unsafe_slug}.zip"))

    def test_duplicate_pin_assignments_are_allowed(self):
        with tempfile.TemporaryDirectory() as tmp:
            repo, hid, conns_map, wires_map = _setup_sample_db(Path(tmp) / "catalog_dup.db")
            bundle = repo.load_bundle(hid)
            assert bundle is not None
            rows = list(bundle.connections)
            rows.append(
                HarnessConnection(
                    harness_id=hid,
                    seq=len(rows) + 1,
                    signal_name="VCC_BRANCH",
                    from_endpoint="X1",
                    from_pin="1",
                    cable_key="W1",
                    cable_core="1",
                    to_endpoint="X2",
                    to_pin="2",
                )
            )
            repo.replace_connections(hid, rows)
            reloaded = repo.load_bundle(hid)
            assert reloaded is not None
            self.assertEqual(len(reloaded.connections), 4)
            issues = validate_harness_bundle(reloaded, conns_map, wires_map)
            self.assertFalse(any(i.code == ValidationCode.DUPLICATE_PIN for i in issues))

    def test_validator_flags_missing_endpoint_and_out_of_range_pin(self):
        with tempfile.TemporaryDirectory() as tmp:
            repo, hid, conns_map, wires_map = _setup_sample_db(Path(tmp) / "catalog_err.db")
            bundle = repo.load_bundle(hid)
            assert bundle is not None
            rows = list(bundle.connections)
            rows[0] = HarnessConnection(
                harness_id=hid,
                seq=1,
                signal_name="BAD_SIG",
                from_endpoint="X99",
                from_pin="1",
                cable_key="W1",
                cable_core="1",
                to_endpoint="X2",
                to_pin="99",
            )
            # Dangling target pin without target endpoint must also be flagged
            rows.append(
                HarnessConnection(
                    harness_id=hid,
                    seq=len(rows) + 1,
                    signal_name="DANGLE",
                    from_endpoint="X1",
                    from_pin="1",
                    cable_key="W1",
                    cable_core="1",
                    to_endpoint="",
                    to_pin="3",
                )
            )
            repo.replace_connections(hid, rows)
            reloaded = repo.load_bundle(hid)
            assert reloaded is not None
            issues = validate_harness_bundle(reloaded, conns_map, wires_map)
            codes = {i.code for i in issues}
            self.assertIn(ValidationCode.MISSING_ENDPOINT, codes)
            self.assertIn(ValidationCode.PIN_OUT_OF_RANGE, codes)
            self.assertTrue(
                any("target pin '3' specified without a target endpoint" in i.message for i in issues)
            )

        # Unknown connector_id emits MISSING_ENDPOINT without spurious PIN_OUT_OF_RANGE; empty from_pin emits PIN_OUT_OF_RANGE
        c1 = ConnectorSpec(id=1, name="2P", conn_type="Header", subtype="female", pin_count=2, pins=["1", "2"])
        edge_bundle = HarnessBundle(
            harness=Harness(dwg_no="STD-PROD-1001", title="Val Edge", rev="A"),
            endpoints=[
                HarnessEndpoint(harness_id=1, designator="X1", connector_id=999, role=EndpointRole.SOURCE),
                HarnessEndpoint(harness_id=1, designator="X2", connector_id=1, role=EndpointRole.ENDPOINT),
            ],
            connections=[
                HarnessConnection(harness_id=1, seq=1, from_endpoint="X1", from_pin="1", to_endpoint="X2", to_pin="1"),
                HarnessConnection(harness_id=1, seq=2, from_endpoint="X2", from_pin="", to_endpoint="X2", to_pin="2"),
            ],
        )
        edge_issues = validate_harness_bundle(edge_bundle, {1: c1})
        codes_by_seq = [(i.seq, i.code) for i in edge_issues]
        self.assertIn((None, ValidationCode.MISSING_ENDPOINT), codes_by_seq)
        self.assertNotIn((1, ValidationCode.PIN_OUT_OF_RANGE), codes_by_seq)
        self.assertIn((2, ValidationCode.PIN_OUT_OF_RANGE), codes_by_seq)

    def test_type_stage_drawing_numbers_and_revision_progression(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            db_file = Path(tmp) / "rev_codes.db"
            ensure_catalog_tables(db_file)
            repo = HarnessRepository(db_file)
            self.assertEqual(repo.next_drawing_number(cat_l1="Standard", cat_l2="Production"), "STD-PROD-1000")
            self.assertEqual(repo.next_drawing_number(cat_l1="Custom", cat_l2="Development"), "CC-DEV-1000")
            self.assertEqual(repo.next_template_drawing_number(cat_l2="Testing"), "TPL-LL-0001")

            repo.upsert_harness(Harness(dwg_no="STD-PROD-1000", title="Main", rev="A", cat_l1="Standard", cat_l2="Production"))
            self.assertEqual(repo.next_revision_for_base("STD-PROD-1000", "A"), "B")
            repo.upsert_harness(Harness(dwg_no="STD-PROD-1000-RB", title="Main Rev B", rev="B", cat_l1="Standard", cat_l2="Production"))
            self.assertEqual(repo.next_revision_for_base("STD-PROD-1000", "A"), "C")
            self.assertEqual(repo.next_drawing_number(cat_l1="Standard", cat_l2="Production"), "STD-PROD-1001")

            # A higher existing drawing number (1005) must never cause 1001..1004 to be skipped
            repo.upsert_harness(Harness(dwg_no="STD-PROD-1005", title="High Number", rev="A", cat_l1="Standard", cat_l2="Production"))
            self.assertEqual(repo.next_drawing_number(cat_l1="Standard", cat_l2="Production"), "STD-PROD-1001")
            self.assertEqual(repo.next_drawing_number(cat_l1="Custom", cat_l2="Development"), "CC-DEV-1001")

            # Global sequence shared across all non-template prefixes, and deleting fills the freed gap
            hid_1001 = repo.upsert_harness(Harness(dwg_no="CC-DEV-1001", title="Custom Dev", rev="A", cat_l1="Custom", cat_l2="Development"))
            self.assertEqual(repo.next_drawing_number(cat_l1="Standard", cat_l2="Production"), "STD-PROD-1002")
            repo.delete_harness(hid_1001)
            self.assertEqual(repo.next_drawing_number(cat_l1="Standard", cat_l2="Production"), "STD-PROD-1001")

            # Templates keep independent 0001..0999 lowest-unused allocation
            repo.upsert_harness(Harness(dwg_no="TPL-PROD-0001", title="Tpl 1", rev="A", cat_l1="Template", cat_l2="Production"))
            repo.upsert_harness(Harness(dwg_no="TPL-PROD-0003", title="Tpl 3", rev="A", cat_l1="Template", cat_l2="Production"))
            self.assertEqual(repo.next_template_drawing_number(cat_l2="Testing"), "TPL-LL-0002")
            self.assertEqual(repo.next_drawing_number(cat_l1="Standard", cat_l2="Production"), "STD-PROD-1001")

    def test_loop_connections_persistence_and_validation(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            db_file = Path(tmp) / "rev_loops.db"
            ensure_catalog_tables(db_file)
            repo = HarnessRepository(db_file)
            with sqlite3.connect(str(db_file)) as conn:
                cid = upsert_connector(conn, "C-DE9", "DE-9", "D-Sub", "female", [str(i) for i in range(1, 10)])
                wid = upsert_wire(conn, "W-1C", "Single Wire", "0.25 mm2", "Single", ["RD"])
                conn.commit()
            conns_map, wires_map = load_catalog_maps(db_file)

            hid = repo.upsert_harness(Harness(dwg_no="STD-PROD-1010", title="RS232 Loopback", rev="A"))
            repo.upsert_endpoint(HarnessEndpoint(hid, "X1", cid, EndpointRole.SOURCE, 1))
            repo.upsert_cable(HarnessCable(hid, "W1", wid, 0.05, sort_order=1))

            repo.replace_connections(
                hid,
                [
                    HarnessConnection(hid, 1, "X1", "4", "1", "DTR-DSR", "W1", "X1", "6"),
                    HarnessConnection(hid, 2, "X1", "7", "", "RTS-CTS", "", "X1", "8"),
                ],
            )
            bundle_a = repo.load_bundle(hid)
            assert bundle_a is not None
            self.assertEqual(len(bundle_a.connections), 2)
            self.assertTrue(all(c.is_loop for c in bundle_a.connections))
            self.assertEqual(validate_harness_bundle(bundle_a, conns_map, wires_map), [])

            bad_bundle = HarnessBundle(
                harness=bundle_a.harness,
                endpoints=bundle_a.endpoints,
                connections=[
                    HarnessConnection(hid, 1, "X1", "4", "", "SELF", "", "X1", "4"),
                    HarnessConnection(hid, 2, "X1", "1", "", "OOR", "", "X1", "99"),
                ],
            )
            bad_issues = validate_harness_bundle(bad_bundle, conns_map, wires_map)
            codes = {i.code for i in bad_issues}
            self.assertIn(ValidationCode.INVALID_LOOP, codes)
            self.assertIn(ValidationCode.PIN_OUT_OF_RANGE, codes)
            self.assertEqual({i.seq for i in bad_issues}, {1, 2})

    def test_resistor_parsing_validation_and_persistence(self) -> None:
        self.assertAlmostEqual(parse_resistance_ohm("120"), 120.0)
        self.assertAlmostEqual(parse_resistance_ohm(".5"), 0.5)
        self.assertAlmostEqual(parse_resistance_ohm("100m"), 0.1)
        self.assertAlmostEqual(parse_resistance_ohm("100 OHM"), 100.0)
        self.assertAlmostEqual(parse_resistance_ohm("10 kOhm"), 10_000.0)
        self.assertAlmostEqual(parse_resistance_ohm("4.7k"), 4700.0)
        self.assertAlmostEqual(parse_resistance_ohm("4k7"), 4700.0)
        self.assertAlmostEqual(parse_resistance_ohm("220R"), 220.0)
        self.assertAlmostEqual(parse_resistance_ohm("1M"), 1_000_000.0)
        self.assertEqual(format_resistance_ohm(4700.0), "4.7 kΩ")
        self.assertEqual(
            format_resistor_summary(120.0, 1.0, 0.25, "RC0603FR-07120RL"),
            "120 Ω · ±1% · 0.25W · RC0603FR-07120RL",
        )
        for bad_val in ("bad_ohm", True, float("nan"), float("inf")):
            with self.assertRaises(ValueError):
                parse_resistance_ohm(bad_val)  # type: ignore[arg-type]

        with tempfile.TemporaryDirectory() as tmp:
            db_file = Path(tmp) / "rev_resistors.db"
            ensure_catalog_tables(db_file)
            repo = HarnessRepository(db_file)
            with sqlite3.connect(str(db_file)) as conn:
                cid = upsert_connector(conn, "C-4P", "4-Pin", "Molex", "female", ["1", "2", "3", "4"])
                wid = upsert_wire(conn, "W-2C", "2-Core", "0.25 mm2", "Multi-core", ["RD", "BK"])
                conn.commit()
            conns_map, wires_map = load_catalog_maps(db_file)

            hid = repo.upsert_harness(Harness(dwg_no="STD-PROD-1020", title="CAN Terminated", rev="A"))
            repo.upsert_endpoint(HarnessEndpoint(hid, "X1", cid, EndpointRole.SOURCE, 1))
            repo.upsert_endpoint(HarnessEndpoint(hid, "X2", cid, EndpointRole.ENDPOINT, 2))
            repo.upsert_cable(HarnessCable(hid, "W1", wid, 0.5, sort_order=1))
            repo.replace_connections(
                hid,
                [
                    HarnessConnection(
                        hid, 1, "X1", "1", "1", "SENSE", "W1", "X2", "1",
                        resistor_ohm=10_000.0, resistor_tol_pct=1.0, resistor_power_w=0.25, resistor_pn="RC0603FR-0710KL",
                    ),
                    HarnessConnection(
                        hid, 2, "X2", "2", "", "CAN_TERM", "", "X2", "3",
                        resistor_ohm=120.0, resistor_tol_pct=1.0, resistor_power_w=0.25, resistor_pn="RC0603FR-07120RL",
                    ),
                ],
            )
            bundle_a = repo.load_bundle(hid)
            assert bundle_a is not None
            self.assertEqual(validate_harness_bundle(bundle_a, conns_map, wires_map), [])
            self.assertTrue(all(c.has_resistor for c in bundle_a.connections))
            self.assertEqual(bundle_a.connections[0].resistor_pn, "RC0603FR-0710KL")
            self.assertEqual(bundle_a.connections[1].resistor_ohm, 120.0)

            bad_bundle = HarnessBundle(
                harness=bundle_a.harness,
                endpoints=bundle_a.endpoints,
                cables=bundle_a.cables,
                connections=[
                    HarnessConnection(
                        hid, 1, "X1", "1", "1", "BAD1", "W1", "X2", "1",
                        resistor_ohm=120.0, resistor_tol_pct=1.0, resistor_power_w=None, resistor_pn="",
                    ),
                    HarnessConnection(
                        hid, 2, "X1", "2", "", "BAD_NAN", "", "X1", "3",
                        resistor_ohm=float("nan"), resistor_power_w=float("nan"), resistor_pn="R-NAN",
                    ),
                ],
            )
            bad_issues = validate_harness_bundle(bad_bundle, conns_map, wires_map)
            self.assertTrue(any(i.code == ValidationCode.INVALID_RESISTOR and "power rating" in i.message for i in bad_issues))
            self.assertTrue(any(i.code == ValidationCode.INVALID_RESISTOR and "Part Number" in i.message for i in bad_issues))
            self.assertTrue(any(i.code == ValidationCode.INVALID_RESISTOR and "positive finite resistance value" in i.message for i in bad_issues))

    def test_atomic_create_bundle_rollback_conflicts_and_mutator_timestamps(self) -> None:
        tiny_png = b"\x89PNG\r\n\x1a\n" + b"\x00" * 16
        with tempfile.TemporaryDirectory() as tmp:
            db = Path(tmp) / "atomic.db"
            ensure_catalog_tables(db)
            with sqlite3.connect(str(db)) as conn:
                cid = upsert_connector(conn, "C-1", "Conn", "D-Sub", "male", ["1", "2"])
                wid = upsert_wire(conn, "W-1", "Wire", "0.25 mm2", "Multi-core", ["RD", "BK"])
                conn.commit()
            repo = HarnessRepository(db)

            # Invalid connector_id=9999 must raise ValueError and roll back the entire harness insert
            with self.assertRaises(ValueError):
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

            # Duplicate endpoint designator wraps IntegrityError into ValueError and rolls back
            with self.assertRaises(ValueError):
                repo.create_bundle(
                    Harness(dwg_no="STD-PROD-1002", title="Dup EP", rev="A"),
                    endpoints=[
                        HarnessEndpoint(harness_id=0, designator="X1", connector_id=cid),
                        HarnessEndpoint(harness_id=0, designator="X1", connector_id=cid),
                    ],
                    cables=[],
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

            # Passing both copy_images_from_id and images raises ValueError
            with self.assertRaises(ValueError):
                repo.create_bundle(
                    Harness(dwg_no="STD-PROD-1001", title="Conflict", rev="A"),
                    endpoints=[],
                    cables=[],
                    connections=[],
                    copy_images_from_id=hid1,
                    images=[HarnessImage(harness_id=0, image_blob=tiny_png, image_mime="image/png", image_path="a.png")],
                )

            # append_harness_images preserves concurrent uploads in order
            repo.append_harness_images(hid1, [HarnessImage(harness_id=hid1, image_blob=b"\x89PNG\r\n\x1a\n1", image_mime="image/png", image_path="a.png")])
            repo.append_harness_images(hid1, [HarnessImage(harness_id=hid1, image_blob=b"\x89PNG\r\n\x1a\n2", image_mime="image/png", image_path="b.png")])
            imgs = repo.list_harness_images(hid1)
            self.assertEqual([i.image_path for i in imgs], ["a.png", "b.png"])

            # Standalone mutators bump harnesses.updated_at
            old_ts = "2000-01-01 00:00:00"
            for mutator in (
                lambda: repo.upsert_endpoint(HarnessEndpoint(harness_id=hid1, designator="X2", connector_id=cid)),
                lambda: repo.upsert_cable(HarnessCable(harness_id=hid1, cable_key="W2", wire_id=wid)),
                lambda: repo.replace_connections(hid1, [HarnessConnection(hid1, 1, "X1", "1", "1", "S1", "W1", "X2", "1")]),
            ):
                with sqlite3.connect(str(db)) as conn:
                    conn.execute("UPDATE harnesses SET updated_at = ? WHERE id = ?", (old_ts, hid1))
                    conn.commit()
                mutator()
                b = repo.load_bundle(hid1)
                assert b is not None
                self.assertNotEqual(b.harness.updated_at, old_ts)

    def test_schema_ddl_caching_normalize_int_ids_and_external_link_env(self) -> None:
        self.assertEqual(normalize_int_ids(["3", 1, "3", -2, 0, True, "bad", 2]), [3, 1, 2])
        self.assertEqual(normalize_int_ids("7"), [7])
        self.assertEqual(normalize_int_ids(None), [])
        self.assertEqual(normalize_int_ids([0, -1, 2], positive_only=False), [0, -1, 2])

        with mock.patch.dict(os.environ, {HARNESS_EXTERNAL_LINK_BASE_URL_ENV: "https://plm.acme.internal/docs/"}):
            self.assertEqual(
                resolve_external_link("STD-PROD-1000"),
                "https://plm.acme.internal/docs/STD-PROD-1000",
            )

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
            with mock.patch("studio.repository.sqlite_transaction", side_effect=AssertionError("Schema DDL should be cached")):
                HarnessRepository(db)

            # Replacing the file (new inode) must automatically re-run DDL
            db.unlink()
            ensure_catalog_tables(db)
            repo2 = HarnessRepository(db)
            self.assertEqual(repo2.list_harnesses(), [])


if __name__ == "__main__":
    unittest.main()
