"""Bootstrap SQLite component catalog and populate template harnesses."""

from __future__ import annotations

import argparse
from pathlib import Path
import sqlite3
import sys
from typing import Any

from studio.catalog import (
    DEFAULT_DB_PATH,
    catalog_connection,
    ensure_catalog_tables,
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

_STARTER_CONNECTORS: dict[str, tuple[str, str, str, list[str], float]] = {
    "CONN-DE9-M": ("D-Sub DE-9 Male (Plug)", "D-Sub", "male", [str(i) for i in range(1, 10)], 3.0),
    "CONN-DE9-F": ("D-Sub DE-9 Female (Receptacle)", "D-Sub", "female", [str(i) for i in range(1, 10)], 3.0),
    "TERM-FERRULE-0.25": ("Crimp Ferrule 0.25 mm2 (24 AWG)", "Crimp Ferrule", "ferrule", ["1"], 3.0),
    "TERM-FERRULE-0.50": ("Crimp Ferrule 0.50 mm2 (20 AWG)", "Crimp Ferrule", "ferrule", ["1"], 3.0),
    "TERM-FERRULE-0.75": ("Crimp Ferrule 0.75 mm2 (18 AWG)", "Crimp Ferrule", "ferrule", ["1"], 3.0),
    "TERM-FERRULE-1.00": ("Crimp Ferrule 1.00 mm2 (17 AWG)", "Crimp Ferrule", "ferrule", ["1"], 3.0),
    "TERM-FERRULE-1.50": ("Crimp Ferrule 1.50 mm2 (16 AWG)", "Crimp Ferrule", "ferrule", ["1"], 3.0),
    "TERM-TINNED-1P": ("Tinned Lead (Single Conductor)", "Tinned Lead", "tinned", ["1"], 3.0),
    "TERM-TINNED-2P": ("Tinned Leads (2-Conductor)", "Tinned Lead", "tinned", ["1", "2"], 3.0),
    "TERM-TINNED-4P": ("Tinned Leads (4-Conductor)", "Tinned Lead", "tinned", ["1", "2", "3", "4"], 3.0),
    "CONN-KK254-3F": ("Molex KK 254 3-Pin Female", "Molex KK 254", "female", ["1", "2", "3"], 3.0),
    "CONN-KK254-4F": ("Molex KK 254 4-Pin Female", "Molex KK 254", "female", ["1", "2", "3", "4"], 3.0),
    "CONN-MICROFIT-4F": ("Molex Micro-Fit 3.0 4-Pin Female", "Molex Micro-Fit 3.0", "female", ["1", "2", "3", "4"], 3.0),
    "CONN-BANANA-4MM-RD": ("4 mm Banana Plug (Red)", "Banana 4mm", "male", ["1"], 32.0),
    "CONN-BANANA-4MM-BK": ("4 mm Banana Plug (Black)", "Banana 4mm", "male", ["1"], 32.0),
}

_STARTER_WIRES: dict[str, tuple[str, str, str, list[str]]] = {
    "WIRE-1C-0.50": ("Single Hookup Wire 0.50 mm2 (BK)", "0.50 mm2", "Single", ["BK"]),
    "WIRE-1C-0.50-RD": ("Single Hookup Wire 0.50 mm2 (RD)", "0.50 mm2", "Single", ["RD"]),
    "WIRE-3C-0.25": ("3-Core Control Cable 0.25 mm2", "0.25 mm2", "Multi-core", ["BN", "BU", "BK"]),
    "WIRE-4C-0.25": ("4-Core Sensor Cable 0.25 mm2", "0.25 mm2", "Multi-core", ["BN", "WH", "BU", "BK"]),
    "WIRE-9C-0.25": ("9-Core Serial/RS-232 Cable 0.25 mm2", "0.25 mm2", "Multi-core", ["BK", "BN", "RD", "OG", "YE", "GN", "BU", "VT", "GY"]),
}

_TEMPLATE_EXTRA_WIRES: dict[str, tuple[str, str, str, list[str]]] = {
    "W-DAISY-4C-025": ("4-Core Harness Cable 0.25 mm2 (BK/RD/YE/BU)", "0.25 mm2", "Multi-core", ["BK", "RD", "YE", "BU"]),
    "CAB-BUNDLE-4C": ("4-Wire Harness Bundle (RD/BK/YE/BU)", "0.25 mm2", "Bundle", ["RD", "BK", "YE", "BU"]),
}


_STARTER_ROLE_SIGNAL_GROUPS: list[dict[str, Any]] = [
    {
        "name": "Power Rails",
        "max_current_a": 5.0,
        "description": "Logic/actuator rails and medium-current power feeds",
        "signals": ["+24V", "+12V", "+3.3V", "GND", "V+"],
    },
    {
        "name": "Low Power Signal",
        "max_current_a": 1.0,
        "description": "Digital buses, encoders, analog sense, and low-current control signals",
        "signals": ["PWM", "RS485_A", "CAN_H", "FB", "RS485_B", "CAN_L", "ENC_A", "ENC_B", "ENC_Z", "I_SENSE", "V_SENSE", "LIM_SW"],
    },
    {
        "name": "Generic / Multi-Role",
        "max_current_a": 50.0,
        "description": "Chassis/case connection",
        "signals": ["CASE"],
    },
]

_STARTER_BUILDER_SIGNAL_GROUPS: list[dict[str, Any]] = [
    {
        "name": "Power Rails",
        "max_current_a": 50.0,
        "description": "Positive supply rails",
        "signals": ["+24V", "+12V", "+3.3V", "V+"],
    },
    {
        "name": "Power Returns",
        "max_current_a": 50.0,
        "description": "Ground and return lines",
        "signals": ["GND"],
    },
    {
        "name": "Signal A",
        "max_current_a": 2.0,
        "description": "Primary control and differential A bus lines",
        "signals": ["PWM", "RS485_A", "CAN_H"],
    },
    {
        "name": "Signal B",
        "max_current_a": 2.0,
        "description": "Feedback and differential B bus lines",
        "signals": ["FB", "RS485_B", "CAN_L"],
    },
    {
        "name": "Generic",
        "max_current_a": 50.0,
        "description": "Chassis, shield, and general-purpose connections",
        "signals": ["CASE"],
    },
]


def _upsert_starter_connector(conn: sqlite3.Connection, part_number: str) -> int:
    name, conn_type, subtype, pins, rated_a = _STARTER_CONNECTORS[part_number]
    return upsert_connector(conn, part_number, name, conn_type, subtype, pins, rated_current_a=rated_a)


def _upsert_starter_wire(conn: sqlite3.Connection, part_number: str) -> int:
    spec = _STARTER_WIRES.get(part_number) or _TEMPLATE_EXTRA_WIRES[part_number]
    name, gauge, wire_type, colors = spec
    return upsert_wire(conn, part_number, name, gauge, wire_type, colors)


def bootstrap_component_library(db_path: Path = DEFAULT_DB_PATH) -> dict[str, list[str]]:
    """Populate the component catalog with reusable connectors, ferrules, tinned leads, and cables."""
    ensure_catalog_tables(db_path)
    created_connectors = list(_STARTER_CONNECTORS.keys())
    created_wires = list(_STARTER_WIRES.keys())

    with catalog_connection(db_path) as conn:
        for pn in created_connectors:
            _upsert_starter_connector(conn, pn)
        for pn in created_wires:
            _upsert_starter_wire(conn, pn)
        conn.commit()

    created_role_groups: list[str] = []
    for r_grp in _STARTER_ROLE_SIGNAL_GROUPS:
        upsert_signal_group(
            db_path,
            name=str(r_grp["name"]),
            max_current_a=float(r_grp["max_current_a"]),
            description=str(r_grp.get("description", "")),
            signals=[str(s) for s in r_grp.get("signals", [])],
            kind="role",
        )
        created_role_groups.append(str(r_grp["name"]))

    created_builder_groups: list[str] = []
    for b_grp in _STARTER_BUILDER_SIGNAL_GROUPS:
        upsert_signal_group(
            db_path,
            name=str(b_grp["name"]),
            max_current_a=float(b_grp["max_current_a"]),
            description=str(b_grp.get("description", "")),
            signals=[str(s) for s in b_grp.get("signals", [])],
            kind="builder",
        )
        created_builder_groups.append(str(b_grp["name"]))

    return {
        "connectors": created_connectors,
        "wires": created_wires,
        "role_groups": created_role_groups,
        "builder_groups": created_builder_groups,
    }


def populate_template_harnesses(db_path: Path = DEFAULT_DB_PATH) -> dict[str, int]:
    """Populate the three bootstrap template harnesses (TPL/PROD-0001..TPL/PROD-0003) into SQLite."""
    ensure_catalog_tables(db_path)
    repo = HarnessRepository(db_path)

    with catalog_connection(db_path) as conn:
        kk254_4f = _upsert_starter_connector(conn, "CONN-KK254-4F")
        de9_m = _upsert_starter_connector(conn, "CONN-DE9-M")
        de9_f = _upsert_starter_connector(conn, "CONN-DE9-F")
        banana_red = _upsert_starter_connector(conn, "CONN-BANANA-4MM-RD")
        banana_bk = _upsert_starter_connector(conn, "CONN-BANANA-4MM-BK")
        w_daisy = _upsert_starter_wire(conn, "W-DAISY-4C-025")
        w_dsub9 = _upsert_starter_wire(conn, "WIRE-9C-0.25")
        w_split_bundle = _upsert_starter_wire(conn, "CAB-BUNDLE-4C")
        conn.commit()

    created: dict[str, int] = {}

    # 1. Template 1 (< 1000): X1..X6 Molex KK 254 female (GND, +5V, TX, RX) daisy-chained via W1..W5 (0.25 mm2, 0.2 m, BK/RD/YE/BU)
    dwg1 = "TPL/PROD-0001"
    h1_id = repo.upsert_harness(
        Harness(
            dwg_no=dwg1,
            title="Template — Multi-Connector Daisy-Chain Harness (X1–X6)",
            rev="A",
            cat_l1="Template",
            cat_l2="Prod",
            length_m=0.20,
            tol_m=0.01,
            notes="X1..X6 Molex KK 254 female [GND, +5V, TX, RX] daisy-chained via W1..W5 (0.25 mm2, 0.2 m, [BK, RD, YE, BU])",
        )
    )
    daisy_designators = ["X1", "X2", "X3", "X4", "X5", "X6"]
    for idx, des in enumerate(daisy_designators, start=1):
        role = (
            EndpointRole.SOURCE
            if idx == 1
            else (EndpointRole.ENDPOINT if idx == len(daisy_designators) else EndpointRole.BRANCH)
        )
        repo.upsert_endpoint(
            HarnessEndpoint(harness_id=h1_id, designator=des, connector_id=kk254_4f, role=role, sort_order=idx),
            pin_nums=["1", "2", "3", "4"],
        )
        repo.set_pin_labels(h1_id, des, {"1": "GND", "2": "+5V", "3": "TX", "4": "RX"}, sync_connections=False)
    daisy_cables = [f"W{i}" for i in range(1, len(daisy_designators))]
    for seg_idx, cab_key in enumerate(daisy_cables, start=1):
        repo.upsert_cable(
            HarnessCable(
                harness_id=h1_id,
                cable_key=cab_key,
                wire_id=w_daisy,
                length_m=0.20,
                wirecount=4,
                sort_order=seg_idx,
            )
        )
    daisy_conns: list[HarnessConnection] = []
    seq_no = 1
    pin_sigs = [("1", "GND"), ("2", "+5V"), ("3", "TX"), ("4", "RX")]
    for cab_key, (src_ep, dst_ep) in zip(daisy_cables, zip(daisy_designators[:-1], daisy_designators[1:])):
        for pin_tok, sig in pin_sigs:
            daisy_conns.append(
                HarnessConnection(
                    harness_id=h1_id,
                    seq=seq_no,
                    signal_name=sig,
                    from_endpoint=src_ep,
                    from_pin=pin_tok,
                    cable_key=cab_key,
                    cable_core=pin_tok,
                    to_endpoint=dst_ep,
                    to_pin=pin_tok,
                )
            )
            seq_no += 1
    repo.replace_connections(h1_id, daisy_conns)
    created[dwg1] = h1_id

    # 2. Template 2 (< 1000): Simple D-Sub 9-pin Male to Female Extension Cable (0.5 m)
    dwg2 = "TPL/PROD-0002"
    h2_id = repo.upsert_harness(
        Harness(
            dwg_no=dwg2,
            title="Template — D-Sub DE-9 Male-to-Female Extension Cable (0.5 m)",
            rev="A",
            cat_l1="Template",
            cat_l2="Prod",
            length_m=0.50,
            tol_m=0.02,
            notes="Straight 1:1 D-Sub DE-9 male (X1) to female (X2) extension cable, 0.5 m",
        )
    )
    de9_pins = ["1", "2", "3", "4", "5", "6", "7", "8", "9"]
    repo.upsert_endpoint(
        HarnessEndpoint(harness_id=h2_id, designator="X1", connector_id=de9_m, role=EndpointRole.SOURCE, sort_order=1),
        pin_nums=de9_pins,
    )
    repo.upsert_endpoint(
        HarnessEndpoint(harness_id=h2_id, designator="X2", connector_id=de9_f, role=EndpointRole.ENDPOINT, sort_order=2),
        pin_nums=de9_pins,
    )
    repo.upsert_cable(
        HarnessCable(
            harness_id=h2_id,
            cable_key="W1",
            wire_id=w_dsub9,
            length_m=0.50,
            wirecount=9,
            sort_order=1,
        )
    )
    repo.replace_connections_1to1(h2_id, 9, cable_key="W1", from_endpoint="X1", to_endpoint="X2")
    created[dwg2] = h2_id

    # 3. Template 3 (< 1000): Split bundle — single DE-9 on left (X1: pin 1 CAN_H, pin 2 CAN_L, pin 6 12V, pin 7 GND)
    #    connected via a single 4-wire cable bundle (W1) to Red Banana (+12V), Black Banana (GND), and DE-9 F (X4: CAN_H pin 7, CAN_L pin 2)
    dwg3 = "TPL/PROD-0003"
    h3_id = repo.upsert_harness(
        Harness(
            dwg_no=dwg3,
            title="Template — DE-9 to Banana & DE-9 Split Bundle",
            rev="A",
            cat_l1="Template",
            cat_l2="Prod",
            length_m=0.50,
            tol_m=0.02,
            notes="Single DE-9 on left (X1: 1=CAN_H, 2=CAN_L, 6=12V, 7=GND) -> 4-wire bundle (W1) -> Red Banana (X2: 12V), Black Banana (X3: GND), DE-9 F (X4: 7=CAN_H, 2=CAN_L)",
        )
    )
    repo.upsert_endpoint(
        HarnessEndpoint(harness_id=h3_id, designator="X1", connector_id=de9_m, role=EndpointRole.SOURCE, sort_order=1),
        pin_nums=de9_pins,
    )
    repo.upsert_endpoint(
        HarnessEndpoint(harness_id=h3_id, designator="X2", connector_id=banana_red, role=EndpointRole.ENDPOINT, sort_order=2),
        pin_nums=["1"],
    )
    repo.upsert_endpoint(
        HarnessEndpoint(harness_id=h3_id, designator="X3", connector_id=banana_bk, role=EndpointRole.ENDPOINT, sort_order=3),
        pin_nums=["1"],
    )
    repo.upsert_endpoint(
        HarnessEndpoint(harness_id=h3_id, designator="X4", connector_id=de9_f, role=EndpointRole.ENDPOINT, sort_order=4),
        pin_nums=de9_pins,
    )
    repo.set_pin_labels(h3_id, "X1", {"1": "CAN_H", "2": "CAN_L", "6": "12V", "7": "GND"}, sync_connections=False)
    repo.set_pin_labels(h3_id, "X2", {"1": "12V"}, sync_connections=False)
    repo.set_pin_labels(h3_id, "X3", {"1": "GND"}, sync_connections=False)
    repo.set_pin_labels(h3_id, "X4", {"2": "CAN_L", "7": "CAN_H"}, sync_connections=False)

    repo.upsert_cable(
        HarnessCable(
            harness_id=h3_id,
            cable_key="W1",
            wire_id=w_split_bundle,
            length_m=0.50,
            wirecount=4,
            cable_type="Bundle",
            sort_order=1,
        )
    )

    split_bundle_conns = [
        (1, "CAN_H", "X1", "1", "YE", "X4", "7"),
        (2, "CAN_L", "X1", "2", "BU", "X4", "2"),
        (3, "12V", "X1", "6", "RD", "X2", "1"),
        (4, "GND", "X1", "7", "BK", "X3", "1"),
    ]
    split_conns: list[HarnessConnection] = [
        HarnessConnection(
            harness_id=h3_id,
            seq=seq_i,
            signal_name=sig_tok,
            from_endpoint=src_ep,
            from_pin=src_pin,
            cable_key="W1",
            cable_core=core_col,
            to_endpoint=dst_ep,
            to_pin=dst_pin,
        )
        for seq_i, sig_tok, src_ep, src_pin, core_col, dst_ep, dst_pin in split_bundle_conns
    ]
    repo.replace_connections(h3_id, split_conns)
    created[dwg3] = h3_id

    return created


def _remove_sqlite_files(db_path: Path) -> None:
    """Remove a SQLite database file and any WAL/SHM sidecar files if present."""
    for target in (
        db_path,
        Path(f"{db_path}-wal"),
        Path(f"{db_path}-shm"),
    ):
        target.unlink(missing_ok=True)


def bootstrap_all(db_path: Path = DEFAULT_DB_PATH, *, reset: bool = False) -> dict[str, object]:
    """Create and seed a fresh SQLite database. Refuses to touch an existing DB unless reset=True."""
    target = Path(db_path).expanduser()
    if target.exists():
        if not reset:
            raise FileExistsError(
                f"Database already exists at '{target}'. Refusing to modify existing database; "
                "pass --reset to delete and recreate it."
            )
        _remove_sqlite_files(target)
    target.parent.mkdir(parents=True, exist_ok=True)
    catalog = bootstrap_component_library(target)
    templates = populate_template_harnesses(target)
    return {"catalog": catalog, "templates": templates}


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        description="Create and seed a fresh SQLite catalog database and starter harness templates."
    )
    parser.add_argument(
        "--db",
        type=Path,
        default=DEFAULT_DB_PATH,
        help=f"Path to SQLite catalog database (default: {DEFAULT_DB_PATH})",
    )
    parser.add_argument(
        "--reset",
        action="store_true",
        help="Delete existing database file at --db before bootstrapping.",
    )
    args = parser.parse_args(argv)
    try:
        summary = bootstrap_all(args.db, reset=bool(args.reset))
    except FileExistsError as exc:
        print(f"Error: {exc}", file=sys.stderr)
        return 1
    cat = summary["catalog"]
    tpls = summary["templates"]
    print(
        f"Bootstrapped {len(cat['connectors'])} connectors, {len(cat['wires'])} wires, "
        f"{len(cat['role_groups'])} signal groups, and {len(tpls)} templates ({', '.join(tpls.keys())}) into {args.db}"
    )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
