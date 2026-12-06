from __future__ import annotations

from contextlib import contextmanager
from dataclasses import dataclass, field
import base64
from enum import Enum
import os
from pathlib import Path
import re
import sqlite3
import struct
import threading
from urllib.parse import quote
import xml.etree.ElementTree as ET
from typing import Any, Iterator, Sequence


class EndpointRole(str, Enum):
    SOURCE = "source"
    ENDPOINT = "endpoint"
    BRANCH = "branch"


class HarnessType(str, Enum):
    STANDARD = "Standard"
    CUSTOM = "Custom"
    TEMPLATE = "Template"

    @property
    def dwg_code(self) -> str:
        return {"Standard": "STD", "Custom": "CC", "Template": "TPL"}[self.value]

    @classmethod
    def parse(cls, val: str | HarnessType | None) -> HarnessType:
        if isinstance(val, cls):
            return val
        raw = str(val or "").strip().lower()
        for item in cls:
            if item.value.lower() == raw:
                return item
        return cls.STANDARD


class HarnessStage(str, Enum):
    PRODUCTION = "Production"
    DEVELOPMENT = "Development"
    TESTING = "Testing"

    @property
    def dwg_code(self) -> str:
        return {"Production": "PROD", "Development": "DEV", "Testing": "LL"}[self.value]

    @classmethod
    def parse(cls, val: str | HarnessStage | None) -> HarnessStage:
        if isinstance(val, cls):
            return val
        raw = str(val or "").strip().lower()
        for item in cls:
            if item.value.lower() == raw:
                return item
        return cls.PRODUCTION


class HarnessStatus(str, Enum):
    DRAFT = "draft"
    REVIEW = "review"
    RELEASED = "released"
    REJECTED = "rejected"


def normalize_harness_status(val: str | HarnessStatus | None) -> HarnessStatus:
    """Normalize a drawing status string/enum to a valid HarnessStatus (default: DRAFT)."""
    if isinstance(val, HarnessStatus):
        return val
    raw = str(val or "").strip().lower()
    for st in HarnessStatus:
        if st.value == raw:
            return st
    return HarnessStatus.DRAFT


class ValidationSeverity(str, Enum):
    ERROR = "error"
    WARNING = "warning"


class ValidationCode(str, Enum):
    MISSING_ENDPOINT = "missing_endpoint"
    DUPLICATE_PIN = "duplicate_pin"
    PIN_OUT_OF_RANGE = "pin_out_of_range"
    MISSING_CABLE = "missing_cable"
    MISSING_TO_PIN = "missing_to_pin"
    INVALID_LOOP = "invalid_loop"
    INVALID_RESISTOR = "invalid_resistor"


@dataclass(slots=True)
class ValidationIssue:
    code: ValidationCode
    severity: ValidationSeverity
    message: str
    seq: int | None = None
    endpoint: str = ""
    pin: str = ""


CASE_PIN_LABEL = "CASE"
SHIELD_CORE_LABEL = "SHLD"


@dataclass(slots=True)
class ConnectorSpec:
    id: int
    name: str
    conn_type: str
    subtype: str
    pin_count: int
    pins: list[str] = field(default_factory=list)
    part_number: str = ""
    alt_part_numbers: list[str] = field(default_factory=list)
    rated_current_a: float = 3.0
    image_path: str = ""
    image_blob: bytes = b""
    image_mime: str = ""
    has_case: bool = False

    def effective_pins(self) -> list[str]:
        """Return ordered pin labels, appending CASE when has_case is enabled."""
        base = [str(p).strip() for p in self.pins if str(p).strip()]
        if not base:
            base = [str(i) for i in range(1, max(0, int(self.pin_count)) + 1)]
        if self.has_case and not any(p.upper() == CASE_PIN_LABEL for p in base):
            base.append(CASE_PIN_LABEL)
        return base


@dataclass(slots=True)
class WireSpec:
    id: int
    name: str
    gauge: str
    colors: list[str] = field(default_factory=list)
    wire_type: str = ""
    part_number: str = ""
    alt_part_numbers: list[str] = field(default_factory=list)
    rated_current_a: float = 3.0
    image_path: str = ""
    image_blob: bytes = b""
    image_mime: str = ""
    has_shield: bool = False

    @property
    def core_count(self) -> int:
        """Return conductor count derived from wire color definitions."""
        return max(1, len(self.colors))



def build_image_data_uri(image_bytes: bytes | bytearray | memoryview | None, mime_type: str = "") -> str:
    """Encode raw image bytes as a data:image/...;base64,... URI for DB/HTML/SVG embedding."""
    if not image_bytes:
        return ""
    raw = bytes(image_bytes)
    if not raw:
        return ""
    mtype = (mime_type or "").strip().lower()
    if not mtype or mtype == "application/octet-stream":
        if raw.startswith(b"\x89PNG\r\n\x1a\n"):
            mtype = "image/png"
        elif raw.startswith(b"\xff\xd8\xff"):
            mtype = "image/jpeg"
        elif raw[:6] in (b"GIF87a", b"GIF89a"):
            mtype = "image/gif"
        elif raw.startswith(b"RIFF") and raw[8:12] == b"WEBP":
            mtype = "image/webp"
        elif b"<svg" in raw[:512].lower():
            mtype = "image/svg+xml"
        else:
            mtype = "image/png"
    elif "/" not in mtype:
        mtype = f"image/{mtype}"
    return f"data:{mtype};base64,{base64.b64encode(raw).decode('ascii')}"


def resolve_image_src(image_path: str = "", image_blob: bytes | bytearray | memoryview | None = None, mime_type: str = "") -> str:
    """Resolve stored image BLOB/data-URI or path/URL into a usable image src string."""
    if image_blob:
        uri = build_image_data_uri(image_blob, mime_type=mime_type)
        if uri:
            return uri
    p = str(image_path or "").strip()
    if not p:
        return ""
    if p.startswith("data:image/"):
        return p
    return p


def _parse_svg_length(raw: str | None) -> float | None:
    if not raw:
        return None
    m = re.match(r"^\s*(\d+(?:\.\d+)?)", str(raw))
    if not m:
        return None
    val = float(m.group(1))
    return val if val > 0 else None


def probe_image_dimensions(
    image_bytes: bytes | bytearray | memoryview | None = None,
    image_path: str = "",
) -> tuple[float, float] | None:
    """Inspect PNG, JPEG, GIF, WEBP, or SVG headers to return intrinsic (width, height) pixels."""
    raw = bytes(image_bytes) if image_bytes else b""
    if not raw and image_path:
        p_str = str(image_path).strip()
        if p_str.startswith("data:image/") and ";base64," in p_str:
            try:
                raw = base64.b64decode(p_str.split(";base64,", 1)[1], validate=False)
            except (ValueError, TypeError):
                raw = b""
    if not raw:
        return None

    # PNG: IHDR width/height at bytes 16..24
    if len(raw) >= 24 and raw.startswith(b"\x89PNG\r\n\x1a\n"):
        w, h = struct.unpack(">II", raw[16:24])
        return (float(w), float(h)) if (w > 0 and h > 0) else None

    # GIF: logical screen width/height at bytes 6..10
    if len(raw) >= 10 and raw[:6] in (b"GIF87a", b"GIF89a"):
        w, h = struct.unpack("<HH", raw[6:10])
        return (float(w), float(h)) if (w > 0 and h > 0) else None

    # WEBP: RIFF....WEBP (VP8 / VP8L / VP8X)
    if len(raw) >= 30 and raw[:4] == b"RIFF" and raw[8:12] == b"WEBP":
        chunk = raw[12:16]
        if chunk == b"VP8 " and raw[23:26] == b"\x9d\x01\x2a":
            w_raw, h_raw = struct.unpack("<HH", raw[26:30])
            w, h = w_raw & 0x3FFF, h_raw & 0x3FFF
            return (float(w), float(h)) if (w > 0 and h > 0) else None
        if chunk == b"VP8L" and len(raw) >= 25:
            bits = struct.unpack("<I", raw[21:25])[0]
            w = (bits & 0x3FFF) + 1
            h = ((bits >> 14) & 0x3FFF) + 1
            return (float(w), float(h)) if (w > 0 and h > 0) else None
        if chunk == b"VP8X" and len(raw) >= 30:
            w = int.from_bytes(raw[24:27], "little") + 1
            h = int.from_bytes(raw[27:30], "little") + 1
            return (float(w), float(h)) if (w > 0 and h > 0) else None

    # JPEG: walk markers until SOF
    if len(raw) >= 4 and raw.startswith(b"\xff\xd8"):
        idx = 2
        n = len(raw)
        sof_markers = {
            0xC0, 0xC1, 0xC2, 0xC3, 0xC5, 0xC6, 0xC7,
            0xC9, 0xCA, 0xCB, 0xCD, 0xCE, 0xCF,
        }
        while idx + 4 <= n:
            while idx < n and raw[idx] == 0xFF:
                idx += 1
            if idx >= n:
                break
            marker = raw[idx]
            idx += 1
            if marker in (0xD8, 0xD9, 0x01) or (0xD0 <= marker <= 0xD7):
                continue
            if idx + 2 > n:
                break
            seg_len = struct.unpack(">H", raw[idx : idx + 2])[0]
            if seg_len < 2 or idx + seg_len > n:
                break
            if marker in sof_markers and seg_len >= 7:
                h, w = struct.unpack(">HH", raw[idx + 3 : idx + 7])
                return (float(w), float(h)) if (w > 0 and h > 0) else None
            idx += seg_len

    # SVG: viewBox or numeric width/height attributes
    head = raw[:2048].lower()
    if b"<svg" in head:
        try:
            root = ET.fromstring(raw)
            vb = (root.attrib.get("viewBox") or root.attrib.get("viewbox") or "").strip()
            if vb:
                parts = re.split(r"[\s,]+", vb)
                if len(parts) == 4:
                    vw, vh = float(parts[2]), float(parts[3])
                    if vw > 0 and vh > 0:
                        return (vw, vh)
            sw = _parse_svg_length(root.attrib.get("width"))
            sh = _parse_svg_length(root.attrib.get("height"))
            if sw and sh:
                return (sw, sh)
        except (ET.ParseError, ValueError):
            pass

    return None





_REV_SUFFIX_RE = r"(?:-R[A-Za-z0-9]+)+$"
_DWG_SEQ_RE = re.compile(r"-(\d+)(?:-R([A-Za-z0-9]+))?$")


def extract_drawing_seq(dwg_no: str | None) -> tuple[int, str] | None:
    """Extract (sequence_number, optional_rev_token) from a canonical drawing number."""
    m = _DWG_SEQ_RE.search(str(dwg_no or "").strip())
    if not m:
        return None
    return int(m.group(1)), str(m.group(2) or "")


def strip_revision_suffix(dwg_no: str | None) -> str:
    """Strip any trailing '-R<rev>' suffix(es) to obtain the canonical base drawing number."""
    raw = str(dwg_no or "").strip()
    return re.sub(_REV_SUFFIX_RE, "", raw) or raw


def canonical_drawing_base(dwg_no: str | None) -> str:
    """Return an uppercase canonical base drawing key without any revision suffix."""
    return strip_revision_suffix(dwg_no).upper()


def format_drawing_rev_label(dwg_no: str | None, rev: str | None) -> str:
    """Format a unified, canonical 'Drawing No' with revision suffix (no redundant '(Rev X)' text)."""
    d = str(dwg_no or "").strip()
    r = str(rev or "").strip()
    if not d:
        return f"R{r}" if r else ""
    if not r:
        return d
    if d.endswith(f"-R{r}"):
        return d
    return f"{d}-R{r}"


_SLUG_UNSAFE_RE = re.compile(r"[^A-Za-z0-9._-]+")


def harness_slug(dwg_no: str, rev: str) -> str:
    """Return a filesystem- and URL-safe '<dwg_no>_<rev>' slug for report and artifact filenames."""
    raw = f"{dwg_no}_{rev}"
    cleaned = _SLUG_UNSAFE_RE.sub("_", raw)
    while ".." in cleaned:
        cleaned = cleaned.replace("..", "_")
    return cleaned.strip("._") or "harness"


def report_filenames_for_harness(harness_id: int | str, dwg_no: str, rev: str) -> tuple[str, str]:
    """Return canonical (atr_filename, mfg_overview_filename) for a harness."""
    slug = f"{harness_id}_{harness_slug(dwg_no, rev)}"
    return f"continuity_{slug}.html", f"mfg_overview_{slug}.html"


def report_urls_for_harness(harness_id: int | str, dwg_no: str, rev: str) -> tuple[str, str]:
    """Return canonical (atr_url, mfg_overview_url) relative paths for a harness."""
    atr_fname, mfg_fname = report_filenames_for_harness(harness_id, dwg_no, rev)
    return f"/reports/{atr_fname}", f"/reports/{mfg_fname}"


def artifact_bundle_filename_for_harness(harness_id: int | str, dwg_no: str, rev: str) -> str:
    """Return canonical downloadable ZIP artifact filename for a harness."""
    return f"artifacts_{harness_id}_{harness_slug(dwg_no, rev)}.zip"


def artifact_bundle_url_for_harness(harness_id: int | str, dwg_no: str, rev: str) -> str:
    """Return canonical relative download URL for a harness ZIP artifact bundle."""
    return f"/reports/{artifact_bundle_filename_for_harness(harness_id, dwg_no, rev)}"


def primary_image_url_for_harness(harness_id: int | str, *, version: str | int = "") -> str:
    """Return canonical on-demand URL for a harness's primary (first) attached image."""
    base = f"/reports/photo_{harness_id}.img"
    ver = str(version or "").strip()
    return f"{base}?v={quote(ver, safe='')}" if ver else base


def format_type_stage_drawing_number(
    cat_l1: str | HarnessType | None,
    cat_l2: str | HarnessStage | None,
    seq_num: int,
    width: int = 4,
) -> str:
    t_code = HarnessType.parse(cat_l1).dwg_code
    s_code = HarnessStage.parse(cat_l2).dwg_code
    return f"{t_code}-{s_code}-{int(seq_num):0{width}d}"


_ALPHA_REV_RE = re.compile(r"^[A-Z]+$")


def normalize_alpha_revision(rev: str | None, *, default: str = "A") -> str:
    """Normalize a revision label to uppercase alphabetic (e.g. 'a' -> 'A', non-alpha -> default)."""
    s = str(rev or "").strip().upper()
    if _ALPHA_REV_RE.match(s):
        return s
    return default


def next_revision_label(rev: str | None) -> str:
    """Increment an alphabetic revision label strictly (A -> B -> ... -> Z -> AA -> AB)."""
    letters = normalize_alpha_revision(rev, default="A")
    chars = list(letters)
    idx = len(chars) - 1
    while idx >= 0:
        if chars[idx] < "Z":
            chars[idx] = chr(ord(chars[idx]) + 1)
            return "".join(chars)
        chars[idx] = "A"
        idx -= 1
    return "A" + "".join(chars)


DEFAULT_LENGTH_TOLERANCE_RATIO = 0.10
HARNESS_EXTERNAL_LINK_BASE_URL_ENV = "HARNESS_EXTERNAL_LINK_BASE_URL"
_FALLBACK_EXTERNAL_LINK_BASE_URL = "https://docs.example.local/"
DEFAULT_EXTERNAL_LINK_BASE_URL = (
    os.environ.get(HARNESS_EXTERNAL_LINK_BASE_URL_ENV, _FALLBACK_EXTERNAL_LINK_BASE_URL).strip()
    or _FALLBACK_EXTERNAL_LINK_BASE_URL
)


def get_external_link_base_url() -> str:
    """Return configured external link base URL from HARNESS_EXTERNAL_LINK_BASE_URL or default."""
    return (
        os.environ.get(HARNESS_EXTERNAL_LINK_BASE_URL_ENV, DEFAULT_EXTERNAL_LINK_BASE_URL).strip()
        or DEFAULT_EXTERNAL_LINK_BASE_URL
    )


def default_length_tolerance_m(length_m: float) -> float:
    """Return the default 10% length tolerance in meters for a given nominal length."""
    return round(max(0.0, float(length_m)) * DEFAULT_LENGTH_TOLERANCE_RATIO, 4)


def resolve_external_link(
    raw_link: str | None,
    *,
    base_url: str | None = None,
) -> str:
    """Resolve an external harness link against HARNESS_EXTERNAL_LINK_BASE_URL / DEFAULT_EXTERNAL_LINK_BASE_URL when relative."""
    val = str(raw_link or "").strip()
    if not val:
        return ""
    low = val.lower()
    if low.startswith(("javascript:", "vbscript:", "data:")):
        return ""
    if low.startswith(("http://", "https://")):
        return val
    eff_base = get_external_link_base_url() if base_url is None else base_url
    base = str(eff_base or "").strip().rstrip("/")
    rel = val.lstrip("/")
    return f"{base}/{rel}" if base else rel


@dataclass(slots=True)
class Harness:
    dwg_no: str
    title: str
    rev: str = "A"
    status: HarnessStatus = HarnessStatus.DRAFT
    legacy_pn: str = ""
    external_link: str = ""
    cat_l1: str = HarnessType.STANDARD.value
    cat_l2: str = HarnessStage.PRODUCTION.value
    length_m: float = 0.50
    tol_m: float = 0.05
    notes: str = ""
    hide_unconnected_pins: bool = False
    updated_at: str = ""
    image_count: int = 0
    id: int | None = None


def is_template_cat_or_dwg(cat_l1: str | None, dwg_no: str | None) -> bool:
    """Return True if a drawing is a template by category or TPL- prefix."""
    return (
        str(cat_l1 or "").strip().lower() == "template"
        or str(dwg_no or "").strip().upper().startswith("TPL-")
    )


def is_viewer_visible_harness(h: Harness) -> bool:
    """Return True when a drawing may be seen by Viewer instances (released non-templates only)."""
    return h.status == HarnessStatus.RELEASED and not is_template_cat_or_dwg(h.cat_l1, h.dwg_no)


@dataclass(slots=True)
class HarnessImage:
    harness_id: int
    image_blob: bytes
    image_mime: str = ""
    image_path: str = ""
    caption: str = ""
    sort_order: int = 0
    id: int | None = None


def filter_newest_revisions(harnesses: Sequence[Harness]) -> list[Harness]:
    """Return only the highest alphabetic revision per canonical base drawing, preserving input order."""
    best_by_base: dict[str, tuple[tuple[int, str, int], int]] = {}
    for idx, h in enumerate(harnesses):
        base_key = canonical_drawing_base(h.dwg_no)
        rev_norm = normalize_alpha_revision(h.rev, default="")
        rank = (len(rev_norm), rev_norm, int(h.id or 0))
        prev = best_by_base.get(base_key)
        if prev is None or rank > prev[0]:
            best_by_base[base_key] = (rank, idx)
    keep_indices = {idx for _rank, idx in best_by_base.values()}
    return [h for idx, h in enumerate(harnesses) if idx in keep_indices]


@dataclass(slots=True)
class HarnessEndpoint:
    harness_id: int
    designator: str
    connector_id: int
    role: EndpointRole = EndpointRole.ENDPOINT
    sort_order: int = 0
    id: int | None = None


@dataclass(slots=True)
class HarnessCable:
    harness_id: int
    cable_key: str
    wire_id: int
    length_m: float | None = None
    sort_order: int = 0
    id: int | None = None


@dataclass(slots=True)
class HarnessConnection:
    harness_id: int
    seq: int
    from_endpoint: str
    from_pin: str
    cable_core: str = ""
    signal_name: str = ""
    cable_key: str = ""
    to_endpoint: str = ""
    to_pin: str = ""
    resistor_ohm: float | None = None
    resistor_tol_pct: float | None = None
    resistor_power_w: float | None = None
    resistor_pn: str = ""
    id: int | None = None

    @property
    def is_loop(self) -> bool:
        """True when this 1:1 connection bridges two pins on the same connector."""
        fe = (self.from_endpoint or "").strip()
        te = (self.to_endpoint or "").strip()
        return bool(fe and te and fe == te)

    @property
    def has_resistor(self) -> bool:
        """True when a positive inline/loop resistance is assigned to this connection."""
        return self.resistor_ohm is not None and float(self.resistor_ohm) > 0.0

    @property
    def has_any_resistor_field(self) -> bool:
        """True when any resistor metadata field is populated on this connection."""
        return (
            self.resistor_ohm is not None
            or self.resistor_tol_pct is not None
            or self.resistor_power_w is not None
            or bool((self.resistor_pn or "").strip())
        )


@dataclass(slots=True)
class ElectricalNet:
    """Connected electrical component produced by Union-Find over active connections (including loops)."""

    nodes: list[tuple[str, str]]
    connections: list[HarnessConnection] = field(default_factory=list)


@dataclass(slots=True)
class HarnessBundle:
    harness: Harness
    endpoints: list[HarnessEndpoint] = field(default_factory=list)
    cables: list[HarnessCable] = field(default_factory=list)
    connections: list[HarnessConnection] = field(default_factory=list)
    images: list[HarnessImage] = field(default_factory=list)


@dataclass(slots=True)
class DraftHarness:
    """In-memory staged builder copy (never mutates persisted SQLite rows until explicitly saved)."""

    bundle: HarnessBundle
    source_harness_id: int | None = None
    dirty: bool = False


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


_RES_SI_RE = re.compile(r"^\s*(\d+(?:\.\d+)?)\s*([kKmMrRΩω]?)\s*(?:[Ωω]|ohm|ohms)?\s*$")
_RES_R_INFIX_RE = re.compile(r"^\s*(\d+)([rRkKmM])(\d+)\s*$")


def parse_resistance_ohm(raw: object) -> float | None:
    """Parse resistance strings like '120', '4.7k', '4k7', '1M', '220R', '0.5 Ω' into ohms."""
    if raw is None:
        return None
    if isinstance(raw, (int, float)):
        return float(raw)
    text = str(raw).strip()
    if not text:
        return None
    m_in = _RES_R_INFIX_RE.match(text)
    if m_in:
        whole, unit, frac = m_in.group(1), m_in.group(2), m_in.group(3)
        val = float(f"{whole}.{frac}")
        mult = {"r": 1.0, "R": 1.0, "k": 1e3, "K": 1e3, "m": 1e-3, "M": 1e6}[unit]
        return val * mult
    m = _RES_SI_RE.match(text)
    if m:
        val = float(m.group(1))
        unit = m.group(2)
        mult = {"": 1.0, "r": 1.0, "R": 1.0, "Ω": 1.0, "ω": 1.0, "k": 1e3, "K": 1e3, "m": 1e-3, "M": 1e6}.get(unit, 1.0)
        return val * mult
    raise ValueError(f"Invalid resistance value {raw!r}; expected e.g. 120, 4.7k, 10k, or 1M.")


def format_resistance_ohm(ohm: float | None) -> str:
    """Format an ohm value into a compact engineering string (e.g., 120 Ω, 4.7 kΩ, 1 MΩ)."""
    if ohm is None:
        return ""
    v = float(ohm)
    if v >= 1e6:
        return f"{v / 1e6:g} MΩ"
    if v >= 1e3:
        return f"{v / 1e3:g} kΩ"
    return f"{v:g} Ω"


def format_resistor_summary(
    ohm: float | None,
    tol_pct: float | None = None,
    power_w: float | None = None,
    part_number: str = "",
) -> str:
    """Format a compact single-line resistor specification for UI badges, SVG labels, and BOM."""
    if ohm is None or float(ohm) <= 0.0:
        return ""
    parts = [format_resistance_ohm(ohm)]
    if tol_pct is not None:
        parts.append(f"±{float(tol_pct):g}%")
    if power_w is not None and float(power_w) > 0.0:
        parts.append(f"{float(power_w):g}W")
    pn = str(part_number or "").strip()
    if pn:
        parts.append(pn)
    return " · ".join(parts)


def pin_sort_key(tok: str) -> tuple[bool, int, str]:
    """Sort numeric pin tokens numerically before alphanumeric tokens."""
    s = str(tok or "").strip()
    return (not s.isdigit(), int(s) if s.isdigit() else 0, s)


def collapse_pin_graph(
    edges: Sequence[tuple[tuple[str, str], tuple[str, str] | None]],
) -> list[list[tuple[str, str]]]:
    """Run deterministic Union-Find over (endpoint, pin) nodes and return ordered components."""
    parent: dict[tuple[str, str], tuple[str, str]] = {}
    order: list[tuple[str, str]] = []

    def _register(node: tuple[str, str]) -> None:
        if node not in parent:
            parent[node] = node
            order.append(node)

    def _find(node: tuple[str, str]) -> tuple[str, str]:
        while parent[node] != node:
            parent[node] = parent[parent[node]]
            node = parent[node]
        return node

    def _union(a: tuple[str, str], b: tuple[str, str]) -> None:
        ra, rb = _find(a), _find(b)
        if ra != rb:
            parent[rb] = ra

    for n1, n2 in edges:
        if not n1[0] or not n1[1]:
            continue
        _register(n1)
        if n2 is not None and n2[0] and n2[1]:
            _register(n2)
            _union(n1, n2)

    comp_order: list[tuple[str, str]] = []
    comp_nodes: dict[tuple[str, str], list[tuple[str, str]]] = {}
    for node in order:
        root = _find(node)
        if root not in comp_nodes:
            comp_order.append(root)
            comp_nodes[root] = []
        comp_nodes[root].append(node)
    return [comp_nodes[r] for r in comp_order]


def pin_signal_lookup(bundle: HarnessBundle) -> dict[tuple[str, str], str]:
    """Derive {(endpoint_designator, pin_num): signal_name} directly from bundle connections."""
    out: dict[tuple[str, str], str] = {}
    for cn in sorted(bundle.connections, key=lambda r: (r.seq, r.id or 0)):
        sig = normalize_signal_label(cn.signal_name)
        if not sig:
            continue
        fe = (cn.from_endpoint or "").strip()
        fp = str(cn.from_pin or "").strip()
        te = (cn.to_endpoint or "").strip()
        tp = str(cn.to_pin or "").strip()
        if fe and fp:
            out.setdefault((fe, fp), sig)
        if te and tp:
            out.setdefault((te, tp), sig)
    return out


def build_electrical_nets(bundle: HarnessBundle) -> list[ElectricalNet]:
    """Build DC-coupled electrical nets across all connections (wires, loops, and resistors)."""
    active_conns = sorted(bundle.connections, key=lambda x: (x.seq, x.id or 0))

    edges: list[tuple[tuple[str, str], tuple[str, str] | None]] = []
    conn_anchors: list[tuple[HarnessConnection, tuple[str, str]]] = []
    for row in active_conns:
        fe = (row.from_endpoint or "").strip()
        fp = str(row.from_pin or "").strip()
        te = (row.to_endpoint or "").strip()
        tp = str(row.to_pin or "").strip()
        if not fe or not fp:
            continue
        n1 = (fe, fp)
        n2 = (te, tp) if (te and tp) else None
        edges.append((n1, n2))
        conn_anchors.append((row, n1))

    components = collapse_pin_graph(edges)
    node_to_net: dict[tuple[str, str], ElectricalNet] = {}
    nets: list[ElectricalNet] = []
    for comp in components:
        net = ElectricalNet(nodes=list(comp))
        nets.append(net)
        for node in comp:
            node_to_net[node] = net

    for row, anchor in conn_anchors:
        net = node_to_net.get(anchor)
        if net is not None:
            net.connections.append(row)

    return nets


def validate_harness_bundle(
    bundle: HarnessBundle,
    connectors_by_id: dict[int, ConnectorSpec],
    wires_by_id: dict[int, WireSpec] | None = None,
) -> list[ValidationIssue]:
    """Validate a HarnessBundle for missing endpoints, out-of-range pins, cables, and 1:1 loops."""
    issues: list[ValidationIssue] = []
    ep_by_desig: dict[str, HarnessEndpoint] = {ep.designator: ep for ep in bundle.endpoints}
    cable_keys: set[str] = {c.cable_key for c in bundle.cables}
    allowed_pins_by_desig: dict[str, set[str]] = {}

    for desig, ep in ep_by_desig.items():
        spec = connectors_by_id.get(ep.connector_id)
        if spec is None:
            issues.append(
                ValidationIssue(
                    code=ValidationCode.MISSING_ENDPOINT,
                    severity=ValidationSeverity.ERROR,
                    message=f"Endpoint {desig} references unknown connector_id={ep.connector_id}.",
                    endpoint=desig,
                )
            )
            continue
        allowed_pins_by_desig[desig] = {str(p).strip() for p in spec.effective_pins()}

    for row in sorted(bundle.connections, key=lambda r: (r.seq, r.id or 0)):

        fe = (row.from_endpoint or "").strip()
        fp = str(row.from_pin or "").strip()
        ck = (row.cable_key or "").strip()
        te = (row.to_endpoint or "").strip()
        tp = str(row.to_pin or "").strip()

        if not fe or fe not in ep_by_desig:
            issues.append(
                ValidationIssue(
                    code=ValidationCode.MISSING_ENDPOINT,
                    severity=ValidationSeverity.ERROR,
                    message=f"Row #{row.seq}: source endpoint '{fe or '<empty>'}' is missing from harness endpoints.",
                    seq=row.seq,
                    endpoint=fe,
                    pin=fp,
                )
            )
        elif not fp:
            issues.append(
                ValidationIssue(
                    code=ValidationCode.PIN_OUT_OF_RANGE,
                    severity=ValidationSeverity.ERROR,
                    message=f"Row #{row.seq}: source endpoint '{fe}' requires a source pin.",
                    seq=row.seq,
                    endpoint=fe,
                )
            )
        elif fe in allowed_pins_by_desig and fp not in allowed_pins_by_desig[fe]:
            issues.append(
                ValidationIssue(
                    code=ValidationCode.PIN_OUT_OF_RANGE,
                    severity=ValidationSeverity.ERROR,
                    message=f"Row #{row.seq}: pin '{fp}' is out of range for endpoint {fe}.",
                    seq=row.seq,
                    endpoint=fe,
                    pin=fp,
                )
            )

        if ck:
            if ck not in cable_keys:
                issues.append(
                    ValidationIssue(
                        code=ValidationCode.MISSING_CABLE,
                        severity=ValidationSeverity.ERROR,
                        message=f"Row #{row.seq}: cable '{ck}' is not defined in harness cables.",
                        seq=row.seq,
                        endpoint=ck,
                    )
                )
            elif wires_by_id is not None:
                cab_obj = next((c for c in bundle.cables if c.cable_key == ck), None)
                if cab_obj is not None and cab_obj.wire_id not in wires_by_id:
                    issues.append(
                        ValidationIssue(
                            code=ValidationCode.MISSING_CABLE,
                            severity=ValidationSeverity.ERROR,
                            message=f"Row #{row.seq}: cable '{ck}' references missing wire_id={cab_obj.wire_id}.",
                            seq=row.seq,
                            endpoint=ck,
                        )
                    )

        if te:
            if te not in ep_by_desig:
                issues.append(
                    ValidationIssue(
                        code=ValidationCode.MISSING_ENDPOINT,
                        severity=ValidationSeverity.ERROR,
                        message=f"Row #{row.seq}: target endpoint '{te}' is missing from harness endpoints.",
                        seq=row.seq,
                        endpoint=te,
                        pin=tp,
                    )
                )
            elif not tp:
                issues.append(
                    ValidationIssue(
                        code=ValidationCode.MISSING_TO_PIN,
                        severity=ValidationSeverity.ERROR,
                        message=f"Row #{row.seq}: target endpoint '{te}' requires a target pin.",
                        seq=row.seq,
                        endpoint=te,
                    )
                )
            elif te == fe and fp == tp:
                issues.append(
                    ValidationIssue(
                        code=ValidationCode.INVALID_LOOP,
                        severity=ValidationSeverity.ERROR,
                        message=f"Row #{row.seq}: loop on {fe} requires two distinct pins (got {fp}↔{tp}).",
                        seq=row.seq,
                        endpoint=fe,
                        pin=f"{fp}↔{tp}",
                    )
                )
            elif te in allowed_pins_by_desig and tp not in allowed_pins_by_desig[te]:
                issues.append(
                    ValidationIssue(
                        code=ValidationCode.PIN_OUT_OF_RANGE,
                        severity=ValidationSeverity.ERROR,
                        message=f"Row #{row.seq}: pin '{tp}' is out of range for target endpoint {te}.",
                        seq=row.seq,
                        endpoint=te,
                        pin=tp,
                    )
                )

        if row.has_any_resistor_field:
            if row.resistor_ohm is None or float(row.resistor_ohm) <= 0.0:
                issues.append(
                    ValidationIssue(
                        code=ValidationCode.INVALID_RESISTOR,
                        severity=ValidationSeverity.ERROR,
                        message=f"Row #{row.seq}: resistor requires a positive resistance value (> 0 Ω).",
                        seq=row.seq,
                        endpoint=fe,
                        pin=fp,
                    )
                )
            if row.resistor_power_w is None or float(row.resistor_power_w) <= 0.0:
                issues.append(
                    ValidationIssue(
                        code=ValidationCode.INVALID_RESISTOR,
                        severity=ValidationSeverity.ERROR,
                        message=f"Row #{row.seq}: resistor requires a positive power rating (W).",
                        seq=row.seq,
                        endpoint=fe,
                        pin=fp,
                    )
                )
            if not (row.resistor_pn or "").strip():
                issues.append(
                    ValidationIssue(
                        code=ValidationCode.INVALID_RESISTOR,
                        severity=ValidationSeverity.ERROR,
                        message=f"Row #{row.seq}: resistor requires a Part Number.",
                        seq=row.seq,
                        endpoint=fe,
                        pin=fp,
                    )
                )
            if row.resistor_tol_pct is not None and not (0.0 <= float(row.resistor_tol_pct) < 100.0):
                issues.append(
                    ValidationIssue(
                        code=ValidationCode.INVALID_RESISTOR,
                        severity=ValidationSeverity.ERROR,
                        message=f"Row #{row.seq}: resistor tolerance must be between 0% and <100%.",
                        seq=row.seq,
                        endpoint=fe,
                        pin=fp,
                    )
                )

    return issues


def normalize_signal_label(signal_text: str) -> str:
    """Trim whitespace and deduplicate '/'-separated signal tokens preserving order."""
    raw = str(signal_text or "").strip()
    if not raw:
        return ""
    parts: list[str] = []
    for tok in raw.split("/"):
        clean = tok.strip()
        if clean and clean not in parts:
            parts.append(clean)
    return "/".join(parts)


def normalize_int_ids(raw: Any, *, positive_only: bool = True) -> list[int]:
    """Coerce a scalar or collection of IDs into a deduplicated list of integers preserving order."""
    if raw is None or raw == "":
        return []
    items = raw if isinstance(raw, (list, tuple, set)) else [raw]
    out: list[int] = []
    seen: set[int] = set()
    for item in items:
        if isinstance(item, bool):
            continue
        try:
            val = int(item)
        except (TypeError, ValueError):
            continue
        if positive_only and val <= 0:
            continue
        if val not in seen:
            seen.add(val)
            out.append(val)
    return out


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
_INITIALIZED_HARNESS_SCHEMAS: set[tuple[str, int, int, int]] = set()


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
            with _HARNESS_SCHEMA_LOCK:
                if key in _INITIALIZED_HARNESS_SCHEMAS:
                    return
        with self.transaction() as conn:
            conn.executescript(SCHEMA_SQL)
            conn.execute("PRAGMA wal_checkpoint(TRUNCATE);")
        post_key = sqlite_schema_cache_key(self.db_path)
        if post_key is not None:
            with _HARNESS_SCHEMA_LOCK:
                _INITIALIZED_HARNESS_SCHEMAS.add(post_key)

    @contextmanager
    def transaction(self, *, immediate: bool = False) -> Iterator[sqlite3.Connection]:
        with sqlite_transaction(self.db_path, immediate=immediate, row_factory=sqlite3.Row) as conn:
            yield conn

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

    def _collect_drawing_numbers(self, *, templates_only: bool) -> list[int]:
        with self.transaction() as conn:
            return self._collect_drawing_numbers_conn(conn, templates_only=templates_only)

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
        nums = cls._collect_drawing_numbers_conn(conn, templates_only=False)
        next_n = max(max(nums, default=999), 999) + 1
        return format_type_stage_drawing_number(norm_t, norm_s, next_n, width=width)

    def next_drawing_number(
        self,
        width: int = 4,
        *,
        cat_l1: str | HarnessType = HarnessType.STANDARD,
        cat_l2: str | HarnessStage = HarnessStage.PRODUCTION,
    ) -> str:
        """Compute the next auto-incrementing standard/custom drawing number (>= 1000; numbers < 1000 are templates)."""
        nums = self._collect_drawing_numbers(templates_only=False)
        next_n = max(max(nums, default=999), 999) + 1
        return format_type_stage_drawing_number(cat_l1, cat_l2, next_n, width=width)

    def next_template_drawing_number(
        self,
        width: int = 4,
        *,
        cat_l2: str | HarnessStage = HarnessStage.PRODUCTION,
    ) -> str:
        """Compute the next auto-incrementing template drawing number strictly below 1000 (0001..0999)."""
        used_nums = {n for n in self._collect_drawing_numbers(templates_only=True) if 1 <= n < 1000}
        for candidate in range(1, 1000):
            if candidate not in used_nums:
                return format_type_stage_drawing_number("Template", cat_l2, candidate, width=width)
        raise ValueError("Exhausted template drawing numbers (< 1000)")

    def upsert_harness(self, harness: Harness) -> int:
        with self.transaction() as conn:
            status_val = normalize_harness_status(harness.status).value
            cat_l1_val = HarnessType.parse(harness.cat_l1).value
            cat_l2_val = HarnessStage.parse(harness.cat_l2).value
            legacy_val = str(harness.legacy_pn or "").strip()
            ext_link_val = str(harness.external_link or "").strip()
            hide_nc_int = 1 if harness.hide_unconnected_pins else 0
            if harness.id is not None:
                conn.execute(
                    """
                    UPDATE harnesses
                    SET dwg_no = ?, title = ?, rev = ?, status = ?, legacy_pn = ?, external_link = ?,
                        cat_l1 = ?, cat_l2 = ?, length_m = ?, tol_m = ?, notes = ?,
                        hide_unconnected_pins = ?, updated_at = datetime('now')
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
                        harness.id,
                    ),
                )
                harness_id = harness.id
            else:
                conn.execute(
                    """
                    INSERT INTO harnesses (
                        dwg_no, title, rev, status, legacy_pn, external_link, cat_l1, cat_l2,
                        length_m, tol_m, notes, hide_unconnected_pins
                    )
                    VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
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

    @staticmethod
    def _row_to_harness(r: sqlite3.Row, *, image_count: int | None = None) -> Harness:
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
            updated_at=str(r["updated_at"] or ""),
            image_count=int(image_count or 0),
        )

    def list_harnesses(self) -> list[Harness]:
        with self.transaction() as conn:
            rows = conn.execute(
                """
                SELECT h.*,
                       (SELECT COUNT(*) FROM harness_images hi WHERE hi.harness_id = h.id) AS img_cnt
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
                "SELECT * FROM harness_images WHERE harness_id = ? ORDER BY sort_order ASC, id ASC",
                (int(harness_id),),
            ).fetchall()
        return [
            HarnessImage(
                id=int(r["id"]),
                harness_id=int(r["harness_id"]),
                image_blob=bytes(r["image_blob"]),
                image_mime=str(r["image_mime"] or ""),
                image_path=str(r["image_path"] or ""),
                caption=str(r["caption"] or ""),
                sort_order=int(r["sort_order"] or 0),
            )
            for r in rows
            if r["image_blob"]
        ]

    def load_primary_image(self, harness_id: int) -> tuple[Harness, HarnessImage] | None:
        """Load the harness metadata and its primary (first) attached image."""
        hid = int(harness_id)
        with self.transaction() as conn:
            h_row = conn.execute("SELECT * FROM harnesses WHERE id = ?", (hid,)).fetchone()
            if h_row is None:
                return None
            img_row = conn.execute(
                """
                SELECT * FROM harness_images
                WHERE harness_id = ?
                ORDER BY sort_order ASC, id ASC
                LIMIT 1
                """,
                (hid,),
            ).fetchone()
            if img_row is None or not img_row["image_blob"]:
                return None
            return (
                self._row_to_harness(h_row),
                HarnessImage(
                    id=int(img_row["id"]),
                    harness_id=int(img_row["harness_id"]),
                    image_path=str(img_row["image_path"] or ""),
                    image_mime=str(img_row["image_mime"] or ""),
                    image_blob=bytes(img_row["image_blob"]),
                    caption=str(img_row["caption"] or ""),
                    sort_order=int(img_row["sort_order"]),
                ),
            )

    def replace_harness_images(
        self,
        harness_id: int,
        images: Sequence[HarnessImage],
    ) -> list[HarnessImage]:
        """Replace all attached images on a harness inside harness_images."""
        hid = int(harness_id)
        cleaned = [
            HarnessImage(
                harness_id=hid,
                image_blob=bytes(img.image_blob),
                image_mime=str(img.image_mime or "").strip(),
                image_path=str(img.image_path or "").strip(),
                caption=str(img.caption or "").strip(),
                sort_order=idx,
            )
            for idx, img in enumerate(images, start=1)
            if img.image_blob
        ]
        with self.transaction() as conn:
            conn.execute("DELETE FROM harness_images WHERE harness_id = ?", (hid,))
            for img in cleaned:
                cur = conn.execute(
                    """
                    INSERT INTO harness_images (harness_id, image_path, image_mime, image_blob, caption, sort_order)
                    VALUES (?, ?, ?, ?, ?, ?)
                    """,
                    (hid, img.image_path, img.image_mime, img.image_blob, img.caption, img.sort_order),
                )
                img.id = int(cur.lastrowid) if cur.lastrowid is not None else None
            conn.execute("UPDATE harnesses SET updated_at = datetime('now') WHERE id = ?", (hid,))
        return cleaned

    def append_harness_images(
        self,
        harness_id: int,
        new_images: Sequence[HarnessImage],
    ) -> list[HarnessImage]:
        """Atomically append new images after existing DB images without overwriting concurrent uploads."""
        hid = int(harness_id)
        to_add = [img for img in new_images if img.image_blob]
        with self.transaction(immediate=True) as conn:
            max_ord_row = conn.execute(
                "SELECT COALESCE(MAX(sort_order), 0) AS m FROM harness_images WHERE harness_id = ?",
                (hid,),
            ).fetchone()
            next_ord = int(max_ord_row["m"] or 0) + 1
            for img in to_add:
                conn.execute(
                    """
                    INSERT INTO harness_images (harness_id, image_path, image_mime, image_blob, caption, sort_order)
                    VALUES (?, ?, ?, ?, ?, ?)
                    """,
                    (
                        hid,
                        str(img.image_path or "").strip(),
                        str(img.image_mime or "").strip(),
                        bytes(img.image_blob),
                        str(img.caption or "").strip(),
                        next_ord,
                    ),
                )
                next_ord += 1
            if to_add:
                conn.execute("UPDATE harnesses SET updated_at = datetime('now') WHERE id = ?", (hid,))
            rows = conn.execute(
                "SELECT * FROM harness_images WHERE harness_id = ? ORDER BY sort_order ASC, id ASC",
                (hid,),
            ).fetchall()
        return [
            HarnessImage(
                id=int(r["id"]),
                harness_id=int(r["harness_id"]),
                image_blob=bytes(r["image_blob"]),
                image_mime=str(r["image_mime"] or ""),
                image_path=str(r["image_path"] or ""),
                caption=str(r["caption"] or ""),
                sort_order=int(r["sort_order"] or 0),
            )
            for r in rows
            if r["image_blob"]
        ]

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
                INSERT INTO harness_cables (
                    harness_id, cable_key, wire_id, length_m, sort_order
                )
                VALUES (?, ?, ?, ?, ?)
                ON CONFLICT(harness_id, cable_key) DO UPDATE SET
                    wire_id = excluded.wire_id,
                    length_m = excluded.length_m,
                    sort_order = excluded.sort_order
                """,
                (
                    cable.harness_id,
                    cable.cable_key,
                    cable.wire_id,
                    cable.length_m,
                    cable.sort_order,
                ),
            )
            row = conn.execute(
                "SELECT id FROM harness_cables WHERE harness_id = ? AND cable_key = ?",
                (cable.harness_id, cable.cable_key),
            ).fetchone()
            cab_id = int(row["id"])
            cable.id = cab_id
            return cab_id

    def replace_connections(self, harness_id: int, rows: Sequence[HarnessConnection]) -> list[HarnessConnection]:
        ordered = sorted(rows, key=lambda r: (r.seq, r.id or 0))
        with self.transaction() as conn:
            conn.execute("DELETE FROM harness_connections WHERE harness_id = ?", (harness_id,))
            for idx, r in enumerate(ordered, start=1):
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
                        harness_id,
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
        return [
            HarnessConnection(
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
            for r in rows
        ]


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
        status_val = normalize_harness_status(harness.status).value
        cat_l1_val = HarnessType.parse(harness.cat_l1).value
        cat_l2_val = HarnessStage.parse(harness.cat_l2).value
        legacy_val = str(harness.legacy_pn or "").strip()
        ext_link_val = str(harness.external_link or "").strip()
        hide_nc_int = 1 if harness.hide_unconnected_pins else 0

        with self.transaction(immediate=True) as conn:
            if revision_base_dwg is not None:
                clean_base = strip_revision_suffix(revision_base_dwg)
                rev_val = self._next_revision_for_base_conn(
                    conn, clean_base, fallback_rev=revision_fallback_rev
                )
                dwg_val = f"{clean_base}-R{rev_val}"
            elif allocate_new_dwg:
                dwg_val = self._next_drawing_number_for_type_conn(
                    conn, cat_l1=cat_l1_val, cat_l2=cat_l2_val
                )
                rev_val = normalize_alpha_revision(harness.rev, default="A")
            else:
                dwg_val = str(harness.dwg_no or "").strip()
                rev_val = str(harness.rev or "A").strip() or "A"

            try:
                cur = conn.execute(
                    """
                    INSERT INTO harnesses (
                        dwg_no, title, rev, status, legacy_pn, external_link, cat_l1, cat_l2,
                        length_m, tol_m, notes, hide_unconnected_pins
                    )
                    VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                    """,
                    (
                        dwg_val,
                        harness.title,
                        rev_val,
                        status_val,
                        legacy_val,
                        ext_link_val,
                        cat_l1_val,
                        cat_l2_val,
                        harness.length_m,
                        harness.tol_m,
                        harness.notes,
                        hide_nc_int,
                    ),
                )
            except sqlite3.IntegrityError as exc:
                raise ValueError(f"Drawing '{dwg_val}' already exists.") from exc
            new_hid = int(cur.lastrowid)

            imgs_to_insert: list[tuple[str, str, bytes, str, int]] = []
            if copy_images_from_id is not None:
                src_img_rows = conn.execute(
                    """
                    SELECT image_path, image_mime, image_blob, caption
                    FROM harness_images
                    WHERE harness_id = ?
                    ORDER BY sort_order ASC, id ASC
                    """,
                    (int(copy_images_from_id),),
                ).fetchall()
                for idx_i, r in enumerate(src_img_rows, start=1):
                    if r["image_blob"]:
                        imgs_to_insert.append(
                            (
                                str(r["image_path"] or ""),
                                str(r["image_mime"] or ""),
                                bytes(r["image_blob"]),
                                str(r["caption"] or ""),
                                idx_i,
                            )
                        )
            else:
                for idx_i, img in enumerate(images, start=1):
                    if img.image_blob:
                        imgs_to_insert.append(
                            (
                                str(img.image_path or "").strip(),
                                str(img.image_mime or "").strip(),
                                bytes(img.image_blob),
                                str(img.caption or "").strip(),
                                idx_i,
                            )
                        )
            for img_p, img_m, img_b, cap, s_ord in imgs_to_insert:
                conn.execute(
                    """
                    INSERT INTO harness_images (harness_id, image_path, image_mime, image_blob, caption, sort_order)
                    VALUES (?, ?, ?, ?, ?, ?)
                    """,
                    (new_hid, img_p, img_m, img_b, cap, s_ord),
                )

            for idx, ep in enumerate(endpoints, start=1):
                role_val = ep.role.value if isinstance(ep.role, EndpointRole) else str(ep.role)
                conn.execute(
                    """
                    INSERT INTO harness_endpoints (harness_id, designator, connector_id, role, sort_order)
                    VALUES (?, ?, ?, ?, ?)
                    """,
                    (new_hid, ep.designator or f"X{idx}", int(ep.connector_id), role_val, int(ep.sort_order or idx)),
                )

            for idx, cab in enumerate(cables, start=1):
                conn.execute(
                    """
                    INSERT INTO harness_cables (harness_id, cable_key, wire_id, length_m, sort_order)
                    VALUES (?, ?, ?, ?, ?)
                    """,
                    (
                        new_hid,
                        cab.cable_key or f"W{idx}",
                        int(cab.wire_id),
                        float(cab.length_m if cab.length_m is not None else harness.length_m),
                        int(cab.sort_order or idx),
                    ),
                )

            for idx, r in enumerate(sorted(connections, key=lambda c: (c.seq, c.id or 0)), start=1):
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
                        new_hid,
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
            connections = [
                HarnessConnection(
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
                for r in conn_rows
            ]

            img_rows = conn.execute(
                "SELECT * FROM harness_images WHERE harness_id = ? ORDER BY sort_order ASC, id ASC",
                (hid,),
            ).fetchall()
            images = [
                HarnessImage(
                    id=int(r["id"]),
                    harness_id=int(r["harness_id"]),
                    image_blob=bytes(r["image_blob"]),
                    image_mime=str(r["image_mime"] or ""),
                    image_path=str(r["image_path"] or ""),
                    caption=str(r["caption"] or ""),
                    sort_order=int(r["sort_order"] or 0),
                )
                for r in img_rows
                if r["image_blob"]
            ]

        harness.image_count = len(images)
        return HarnessBundle(
            harness=harness,
            endpoints=endpoints,
            cables=cables,
            connections=connections,
            images=images,
        )
