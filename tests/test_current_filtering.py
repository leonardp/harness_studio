"""Tests for current-filtered signal/group selection and net-to-pin label propagation."""

from __future__ import annotations

from pathlib import Path
import sqlite3
import tempfile
import unittest

from nicegui_stubs import fire_change, open_studio, walk_elems
from studio.catalog import (
    add_signal_to_group,
    ensure_catalog_tables,
    load_catalog_maps,
    load_signal_groups,
    upsert_connector,
    upsert_signal_group,
    upsert_wire,
)
from studio.harness import (
    EndpointRole,
    Harness,
    HarnessCable,
    HarnessConnection,
    HarnessEndpoint,
    HarnessRepository,
    pin_signal_lookup,
)
from studio.views.builder_draft import compatible_signal_choices, max_path_current_a


class TestCurrentFilteringAndPinPropagation(unittest.TestCase):
    def setUp(self) -> None:
        self.tmp = tempfile.TemporaryDirectory()
        self.db_path = Path(self.tmp.name) / "net_pin_prop.db"
        ensure_catalog_tables(self.db_path)

    def tearDown(self) -> None:
        self.tmp.cleanup()

    def test_current_filtering_and_pin_label_propagation(self) -> None:
        with sqlite3.connect(str(self.db_path)) as conn:
            c_low = upsert_connector(conn, "CONN-1A", "1A Signal Header", "Molex", "female", ["1", "2"], rated_current_a=1.0)
            c_high = upsert_connector(conn, "CONN-25A", "25A Power Header", "Molex", "male", ["1", "2"], rated_current_a=25.0)
            w_low = upsert_wire(conn, "WIRE-1A", "1A Signal Cable", "24 AWG", "Multi-core", ["WH", "BU"], rated_current_a=1.0)
            w_high = upsert_wire(conn, "WIRE-20A", "20A Power Cable", "12 AWG", "Multi-core", ["RD", "BK"], rated_current_a=20.0)
            conn.commit()

        g_sig = upsert_signal_group(self.db_path, name="CAN Bus", max_current_a=1.0, description="Low-current differential bus")
        add_signal_to_group(self.db_path, g_sig, "CAN_H", typical_current_a=0.25)
        g_pwr = upsert_signal_group(self.db_path, name="Servo Power", max_current_a=20.0, description="High-current motor rail")
        add_signal_to_group(self.db_path, g_pwr, "M_PWR_24V", typical_current_a=15.0)

        conns_map, wires_map = load_catalog_maps(self.db_path)
        groups = load_signal_groups(self.db_path)

        repo = HarnessRepository(self.db_path)
        hid = repo.upsert_harness(Harness(dwg_no="DWG-500", rev="A", title="Current Filter Harness"))
        repo.upsert_endpoint(HarnessEndpoint(harness_id=hid, designator="X1", connector_id=c_low, role=EndpointRole.SOURCE, sort_order=1))
        repo.upsert_endpoint(HarnessEndpoint(harness_id=hid, designator="X2", connector_id=c_high, role=EndpointRole.BRANCH, sort_order=2))
        repo.upsert_endpoint(HarnessEndpoint(harness_id=hid, designator="X3", connector_id=c_high, role=EndpointRole.ENDPOINT, sort_order=3))
        repo.upsert_cable(HarnessCable(harness_id=hid, cable_key="W1", wire_id=w_low, sort_order=1))
        repo.upsert_cable(HarnessCable(harness_id=hid, cable_key="W2", wire_id=w_high, sort_order=2))
        repo.replace_connections(hid, [HarnessConnection(hid, 1, "X1", "1", "1", "CAN_H", "W1", "X2", "1")])
        loaded = repo.load_bundle(hid)
        assert loaded is not None

        # Low-current path (min(1.0, 25.0, 1.0) = 1.0 A) excludes 15.0 A M_PWR_24V via production helpers
        low_path_max_a = max_path_current_a(loaded, "X1", "W1", "X2", conns_map, wires_map)
        self.assertAlmostEqual(low_path_max_a, 1.0)
        low_choices = compatible_signal_choices(groups, low_path_max_a, current_value="CUSTOM_PIN")
        self.assertIn("CAN_H", low_choices)
        self.assertNotIn("M_PWR_24V", low_choices)
        self.assertIn("CUSTOM_PIN", low_choices)

        # High-current path (min(25.0, 25.0, 20.0) = 20.0 A) includes 15.0 A M_PWR_24V
        high_path_max_a = max_path_current_a(loaded, "X2", "W2", "X3", conns_map, wires_map)
        self.assertAlmostEqual(high_path_max_a, 20.0)
        self.assertIn("M_PWR_24V", compatible_signal_choices(groups, high_path_max_a))

        # Explicit group filter surfaces group's signals even on lower-current paths
        self.assertIn("M_PWR_24V", compatible_signal_choices(groups, low_path_max_a, group_filter="Servo Power"))

        # Pin labels are derived directly from connection signal_name on both endpoints
        derived = pin_signal_lookup(loaded)
        self.assertEqual((derived[("X1", "1")], derived[("X2", "1")]), ("CAN_H", "CAN_H"))

    def test_multiselect_signal_dropdown_populates_text_field_and_persists(self) -> None:
        with open_studio(self.db_path) as (ctrl, _, _):
            assert ctrl.builder_tab is not None and ctrl.builder_tab.view is not None
            pin_table = ctrl.builder_tab.view.pin_table.view
            assert pin_table is not None

            qa_multi = pin_table.sig_preset_sel
            self.assertTrue(getattr(qa_multi, "multiple", False))
            self.assertTrue(getattr(qa_multi, "with_input", False))

            fire_change(qa_multi, ["CAN_H", "CAN_L"])
            self.assertEqual(pin_table.qa_sig.value, "CAN_H/CAN_L")

    def test_row_custom_signal_entry_and_multisignal_persistence(self) -> None:
        repo = HarnessRepository(self.db_path)
        with sqlite3.connect(str(self.db_path)) as conn:
            c_id = upsert_connector(conn, "CONN-TEST-4", "Test 4-Pin Header", "Molex", "female", ["1", "2", "3", "4"], rated_current_a=3.0)
            w_id = upsert_wire(conn, "WIRE-TEST-4", "Test 4-Core Cable", "22 AWG", "Multi-core", ["RD", "BK", "WH", "BU"], rated_current_a=3.0)
            conn.commit()
        hid = repo.upsert_harness(Harness(dwg_no="STD-PROD-6601", rev="A", title="Row MultiSig Harness"))
        repo.upsert_endpoint(HarnessEndpoint(harness_id=hid, designator="X1", connector_id=c_id, role=EndpointRole.SOURCE, sort_order=1))
        repo.upsert_endpoint(HarnessEndpoint(harness_id=hid, designator="X2", connector_id=c_id, role=EndpointRole.ENDPOINT, sort_order=2))
        repo.upsert_cable(HarnessCable(harness_id=hid, cable_key="W1", wire_id=w_id, sort_order=1))
        repo.replace_connections(hid, [HarnessConnection(hid, 1, "X1", "1", "1", "", "W1", "X2", "1")])

        with open_studio(self.db_path) as (ctrl, _, _):
            assert ctrl.builder_tab is not None and ctrl.builder_tab.view is not None
            pin_table = ctrl.builder_tab.view.pin_table.view
            assert pin_table is not None

            row_sig_selects = [
                el for el in walk_elems(pin_table.pin_table_container)
                if getattr(el, "label", "") == "Signal" and getattr(el, "multiple", False) is True
            ]
            self.assertEqual(len(row_sig_selects), 1)
            row_sig = row_sig_selects[0]
            self.assertTrue(getattr(row_sig, "with_input", False))
            self.assertEqual(getattr(row_sig, "new_value_mode", None), "add-unique")

            # Selecting a catalog signal plus a custom signal updates the draft in place and persists on revision save
            fire_change(row_sig, ["CAN_H", "AUX_SENSE"])
            assert ctrl.state.draft_harness is not None
            self.assertEqual(ctrl.state.draft_harness.bundle.connections[0].signal_name, "CAN_H/AUX_SENSE")
            self.assertTrue(ctrl.state.draft_harness.dirty)

            new_hid = ctrl.builder_tab.commit_new_revision()
            assert new_hid is not None
            reloaded = repo.load_bundle(new_hid)
            assert reloaded is not None
            self.assertEqual(reloaded.connections[0].signal_name, "CAN_H/AUX_SENSE")
            derived = pin_signal_lookup(reloaded)
            self.assertEqual((derived[("X1", "1")], derived[("X2", "1")]), ("CAN_H/AUX_SENSE", "CAN_H/AUX_SENSE"))


if __name__ == "__main__":
    unittest.main()
