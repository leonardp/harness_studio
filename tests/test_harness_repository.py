import sqlite3
import tempfile
from pathlib import Path
import unittest

from studio.catalog import ensure_catalog_tables, load_catalog_maps, upsert_connector, upsert_wire
from studio.harness import (
    EndpointRole,
    Harness,
    HarnessBundle,
    HarnessCable,
    HarnessConnection,
    HarnessEndpoint,
    HarnessRepository,
    ValidationCode,
    format_resistance_ohm,
    format_resistor_summary,
    harness_slug,
    parse_resistance_ohm,
    validate_harness_bundle,
)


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
            cat_l2="Prod",
            length_m=0.50,
            tol_m=0.02,
            notes="Test harness",
        )
    )
    ep1_id = repo.upsert_endpoint(
        HarnessEndpoint(harness_id=hid, designator="X1", connector_id=c1_id, role=EndpointRole.SOURCE, sort_order=1),
        pin_nums=["1", "2", "3"],
    )
    repo.upsert_endpoint(
        HarnessEndpoint(harness_id=hid, designator="X2", connector_id=c2_id, role=EndpointRole.ENDPOINT, sort_order=2),
        pin_nums=["1", "2", "3"],
    )
    repo.upsert_cable(HarnessCable(harness_id=hid, cable_key="W1", wire_id=w_id, length_m=0.50, sort_order=1))
    repo.replace_connections_1to1(hid, pin_count=3, cable_key="W1", from_endpoint="X1", to_endpoint="X2")
    repo.set_pin_label(ep1_id, "1", "VCC_24V")
    repo.set_pin_label(ep1_id, "2", "GND")
    repo.set_pin_label(ep1_id, "3", "SIG_OUT")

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
            ep1 = next(e for e in bundle.endpoints if e.designator == "X1")
            self.assertEqual(bundle.pin_labels[ep1.id][0].signal_name, "VCC_24V")
            self.assertEqual(harness_slug("STD/PROD-1001", "A"), "STD_PROD-1001_A")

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
                is_active=True,
            )
            repo.replace_connections(hid, rows)
            reloaded = repo.load_bundle(hid)
            assert reloaded is not None
            issues = validate_harness_bundle(reloaded, conns_map, wires_map)
            codes = {i.code for i in issues}
            self.assertIn(ValidationCode.MISSING_ENDPOINT, codes)
            self.assertIn(ValidationCode.PIN_OUT_OF_RANGE, codes)

    def test_type_stage_drawing_numbers_and_revision_progression(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            db_file = Path(tmp) / "rev_codes.db"
            ensure_catalog_tables(db_file)
            repo = HarnessRepository(db_file)
            self.assertEqual(repo.next_drawing_number(cat_l1="Standard", cat_l2="Production"), "STD/PROD-1000")
            self.assertEqual(repo.next_drawing_number(cat_l1="Custom", cat_l2="Development"), "CC/DEV-1000")
            self.assertEqual(repo.next_template_drawing_number(cat_l2="Testing"), "TPL/LL-0001")

            repo.upsert_harness(Harness(dwg_no="STD/PROD-1000", title="Main", rev="A", cat_l1="Standard", cat_l2="Production"))
            self.assertEqual(repo.next_revision_for_base("STD/PROD-1000", "A"), "B")
            repo.upsert_harness(Harness(dwg_no="STD/PROD-1000-RB", title="Main Rev B", rev="B", cat_l1="Standard", cat_l2="Production"))
            self.assertEqual(repo.next_revision_for_base("STD/PROD-1000", "A"), "C")
            self.assertEqual(repo.next_drawing_number(cat_l1="Standard", cat_l2="Production"), "STD/PROD-1001")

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

            hid = repo.upsert_harness(Harness(dwg_no="STD/PROD-1010", title="RS232 Loopback", rev="A"))
            repo.upsert_endpoint(HarnessEndpoint(hid, "X1", cid, EndpointRole.SOURCE, 1), [str(i) for i in range(1, 10)])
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
        self.assertAlmostEqual(parse_resistance_ohm("4.7k"), 4700.0)
        self.assertAlmostEqual(parse_resistance_ohm("4k7"), 4700.0)
        self.assertAlmostEqual(parse_resistance_ohm("220R"), 220.0)
        self.assertAlmostEqual(parse_resistance_ohm("1M"), 1_000_000.0)
        self.assertEqual(format_resistance_ohm(4700.0), "4.7 kΩ")
        self.assertEqual(
            format_resistor_summary(120.0, 1.0, 0.25, "RC0603FR-07120RL"),
            "120 Ω · ±1% · 0.25W · RC0603FR-07120RL",
        )
        with self.assertRaises(ValueError):
            parse_resistance_ohm("bad_ohm")

        with tempfile.TemporaryDirectory() as tmp:
            db_file = Path(tmp) / "rev_resistors.db"
            ensure_catalog_tables(db_file)
            repo = HarnessRepository(db_file)
            with sqlite3.connect(str(db_file)) as conn:
                cid = upsert_connector(conn, "C-4P", "4-Pin", "Molex", "female", ["1", "2", "3", "4"])
                wid = upsert_wire(conn, "W-2C", "2-Core", "0.25 mm2", "Multi-core", ["RD", "BK"])
                conn.commit()
            conns_map, wires_map = load_catalog_maps(db_file)

            hid = repo.upsert_harness(Harness(dwg_no="STD/PROD-1020", title="CAN Terminated", rev="A"))
            repo.upsert_endpoint(HarnessEndpoint(hid, "X1", cid, EndpointRole.SOURCE, 1), ["1", "2", "3", "4"])
            repo.upsert_endpoint(HarnessEndpoint(hid, "X2", cid, EndpointRole.ENDPOINT, 2), ["1", "2", "3", "4"])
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
                ],
            )
            bad_issues = validate_harness_bundle(bad_bundle, conns_map, wires_map)
            self.assertTrue(any(i.code == ValidationCode.INVALID_RESISTOR and "power rating" in i.message for i in bad_issues))
            self.assertTrue(any(i.code == ValidationCode.INVALID_RESISTOR and "Part Number" in i.message for i in bad_issues))


if __name__ == "__main__":
    unittest.main()
