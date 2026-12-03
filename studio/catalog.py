"""SQLite catalog schema and lookup helpers for connectors, wires, and signal groups."""

from __future__ import annotations

from contextlib import contextmanager
import json
import os
from pathlib import Path
import sqlite3
from typing import Any, Iterator, Sequence

from studio.harness import ConnectorSpec, WireSpec, build_image_data_uri, configure_sqlite_connection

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
    configure_sqlite_connection(conn)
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
                image_mime TEXT NOT NULL DEFAULT '',
                has_case INTEGER NOT NULL DEFAULT 0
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
                image_mime TEXT NOT NULL DEFAULT '',
                has_shield INTEGER NOT NULL DEFAULT 0
            )
            """
        )
        conn.execute(
            """
            CREATE TABLE IF NOT EXISTS signal_groups (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                name TEXT NOT NULL UNIQUE,
                sort_order INTEGER NOT NULL DEFAULT 0,
                max_current_a REAL NOT NULL DEFAULT 50.0,
                description TEXT NOT NULL DEFAULT ''
            )
            """
        )
        conn.execute(
            """
            CREATE TABLE IF NOT EXISTS signal_definitions (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                signal_name TEXT NOT NULL UNIQUE,
                typical_current_a REAL NOT NULL DEFAULT 0.1,
                notes TEXT NOT NULL DEFAULT '',
                sort_order INTEGER NOT NULL DEFAULT 0
            )
            """
        )
        conn.execute(
            """
            CREATE TABLE IF NOT EXISTS signal_group_members (
                signal_id INTEGER NOT NULL REFERENCES signal_definitions(id) ON DELETE CASCADE,
                group_id  INTEGER NOT NULL REFERENCES signal_groups(id) ON DELETE CASCADE,
                PRIMARY KEY (signal_id, group_id)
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
    has_case: bool = False,
    allow_update: bool = True,
) -> int:
    pn = part_number.strip()
    if connector_id is not None and not allow_update:
        raise ValueError("Only admins can update existing connectors.")
    if connector_id is None and not allow_update:
        if conn.execute("SELECT id FROM connectors WHERE part_number = ?", (pn,)).fetchone() is not None:
            raise ValueError(f"Connector Part Number '{pn}' already exists; only admins can update existing connectors.")
    alts = parse_alt_part_numbers(alt_part_numbers)
    alts_json = json.dumps(alts)
    pins_json = json.dumps(pins)
    cur_rating = max(0.0, float(rated_current_a))
    has_case_int = 1 if has_case else 0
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
                    image_mime = ?,
                    has_case = ?
                WHERE id = ?
                """,
                (pn, alts_json, name, conn_type, subtype, len(pins), pins_json, cur_rating, img_val, db_blob, mime_val, has_case_int, int(connector_id)),
            )
        except sqlite3.IntegrityError as exc:
            raise ValueError(f"Connector Part Number '{pn}' already exists on another record.") from exc
        if cur.rowcount > 0:
            return int(connector_id)

    conn.execute(
        """
        INSERT INTO connectors (part_number, alt_part_numbers_json, name, conn_type, subtype, pin_count, pins_json, rated_current_a, image_path, image_blob, image_mime, has_case)
        VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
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
            image_mime = excluded.image_mime,
            has_case = excluded.has_case
        """,
        (pn, alts_json, name, conn_type, subtype, len(pins), pins_json, cur_rating, img_val, db_blob, mime_val, has_case_int),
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
    has_shield: bool = False,
    allow_update: bool = True,
) -> int:
    pn = part_number.strip()
    if wire_id is not None and not allow_update:
        raise ValueError("Only admins can update existing wires.")
    if wire_id is None and not allow_update:
        if conn.execute("SELECT id FROM wires WHERE part_number = ?", (pn,)).fetchone() is not None:
            raise ValueError(f"Wire Part Number '{pn}' already exists; only admins can update existing wires.")
    alts = parse_alt_part_numbers(alt_part_numbers)
    alts_json = json.dumps(alts)
    cols_json = json.dumps(colors)
    cur_rating = max(0.0, float(rated_current_a))
    has_shield_int = 1 if has_shield else 0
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
                    image_mime = ?,
                    has_shield = ?
                WHERE id = ?
                """,
                (pn, alts_json, name, gauge, wire_type, cols_json, cur_rating, img_val, db_blob, mime_val, has_shield_int, int(wire_id)),
            )
        except sqlite3.IntegrityError as exc:
            raise ValueError(f"Wire Part Number '{pn}' already exists on another record.") from exc
        if cur.rowcount > 0:
            return int(wire_id)

    conn.execute(
        """
        INSERT INTO wires (part_number, alt_part_numbers_json, name, gauge, wire_type, colors_json, rated_current_a, image_path, image_blob, image_mime, has_shield)
        VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
        ON CONFLICT(part_number) DO UPDATE SET
            alt_part_numbers_json = excluded.alt_part_numbers_json,
            name = excluded.name,
            gauge = excluded.gauge,
            wire_type = excluded.wire_type,
            colors_json = excluded.colors_json,
            rated_current_a = excluded.rated_current_a,
            image_path = excluded.image_path,
            image_blob = excluded.image_blob,
            image_mime = excluded.image_mime,
            has_shield = excluded.has_shield
        """,
        (pn, alts_json, name, gauge, wire_type, cols_json, cur_rating, img_val, db_blob, mime_val, has_shield_int),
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
            SELECT id, part_number, alt_part_numbers_json, name, conn_type, subtype, pin_count, pins_json, rated_current_a, image_path, image_blob, image_mime, has_case
            FROM connectors ORDER BY id
            """
        ).fetchall()
        w_rows = conn.execute(
            """
            SELECT id, part_number, alt_part_numbers_json, name, gauge, wire_type, colors_json, rated_current_a, image_path, image_blob, image_mime, has_shield
            FROM wires ORDER BY id
            """
        ).fetchall()

    conns: dict[int, ConnectorSpec] = {}
    for cid, pn, alts_json, name, ctype, sub, pcnt, pjson, cur_a, img_p, img_b, img_m, has_case_v in c_rows:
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
            has_case=bool(has_case_v),
        )

    wires: dict[int, WireSpec] = {}
    for wid, pn, alts_json, name, gauge, wtype, cols_json, cur_a, img_p, img_b, img_m, has_shld_v in w_rows:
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
            has_shield=bool(has_shld_v),
        )
    return conns, wires


def _load_signals_and_groups_conn(
    conn: sqlite3.Connection,
) -> tuple[list[dict[str, Any]], list[dict[str, Any]]]:
    g_rows = conn.execute(
        "SELECT id, name, sort_order, max_current_a, description FROM signal_groups ORDER BY sort_order, id"
    ).fetchall()
    s_rows = conn.execute(
        "SELECT id, signal_name, typical_current_a, notes, sort_order FROM signal_definitions ORDER BY sort_order, id"
    ).fetchall()
    m_rows = conn.execute("SELECT signal_id, group_id FROM signal_group_members").fetchall()

    group_order_idx = {int(gid): idx for idx, (gid, *_rest) in enumerate(g_rows)}
    group_name_by_id: dict[int, str] = {int(gid): str(gname) for gid, gname, *_ in g_rows}

    gids_by_sig: dict[int, list[int]] = {}
    for sid, gid in m_rows:
        gid_i = int(gid)
        if gid_i in group_name_by_id:
            gids_by_sig.setdefault(int(sid), []).append(gid_i)

    signals_out: list[dict[str, Any]] = []
    sigs_by_group: dict[int, list[dict[str, Any]]] = {}
    for sid, sname, typ_cur, notes, s_ord in s_rows:
        sid_i = int(sid)
        member_gids = sorted(set(gids_by_sig.get(sid_i, [])), key=lambda g: group_order_idx.get(g, 999999))
        member_gnames = [group_name_by_id[g] for g in member_gids]
        sig_dict = {
            "id": sid_i,
            "group_ids": member_gids,
            "group_names": member_gnames,
            "signal_name": str(sname),
            "typical_current_a": float(typ_cur if typ_cur is not None else 0.1),
            "notes": str(notes or ""),
            "sort_order": int(s_ord or 0),
        }
        signals_out.append(sig_dict)
        for gid_m in member_gids:
            sigs_by_group.setdefault(gid_m, []).append(sig_dict)

    groups_out = [
        {
            "id": int(gid),
            "name": str(gname),
            "sort_order": int(s_ord or 0),
            "max_current_a": float(max_c if max_c is not None else 50.0),
            "description": str(desc or ""),
            "signals": sigs_by_group.get(int(gid), []),
        }
        for gid, gname, s_ord, max_c, desc in g_rows
    ]
    return groups_out, signals_out


def load_signal_groups(db_path: Path = DEFAULT_DB_PATH) -> list[dict[str, Any]]:
    """Load all signal groups and their member signals (many-to-many via signal_group_members)."""
    ensure_catalog_tables(db_path)
    with catalog_connection(db_path) as conn:
        groups_out, _signals_out = _load_signals_and_groups_conn(conn)
    return groups_out


def load_signal_definitions(db_path: Path = DEFAULT_DB_PATH) -> list[dict[str, Any]]:
    """Load all canonical signal definitions along with their assigned group_ids and group_names."""
    ensure_catalog_tables(db_path)
    with catalog_connection(db_path) as conn:
        _groups_out, signals_out = _load_signals_and_groups_conn(conn)
    return signals_out


def upsert_signal_group(
    db_path: Path,
    name: str,
    max_current_a: float = 50.0,
    description: str = "",
    signals: list[str] | None = None,
    group_id: int | None = None,
    *,
    allow_update: bool = True,
) -> int:
    """Create or update a signal group (renaming cleanly when group_id is provided)."""
    ensure_catalog_tables(db_path)
    gname = name.strip()
    if not gname:
        raise ValueError("Signal group name is required")
    max_c = max(0.0, float(max_current_a))
    desc_s = description.strip()
    if group_id is not None and not allow_update:
        raise ValueError("Only admins can update existing signal groups.")

    with catalog_connection(db_path) as conn:
        if group_id is not None:
            dup = conn.execute(
                "SELECT id FROM signal_groups WHERE LOWER(name) = LOWER(?) AND id != ?",
                (gname, int(group_id)),
            ).fetchone()
            if dup is not None:
                raise ValueError(f"Signal group '{gname}' already exists.")
            cur = conn.execute(
                "UPDATE signal_groups SET name = ?, max_current_a = ?, description = ? WHERE id = ?",
                (gname, max_c, desc_s, int(group_id)),
            )
            if cur.rowcount == 0:
                raise ValueError(f"Signal group #{group_id} not found.")
            gid = int(group_id)
        else:
            existing_row = conn.execute(
                "SELECT id FROM signal_groups WHERE LOWER(name) = LOWER(?)",
                (gname,),
            ).fetchone()
            if existing_row is not None:
                if not allow_update:
                    raise ValueError(f"Signal group '{gname}' already exists; only admins can update existing groups.")
                gid = int(existing_row[0])
                conn.execute(
                    "UPDATE signal_groups SET name = ?, max_current_a = ?, description = ? WHERE id = ?",
                    (gname, max_c, desc_s, gid),
                )
            else:
                max_ord_row = conn.execute("SELECT COALESCE(MAX(sort_order), 0) FROM signal_groups").fetchone()
                next_ord = int(max_ord_row[0] or 0) + 1
                cur = conn.execute(
                    "INSERT INTO signal_groups (name, sort_order, max_current_a, description) VALUES (?, ?, ?, ?)",
                    (gname, next_ord, max_c, desc_s),
                )
                gid = int(cur.lastrowid)

        if signals is not None:
            for idx_s, sig in enumerate(signals, start=1):
                s_clean = str(sig).strip()
                if not s_clean:
                    continue
                ex_sig = conn.execute(
                    "SELECT id FROM signal_definitions WHERE signal_name = ?",
                    (s_clean,),
                ).fetchone()
                if ex_sig is not None:
                    sid = int(ex_sig[0])
                else:
                    cur_s = conn.execute(
                        "INSERT INTO signal_definitions (signal_name, typical_current_a, sort_order) VALUES (?, ?, ?)",
                        (s_clean, round(min(max_c, 0.25), 2), idx_s),
                    )
                    sid = int(cur_s.lastrowid)
                conn.execute(
                    "INSERT OR IGNORE INTO signal_group_members (signal_id, group_id) VALUES (?, ?)",
                    (sid, gid),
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


def _normalize_group_id_list(
    group_id: int | None,
    group_ids: Sequence[int] | None,
) -> list[int]:
    raw: list[int] = []
    if group_ids is not None:
        for g in group_ids:
            try:
                gi = int(g)
                if gi > 0 and gi not in raw:
                    raw.append(gi)
            except (TypeError, ValueError):
                continue
    if group_id is not None:
        try:
            gi = int(group_id)
            if gi > 0 and gi not in raw:
                raw.insert(0, gi)
        except (TypeError, ValueError):
            pass
    return raw


def add_signal_to_group(
    db_path: Path,
    group_id: int | None,
    signal_name: str,
    typical_current_a: float = 0.2,
    notes: str = "",
    *,
    group_ids: Sequence[int] | None = None,
    allow_update: bool = True,
) -> int:
    """Create a canonical signal and assign it to one or more groups."""
    ensure_catalog_tables(db_path)
    sname = signal_name.strip()
    if not sname:
        raise ValueError("Signal name is required")
    target_gids = _normalize_group_id_list(group_id, group_ids)
    if not target_gids:
        raise ValueError("Select at least one Signal Group.")
    cur_val = max(0.0, float(typical_current_a))
    with catalog_connection(db_path) as conn:
        for gid in target_gids:
            _validate_signal_current_in_group(conn, gid, sname, cur_val)
        existing = conn.execute(
            "SELECT id FROM signal_definitions WHERE signal_name = ?",
            (sname,),
        ).fetchone()
        if existing is not None:
            if not allow_update:
                raise ValueError(f"Signal '{sname}' already exists; only admins can update existing signals.")
            sid = int(existing[0])
            conn.execute(
                "UPDATE signal_definitions SET typical_current_a = ?, notes = ? WHERE id = ?",
                (cur_val, notes.strip(), sid),
            )
        else:
            max_ord_row = conn.execute("SELECT COALESCE(MAX(sort_order), 0) FROM signal_definitions").fetchone()
            next_ord = int(max_ord_row[0] or 0) + 1
            cur_s = conn.execute(
                "INSERT INTO signal_definitions (signal_name, typical_current_a, notes, sort_order) VALUES (?, ?, ?, ?)",
                (sname, cur_val, notes.strip(), next_ord),
            )
            sid = int(cur_s.lastrowid)
        for gid in target_gids:
            conn.execute(
                "INSERT OR IGNORE INTO signal_group_members (signal_id, group_id) VALUES (?, ?)",
                (sid, gid),
            )
        conn.commit()
    return sid


def update_signal_definition(
    db_path: Path,
    signal_id: int,
    signal_name: str,
    typical_current_a: float,
    notes: str = "",
    group_id: int | None = None,
    *,
    group_ids: Sequence[int] | None = None,
) -> None:
    """Update an existing signal's name, current rating, notes, and group memberships."""
    ensure_catalog_tables(db_path)
    sname = signal_name.strip()
    if not sname:
        raise ValueError("Signal name is required")
    cur_val = max(0.0, float(typical_current_a))
    with catalog_connection(db_path) as conn:
        existing = conn.execute(
            "SELECT id FROM signal_definitions WHERE id = ?",
            (int(signal_id),),
        ).fetchone()
        if existing is None:
            raise ValueError(f"Signal definition #{signal_id} not found.")

        dup = conn.execute(
            "SELECT id FROM signal_definitions WHERE signal_name = ? AND id != ?",
            (sname, int(signal_id)),
        ).fetchone()
        if dup is not None:
            raise ValueError(f"Signal '{sname}' already exists.")

        if group_ids is not None or group_id is not None:
            target_gids = _normalize_group_id_list(group_id, group_ids)
            if not target_gids:
                raise ValueError("Select at least one Signal Group.")
        else:
            target_gids = [
                int(r[0])
                for r in conn.execute(
                    "SELECT group_id FROM signal_group_members WHERE signal_id = ?",
                    (int(signal_id),),
                ).fetchall()
            ]

        for gid in target_gids:
            _validate_signal_current_in_group(conn, gid, sname, cur_val)

        conn.execute(
            "UPDATE signal_definitions SET signal_name = ?, typical_current_a = ?, notes = ? WHERE id = ?",
            (sname, cur_val, notes.strip(), int(signal_id)),
        )
        conn.execute("DELETE FROM signal_group_members WHERE signal_id = ?", (int(signal_id),))
        for gid in target_gids:
            conn.execute(
                "INSERT OR IGNORE INTO signal_group_members (signal_id, group_id) VALUES (?, ?)",
                (int(signal_id), gid),
            )
        conn.commit()


def delete_signal_definition(db_path: Path, signal_id: int) -> None:
    """Delete a signal definition and all its group memberships by ID."""
    ensure_catalog_tables(db_path)
    with catalog_connection(db_path) as conn:
        conn.execute("DELETE FROM signal_definitions WHERE id = ?", (int(signal_id),))
        conn.commit()


def delete_signal_group(db_path: Path, group_id: int) -> None:
    """Delete a signal group and prune signals that have no remaining group memberships."""
    ensure_catalog_tables(db_path)
    with catalog_connection(db_path) as conn:
        conn.execute("DELETE FROM signal_groups WHERE id = ?", (int(group_id),))
        conn.execute(
            "DELETE FROM signal_definitions WHERE id NOT IN (SELECT DISTINCT signal_id FROM signal_group_members)"
        )
        conn.commit()
