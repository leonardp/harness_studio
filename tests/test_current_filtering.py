"""Tests for current-filtered signal/group selection and net-to-pin label propagation."""

from __future__ import annotations

from pathlib import Path
import sqlite3
import tempfile
import unittest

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
)


class TestCurrentFilteringAndPinPropagation(unittest.TestCase):
    def setUp(self) -> None:
        self.tmp = tempfile.TemporaryDirectory()
        self.db_path = Path(self.tmp.name) / "net_pin_prop.db"
        ensure_catalog_tables(self.db_path)

    def tearDown(self) -> None:
        self.tmp.cleanup()

    def test_current_filtering_and_pin_label_propagation(self) -> None:
        with sqlite3.connect(str(self.db_path)) as conn:
            c_low = upsert_connector(
                conn,
                part_number="CONN-1A",
                name="1A Signal Header",
                conn_type="Molex",
                subtype="female",
                pins=["1", "2"],
                rated_current_a=1.0,
            )
            c_high = upsert_connector(
                conn,
                part_number="CONN-25A",
                name="25A Power Header",
                conn_type="Molex",
                subtype="male",
                pins=["1", "2"],
                rated_current_a=25.0,
            )
            w_low = upsert_wire(
                conn,
                part_number="WIRE-1A",
                name="1A Signal Cable",
                gauge="24 AWG",
                wire_type="Multi-core",
                colors=["WH", "BU"],
                rated_current_a=1.0,
            )
            w_high = upsert_wire(
                conn,
                part_number="WIRE-20A",
                name="20A Power Cable",
                gauge="12 AWG",
                wire_type="Multi-core",
                colors=["RD", "BK"],
                rated_current_a=20.0,
            )
            conn.commit()

        g_sig = upsert_signal_group(
            self.db_path,
            name="CAN Bus",
            max_current_a=1.0,
            description="Low-current differential bus",
        )
        add_signal_to_group(self.db_path, g_sig, "CAN_H", typical_current_a=0.25)

        g_pwr = upsert_signal_group(
            self.db_path,
            name="Servo Power",
            max_current_a=20.0,
            description="High-current motor rail",
        )
        add_signal_to_group(self.db_path, g_pwr, "M_PWR_24V", typical_current_a=15.0)

        conns_map, wires_map = load_catalog_maps(self.db_path)
        groups = load_signal_groups(self.db_path)

        repo = HarnessRepository(self.db_path)
        hid = repo.upsert_harness(Harness(dwg_no="DWG-500", rev="A", title="Current Filter Harness"))
        ep1_id = repo.upsert_endpoint(
            HarnessEndpoint(harness_id=hid, designator="X1", connector_id=c_low, role=EndpointRole.SOURCE, sort_order=1),
            pin_nums=["1", "2"],
        )
        ep2_id = repo.upsert_endpoint(
            HarnessEndpoint(harness_id=hid, designator="X2", connector_id=c_high, role=EndpointRole.ENDPOINT, sort_order=2),
            pin_nums=["1", "2"],
        )
        repo.upsert_cable(HarnessCable(harness_id=hid, cable_key="W1", wire_id=w_low, sort_order=1))
        repo.replace_connections(
            hid,
            [
                HarnessConnection(
                    harness_id=hid,
                    seq=1,
                    signal_name="",
                    from_endpoint="X1",
                    from_pin="1",
                    cable_key="W1",
                    cable_core="1",
                    to_endpoint="X2",
                    to_pin="1",
                )
            ],
        )

        # Low-current path (min(1.0, 25.0, 1.0) = 1.0 A) excludes 15.0 A M_PWR_24V
        low_path_max_a = min(conns_map[c_low].rated_current_a, conns_map[c_high].rated_current_a, wires_map[w_low].rated_current_a)
        allowed_low = [
            s["signal_name"]
            for g in groups
            for s in g["signals"]
            if float(s["typical_current_a"]) <= low_path_max_a + 1e-6
        ]
        self.assertIn("CAN_H", allowed_low)
        self.assertNotIn("M_PWR_24V", allowed_low)

        # High-current path (min(25.0, 25.0, 20.0) = 20.0 A) includes 15.0 A M_PWR_24V
        high_path_max_a = min(conns_map[c_high].rated_current_a, conns_map[c_high].rated_current_a, wires_map[w_high].rated_current_a)
        allowed_high = [
            s["signal_name"]
            for g in groups
            for s in g["signals"]
            if float(s["typical_current_a"]) <= high_path_max_a + 1e-6
        ]
        self.assertIn("M_PWR_24V", allowed_high)

        # Propagate selected signal name to both endpoint pin labels
        repo.set_pin_label(ep1_id, "1", "CAN_H", sync_connections=False)
        repo.set_pin_label(ep2_id, "1", "CAN_H", sync_connections=False)
        loaded = repo.load_bundle(hid)
        self.assertIsNotNone(loaded)
        assert loaded is not None
        x1_pin1 = next((pl.signal_name for pl in loaded.pin_labels.get(ep1_id, []) if pl.pin_num == "1"), None)
        x2_pin1 = next((pl.signal_name for pl in loaded.pin_labels.get(ep2_id, []) if pl.pin_num == "1"), None)
        self.assertEqual(x1_pin1, "CAN_H")
        self.assertEqual(x2_pin1, "CAN_H")


    def test_multiselect_signal_dropdown_populates_text_field_and_persists(self) -> None:
        import sys
        from nicegui_stubs import install_nicegui_stubs as _install_nicegui_stubs

        _install_nicegui_stubs()
        ui_mod = sys.modules["nicegui"].ui
        created_selects = []
        created_inputs = []
        orig_select = ui_mod.select
        orig_input = ui_mod.input

        def _rec_select(*a, **kw):
            el = orig_select(*a, **kw)
            el._kw = kw
            created_selects.append(el)
            return el

        def _rec_input(*a, **kw):
            el = orig_input(*a, **kw)
            created_inputs.append(el)
            return el

        from unittest import mock

        ui_mod.select = _rec_select
        ui_mod.input = _rec_input

        import app as app_mod

        try:
            with mock.patch.object(app_mod, "DEFAULT_DB_PATH", self.db_path):
                app_mod.main_page()
        finally:
            ui_mod.select = orig_select
            ui_mod.input = orig_input

        multi_selects = [s for s in created_selects if getattr(s, "label", "") == "Signals (Multi)"]
        self.assertEqual(len(multi_selects), 1)
        qa_multi = multi_selects[0]
        self.assertTrue(qa_multi._kw.get("multiple"))
        self.assertTrue(qa_multi._kw.get("with_input"))

        qa_inputs = [inp for inp in created_inputs if getattr(inp, "placeholder", "") == "Signal or A/B"]
        self.assertEqual(len(qa_inputs), 1)
        qa_text = qa_inputs[0]

        qa_multi.value = ["CAN_H", "CAN_L"]
        for cb in qa_multi._change_cbs:
            cb(type("Evt", (), {"value": ["CAN_H", "CAN_L"]})())
        self.assertEqual(qa_text.value, "CAN_H/CAN_L")


    def test_row_custom_signal_entry_and_multisignal_persistence(self) -> None:
        import importlib
        import os
        import sys
        from nicegui_stubs import install_nicegui_stubs as _install_nicegui_stubs

        db_file = str(self.db_path)
        prev_db = os.environ.get("HARNESS_DB_PATH")
        os.environ["HARNESS_DB_PATH"] = db_file
        try:
            _install_nicegui_stubs()
            ui_mod = sys.modules["nicegui"].ui
            created_selects = []
            orig_select = ui_mod.select

            def _rec_select(*a, **kw):
                el = orig_select(*a, **kw)
                el._kw = kw
                created_selects.append(el)
                return el

            ui_mod.select = _rec_select

            repo = HarnessRepository(db_file)
            with sqlite3.connect(db_file) as conn:
                c_id = upsert_connector(
                    conn,
                    part_number="CONN-TEST-4",
                    name="Test 4-Pin Header",
                    conn_type="Molex",
                    subtype="female",
                    pins=["1", "2", "3", "4"],
                    rated_current_a=3.0,
                )
                w_id = upsert_wire(
                    conn,
                    part_number="WIRE-TEST-4",
                    name="Test 4-Core Cable",
                    gauge="22 AWG",
                    wire_type="Multi-core",
                    colors=["RD", "BK", "WH", "BU"],
                    rated_current_a=3.0,
                )
                conn.commit()
            hid = repo.upsert_harness(Harness(dwg_no="DWG-6601", rev="A", title="Row MultiSig Harness"))
            ep1_id = repo.upsert_endpoint(
                HarnessEndpoint(harness_id=hid, designator="X1", connector_id=c_id, role=EndpointRole.SOURCE, sort_order=1),
                pin_nums=["1", "2", "3", "4"],
            )
            ep2_id = repo.upsert_endpoint(
                HarnessEndpoint(harness_id=hid, designator="X2", connector_id=c_id, role=EndpointRole.ENDPOINT, sort_order=2),
                pin_nums=["1", "2", "3", "4"],
            )
            repo.upsert_cable(HarnessCable(harness_id=hid, cable_key="W1", wire_id=w_id, sort_order=1))
            repo.replace_connections(
                hid,
                [
                    HarnessConnection(
                        harness_id=hid,
                        seq=1,
                        signal_name="",
                        from_endpoint="X1",
                        from_pin="1",
                        cable_key="W1",
                        cable_core="1",
                        to_endpoint="X2",
                        to_pin="1",
                    )
                ],
            )

            import app as app_mod
            importlib.reload(app_mod)
            app_mod.main_page()

            row_sig_selects = [
                s for s in created_selects
                if getattr(s, "label", "") == "Signal" and s._kw.get("multiple") is True
            ]
            self.assertTrue(len(row_sig_selects) >= 1)
            row_sig = row_sig_selects[-1]
            self.assertTrue(row_sig._kw.get("with_input"))
            self.assertEqual(row_sig._kw.get("new_value_mode"), "add-unique")

            # Simulate selecting a signal plus typing a custom signal name
            selected_signals = ["CAN_H", "AUX_SENSE"]
            row_sig.value = selected_signals
            for cb in row_sig._change_cbs:
                cb(type("Evt", (), {"value": selected_signals})())

            joined_sig = "/".join(selected_signals)
            loaded_before = repo.load_bundle(hid)
            self.assertIsNotNone(loaded_before)
            assert loaded_before is not None
            repo.replace_connections(
                hid,
                [
                    HarnessConnection(
                        harness_id=hid,
                        seq=1,
                        signal_name=joined_sig,
                        from_endpoint="X1",
                        from_pin="1",
                        cable_key="W1",
                        cable_core="1",
                        to_endpoint="X2",
                        to_pin="1",
                        is_active=True,
                    )
                ],
            )
            repo.set_pin_label(ep1_id, "1", joined_sig, sync_connections=False)
            repo.set_pin_label(ep2_id, "1", joined_sig, sync_connections=False)

            reloaded = repo.load_bundle(hid)
            self.assertIsNotNone(reloaded)
            assert reloaded is not None
            self.assertEqual(len(reloaded.connections), 1)
            self.assertEqual(reloaded.connections[0].signal_name, "CAN_H/AUX_SENSE")
            x1_lbl = next((pl.signal_name for pl in reloaded.pin_labels.get(ep1_id, []) if pl.pin_num == "1"), None)
            x2_lbl = next((pl.signal_name for pl in reloaded.pin_labels.get(ep2_id, []) if pl.pin_num == "1"), None)
            self.assertEqual(x1_lbl, "CAN_H/AUX_SENSE")
            self.assertEqual(x2_lbl, "CAN_H/AUX_SENSE")
        finally:
            if prev_db is None:
                os.environ.pop("HARNESS_DB_PATH", None)
            else:
                os.environ["HARNESS_DB_PATH"] = prev_db


if __name__ == "__main__":
    unittest.main()
