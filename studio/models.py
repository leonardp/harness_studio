"""Core domain enums, dataclasses, drawing/revision numbering, resistance parsing, and URL helpers."""

from __future__ import annotations

from dataclasses import dataclass, field
from enum import Enum
import math
import os
import re
from typing import Any
from urllib.parse import quote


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


_REV_SUFFIX_RE = r"(?:-R[A-Za-z0-9]+)+$"
_DWG_SEQ_RE = re.compile(r"(?:^|-)(\d+)(?:-R([A-Za-z0-9]+))?$")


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


DEFAULT_DIAGRAM_RENDERER = "builtin"
DISABLED_DIAGRAM_RENDERER = "none"


def normalize_diagram_renderer(val: str | None) -> str:
    """Normalize a drawing's diagram renderer key (empty/None -> 'builtin'; 'disabled' -> 'none')."""
    raw = str(val or "").strip().lower()
    if not raw or raw == DEFAULT_DIAGRAM_RENDERER:
        return DEFAULT_DIAGRAM_RENDERER
    if raw in {DISABLED_DIAGRAM_RENDERER, "disabled"}:
        return DISABLED_DIAGRAM_RENDERER
    return raw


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
    diagram_renderer: str = DEFAULT_DIAGRAM_RENDERER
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
        """True when a positive finite inline/loop resistance is assigned to this connection."""
        if self.resistor_ohm is None:
            return False
        val = float(self.resistor_ohm)
        return math.isfinite(val) and val > 0.0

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


_RES_SI_RE = re.compile(r"^\s*((?:\d+(?:\.\d+)?|\.\d+))\s*([kKmMrRΩω]?)\s*(?:[Ωω]|(?i:ohms?))?\s*$")
_RES_R_INFIX_RE = re.compile(r"^\s*(\d+)([rRkKmM])(\d+)\s*$")


def parse_resistance_ohm(raw: object) -> float | None:
    """Parse resistance strings like '120', '.5', '4.7k', '4k7', '1M', '220R', '100 OHM' into ohms."""
    if raw is None:
        return None
    if isinstance(raw, bool):
        raise ValueError(f"Invalid resistance value {raw!r}; boolean is not a valid resistance.")
    if isinstance(raw, (int, float)):
        val = float(raw)
        if not math.isfinite(val):
            raise ValueError(f"Invalid resistance value {raw!r}; must be a finite number.")
        return val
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
    if ohm is None or not math.isfinite(float(ohm)) or float(ohm) <= 0.0:
        return ""
    parts = [format_resistance_ohm(ohm)]
    if tol_pct is not None:
        parts.append(f"±{float(tol_pct):g}%")
    if power_w is not None and math.isfinite(float(power_w)) and float(power_w) > 0.0:
        parts.append(f"{float(power_w):g}W")
    pn = str(part_number or "").strip()
    if pn:
        parts.append(pn)
    return " · ".join(parts)


def pin_sort_key(tok: str) -> tuple[bool, int, str]:
    """Sort numeric pin tokens numerically before alphanumeric tokens."""
    s = str(tok or "").strip()
    return (not s.isdigit(), int(s) if s.isdigit() else 0, s)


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
