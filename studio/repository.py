"""SQLite connection/transaction helpers, bounded DDL schema caching, and HarnessRepository."""

from __future__ import annotations

from contextlib import contextmanager
import os
from pathlib import Path
import sqlite3
import struct
import threading
from typing import Any, Iterator, Sequence

from studio.images import sanitize_image_mime
from studio.models import (
    DEFAULT_DIAGRAM_RENDERER,
    EndpointRole,
    Harness,
    HarnessBundle,
    HarnessCable,
    HarnessConnection,
    HarnessEndpoint,
    HarnessImage,
    HarnessStage,
    HarnessStatus,
    HarnessType,
    canonical_drawing_base,
    extract_drawing_seq,
    format_type_stage_drawing_number,
    is_template_cat_or_dwg,
    next_revision_label,
    normalize_alpha_revision,
    normalize_diagram_renderer,
    normalize_harness_status,
    strip_revision_suffix,
)

SCHEMA_SQL = """
PRAGMA foreign_keys = ON;

CREATE TABLE IF NOT EXISTS harnesses (
    id          INTEGER PRIMARY KEY AUTOINCREMENT,
    dwg_no      TEXT NOT NULL UNIQUE,
    title       TEXT NOT NULL,
    rev           TEXT NOT NULL DEFAULT 'A',
    status        TEXT NOT NULL DEFAULT 'draft',
    legacy_pn     TEXT NOT NULL DEFAULT '',
    external_link TEXT NOT NULL DEFAULT '',
    cat_l1        TEXT NOT NULL DEFAULT 'Standard',
    cat_l2        TEXT NOT NULL DEFAULT 'Production',
    length_m    REAL NOT NULL DEFAULT 0.50,
    tol_m       REAL NOT NULL DEFAULT 0.05,
    notes                 TEXT NOT NULL DEFAULT '',
    hide_unconnected_pins INTEGER NOT NULL DEFAULT 0,
    diagram_renderer      TEXT NOT NULL DEFAULT 'builtin',
    updated_at            TEXT NOT NULL DEFAULT (datetime('now'))
);

CREATE TABLE IF NOT EXISTS harness_endpoints (
    id            INTEGER PRIMARY KEY AUTOINCREMENT,
    harness_id    INTEGER NOT NULL REFERENCES harnesses(id) ON DELETE CASCADE,
    designator    TEXT NOT NULL,
    connector_id  INTEGER NOT NULL REFERENCES connectors(id),
    role          TEXT NOT NULL DEFAULT 'endpoint',
    sort_order    INTEGER NOT NULL DEFAULT 0,
    UNIQUE(harness_id, designator)
);

CREATE TABLE IF NOT EXISTS harness_cables (
    id            INTEGER PRIMARY KEY AUTOINCREMENT,
    harness_id    INTEGER NOT NULL REFERENCES harnesses(id) ON DELETE CASCADE,
    cable_key     TEXT NOT NULL,
    wire_id       INTEGER NOT NULL REFERENCES wires(id),
    length_m      REAL,
    sort_order    INTEGER NOT NULL DEFAULT 0,
    UNIQUE(harness_id, cable_key)
);

CREATE TABLE IF NOT EXISTS harness_connections (
    id                INTEGER PRIMARY KEY AUTOINCREMENT,
    harness_id        INTEGER NOT NULL REFERENCES harnesses(id) ON DELETE CASCADE,
    seq               INTEGER NOT NULL,
    signal_name       TEXT NOT NULL DEFAULT '',
    from_endpoint     TEXT NOT NULL,
    from_pin          TEXT NOT NULL,
    cable_key         TEXT NOT NULL DEFAULT '',
    cable_core        TEXT NOT NULL DEFAULT '',
    to_endpoint       TEXT NOT NULL DEFAULT '',
    to_pin            TEXT NOT NULL DEFAULT '',
    resistor_ohm      REAL,
    resistor_tol_pct  REAL,
    resistor_power_w  REAL,
    resistor_pn       TEXT NOT NULL DEFAULT '',
    UNIQUE(harness_id, seq)
);

CREATE TABLE IF NOT EXISTS harness_images (
    id          INTEGER PRIMARY KEY AUTOINCREMENT,
    harness_id  INTEGER NOT NULL REFERENCES harnesses(id) ON DELETE CASCADE,
    image_path  TEXT NOT NULL DEFAULT '',
    image_mime  TEXT NOT NULL DEFAULT '',
    image_blob  BLOB NOT NULL,
    caption     TEXT NOT NULL DEFAULT '',
    sort_order  INTEGER NOT NULL DEFAULT 0
);

CREATE INDEX IF NOT EXISTS idx_conn_harness_seq ON harness_connections(harness_id, seq);
CREATE INDEX IF NOT EXISTS idx_harness_images_hid ON harness_images(harness_id, sort_order, id);
"""


def configure_sqlite_connection(conn: sqlite3.Connection) -> None:
    """Apply production SQLite PRAGMAs (WAL, NORMAL sync, foreign keys, 5s busy timeout)."""
    conn.execute("PRAGMA journal_mode = WAL;")
    conn.execute("PRAGMA synchronous = NORMAL;")
    conn.execute("PRAGMA foreign_keys = ON;")
    conn.execute("PRAGMA busy_timeout = 5000;")


@contextmanager
def sqlite_transaction(
    db_path: str | Path,
    *,
    immediate: bool = False,
    row_factory: Any = None,
) -> Iterator[sqlite3.Connection]:
    """Open a configured SQLite connection in a managed transaction with clean commit/rollback/close."""
    conn = sqlite3.connect(
        str(db_path),
        timeout=10.0,
        isolation_level=None if immediate else "",
    )
    if row_factory is not None:
        conn.row_factory = row_factory
    configure_sqlite_connection(conn)
    try:
        if immediate:
            conn.execute("BEGIN IMMEDIATE")
        yield conn
        conn.commit()
    except Exception:
        if conn.in_transaction:
            conn.rollback()
        raise
    finally:
        conn.close()


_HARNESS_SCHEMA_LOCK = threading.Lock()
# Maps (resolved_path, st_dev, st_ino) -> last initialized SQLite schema_cookie (bounded per file).
_INITIALIZED_HARNESS_SCHEMAS: dict[tuple[str, int, int], int] = {}


def sqlite_schema_cache_key(db_path: str | Path) -> tuple[str, int, int, int] | None:
    """Return a (resolved_path, dev, ino, schema_cookie) key for initialized on-disk SQLite files, or None."""
    raw = str(db_path or "").strip()
    if not raw or raw == ":memory:" or raw.startswith("file:"):
        return None
    try:
        resolved = Path(raw).expanduser().resolve()
        st = os.stat(resolved)
        if st.st_size < 100:
            return None
        with open(resolved, "rb") as fh:
            hdr = fh.read(44)
    except OSError:
        return None
    if len(hdr) < 44 or not hdr.startswith(b"SQLite format 3\x00"):
        return None
    schema_cookie = struct.unpack(">I", hdr[40:44])[0]
    if schema_cookie <= 0:
        return None
    return (str(resolved), int(st.st_dev), int(st.st_ino), int(schema_cookie))


def clear_harness_schema_cache() -> None:
    """Reset the in-process HarnessRepository DDL initialization cache."""
    with _HARNESS_SCHEMA_LOCK:
        _INITIALIZED_HARNESS_SCHEMAS.clear()


class HarnessRepository:
    """SQLite repository treating relational harness/pin rows as the single source of truth."""

    def __init__(self, db_path: str | Path) -> None:
        self.db_path = str(db_path)
        self._ensure_schema()

    def _ensure_schema(self) -> None:
        key = sqlite_schema_cache_key(self.db_path)
        if key is not None:
            file_id, cookie = key[:3], key[3]
            with _HARNESS_SCHEMA_LOCK:
                if _INITIALIZED_HARNESS_SCHEMAS.get(file_id) == cookie:
                    return
        with self.transaction() as conn:
            conn.executescript(SCHEMA_SQL)
            h_cols = {r["name"] for r in conn.execute("PRAGMA table_info(harnesses)").fetchall()}
            if "diagram_renderer" not in h_cols:
                try:
                    conn.execute(
                        f"ALTER TABLE harnesses ADD COLUMN diagram_renderer TEXT NOT NULL DEFAULT '{DEFAULT_DIAGRAM_RENDERER}'"
                    )
                except sqlite3.OperationalError as exc:
                    if "duplicate column name" not in str(exc).lower():
                        raise
            conn.commit()
            conn.execute("PRAGMA wal_checkpoint(TRUNCATE);")
        post_key = sqlite_schema_cache_key(self.db_path)
        if post_key is not None:
            with _HARNESS_SCHEMA_LOCK:
                _INITIALIZED_HARNESS_SCHEMAS[post_key[:3]] = post_key[3]

    @contextmanager
    def transaction(self, *, immediate: bool = False) -> Iterator[sqlite3.Connection]:
        with sqlite_transaction(self.db_path, immediate=immediate, row_factory=sqlite3.Row) as conn:
            yield conn

    @staticmethod
    def _row_to_harness(r: sqlite3.Row, *, image_count: int | None = None) -> Harness:
        keys = set(r.keys())
        return Harness(
            id=int(r["id"]),
            dwg_no=str(r["dwg_no"]),
            title=str(r["title"]),
            rev=str(r["rev"]),
            status=normalize_harness_status(r["status"]),
            legacy_pn=str(r["legacy_pn"] or ""),
            external_link=str(r["external_link"] or ""),
            cat_l1=HarnessType.parse(r["cat_l1"]).value,
            cat_l2=HarnessStage.parse(r["cat_l2"]).value,
            length_m=float(r["length_m"]),
            tol_m=float(r["tol_m"]),
            notes=str(r["notes"] or ""),
            hide_unconnected_pins=bool(r["hide_unconnected_pins"]),
            diagram_renderer=normalize_diagram_renderer(r["diagram_renderer"]) if "diagram_renderer" in keys else DEFAULT_DIAGRAM_RENDERER,
            updated_at=str(r["updated_at"] or ""),
            image_count=int(image_count or 0),
        )

    @staticmethod
    def _row_to_image(r: sqlite3.Row) -> HarnessImage:
        return HarnessImage(
            id=int(r["id"]),
            harness_id=int(r["harness_id"]),
            image_blob=bytes(r["image_blob"]),
            image_mime=str(r["image_mime"] or ""),
            image_path=str(r["image_path"] or ""),
            caption=str(r["caption"] or ""),
            sort_order=int(r["sort_order"] or 0),
        )

    @staticmethod
    def _row_to_connection(r: sqlite3.Row) -> HarnessConnection:
        return HarnessConnection(
            id=int(r["id"]),
            harness_id=int(r["harness_id"]),
            seq=int(r["seq"]),
            signal_name=str(r["signal_name"] or ""),
            from_endpoint=str(r["from_endpoint"]),
            from_pin=str(r["from_pin"]),
            cable_key=str(r["cable_key"]),
            cable_core=str(r["cable_core"]),
            to_endpoint=str(r["to_endpoint"] or ""),
            to_pin=str(r["to_pin"] or ""),
            resistor_ohm=float(r["resistor_ohm"]) if r["resistor_ohm"] is not None else None,
            resistor_tol_pct=float(r["resistor_tol_pct"]) if r["resistor_tol_pct"] is not None else None,
            resistor_power_w=float(r["resistor_power_w"]) if r["resistor_power_w"] is not None else None,
            resistor_pn=str(r["resistor_pn"] or ""),
        )

    @staticmethod
    def _collect_drawing_numbers_conn(conn: sqlite3.Connection, *, templates_only: bool) -> list[int]:
        rows = conn.execute("SELECT dwg_no, cat_l1 FROM harnesses").fetchall()
        nums: list[int] = []
        for r in rows:
            dwg = str(r["dwg_no"] or "").strip()
            is_tpl = is_template_cat_or_dwg(r["cat_l1"], dwg)
            if is_tpl != templates_only:
                continue
            parsed = extract_drawing_seq(dwg)
            if parsed is not None:
                nums.append(parsed[0])
        return nums

    @classmethod
    def _next_drawing_number_for_type_conn(
        cls,
        conn: sqlite3.Connection,
        *,
        cat_l1: str | HarnessType = HarnessType.STANDARD,
        cat_l2: str | HarnessStage = HarnessStage.PRODUCTION,
        width: int = 4,
    ) -> str:
        norm_t = HarnessType.parse(cat_l1)
        norm_s = HarnessStage.parse(cat_l2)
        if norm_t == HarnessType.TEMPLATE:
            used_nums = {
                n for n in cls._collect_drawing_numbers_conn(conn, templates_only=True) if 1 <= n < 1000
            }
            for candidate in range(1, 1000):
                if candidate not in used_nums:
                    return format_type_stage_drawing_number(norm_t, norm_s, candidate, width=width)
            raise ValueError("Exhausted template drawing numbers (< 1000)")
        used_nums = {
            n for n in cls._collect_drawing_numbers_conn(conn, templates_only=False) if n >= 1000
        }
        candidate = 1000
        while candidate in used_nums:
            candidate += 1
        return format_type_stage_drawing_number(norm_t, norm_s, candidate, width=width)

    def next_drawing_number(
        self,
        width: int = 4,
        *,
        cat_l1: str | HarnessType = HarnessType.STANDARD,
        cat_l2: str | HarnessStage = HarnessStage.PRODUCTION,
    ) -> str:
        """Compute the lowest unused global standard/custom drawing number (>= 1000; < 1000 are templates)."""
        norm_t = HarnessType.parse(cat_l1)
        if norm_t == HarnessType.TEMPLATE:
            norm_t = HarnessType.STANDARD
        with self.transaction() as conn:
            return self._next_drawing_number_for_type_conn(conn, cat_l1=norm_t, cat_l2=cat_l2, width=width)

    def next_template_drawing_number(
        self,
        width: int = 4,
        *,
        cat_l2: str | HarnessStage = HarnessStage.PRODUCTION,
    ) -> str:
        """Compute the lowest unused template drawing number strictly below 1000 (0001..0999)."""
        with self.transaction() as conn:
            return self._next_drawing_number_for_type_conn(
                conn, cat_l1=HarnessType.TEMPLATE, cat_l2=cat_l2, width=width
            )

    def upsert_harness(self, harness: Harness) -> int:
        with self.transaction() as conn:
            status_val = normalize_harness_status(harness.status).value
            cat_l1_val = HarnessType.parse(harness.cat_l1).value
            cat_l2_val = HarnessStage.parse(harness.cat_l2).value
            legacy_val = str(harness.legacy_pn or "").strip()
            ext_link_val = str(harness.external_link or "").strip()
            hide_nc_int = 1 if harness.hide_unconnected_pins else 0
            renderer_val = normalize_diagram_renderer(harness.diagram_renderer)
            if harness.id is not None:
                conn.execute(
                    """
                    UPDATE harnesses
                    SET dwg_no = ?, title = ?, rev = ?, status = ?, legacy_pn = ?, external_link = ?,
                        cat_l1 = ?, cat_l2 = ?, length_m = ?, tol_m = ?, notes = ?,
                        hide_unconnected_pins = ?, diagram_renderer = ?, updated_at = datetime('now')
                    WHERE id = ?
                    """,
                    (
                        harness.dwg_no,
                        harness.title,
                        harness.rev,
                        status_val,
                        legacy_val,
                        ext_link_val,
                        cat_l1_val,
                        cat_l2_val,
                        harness.length_m,
                        harness.tol_m,
                        harness.notes,
                        hide_nc_int,
                        renderer_val,
                        harness.id,
                    ),
                )
                harness_id = harness.id
            else:
                conn.execute(
                    """
                    INSERT INTO harnesses (
                        dwg_no, title, rev, status, legacy_pn, external_link, cat_l1, cat_l2,
                        length_m, tol_m, notes, hide_unconnected_pins, diagram_renderer
                    )
                    VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                    ON CONFLICT(dwg_no) DO UPDATE SET
                        title = excluded.title,
                        rev = excluded.rev,
                        status = excluded.status,
                        legacy_pn = excluded.legacy_pn,
                        external_link = excluded.external_link,
                        cat_l1 = excluded.cat_l1,
                        cat_l2 = excluded.cat_l2,
                        length_m = excluded.length_m,
                        tol_m = excluded.tol_m,
                        notes = excluded.notes,
                        hide_unconnected_pins = excluded.hide_unconnected_pins,
                        diagram_renderer = excluded.diagram_renderer,
                        updated_at = datetime('now')
                    """,
                    (
                        harness.dwg_no,
                        harness.title,
                        harness.rev,
                        status_val,
                        legacy_val,
                        ext_link_val,
                        cat_l1_val,
                        cat_l2_val,
                        harness.length_m,
                        harness.tol_m,
                        harness.notes,
                        hide_nc_int,
                        renderer_val,
                    ),
                )
                row = conn.execute("SELECT id FROM harnesses WHERE dwg_no = ?", (harness.dwg_no,)).fetchone()
                harness_id = int(row["id"])
            harness.id = harness_id
            return harness_id

    @staticmethod
    def _next_revision_for_base_conn(
        conn: sqlite3.Connection,
        base_dwg: str,
        fallback_rev: str | None = "A",
    ) -> str:
        clean_base = canonical_drawing_base(base_dwg)
        highest_rev = normalize_alpha_revision(fallback_rev, default="") if fallback_rev is not None else ""
        for r_row in conn.execute("SELECT dwg_no, rev FROM harnesses").fetchall():
            if canonical_drawing_base(r_row["dwg_no"]) == clean_base:
                cand_r = normalize_alpha_revision(r_row["rev"], default="")
                if cand_r and (len(cand_r), cand_r) > (len(highest_rev), highest_rev):
                    highest_rev = cand_r
        if not highest_rev:
            return "A"
        return next_revision_label(highest_rev)

    def next_revision_for_base(self, base_dwg: str, fallback_rev: str | None = "A") -> str:
        """Compute the next alphabetic revision label strictly above all existing rows sharing base_dwg."""
        with self.transaction() as conn:
            return self._next_revision_for_base_conn(conn, base_dwg, fallback_rev=fallback_rev)

    def list_harnesses(self) -> list[Harness]:
        with self.transaction() as conn:
            rows = conn.execute(
                """
                SELECT h.*,
                       (SELECT COUNT(*) FROM harness_images hi
                        WHERE hi.harness_id = h.id AND length(hi.image_blob) > 0) AS img_cnt
                FROM harnesses h
                ORDER BY h.id DESC
                """
            ).fetchall()
        return [self._row_to_harness(r, image_count=int(r["img_cnt"] or 0)) for r in rows]

    def connector_ids_by_harness(
        self,
        harness_ids: Sequence[int] | None = None,
    ) -> dict[int, set[int]]:
        """Return {harness_id: {connector_id, ...}} in a single SQL query."""
        params: list[Any] = []
        where_clause = ""
        if harness_ids is not None:
            clean_ids = [int(h) for h in harness_ids]
            if not clean_ids:
                return {}
            placeholders = ",".join("?" for _ in clean_ids)
            where_clause = f"WHERE harness_id IN ({placeholders})"
            params.extend(clean_ids)
        with self.transaction() as conn:
            rows = conn.execute(
                f"SELECT DISTINCT harness_id, connector_id FROM harness_endpoints {where_clause}",
                params,
            ).fetchall()
        out: dict[int, set[int]] = {}
        for r in rows:
            out.setdefault(int(r["harness_id"]), set()).add(int(r["connector_id"]))
        return out

    def list_harness_images(self, harness_id: int) -> list[HarnessImage]:
        """Return ordered attached images for a harness from harness_images."""
        with self.transaction() as conn:
            rows = conn.execute(
                "SELECT * FROM harness_images WHERE harness_id = ? AND length(image_blob) > 0 ORDER BY sort_order ASC, id ASC",
                (int(harness_id),),
            ).fetchall()
        return [self._row_to_image(r) for r in rows]

    def load_primary_image(self, harness_id: int) -> tuple[Harness, HarnessImage] | None:
        """Load the harness metadata and its primary (first non-empty) attached image."""
        hid = int(harness_id)
        with self.transaction() as conn:
            h_row = conn.execute("SELECT * FROM harnesses WHERE id = ?", (hid,)).fetchone()
            if h_row is None:
                return None
            img_row = conn.execute(
                """
                SELECT * FROM harness_images
                WHERE harness_id = ? AND length(image_blob) > 0
                ORDER BY sort_order ASC, id ASC
                LIMIT 1
                """,
                (hid,),
            ).fetchone()
            if img_row is None:
                return None
            return self._row_to_harness(h_row), self._row_to_image(img_row)

    @staticmethod
    def _clean_image_record(harness_id: int, img: HarnessImage, sort_order: int) -> HarnessImage | None:
        if not img.image_blob:
            return None
        raw = bytes(img.image_blob)
        safe_mime = sanitize_image_mime(raw, str(img.image_mime or ""), strict=False)
        if not safe_mime:
            raise ValueError("Unsupported image format or MIME type.")
        return HarnessImage(
            harness_id=harness_id,
            image_blob=raw,
            image_mime=safe_mime,
            image_path=str(img.image_path or "").strip(),
            caption=str(img.caption or "").strip(),
            sort_order=sort_order,
        )

    @classmethod
    def _insert_images_conn(
        cls,
        conn: sqlite3.Connection,
        hid: int,
        images: Sequence[HarnessImage],
        *,
        start_order: int = 1,
    ) -> list[HarnessImage]:
        cleaned: list[HarnessImage] = []
        next_ord = start_order
        for img in images:
            clean = cls._clean_image_record(hid, img, next_ord)
            if clean is not None:
                cur = conn.execute(
                    """
                    INSERT INTO harness_images (harness_id, image_path, image_mime, image_blob, caption, sort_order)
                    VALUES (?, ?, ?, ?, ?, ?)
                    """,
                    (hid, clean.image_path, clean.image_mime, clean.image_blob, clean.caption, clean.sort_order),
                )
                clean.id = int(cur.lastrowid) if cur.lastrowid is not None else None
                cleaned.append(clean)
                next_ord += 1
        return cleaned

    @staticmethod
    def _insert_connections_conn(
        conn: sqlite3.Connection,
        hid: int,
        rows: Sequence[HarnessConnection],
    ) -> None:
        for idx, r in enumerate(sorted(rows, key=lambda c: (c.seq, c.id or 0)), start=1):
            conn.execute(
                """
                INSERT INTO harness_connections (
                    harness_id, seq, signal_name, from_endpoint, from_pin,
                    cable_key, cable_core, to_endpoint, to_pin,
                    resistor_ohm, resistor_tol_pct, resistor_power_w, resistor_pn
                )
                VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    hid,
                    idx,
                    r.signal_name,
                    r.from_endpoint,
                    str(r.from_pin),
                    r.cable_key,
                    str(r.cable_core),
                    r.to_endpoint,
                    str(r.to_pin),
                    r.resistor_ohm,
                    r.resistor_tol_pct,
                    r.resistor_power_w,
                    str(r.resistor_pn or "").strip(),
                ),
            )

    def replace_harness_images(
        self,
        harness_id: int,
        images: Sequence[HarnessImage],
    ) -> list[HarnessImage]:
        """Replace all attached images on a harness inside harness_images."""
        hid = int(harness_id)
        with self.transaction() as conn:
            conn.execute("DELETE FROM harness_images WHERE harness_id = ?", (hid,))
            cleaned = self._insert_images_conn(conn, hid, images)
            conn.execute("UPDATE harnesses SET updated_at = datetime('now') WHERE id = ?", (hid,))
        return cleaned

    def append_harness_images(
        self,
        harness_id: int,
        new_images: Sequence[HarnessImage],
    ) -> list[HarnessImage]:
        """Atomically append new images after existing DB images without overwriting concurrent uploads."""
        hid = int(harness_id)
        with self.transaction(immediate=True) as conn:
            max_ord_row = conn.execute(
                "SELECT COALESCE(MAX(sort_order), 0) AS m FROM harness_images WHERE harness_id = ?",
                (hid,),
            ).fetchone()
            next_ord = int(max_ord_row["m"] or 0) + 1
            cleaned = self._insert_images_conn(conn, hid, new_images, start_order=next_ord)
            if cleaned:
                conn.execute("UPDATE harnesses SET updated_at = datetime('now') WHERE id = ?", (hid,))
            rows = conn.execute(
                "SELECT * FROM harness_images WHERE harness_id = ? AND length(image_blob) > 0 ORDER BY sort_order ASC, id ASC",
                (hid,),
            ).fetchall()
        return [self._row_to_image(r) for r in rows]

    def update_harness_status(self, harness_id: int, status: HarnessStatus | str) -> HarnessStatus | None:
        """Update the lifecycle status of a saved harness in place."""
        new_status = status if isinstance(status, HarnessStatus) else HarnessStatus(str(status).strip().lower())
        with self.transaction() as conn:
            cur = conn.execute(
                "UPDATE harnesses SET status = ?, updated_at = datetime('now') WHERE id = ?",
                (new_status.value, int(harness_id)),
            )
            return new_status if cur.rowcount > 0 else None

    def delete_harness(self, harness_id: int) -> bool:
        """Delete a harness or template drawing (and its cascading endpoints/cables/connections)."""
        with self.transaction() as conn:
            cur = conn.execute("DELETE FROM harnesses WHERE id = ?", (int(harness_id),))
            return int(cur.rowcount or 0) > 0

    def upsert_endpoint(self, endpoint: HarnessEndpoint) -> int:
        role_val = endpoint.role.value if isinstance(endpoint.role, EndpointRole) else str(endpoint.role)
        with self.transaction() as conn:
            conn.execute(
                """
                INSERT INTO harness_endpoints (harness_id, designator, connector_id, role, sort_order)
                VALUES (?, ?, ?, ?, ?)
                ON CONFLICT(harness_id, designator) DO UPDATE SET
                    connector_id = excluded.connector_id,
                    role = excluded.role,
                    sort_order = excluded.sort_order
                """,
                (endpoint.harness_id, endpoint.designator, endpoint.connector_id, role_val, endpoint.sort_order),
            )
            conn.execute("UPDATE harnesses SET updated_at = datetime('now') WHERE id = ?", (endpoint.harness_id,))
            ep_row = conn.execute(
                "SELECT id FROM harness_endpoints WHERE harness_id = ? AND designator = ?",
                (endpoint.harness_id, endpoint.designator),
            ).fetchone()
            ep_id = int(ep_row["id"])
            endpoint.id = ep_id
            return ep_id

    def upsert_cable(self, cable: HarnessCable) -> int:
        with self.transaction() as conn:
            conn.execute(
                """
                INSERT INTO harness_cables (harness_id, cable_key, wire_id, length_m, sort_order)
                VALUES (?, ?, ?, ?, ?)
                ON CONFLICT(harness_id, cable_key) DO UPDATE SET
                    wire_id = excluded.wire_id,
                    length_m = excluded.length_m,
                    sort_order = excluded.sort_order
                """,
                (cable.harness_id, cable.cable_key, cable.wire_id, cable.length_m, cable.sort_order),
            )
            conn.execute("UPDATE harnesses SET updated_at = datetime('now') WHERE id = ?", (cable.harness_id,))
            row = conn.execute(
                "SELECT id FROM harness_cables WHERE harness_id = ? AND cable_key = ?",
                (cable.harness_id, cable.cable_key),
            ).fetchone()
            cab_id = int(row["id"])
            cable.id = cab_id
            return cab_id

    def replace_connections(self, harness_id: int, rows: Sequence[HarnessConnection]) -> list[HarnessConnection]:
        with self.transaction() as conn:
            conn.execute("DELETE FROM harness_connections WHERE harness_id = ?", (harness_id,))
            self._insert_connections_conn(conn, harness_id, rows)
            conn.execute("UPDATE harnesses SET updated_at = datetime('now') WHERE id = ?", (harness_id,))
        return self.list_connections(harness_id)

    def list_connections(self, harness_id: int) -> list[HarnessConnection]:
        with self.transaction() as conn:
            rows = conn.execute(
                """
                SELECT id, harness_id, seq, signal_name, from_endpoint, from_pin,
                       cable_key, cable_core, to_endpoint, to_pin,
                       resistor_ohm, resistor_tol_pct, resistor_power_w, resistor_pn
                FROM harness_connections
                WHERE harness_id = ?
                ORDER BY seq ASC, id ASC
                """,
                (harness_id,),
            ).fetchall()
        return [self._row_to_connection(r) for r in rows]

    def create_bundle(
        self,
        harness: Harness,
        endpoints: Sequence[HarnessEndpoint],
        cables: Sequence[HarnessCable],
        connections: Sequence[HarnessConnection],
        *,
        copy_images_from_id: int | None = None,
        images: Sequence[HarnessImage] = (),
        allocate_new_dwg: bool = False,
        revision_base_dwg: str | None = None,
        revision_fallback_rev: str | None = None,
    ) -> tuple[int, str, str]:
        """Atomically persist a brand-new harness bundle in one IMMEDIATE transaction.

        Never overwrites an existing drawing (strict INSERT). When `allocate_new_dwg=True`
        or `revision_base_dwg` is set, drawing/revision numbering is allocated inside the
        same write lock to eliminate concurrent TOCTOU collisions.
        """
        if copy_images_from_id is not None and any(img.image_blob for img in images):
            raise ValueError("Pass either copy_images_from_id or images, not both.")

        status_val = normalize_harness_status(harness.status).value
        cat_l1_val = HarnessType.parse(harness.cat_l1).value
        cat_l2_val = HarnessStage.parse(harness.cat_l2).value

        with self.transaction(immediate=True) as conn:
            if revision_base_dwg is not None:
                clean_base = strip_revision_suffix(revision_base_dwg)
                rev_val = self._next_revision_for_base_conn(conn, clean_base, fallback_rev=revision_fallback_rev)
                dwg_val = f"{clean_base}-R{rev_val}"
            elif allocate_new_dwg:
                dwg_val = self._next_drawing_number_for_type_conn(conn, cat_l1=cat_l1_val, cat_l2=cat_l2_val)
                rev_val = normalize_alpha_revision(harness.rev, default="A")
            else:
                dwg_val = str(harness.dwg_no or "").strip()
                rev_val = str(harness.rev or "A").strip() or "A"

            try:
                cur = conn.execute(
                    """
                    INSERT INTO harnesses (
                        dwg_no, title, rev, status, legacy_pn, external_link, cat_l1, cat_l2,
                        length_m, tol_m, notes, hide_unconnected_pins, diagram_renderer
                    )
                    VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                    """,
                    (
                        dwg_val,
                        harness.title,
                        rev_val,
                        status_val,
                        str(harness.legacy_pn or "").strip(),
                        str(harness.external_link or "").strip(),
                        cat_l1_val,
                        cat_l2_val,
                        harness.length_m,
                        harness.tol_m,
                        harness.notes,
                        1 if harness.hide_unconnected_pins else 0,
                        normalize_diagram_renderer(harness.diagram_renderer),
                    ),
                )
            except sqlite3.IntegrityError as exc:
                raise ValueError(f"Drawing '{dwg_val}' already exists.") from exc
            new_hid = int(cur.lastrowid)

            if copy_images_from_id is not None:
                src_rows = conn.execute(
                    """
                    SELECT image_path, image_mime, image_blob, caption
                    FROM harness_images
                    WHERE harness_id = ? AND length(image_blob) > 0
                    ORDER BY sort_order ASC, id ASC
                    """,
                    (int(copy_images_from_id),),
                ).fetchall()
                copied_imgs: list[HarnessImage] = []
                for r in src_rows:
                    raw_b = bytes(r["image_blob"])
                    safe_m = sanitize_image_mime(raw_b, str(r["image_mime"] or ""), strict=False)
                    if safe_m:
                        copied_imgs.append(
                            HarnessImage(
                                harness_id=new_hid,
                                image_blob=raw_b,
                                image_mime=safe_m,
                                image_path=str(r["image_path"] or ""),
                                caption=str(r["caption"] or ""),
                            )
                        )
                self._insert_images_conn(conn, new_hid, copied_imgs)
            else:
                self._insert_images_conn(conn, new_hid, images)

            for idx, ep in enumerate(endpoints, start=1):
                role_val = ep.role.value if isinstance(ep.role, EndpointRole) else str(ep.role)
                try:
                    conn.execute(
                        "INSERT INTO harness_endpoints (harness_id, designator, connector_id, role, sort_order) VALUES (?, ?, ?, ?, ?)",
                        (new_hid, ep.designator or f"X{idx}", int(ep.connector_id), role_val, int(ep.sort_order or idx)),
                    )
                except sqlite3.IntegrityError as exc:
                    raise ValueError(
                        f"Invalid or duplicate endpoint '{ep.designator or f'X{idx}'}' (connector_id={ep.connector_id})."
                    ) from exc

            for idx, cab in enumerate(cables, start=1):
                try:
                    conn.execute(
                        "INSERT INTO harness_cables (harness_id, cable_key, wire_id, length_m, sort_order) VALUES (?, ?, ?, ?, ?)",
                        (
                            new_hid,
                            cab.cable_key or f"W{idx}",
                            int(cab.wire_id),
                            float(cab.length_m if cab.length_m is not None else harness.length_m),
                            int(cab.sort_order or idx),
                        ),
                    )
                except sqlite3.IntegrityError as exc:
                    raise ValueError(
                        f"Invalid or duplicate cable '{cab.cable_key or f'W{idx}'}' (wire_id={cab.wire_id})."
                    ) from exc

            self._insert_connections_conn(conn, new_hid, connections)

        harness.id = new_hid
        harness.dwg_no = dwg_val
        harness.rev = rev_val
        return new_hid, dwg_val, rev_val

    def load_bundle(self, harness_id: int) -> HarnessBundle | None:
        hid = int(harness_id)
        with self.transaction() as conn:
            h_row = conn.execute("SELECT * FROM harnesses WHERE id = ?", (hid,)).fetchone()
            if h_row is None:
                return None

            harness = self._row_to_harness(h_row)

            ep_rows = conn.execute(
                "SELECT * FROM harness_endpoints WHERE harness_id = ? ORDER BY sort_order ASC, id ASC",
                (hid,),
            ).fetchall()
            endpoints = [
                HarnessEndpoint(
                    id=int(r["id"]),
                    harness_id=int(r["harness_id"]),
                    designator=str(r["designator"]),
                    connector_id=int(r["connector_id"]),
                    role=EndpointRole(str(r["role"])) if str(r["role"]) in EndpointRole._value2member_map_ else EndpointRole.ENDPOINT,
                    sort_order=int(r["sort_order"]),
                )
                for r in ep_rows
            ]

            cab_rows = conn.execute(
                "SELECT * FROM harness_cables WHERE harness_id = ? ORDER BY sort_order ASC, id ASC",
                (hid,),
            ).fetchall()
            cables = [
                HarnessCable(
                    id=int(cr["id"]),
                    harness_id=int(cr["harness_id"]),
                    cable_key=str(cr["cable_key"]),
                    wire_id=int(cr["wire_id"]),
                    length_m=float(cr["length_m"]) if cr["length_m"] is not None else None,
                    sort_order=int(cr["sort_order"]),
                )
                for cr in cab_rows
            ]

            conn_rows = conn.execute(
                """
                SELECT id, harness_id, seq, signal_name, from_endpoint, from_pin,
                       cable_key, cable_core, to_endpoint, to_pin,
                       resistor_ohm, resistor_tol_pct, resistor_power_w, resistor_pn
                FROM harness_connections
                WHERE harness_id = ?
                ORDER BY seq ASC, id ASC
                """,
                (hid,),
            ).fetchall()
            connections = [self._row_to_connection(r) for r in conn_rows]

            img_rows = conn.execute(
                "SELECT * FROM harness_images WHERE harness_id = ? AND length(image_blob) > 0 ORDER BY sort_order ASC, id ASC",
                (hid,),
            ).fetchall()
            images = [self._row_to_image(r) for r in img_rows]

        harness.image_count = len(images)
        return HarnessBundle(
            harness=harness,
            endpoints=endpoints,
            cables=cables,
            connections=connections,
            images=images,
        )
