from __future__ import annotations

from contextlib import contextmanager
from dataclasses import dataclass, field
import base64
from enum import Enum
import re
import sqlite3
from typing import Iterator, Sequence


class EndpointRole(str, Enum):
    SOURCE = "source"
    ENDPOINT = "endpoint"
    BRANCH = "branch"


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


@dataclass(slots=True)
class WireSpec:
    id: int
    name: str
    gauge: str
    colors: list[str] = field(default_factory=list)
    wirecount: int | None = None
    wire_type: str = ""
    part_number: str = ""
    alt_part_numbers: list[str] = field(default_factory=list)
    rated_current_a: float = 3.0
    image_path: str = ""
    image_blob: bytes = b""
    image_mime: str = ""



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


TYPE_DWG_MAP: dict[str, str] = {
    "standard": "STD",
    "custom": "CC",
    "template": "TPL",
}

STAGE_DWG_MAP: dict[str, str] = {
    "production": "PROD",
    "prod": "PROD",
    "development": "DEV",
    "dev": "DEV",
    "testing": "LL",
    "test": "LL",
}


def type_code_for_cat_l1(cat_l1: str | None) -> str:
    key = str(cat_l1 or "Standard").strip().lower()
    return TYPE_DWG_MAP.get(key, "STD")


def stage_code_for_cat_l2(cat_l2: str | None) -> str:
    key = str(cat_l2 or "Prod").strip().lower()
    return STAGE_DWG_MAP.get(key, "PROD")


_REV_SUFFIX_RE = r"(?:-R[A-Za-z0-9]+(?:-\d+)?)+$"


def strip_revision_suffix(dwg_no: str | None) -> str:
    """Strip any trailing '-R<rev>' suffix(es) to obtain the canonical base drawing number."""
    raw = str(dwg_no or "").strip()
    return re.sub(_REV_SUFFIX_RE, "", raw) or raw


def format_drawing_rev_label(dwg_no: str | None, rev: str | None) -> str:
    """Format a unified, canonical 'Drawing No' with revision suffix (no redundant '(Rev X)' text)."""
    d = str(dwg_no or "").strip()
    r = str(rev or "").strip()
    if not d:
        return f"R{r}" if r else ""
    if not r:
        return d
    if re.search(rf"-R{re.escape(r)}(?:-\d+)?$", d):
        return d
    return f"{d}-R{r}"


def harness_slug(dwg_no: str, rev: str) -> str:
    """Return a filesystem-safe '<dwg_no>_<rev>' slug for report and artifact filenames."""
    return f"{dwg_no}_{rev}".replace("/", "_").replace(" ", "_")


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


def format_type_stage_drawing_number(
    cat_l1: str | None,
    cat_l2: str | None,
    seq_num: int,
    width: int = 4,
) -> str:
    t_code = type_code_for_cat_l1(cat_l1)
    s_code = stage_code_for_cat_l2(cat_l2)
    return f"{t_code}/{s_code}-{int(seq_num):0{width}d}"


_ALPHA_REV_RE = re.compile(r"^[A-Z]+$")


def normalize_alpha_revision(rev: str | None, *, default: str = "A") -> str:
    """Normalize a revision label to uppercase alphabetic (e.g. 'a' -> 'A', legacy 'T0'/'1' -> 'A')."""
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


@dataclass(slots=True)
class Harness:
    dwg_no: str
    title: str
    rev: str = "A"
    cat_l1: str = "Standard"
    cat_l2: str = "Prod"
    length_m: float = 0.50
    tol_m: float = 0.02
    notes: str = ""
    updated_at: str = ""
    image_path: str = ""
    image_mime: str = ""
    image_blob: bytes | None = None
    image_count: int = 0
    id: int | None = None


@dataclass(slots=True)
class HarnessImage:
    harness_id: int
    image_blob: bytes
    image_mime: str = ""
    image_path: str = ""
    caption: str = ""
    sort_order: int = 0
    id: int | None = None


@dataclass(slots=True)
class HarnessEndpoint:
    harness_id: int
    designator: str
    connector_id: int
    role: EndpointRole = EndpointRole.ENDPOINT
    sort_order: int = 0
    id: int | None = None


@dataclass(slots=True)
class HarnessPinLabel:
    endpoint_id: int
    pin_num: str
    signal_name: str = ""
    id: int | None = None


@dataclass(slots=True)
class HarnessCable:
    harness_id: int
    cable_key: str
    wire_id: int
    length_m: float | None = None
    shield_mode: str = ""
    wirecount: int | None = None
    cable_type: str = ""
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
    is_active: bool = True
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
    pin_labels: dict[int, list[HarnessPinLabel]] = field(default_factory=dict)
    cables: list[HarnessCable] = field(default_factory=list)
    connections: list[HarnessConnection] = field(default_factory=list)
    images: list[HarnessImage] = field(default_factory=list)

    def effective_images(self) -> list[HarnessImage]:
        """Return ordered attached images, falling back to legacy harnesses.image_blob if needed."""
        if self.images:
            return [img for img in self.images if img.image_blob]
        blob = bytes(getattr(self.harness, "image_blob", b"") or b"")
        if blob:
            return [
                HarnessImage(
                    harness_id=int(self.harness.id or 0),
                    image_blob=blob,
                    image_mime=str(getattr(self.harness, "image_mime", "") or ""),
                    image_path=str(getattr(self.harness, "image_path", "") or ""),
                    caption="",
                    sort_order=1,
                )
            ]
        return []


SCHEMA_SQL = """
PRAGMA foreign_keys = ON;

CREATE TABLE IF NOT EXISTS harnesses (
    id          INTEGER PRIMARY KEY AUTOINCREMENT,
    dwg_no      TEXT NOT NULL UNIQUE,
    title       TEXT NOT NULL,
    rev         TEXT NOT NULL DEFAULT 'A',
    cat_l1      TEXT NOT NULL DEFAULT 'Standard',
    cat_l2      TEXT NOT NULL DEFAULT 'Prod',
    length_m    REAL NOT NULL DEFAULT 0.50,
    tol_m       REAL NOT NULL DEFAULT 0.02,
    notes       TEXT NOT NULL DEFAULT '',
    image_path  TEXT NOT NULL DEFAULT '',
    image_mime  TEXT NOT NULL DEFAULT '',
    image_blob  BLOB,
    updated_at  TEXT NOT NULL DEFAULT (datetime('now'))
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

CREATE TABLE IF NOT EXISTS harness_pin_labels (
    id            INTEGER PRIMARY KEY AUTOINCREMENT,
    endpoint_id   INTEGER NOT NULL REFERENCES harness_endpoints(id) ON DELETE CASCADE,
    pin_num       TEXT NOT NULL,
    signal_name   TEXT NOT NULL DEFAULT '',
    UNIQUE(endpoint_id, pin_num)
);

CREATE TABLE IF NOT EXISTS harness_cables (
    id            INTEGER PRIMARY KEY AUTOINCREMENT,
    harness_id    INTEGER NOT NULL REFERENCES harnesses(id) ON DELETE CASCADE,
    cable_key     TEXT NOT NULL,
    wire_id       INTEGER NOT NULL REFERENCES wires(id),
    length_m      REAL,
    shield_mode   TEXT NOT NULL DEFAULT '',
    wirecount     INTEGER,
    cable_type    TEXT NOT NULL DEFAULT '',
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
    is_active         INTEGER NOT NULL DEFAULT 1,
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
CREATE INDEX IF NOT EXISTS idx_pin_labels_ep ON harness_pin_labels(endpoint_id);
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


def build_electrical_nets(
    bundle: HarnessBundle,
    *,
    include_inactive: bool = False,
    include_resistors: bool = True,
) -> list[ElectricalNet]:
    """Build connected electrical nets across active connections (wires, loops, and optionally resistors)."""
    active_conns = [
        r
        for r in sorted(bundle.connections, key=lambda x: (x.seq, x.id or 0))
        if (include_inactive or r.is_active) and (include_resistors or not r.has_resistor)
    ]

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
        raw_pins = spec.pins or [str(i) for i in range(1, max(0, int(spec.pin_count)) + 1)]
        allowed_pins_by_desig[desig] = {str(p).strip() for p in raw_pins}

    for row in sorted(bundle.connections, key=lambda r: (r.seq, r.id or 0)):
        if not row.is_active:
            continue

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
        elif fp and fp not in allowed_pins_by_desig.get(fe, set()):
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
            if cable_keys and ck not in cable_keys:
                issues.append(
                    ValidationIssue(
                        code=ValidationCode.MISSING_CABLE,
                        severity=ValidationSeverity.ERROR,
                        message=f"Row #{row.seq}: cable '{ck}' is not defined in harness cables.",
                        seq=row.seq,
                        endpoint=ck,
                    )
                )
            elif not cable_keys:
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


class HarnessRepository:
    """SQLite repository treating relational harness/pin rows as the single source of truth."""

    def __init__(self, db_path: str | Path) -> None:
        self.db_path = str(db_path)
        with self.transaction() as conn:
            conn.executescript(SCHEMA_SQL)

    @contextmanager
    def transaction(self) -> Iterator[sqlite3.Connection]:
        conn = sqlite3.connect(self.db_path, timeout=10.0)
        conn.row_factory = sqlite3.Row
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

    def next_drawing_number(
        self,
        prefix: str | None = None,
        width: int = 4,
        *,
        cat_l1: str = "Standard",
        cat_l2: str = "Prod",
    ) -> str:
        """Compute the next auto-incrementing standard/custom drawing number (>= 1000; numbers < 1000 are templates)."""
        max_num = 999
        with self.transaction() as conn:
            rows = conn.execute("SELECT dwg_no, cat_l1 FROM harnesses").fetchall()
        for r in rows:
            dwg = str(r["dwg_no"] or "").strip()
            cat1 = str(r["cat_l1"] or "").strip().lower()
            if cat1 == "template" or dwg.upper().startswith("TPL/") or dwg.upper().startswith("TPL-"):
                continue
            m = re.search(r"-(\d+)(?:-R[A-Za-z0-9]+(?:-\d+)?)?$", dwg)
            if m:
                max_num = max(max_num, int(m.group(1)))
        next_n = max_num + 1
        if prefix:
            return f"{prefix}{next_n:0{width}d}"
        return format_type_stage_drawing_number(cat_l1, cat_l2, next_n, width=width)

    def next_template_drawing_number(
        self,
        prefix: str | None = None,
        width: int = 4,
        *,
        cat_l2: str = "Prod",
    ) -> str:
        """Compute the next auto-incrementing template drawing number strictly below 1000 (0001..0999)."""
        used_nums: set[int] = set()
        with self.transaction() as conn:
            rows = conn.execute("SELECT dwg_no, cat_l1 FROM harnesses").fetchall()
        for r in rows:
            dwg = str(r["dwg_no"] or "").strip()
            cat1 = str(r["cat_l1"] or "").strip().lower()
            if cat1 == "template" or dwg.upper().startswith("TPL/") or dwg.upper().startswith("TPL-"):
                m = re.search(r"-(\d+)(?:-R[A-Za-z0-9]+(?:-\d+)?)?$", dwg)
                if m:
                    num = int(m.group(1))
                    if 1 <= num < 1000:
                        used_nums.add(num)
        for candidate in range(1, 1000):
            if candidate not in used_nums:
                if prefix:
                    return f"{prefix}{candidate:0{width}d}"
                return format_type_stage_drawing_number("Template", cat_l2, candidate, width=width)
        raise ValueError("Exhausted template drawing numbers (< 1000)")

    def upsert_harness(self, harness: Harness) -> int:
        img_blob = bytes(harness.image_blob) if harness.image_blob is not None else None
        img_mime = str(harness.image_mime or "").strip()
        img_path = str(harness.image_path or "").strip()
        with self.transaction() as conn:
            if harness.id is not None:
                conn.execute(
                    """
                    UPDATE harnesses
                    SET dwg_no = ?, title = ?, rev = ?, cat_l1 = ?, cat_l2 = ?,
                        length_m = ?, tol_m = ?, notes = ?,
                        image_path = CASE WHEN ? != '' THEN ? ELSE image_path END,
                        image_mime = CASE WHEN ? != '' THEN ? ELSE image_mime END,
                        image_blob = COALESCE(?, image_blob),
                        updated_at = datetime('now')
                    WHERE id = ?
                    """,
                    (
                        harness.dwg_no,
                        harness.title,
                        harness.rev,
                        harness.cat_l1,
                        harness.cat_l2,
                        harness.length_m,
                        harness.tol_m,
                        harness.notes,
                        img_path,
                        img_path,
                        img_mime,
                        img_mime,
                        img_blob,
                        harness.id,
                    ),
                )
                harness_id = harness.id
            else:
                conn.execute(
                    """
                    INSERT INTO harnesses (
                        dwg_no, title, rev, cat_l1, cat_l2, length_m, tol_m, notes,
                        image_path, image_mime, image_blob
                    )
                    VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                    ON CONFLICT(dwg_no) DO UPDATE SET
                        title = excluded.title,
                        rev = excluded.rev,
                        cat_l1 = excluded.cat_l1,
                        cat_l2 = excluded.cat_l2,
                        length_m = excluded.length_m,
                        tol_m = excluded.tol_m,
                        notes = excluded.notes,
                        image_path = CASE WHEN excluded.image_path != '' THEN excluded.image_path ELSE harnesses.image_path END,
                        image_mime = CASE WHEN excluded.image_mime != '' THEN excluded.image_mime ELSE harnesses.image_mime END,
                        image_blob = COALESCE(excluded.image_blob, harnesses.image_blob),
                        updated_at = datetime('now')
                    """,
                    (
                        harness.dwg_no,
                        harness.title,
                        harness.rev,
                        harness.cat_l1,
                        harness.cat_l2,
                        harness.length_m,
                        harness.tol_m,
                        harness.notes,
                        img_path,
                        img_mime,
                        img_blob,
                    ),
                )
                row = conn.execute("SELECT id FROM harnesses WHERE dwg_no = ?", (harness.dwg_no,)).fetchone()
                harness_id = int(row["id"])
            harness.id = harness_id
            return harness_id

    @staticmethod
    def _canonical_base_key(dwg_no: str | None) -> str:
        base = strip_revision_suffix(dwg_no).upper()
        # Normalize legacy 'TPL-0001' to 'TPL/PROD-0001' so old DBs match canonical template bases
        if re.match(r"^TPL-\d+$", base):
            return "TPL/PROD-" + base[4:]
        return base

    def next_revision_for_base(self, base_dwg: str, fallback_rev: str = "A") -> str:
        """Compute the next alphabetic revision label strictly above all existing rows sharing base_dwg."""
        clean_base = self._canonical_base_key(base_dwg)
        highest_rev = normalize_alpha_revision(fallback_rev, default="A")
        with self.transaction() as conn:
            for r_row in conn.execute("SELECT dwg_no, rev FROM harnesses").fetchall():
                if self._canonical_base_key(r_row["dwg_no"]) == clean_base:
                    cand_r = normalize_alpha_revision(r_row["rev"], default="")
                    if cand_r and (len(cand_r), cand_r) > (len(highest_rev), highest_rev):
                        highest_rev = cand_r
        return next_revision_label(highest_rev)

    @staticmethod
    def _row_to_harness(r: sqlite3.Row, *, image_count: int | None = None) -> Harness:
        blob = bytes(r["image_blob"]) if r["image_blob"] is not None else None
        cnt = int(image_count or 0)
        if cnt == 0 and blob:
            cnt = 1
        return Harness(
            id=int(r["id"]),
            dwg_no=str(r["dwg_no"]),
            title=str(r["title"]),
            rev=str(r["rev"]),
            cat_l1=str(r["cat_l1"]),
            cat_l2=str(r["cat_l2"]),
            length_m=float(r["length_m"]),
            tol_m=float(r["tol_m"]),
            notes=str(r["notes"] or ""),
            updated_at=str(r["updated_at"] or ""),
            image_path=str(r["image_path"] or ""),
            image_mime=str(r["image_mime"] or ""),
            image_blob=blob,
            image_count=cnt,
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

    def list_harness_images(self, harness_id: int) -> list[HarnessImage]:
        """Return ordered attached images for a harness (with legacy single-blob fallback)."""
        with self.transaction() as conn:
            rows = conn.execute(
                "SELECT * FROM harness_images WHERE harness_id = ? ORDER BY sort_order ASC, id ASC",
                (int(harness_id),),
            ).fetchall()
            if rows:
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
            h_row = conn.execute(
                "SELECT image_path, image_mime, image_blob FROM harnesses WHERE id = ?",
                (int(harness_id),),
            ).fetchone()
            if h_row is not None and h_row["image_blob"]:
                return [
                    HarnessImage(
                        harness_id=int(harness_id),
                        image_blob=bytes(h_row["image_blob"]),
                        image_mime=str(h_row["image_mime"] or ""),
                        image_path=str(h_row["image_path"] or ""),
                        caption="",
                        sort_order=1,
                    )
                ]
            return []

    def replace_harness_images(
        self,
        harness_id: int,
        images: Sequence[HarnessImage],
    ) -> list[HarnessImage]:
        """Replace all attached images on a harness and keep harnesses.image_* synced to image #1."""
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
        primary = cleaned[0] if cleaned else None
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
            conn.execute(
                """
                UPDATE harnesses
                SET image_blob = ?,
                    image_mime = ?,
                    image_path = ?,
                    updated_at = datetime('now')
                WHERE id = ?
                """,
                (
                    primary.image_blob if primary else None,
                    primary.image_mime if primary else "",
                    primary.image_path if primary else "",
                    hid,
                ),
            )
        return cleaned

    def delete_harness(self, harness_id: int) -> bool:
        """Delete a harness or template drawing (and its cascading endpoints/cables/connections)."""
        with self.transaction() as conn:
            cur = conn.execute("DELETE FROM harnesses WHERE id = ?", (int(harness_id),))
            return int(cur.rowcount or 0) > 0

    def upsert_endpoint(self, endpoint: HarnessEndpoint, pin_nums: Sequence[str] | None = None) -> int:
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

            if pin_nums is not None:
                for p in pin_nums:
                    conn.execute(
                        """
                        INSERT INTO harness_pin_labels (endpoint_id, pin_num, signal_name)
                        VALUES (?, ?, '')
                        ON CONFLICT(endpoint_id, pin_num) DO NOTHING
                        """,
                        (ep_id, str(p)),
                    )
            return ep_id

    def set_pin_labels(
        self,
        harness_id: int,
        designator: str,
        labels: dict[str, str],
        sync_connections: bool = True,
    ) -> None:
        """Replace pin labels for a harness endpoint and optionally sync signal names."""
        with self.transaction() as conn:
            row = conn.execute(
                "SELECT id FROM harness_endpoints WHERE harness_id = ? AND designator = ?",
                (harness_id, designator),
            ).fetchone()
            if not row:
                return
            ep_id = int(row[0])
            conn.execute("DELETE FROM harness_pin_labels WHERE endpoint_id = ?", (ep_id,))
            for pin_num, sig in labels.items():
                clean_pin = str(pin_num).strip()
                clean_sig = str(sig).strip()
                if not clean_pin:
                    continue
                conn.execute(
                    "INSERT INTO harness_pin_labels (endpoint_id, pin_num, signal_name) VALUES (?, ?, ?)",
                    (ep_id, clean_pin, clean_sig),
                )
                if sync_connections and clean_sig:
                    conn.execute(
                        """
                        UPDATE harness_connections
                        SET signal_name = ?
                        WHERE harness_id = ?
                          AND ((from_endpoint = ? AND from_pin = ?) OR (to_endpoint = ? AND to_pin = ?))
                          AND TRIM(signal_name) = ''
                        """,
                        (clean_sig, harness_id, designator, clean_pin, designator, clean_pin),
                    )

    def set_pin_label(self, endpoint_id: int, pin_num: str, signal_name: str, sync_connections: bool = True) -> None:
        clean_pin = str(pin_num).strip()
        clean_sig = signal_name.strip()
        with self.transaction() as conn:
            conn.execute(
                """
                INSERT INTO harness_pin_labels (endpoint_id, pin_num, signal_name)
                VALUES (?, ?, ?)
                ON CONFLICT(endpoint_id, pin_num) DO UPDATE SET signal_name = excluded.signal_name
                """,
                (endpoint_id, clean_pin, clean_sig),
            )
            if sync_connections:
                ep = conn.execute(
                    "SELECT harness_id, designator FROM harness_endpoints WHERE id = ?",
                    (endpoint_id,),
                ).fetchone()
                if ep is not None:
                    hid, desig = int(ep["harness_id"]), str(ep["designator"])
                    conn.execute(
                        """
                        UPDATE harness_connections
                        SET signal_name = ?
                        WHERE harness_id = ? AND ((from_endpoint = ? AND from_pin = ?) OR (to_endpoint = ? AND to_pin = ?))
                        """,
                        (clean_sig, hid, desig, clean_pin, desig, clean_pin),
                    )

    def upsert_cable(self, cable: HarnessCable) -> int:
        with self.transaction() as conn:
            conn.execute(
                """
                INSERT INTO harness_cables (
                    harness_id, cable_key, wire_id, length_m, shield_mode,
                    wirecount, cable_type, sort_order
                )
                VALUES (?, ?, ?, ?, ?, ?, ?, ?)
                ON CONFLICT(harness_id, cable_key) DO UPDATE SET
                    wire_id = excluded.wire_id,
                    length_m = excluded.length_m,
                    shield_mode = excluded.shield_mode,
                    wirecount = excluded.wirecount,
                    cable_type = excluded.cable_type,
                    sort_order = excluded.sort_order
                """,
                (
                    cable.harness_id,
                    cable.cable_key,
                    cable.wire_id,
                    cable.length_m,
                    cable.shield_mode,
                    cable.wirecount,
                    cable.cable_type,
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
                        cable_key, cable_core, to_endpoint, to_pin, is_active,
                        resistor_ohm, resistor_tol_pct, resistor_power_w, resistor_pn
                    )
                    VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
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
                        1 if r.is_active else 0,
                        r.resistor_ohm,
                        r.resistor_tol_pct,
                        r.resistor_power_w,
                        str(r.resistor_pn or "").strip(),
                    ),
                )
        return self.list_connections(harness_id)

    def replace_connections_1to1(
        self,
        harness_id: int,
        pin_count: int,
        cable_key: str = "W1",
        from_endpoint: str = "X1",
        to_endpoint: str = "X2",
        include_shield: bool = False,
    ) -> list[HarnessConnection]:
        rows_to_insert: list[HarnessConnection] = []
        for idx in range(1, max(0, pin_count) + 1):
            p = str(idx)
            rows_to_insert.append(
                HarnessConnection(
                    harness_id=harness_id,
                    seq=idx,
                    signal_name="",
                    from_endpoint=from_endpoint,
                    from_pin=p,
                    cable_key=cable_key,
                    cable_core=p,
                    to_endpoint=to_endpoint,
                    to_pin=p if to_endpoint else "",
                    is_active=True,
                )
            )
        if include_shield:
            rows_to_insert.append(
                HarnessConnection(
                    harness_id=harness_id,
                    seq=len(rows_to_insert) + 1,
                    signal_name="SHIELD_GND",
                    from_endpoint=from_endpoint,
                    from_pin="1",
                    cable_key=cable_key,
                    cable_core="s",
                    to_endpoint="",
                    to_pin="",
                    is_active=True,
                )
            )
        return self.replace_connections(harness_id, rows_to_insert)

    def list_connections(self, harness_id: int) -> list[HarnessConnection]:
        with self.transaction() as conn:
            rows = conn.execute(
                """
                SELECT id, harness_id, seq, signal_name, from_endpoint, from_pin,
                       cable_key, cable_core, to_endpoint, to_pin, is_active,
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
                is_active=bool(r["is_active"]),
                resistor_ohm=float(r["resistor_ohm"]) if r["resistor_ohm"] is not None else None,
                resistor_tol_pct=float(r["resistor_tol_pct"]) if r["resistor_tol_pct"] is not None else None,
                resistor_power_w=float(r["resistor_power_w"]) if r["resistor_power_w"] is not None else None,
                resistor_pn=str(r["resistor_pn"] or ""),
            )
            for r in rows
        ]


    def load_bundle(self, harness_id: int) -> HarnessBundle | None:
        with self.transaction() as conn:
            h_row = conn.execute("SELECT * FROM harnesses WHERE id = ?", (harness_id,)).fetchone()
            if h_row is None:
                return None

            harness = self._row_to_harness(h_row)

            ep_rows = conn.execute(
                "SELECT * FROM harness_endpoints WHERE harness_id = ? ORDER BY sort_order ASC, id ASC",
                (harness_id,),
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

            pin_labels: dict[int, list[HarnessPinLabel]] = {}
            for ep in endpoints:
                assert ep.id is not None
                p_rows = conn.execute(
                    "SELECT * FROM harness_pin_labels WHERE endpoint_id = ? ORDER BY id ASC",
                    (ep.id,),
                ).fetchall()
                pin_labels[ep.id] = [
                    HarnessPinLabel(
                        id=int(pr["id"]),
                        endpoint_id=int(pr["endpoint_id"]),
                        pin_num=str(pr["pin_num"]),
                        signal_name=str(pr["signal_name"] or ""),
                    )
                    for pr in p_rows
                ]

            cab_rows = conn.execute(
                "SELECT * FROM harness_cables WHERE harness_id = ? ORDER BY sort_order ASC, id ASC",
                (harness_id,),
            ).fetchall()
            cables = [
                HarnessCable(
                    id=int(cr["id"]),
                    harness_id=int(cr["harness_id"]),
                    cable_key=str(cr["cable_key"]),
                    wire_id=int(cr["wire_id"]),
                    length_m=float(cr["length_m"]) if cr["length_m"] is not None else None,
                    shield_mode=str(cr["shield_mode"] or ""),
                    wirecount=int(cr["wirecount"]) if cr["wirecount"] is not None else None,
                    cable_type=str(cr["cable_type"] or ""),
                    sort_order=int(cr["sort_order"]),
                )
                for cr in cab_rows
            ]

        connections = self.list_connections(harness_id)
        images = self.list_harness_images(harness_id)
        harness.image_count = len(images)
        if images and not harness.image_blob:
            harness.image_blob = images[0].image_blob
            harness.image_mime = images[0].image_mime
            harness.image_path = images[0].image_path
        return HarnessBundle(
            harness=harness,
            endpoints=endpoints,
            pin_labels=pin_labels,
            cables=cables,
            connections=connections,
            images=images,
        )
