"""SQLite catalog schema and lookup helpers for connectors, wires, and signal groups."""

from __future__ import annotations

from contextlib import contextmanager
import json
import os
from pathlib import Path
import sqlite3
from typing import Any, Iterator

from studio.harness import ConnectorSpec, WireSpec, build_image_data_uri

REPORTS_DIR = Path(os.environ.get("HARNESS_REPORTS_DIR", ".")).expanduser()
DEFAULT_DB_PATH = Path(os.environ.get("HARNESS_DB_PATH", "./harness_studio.db")).expanduser()


def parse_alt_part_numbers(raw: str | list[str] | None) -> list[str]:
    """Parse comma-, semicolon-, or newline-delimited alternative part numbers into a deduplicated list."""
    if raw is None:
        return []
    items = raw if isinstance(raw, list) else raw.replace(";", ",").replace("\n", ",").split(",")
    seen: set[str] = set()
    out: list[str] = []
    for item in items:
        cleaned = str(item).strip()
        if cleaned and cleaned not in seen:
            seen.add(cleaned)
            out.append(cleaned)
    return out


def normalize_numeric_pins(pins: list[str] | None, pin_count: int) -> list[str]:
    """Normalize connector pins to strictly numeric pin numbers '1'..'N' in ascending order."""
    count = max(1, int(pin_count))
    if not pins:
        return [str(i) for i in range(1, count + 1)]
    valid_nums: set[int] = set()
    for p in pins:
        s = str(p).strip()
        if s.isdigit():
            n = int(s)
            if 1 <= n <= count:
                valid_nums.add(n)
    if not valid_nums:
        return [str(i) for i in range(1, count + 1)]
    return [str(i) for i in sorted(valid_nums)]


@contextmanager
def catalog_connection(db_path: Path = DEFAULT_DB_PATH) -> Iterator[sqlite3.Connection]:
    """Open a SQLite connection with WAL mode, foreign keys, busy timeout, and clean commit/close."""
    conn = sqlite3.connect(str(db_path), timeout=10.0)
    conn.execute("PRAGMA journal_mode = WAL;")
    conn.execute("PRAGMA synchronous = NORMAL;")
    conn.execute("PRAGMA foreign_keys = ON;")
    conn.execute("PRAGMA busy_timeout = 5000;")
    try:
        yield conn
        conn.commit()
    except Exception:
        conn.rollback()
        raise
    finally:
        conn.close()


def ensure_catalog_tables(db_path: Path = DEFAULT_DB_PATH) -> None:
    with catalog_connection(db_path) as conn:
        conn.execute(
            """
            CREATE TABLE IF NOT EXISTS connectors (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                part_number TEXT NOT NULL UNIQUE,
                alt_part_numbers_json TEXT NOT NULL DEFAULT '[]',
                name TEXT NOT NULL,
                conn_type TEXT NOT NULL,
                subtype TEXT NOT NULL,
                pin_count INTEGER NOT NULL,
                pins_json TEXT NOT NULL,
                rated_current_a REAL NOT NULL DEFAULT 3.0,
                image_path TEXT NOT NULL DEFAULT '',
                image_blob BLOB,
                image_mime TEXT NOT NULL DEFAULT ''
            )
            """
        )
        conn.execute(
            """
            CREATE TABLE IF NOT EXISTS wires (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                part_number TEXT NOT NULL UNIQUE,
                alt_part_numbers_json TEXT NOT NULL DEFAULT '[]',
                name TEXT NOT NULL,
                gauge TEXT NOT NULL,
                wire_type TEXT NOT NULL,
                colors_json TEXT NOT NULL,
                rated_current_a REAL NOT NULL DEFAULT 3.0,
                image_path TEXT NOT NULL DEFAULT '',
                image_blob BLOB,
                image_mime TEXT NOT NULL DEFAULT ''
            )
            """
        )
        conn.execute(
            """
            CREATE TABLE IF NOT EXISTS signal_groups (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                name TEXT NOT NULL,
                kind TEXT NOT NULL DEFAULT 'role',
                sort_order INTEGER NOT NULL DEFAULT 0,
                max_current_a REAL NOT NULL DEFAULT 50.0,
                description TEXT NOT NULL DEFAULT '',
                UNIQUE(name, kind)
            )
            """
        )
        conn.execute(
            """
            CREATE TABLE IF NOT EXISTS signal_definitions (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                group_id INTEGER NOT NULL REFERENCES signal_groups(id) ON DELETE CASCADE,
                signal_name TEXT NOT NULL,
                typical_current_a REAL NOT NULL DEFAULT 0.1,
                notes TEXT NOT NULL DEFAULT '',
                builder_group_id INTEGER REFERENCES signal_groups(id) ON DELETE SET NULL,
                sort_order INTEGER NOT NULL DEFAULT 0,
                UNIQUE(group_id, signal_name)
            )
            """
        )

        conn.commit()


def _normalize_blob_and_mime(
    image_blob: bytes | bytearray | memoryview | None,
    image_mime: str,
    image_path: str,
) -> tuple[bytes | None, str, str]:
    blob_bytes = bytes(image_blob) if image_blob else b""
    mime_val = str(image_mime or "").strip()
    path_val = str(image_path or "").strip()
    if blob_bytes:
        uri = build_image_data_uri(blob_bytes, mime_type=mime_val)
        if uri.startswith("data:") and ";base64," in uri:
            mime_val = uri.split(":", 1)[1].split(";base64,", 1)[0]
        if not path_val:
            path_val = f"db://image/{len(blob_bytes)}B"
        return sqlite3.Binary(blob_bytes), mime_val, path_val
    # Clear BLOB when image_path is explicitly cleared or set to a non-db path
    if not path_val or not path_val.startswith("db://"):
        return None, "", path_val
    return None, mime_val, path_val



def _resolve_catalog_image(
    conn: sqlite3.Connection,
    table: str,
    row_id: int | None,
    image_path: str,
    image_blob: bytes | bytearray | memoryview | None,
    image_mime: str,
) -> tuple[bytes | None, str, str]:
    """Preserve an existing DB blob when editing a 'db://' item without re-uploading."""
    existing_blob: bytes = b""
    existing_mime: str = ""
    if row_id is not None and not image_blob:
        ex_row = conn.execute(
            f"SELECT image_blob, image_mime FROM {table} WHERE id = ?",
            (int(row_id),),
        ).fetchone()
        if ex_row:
            existing_blob = bytes(ex_row[0]) if ex_row[0] else b""
            existing_mime = str(ex_row[1] or "")
    eff_blob = bytes(image_blob) if image_blob else (existing_blob if str(image_path or "").strip().startswith("db://") else b"")
    eff_mime = str(image_mime or "").strip() or existing_mime
    return _normalize_blob_and_mime(eff_blob, eff_mime, image_path)


def upsert_connector(
    conn: sqlite3.Connection,
    part_number: str,
    name: str,
    conn_type: str,
    subtype: str,
    pins: list[str],
    alt_part_numbers: list[str] | str | None = None,
    connector_id: int | None = None,
    rated_current_a: float = 3.0,
    image_path: str = "",
    image_blob: bytes | bytearray | memoryview | None = None,
    image_mime: str = "",
) -> int:
    pn = part_number.strip()
    alts = parse_alt_part_numbers(alt_part_numbers)
    alts_json = json.dumps(alts)
    pins_json = json.dumps(pins)
    cur_rating = max(0.0, float(rated_current_a))
    db_blob, mime_val, img_val = _resolve_catalog_image(conn, "connectors", connector_id, image_path, image_blob, image_mime)

    if connector_id is not None:
        try:
            cur = conn.execute(
                """
                UPDATE connectors
                SET part_number = ?,
                    alt_part_numbers_json = ?,
                    name = ?,
                    conn_type = ?,
                    subtype = ?,
                    pin_count = ?,
                    pins_json = ?,
                    rated_current_a = ?,
                    image_path = ?,
                    image_blob = ?,
                    image_mime = ?
                WHERE id = ?
                """,
                (pn, alts_json, name, conn_type, subtype, len(pins), pins_json, cur_rating, img_val, db_blob, mime_val, int(connector_id)),
            )
        except sqlite3.IntegrityError as exc:
            raise ValueError(f"Connector Part Number '{pn}' already exists on another record.") from exc
        if cur.rowcount > 0:
            return int(connector_id)

    conn.execute(
        """
        INSERT INTO connectors (part_number, alt_part_numbers_json, name, conn_type, subtype, pin_count, pins_json, rated_current_a, image_path, image_blob, image_mime)
        VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
        ON CONFLICT(part_number) DO UPDATE SET
            alt_part_numbers_json = excluded.alt_part_numbers_json,
            name = excluded.name,
            conn_type = excluded.conn_type,
            subtype = excluded.subtype,
            pin_count = excluded.pin_count,
            pins_json = excluded.pins_json,
            rated_current_a = excluded.rated_current_a,
            image_path = excluded.image_path,
            image_blob = excluded.image_blob,
            image_mime = excluded.image_mime
        """,
        (pn, alts_json, name, conn_type, subtype, len(pins), pins_json, cur_rating, img_val, db_blob, mime_val),
    )
    row = conn.execute("SELECT id FROM connectors WHERE part_number = ?", (pn,)).fetchone()
    return int(row[0])


def upsert_wire(
    conn: sqlite3.Connection,
    part_number: str,
    name: str,
    gauge: str,
    wire_type: str,
    colors: list[str],
    alt_part_numbers: list[str] | str | None = None,
    wire_id: int | None = None,
    rated_current_a: float = 3.0,
    image_path: str = "",
    image_blob: bytes | bytearray | memoryview | None = None,
    image_mime: str = "",
) -> int:
    pn = part_number.strip()
    alts = parse_alt_part_numbers(alt_part_numbers)
    alts_json = json.dumps(alts)
    cols_json = json.dumps(colors)
    cur_rating = max(0.0, float(rated_current_a))
    db_blob, mime_val, img_val = _resolve_catalog_image(conn, "wires", wire_id, image_path, image_blob, image_mime)

    if wire_id is not None:
        try:
            cur = conn.execute(
                """
                UPDATE wires
                SET part_number = ?,
                    alt_part_numbers_json = ?,
                    name = ?,
                    gauge = ?,
                    wire_type = ?,
                    colors_json = ?,
                    rated_current_a = ?,
                    image_path = ?,
                    image_blob = ?,
                    image_mime = ?
                WHERE id = ?
                """,
                (pn, alts_json, name, gauge, wire_type, cols_json, cur_rating, img_val, db_blob, mime_val, int(wire_id)),
            )
        except sqlite3.IntegrityError as exc:
            raise ValueError(f"Wire Part Number '{pn}' already exists on another record.") from exc
        if cur.rowcount > 0:
            return int(wire_id)

    conn.execute(
        """
        INSERT INTO wires (part_number, alt_part_numbers_json, name, gauge, wire_type, colors_json, rated_current_a, image_path, image_blob, image_mime)
        VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
        ON CONFLICT(part_number) DO UPDATE SET
            alt_part_numbers_json = excluded.alt_part_numbers_json,
            name = excluded.name,
            gauge = excluded.gauge,
            wire_type = excluded.wire_type,
            colors_json = excluded.colors_json,
            rated_current_a = excluded.rated_current_a,
            image_path = excluded.image_path,
            image_blob = excluded.image_blob,
            image_mime = excluded.image_mime
        """,
        (pn, alts_json, name, gauge, wire_type, cols_json, cur_rating, img_val, db_blob, mime_val),
    )
    row = conn.execute("SELECT id FROM wires WHERE part_number = ?", (pn,)).fetchone()
    return int(row[0])


def load_catalog_maps(
    db_path: Path = DEFAULT_DB_PATH,
) -> tuple[dict[int, ConnectorSpec], dict[int, WireSpec]]:
    ensure_catalog_tables(db_path)
    with catalog_connection(db_path) as conn:
        c_rows = conn.execute(
            """
            SELECT id, part_number, alt_part_numbers_json, name, conn_type, subtype, pin_count, pins_json, rated_current_a, image_path, image_blob, image_mime
            FROM connectors ORDER BY id
            """
        ).fetchall()
        w_rows = conn.execute(
            """
            SELECT id, part_number, alt_part_numbers_json, name, gauge, wire_type, colors_json, rated_current_a, image_path, image_blob, image_mime
            FROM wires ORDER BY id
            """
        ).fetchall()

    conns: dict[int, ConnectorSpec] = {}
    for cid, pn, alts_json, name, ctype, sub, pcnt, pjson, cur_a, img_p, img_b, img_m in c_rows:
        pins = json.loads(pjson) if pjson else [str(i) for i in range(1, int(pcnt) + 1)]
        alts = json.loads(alts_json) if alts_json else []
        conns[int(cid)] = ConnectorSpec(
            id=int(cid),
            name=str(name),
            conn_type=str(ctype),
            subtype=str(sub),
            pin_count=int(pcnt),
            pins=[str(x) for x in pins],
            part_number=str(pn or ""),
            alt_part_numbers=[str(x) for x in alts],
            rated_current_a=float(cur_a if cur_a is not None else 3.0),
            image_path=str(img_p or ""),
            image_blob=bytes(img_b) if img_b else b"",
            image_mime=str(img_m or ""),
        )

    wires: dict[int, WireSpec] = {}
    for wid, pn, alts_json, name, gauge, wtype, cols_json, cur_a, img_p, img_b, img_m in w_rows:
        cols = json.loads(cols_json) if cols_json else []
        alts = json.loads(alts_json) if alts_json else []
        wires[int(wid)] = WireSpec(
            id=int(wid),
            name=str(name),
            gauge=str(gauge),
            colors=[str(x) for x in cols],
            wire_type=str(wtype or ""),
            part_number=str(pn or ""),
            alt_part_numbers=[str(x) for x in alts],
            rated_current_a=float(cur_a if cur_a is not None else 3.0),
            image_path=str(img_p or ""),
            image_blob=bytes(img_b) if img_b else b"",
            image_mime=str(img_m or ""),
        )
    return conns, wires


def load_signal_groups(
    db_path: Path = DEFAULT_DB_PATH,
    kind: str | None = None,
) -> list[dict[str, Any]]:
    """Load signal groups (optionally filtered by kind='role'|'builder') and member signals."""
    ensure_catalog_tables(db_path)
    with catalog_connection(db_path) as conn:
        g_rows = conn.execute(
            "SELECT id, name, kind, sort_order, max_current_a, description FROM signal_groups ORDER BY sort_order, id"
        ).fetchall()
        s_rows = conn.execute(
            "SELECT id, group_id, signal_name, typical_current_a, notes, builder_group_id, sort_order FROM signal_definitions ORDER BY sort_order, id"
        ).fetchall()

    group_name_by_id: dict[int, str] = {int(gid): str(gname) for gid, gname, *_ in g_rows}
    sigs_by_role_group: dict[int, list[dict[str, Any]]] = {}
    sigs_by_builder_group: dict[int, list[dict[str, Any]]] = {}
    for sid, gid, sname, typ_cur, notes, b_gid, s_ord in s_rows:
        b_id_int = int(b_gid) if b_gid is not None else None
        item = {
            "id": int(sid),
            "group_id": int(gid),
            "role_group_name": group_name_by_id.get(int(gid), ""),
            "builder_group_id": b_id_int,
            "builder_group_name": group_name_by_id.get(b_id_int, "") if b_id_int is not None else "",
            "signal_name": str(sname),
            "typical_current_a": float(typ_cur if typ_cur is not None else 0.1),
            "notes": str(notes or ""),
            "sort_order": int(s_ord or 0),
        }
        sigs_by_role_group.setdefault(int(gid), []).append(item)
        if b_id_int is not None:
            sigs_by_builder_group.setdefault(b_id_int, []).append(item)

    kind_filter = str(kind).strip().lower() if kind else None
    out: list[dict[str, Any]] = []
    for gid, gname, gkind, s_ord, max_c, desc in g_rows:
        gkind_s = str(gkind or "role").strip().lower() or "role"
        if kind_filter and gkind_s != kind_filter:
            continue
        members = (
            sigs_by_builder_group.get(int(gid), [])
            if gkind_s == "builder"
            else sigs_by_role_group.get(int(gid), [])
        )
        out.append(
            {
                "id": int(gid),
                "name": str(gname),
                "kind": gkind_s,
                "sort_order": int(s_ord or 0),
                "max_current_a": float(max_c if max_c is not None else 50.0),
                "description": str(desc or ""),
                "signals": members,
            }
        )
    return out


def upsert_signal_group(
    db_path: Path,
    name: str,
    max_current_a: float = 50.0,
    description: str = "",
    signals: list[str] | None = None,
    kind: str = "role",
) -> int:
    ensure_catalog_tables(db_path)
    gname = name.strip()
    if not gname:
        raise ValueError("Signal group name is required")
    max_c = max(0.0, float(max_current_a))
    gkind = str(kind or "role").strip().lower() or "role"
    with catalog_connection(db_path) as conn:
        existing_row = conn.execute("SELECT id, sort_order FROM signal_groups WHERE name = ? AND kind = ?", (gname, gkind)).fetchone()
        if existing_row is not None:
            next_ord = int(existing_row[1] or 0)
        else:
            max_ord_row = conn.execute("SELECT COALESCE(MAX(sort_order), 0) FROM signal_groups").fetchone()
            next_ord = int(max_ord_row[0] or 0) + 1
        conn.execute(
            """
            INSERT INTO signal_groups (name, kind, sort_order, max_current_a, description)
            VALUES (?, ?, ?, ?, ?)
            ON CONFLICT(name, kind) DO UPDATE SET
                max_current_a = excluded.max_current_a,
                description = excluded.description
            """,
            (gname, gkind, next_ord, max_c, description.strip()),
        )
        gid = int(conn.execute("SELECT id FROM signal_groups WHERE name = ? AND kind = ?", (gname, gkind)).fetchone()[0])
        if signals is not None:
            for idx_s, sig in enumerate(signals, start=1):
                s_clean = str(sig).strip()
                if s_clean:
                    if gkind == "builder":
                        cur_upd = conn.execute(
                            "UPDATE signal_definitions SET builder_group_id = ? WHERE signal_name = ?",
                            (gid, s_clean),
                        )
                        if cur_upd.rowcount == 0:
                            role_row = conn.execute(
                                "SELECT id, max_current_a FROM signal_groups WHERE kind = 'role' ORDER BY sort_order, id LIMIT 1"
                            ).fetchone()
                            if role_row is not None:
                                r_id, r_max = int(role_row[0]), float(role_row[1] or 50.0)
                                conn.execute(
                                    """
                                    INSERT OR IGNORE INTO signal_definitions (group_id, signal_name, typical_current_a, builder_group_id, sort_order)
                                    VALUES (?, ?, ?, ?, ?)
                                    """,
                                    (r_id, s_clean, round(min(max_c, r_max, 0.25), 2), gid, idx_s),
                                )
                    else:
                        conn.execute(
                            """
                            INSERT OR IGNORE INTO signal_definitions (group_id, signal_name, typical_current_a, sort_order)
                            VALUES (?, ?, ?, ?)
                            """,
                            (gid, s_clean, round(min(max_c, 0.25), 2), idx_s),
                        )
        conn.commit()
    return gid


def _validate_signal_current_in_group(
    conn: sqlite3.Connection,
    group_id: int,
    signal_name: str,
    cur_val: float,
) -> None:
    row = conn.execute(
        "SELECT name, max_current_a FROM signal_groups WHERE id = ?",
        (int(group_id),),
    ).fetchone()
    if row is None:
        return
    gname, max_a = str(row[0]), float(row[1])
    if cur_val > max_a + 1e-6:
        raise ValueError(
            f"Signal '{signal_name}' ({cur_val:g} A) exceeds group '{gname}' max current ({max_a:g} A)."
        )


def add_signal_to_group(
    db_path: Path,
    group_id: int,
    signal_name: str,
    typical_current_a: float = 0.2,
    notes: str = "",
    builder_group_id: int | None = None,
) -> int:
    ensure_catalog_tables(db_path)
    sname = signal_name.strip()
    if not sname:
        raise ValueError("Signal name is required")
    cur_val = max(0.0, float(typical_current_a))
    with catalog_connection(db_path) as conn:
        _validate_signal_current_in_group(conn, int(group_id), sname, cur_val)
        if builder_group_id is not None:
            _validate_signal_current_in_group(conn, int(builder_group_id), sname, cur_val)
        max_ord_row = conn.execute(
            "SELECT COALESCE(MAX(sort_order), 0) FROM signal_definitions WHERE group_id = ?",
            (int(group_id),),
        ).fetchone()
        next_ord = int(max_ord_row[0] or 0) + 1
        conn.execute(
            """
            INSERT INTO signal_definitions (group_id, signal_name, typical_current_a, notes, builder_group_id, sort_order)
            VALUES (?, ?, ?, ?, ?, ?)
            ON CONFLICT(group_id, signal_name) DO UPDATE SET
                typical_current_a = excluded.typical_current_a,
                notes = excluded.notes,
                builder_group_id = COALESCE(excluded.builder_group_id, signal_definitions.builder_group_id)
            """,
            (int(group_id), sname, cur_val, notes.strip(), int(builder_group_id) if builder_group_id is not None else None, next_ord),
        )
        sid = int(
            conn.execute(
                "SELECT id FROM signal_definitions WHERE group_id = ? AND signal_name = ?",
                (int(group_id), sname),
            ).fetchone()[0]
        )
        conn.commit()
    return sid


def update_signal_definition(
    db_path: Path,
    signal_id: int,
    signal_name: str,
    typical_current_a: float,
    notes: str = "",
    builder_group_id: int | None = None,
    update_builder_group: bool = False,
    group_id: int | None = None,
) -> None:
    """Update an existing candidate signal's name, current rating, notes, and optional builder group."""
    ensure_catalog_tables(db_path)
    sname = signal_name.strip()
    if not sname:
        raise ValueError("Signal name is required")
    cur_val = max(0.0, float(typical_current_a))
    with catalog_connection(db_path) as conn:
        existing = conn.execute(
            "SELECT group_id, builder_group_id FROM signal_definitions WHERE id = ?",
            (int(signal_id),),
        ).fetchone()
        if existing is not None:
            target_role_gid = int(group_id) if (group_id is not None and int(group_id) > 0) else int(existing[0])
            _validate_signal_current_in_group(conn, target_role_gid, sname, cur_val)
            effective_bg = (int(builder_group_id) if builder_group_id is not None else None) if update_builder_group else existing[1]
            if effective_bg is not None:
                _validate_signal_current_in_group(conn, int(effective_bg), sname, cur_val)
        else:
            target_role_gid = int(group_id) if (group_id is not None and int(group_id) > 0) else 0
            effective_bg = int(builder_group_id) if (update_builder_group and builder_group_id is not None) else None
        if target_role_gid > 0:
            conn.execute(
                """
                UPDATE signal_definitions
                SET group_id = ?, signal_name = ?, typical_current_a = ?, notes = ?, builder_group_id = ?
                WHERE id = ?
                """,
                (target_role_gid, sname, cur_val, notes.strip(), effective_bg, int(signal_id)),
            )
        else:
            conn.execute(
                """
                UPDATE signal_definitions
                SET signal_name = ?, typical_current_a = ?, notes = ?, builder_group_id = ?
                WHERE id = ?
                """,
                (sname, cur_val, notes.strip(), effective_bg, int(signal_id)),
            )
        conn.commit()


def delete_signal_definition(db_path: Path, signal_id: int) -> None:
    """Delete a candidate signal definition by ID."""
    ensure_catalog_tables(db_path)
    with catalog_connection(db_path) as conn:
        conn.execute("DELETE FROM signal_definitions WHERE id = ?", (int(signal_id),))
        conn.commit()


def delete_signal_group(db_path: Path, group_id: int) -> None:
    """Delete a signal group and its member signal definitions."""
    ensure_catalog_tables(db_path)
    with catalog_connection(db_path) as conn:
        conn.execute("DELETE FROM signal_groups WHERE id = ?", (int(group_id),))
        conn.commit()



def set_signal_builder_group(
    db_path: Path,
    signal_id: int,
    builder_group_id: int | None,
) -> None:
    """Assign (or clear) the Harness Builder group for an existing SSOT signal definition."""
    ensure_catalog_tables(db_path)
    with catalog_connection(db_path) as conn:
        row = conn.execute(
            "SELECT signal_name, typical_current_a FROM signal_definitions WHERE id = ?",
            (int(signal_id),),
        ).fetchone()
        if row is None:
            raise ValueError(f"Signal definition #{signal_id} not found")
        sname, cur_val = str(row[0]), float(row[1] or 0.0)
        b_id_val = int(builder_group_id) if (builder_group_id is not None and int(builder_group_id) > 0) else None
        if b_id_val is not None:
            _validate_signal_current_in_group(conn, b_id_val, sname, cur_val)
        conn.execute(
            "UPDATE signal_definitions SET builder_group_id = ? WHERE id = ?",
            (b_id_val, int(signal_id)),
        )
        conn.commit()

