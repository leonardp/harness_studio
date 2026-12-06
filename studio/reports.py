"""Generate continuity acceptance test forms (HTML) and Manufacturing Overviews (HTML) from a HarnessBundle."""

from __future__ import annotations

import csv
import html as html_lib
import io
import math
import re
from typing import Any, Sequence

from studio.harness import (
    artifact_bundle_url_for_harness,
    build_electrical_nets,
    build_image_data_uri,
    default_length_tolerance_m,
    format_resistance_ohm,
    format_resistor_summary,
    harness_slug,
    normalize_signal_label,
    pin_signal_lookup,
    ConnectorSpec,
    HarnessBundle,
    HarnessStatus,
    ValidationIssue,
    ValidationSeverity,
    WireSpec,
    validate_harness_bundle,
)

COPPER_RHO_20C_OHM_M = 1.724e-8
AWG_AREA_MM2: dict[str, float] = {
    "AWG 16": 1.309,
    "AWG 18": 0.823,
    "AWG 20": 0.518,
    "AWG 22": 0.326,
    "AWG 24": 0.205,
    "AWG 26": 0.129,
    "AWG 28": 0.081,
}
DEFAULT_MAX_RESISTANCE_OHM = 0.10
DEFAULT_LOOP_MAX_RESISTANCE_OHM = 0.05
DEFAULT_LOOP_LENGTH_M = 0.05
CONTACT_RESISTANCE_ALLOWANCE_OHM = 0.025
DEFAULT_MIN_INSULATION_MOHM = 50
DEFAULT_INSULATION_TEST_VOLTAGE_V = 50
DEFAULT_RESISTOR_TOL_PCT = 1.0

_BASE_REPORT_CSS = """    body { font-family: system-ui, -apple-system, sans-serif; margin: 20px; color: #0f172a; background: #f8fafc; }
    .sheet { max-width: 1240px; margin: 0 auto; background: #ffffff; padding: 24px; border: 1px solid #cbd5e1; border-radius: 8px; }
    .drawing-box { border: 1px solid #cbd5e1; border-radius: 6px; padding: 12px; background: #ffffff; overflow-x: auto; text-align: center; margin: 10px 0 16px 0; }
    .drawing-box svg { display: block; width: 100%; max-width: 100%; height: auto; margin: 0 auto; }
    .drawing-box img, .sheet img { width: 100%; height: 280px; max-width: 100%; max-height: 280px; object-fit: contain; display: block; margin: 0 auto; }
    .photo-grid { display: grid; grid-template-columns: repeat(2, minmax(0, 1fr)); gap: 12px; margin: 10px 0 16px 0; }
    .photo-grid-single { display: grid; grid-template-columns: minmax(0, 560px); justify-content: center; gap: 12px; margin: 10px 0 16px 0; }
    .photo-card { border: 1px solid #cbd5e1; border-radius: 6px; padding: 10px; background: #ffffff; text-align: center; break-inside: avoid; page-break-inside: avoid; }
    .photo-card img { width: 100%; height: 280px; max-width: 100%; max-height: 280px; object-fit: contain; display: block; margin: 0 auto; }
    .photo-caption { font-size: 11px; color: #475569; margin-top: 6px; word-break: break-word; }
    h1 { margin: 0 0 6px 0; font-size: 20px; }
    h2 { margin: 18px 0 8px 0; font-size: 13px; text-transform: uppercase; letter-spacing: 0.04em; color: #334155; }
    .meta-grid { display: grid; grid-template-columns: repeat(4, minmax(0, 1fr)); gap: 10px; margin: 14px 0; }
    .meta-card { border: 1px solid #e2e8f0; border-radius: 6px; padding: 8px 10px; background: #f8fafc; }
    .meta-card label { display: block; font-size: 11px; color: #64748b; margin-bottom: 2px; }
    .md-notes { font-size: 13px; font-weight: 400; line-height: 1.5; color: #1e293b; }
    .md-notes > *:first-child { margin-top: 0; }
    .md-notes > *:last-child { margin-bottom: 0; }
    .md-notes h1, .md-notes h2, .md-notes h3, .md-notes h4, .md-notes h5, .md-notes h6 {
      text-transform: none; letter-spacing: normal; color: #0f172a; font-weight: 700; margin: 10px 0 4px 0;
    }
    .md-notes h1 { font-size: 16px; }
    .md-notes h2 { font-size: 15px; }
    .md-notes h3 { font-size: 14px; }
    .md-notes h4, .md-notes h5, .md-notes h6 { font-size: 13px; }
    .md-notes p { margin: 0 0 6px 0; }
    .md-notes ul, .md-notes ol { margin: 4px 0 8px 0; padding-left: 20px; }
    .md-notes li { margin: 2px 0; }
    .md-notes code { font-family: ui-monospace, SFMono-Regular, Menlo, monospace; font-size: 11.5px; background: #e2e8f0; padding: 1px 4px; border-radius: 3px; }
    .md-notes pre { background: #0f172a; color: #f8fafc; padding: 8px 10px; border-radius: 5px; overflow-x: auto; margin: 6px 0; }
    .md-notes pre code { background: transparent; color: inherit; padding: 0; }
    .md-notes blockquote { margin: 6px 0; padding: 4px 10px; border-left: 3px solid #94a3b8; color: #475569; background: #f1f5f9; border-radius: 0 4px 4px 0; }
    .md-notes hr { border: 0; border-top: 1px solid #cbd5e1; margin: 10px 0; }
    .md-notes a { color: #1d4ed8; text-decoration: underline; }
    .md-notes table { width: auto; min-width: 40%; margin: 6px 0; }
    table { width: 100%; border-collapse: collapse; font-size: 12px; }
    th, td { border: 1px solid #cbd5e1; padding: 5px 6px; vertical-align: middle; }
    th { background: #e2e8f0; text-align: left; font-weight: 700; }
    td.num, th.num { text-align: right; }
    td.mono { font-family: ui-monospace, SFMono-Regular, Menlo, monospace; font-size: 11px; }
    .actions { margin-top: 16px; display: flex; gap: 8px; }
    button, .btn-link { display: inline-flex; align-items: center; padding: 6px 12px; border-radius: 4px; border: 1px solid #0f172a; background: #0f172a; color: #fff; cursor: pointer; font-size: 12px; text-decoration: none; }
    .btn-secondary { background: #fff; color: #0f172a; border-color: #94a3b8; }
    @page { margin: 12mm; }
    @media print {
      .actions { display: none; }
      body { background: #fff; margin: 0; }
      .sheet { max-width: none; border: none; border-radius: 0; padding: 0; }
      .drawing-box { overflow: visible; padding: 6px; break-inside: avoid; page-break-inside: avoid; }
      .drawing-box svg { width: 100% !important; max-width: 100% !important; height: auto !important; }
      .meta-grid, .signoff-grid, .alert-panel, .panel { break-inside: avoid; page-break-inside: avoid; }
      h1, h2 { break-after: avoid; page-break-after: avoid; }
      thead { display: table-header-group; }
      tr { break-inside: avoid; page-break-inside: avoid; }
    }"""




_MD_SAFE_URL_RE = re.compile(r"^(?:https?://|mailto:|/|#)", re.IGNORECASE)
_MD_TABLE_SEP_RE = re.compile(r"^\s*\|?(?:\s*:?-{3,}:?\s*\|)+\s*:?-{3,}:?\s*\|?\s*$")
_MD_UL_RE = re.compile(r"^\s*[-*+]\s+(.*)$")
_MD_OL_RE = re.compile(r"^\s*\d+[.)]\s+(.*)$")
_MD_HEADING_RE = re.compile(r"^(#{1,6})\s+(.*?)\s*#*\s*$")
_MD_HR_RE = re.compile(r"^\s*(?:---+|\*\*\*+|___+)\s*$")


def _render_markdown_inline(raw_text: str) -> str:
    """Render inline Markdown safely (HTML-escaped first; preserves snake_case identifiers like CAN_H)."""
    code_spans: list[str] = []

    def _stash_code(m: re.Match[str]) -> str:
        idx = len(code_spans)
        code_spans.append(f"<code>{m.group(1)}</code>")
        return f"\x00CODE{idx}\x00"

    escaped = html_lib.escape(raw_text)
    escaped = re.sub(r"`([^`]+)`", _stash_code, escaped)

    link_spans: list[str] = []

    def _stash_link(m: re.Match[str]) -> str:
        lbl = m.group(1)
        url_unesc = html_lib.unescape(m.group(2)).strip()
        if not _MD_SAFE_URL_RE.match(url_unesc):
            return f"{lbl} ({m.group(2)})"
        idx = len(link_spans)
        link_spans.append(
            f'<a href="{html_lib.escape(url_unesc, quote=True)}" target="_blank" rel="noopener noreferrer">{lbl}</a>'
        )
        return f"\x00LINK{idx}\x00"

    escaped = re.sub(r"\[([^\]]+)\]\(([^)\s]+)\)", _stash_link, escaped)
    escaped = re.sub(r"\*\*\*(.+?)\*\*\*", r"<strong><em>\1</em></strong>", escaped)
    escaped = re.sub(r"(?<!\w)___(.+?)___(?!\w)", r"<strong><em>\1</em></strong>", escaped)
    escaped = re.sub(r"\*\*(.+?)\*\*", r"<strong>\1</strong>", escaped)
    escaped = re.sub(r"(?<!\w)__(.+?)__(?!\w)", r"<strong>\1</strong>", escaped)
    escaped = re.sub(r"~~(.+?)~~", r"<del>\1</del>", escaped)
    escaped = re.sub(r"(?<!\*)\*([^\s*](?:.*?[^\s*])?)\*(?!\*)", r"<em>\1</em>", escaped)
    escaped = re.sub(r"(?<!\w)_([^\s_](?:.*?[^\s_])?)_(?!\w)", r"<em>\1</em>", escaped)

    for idx, link_html in enumerate(link_spans):
        escaped = escaped.replace(f"\x00LINK{idx}\x00", link_html)
    for idx, code_html in enumerate(code_spans):
        escaped = escaped.replace(f"\x00CODE{idx}\x00", code_html)
    return escaped


def _split_md_table_row(line: str) -> list[str]:
    stripped = line.strip()
    if stripped.startswith("|"):
        stripped = stripped[1:]
    if stripped.endswith("|"):
        stripped = stripped[:-1]
    return [cell.strip() for cell in stripped.split("|")]


def render_markdown_html(text: str | None) -> str:
    """Convert Markdown text into safe HTML (uses NiceGUI's markdown2 when installed, else stdlib fallback)."""
    src = str(text or "").replace("\r\n", "\n").replace("\r", "\n").strip()
    if not src:
        return ""
    try:
        import markdown2  # type: ignore[import-not-found]
    except ImportError:
        markdown2 = None
    if markdown2 is not None:
        rendered = str(
            markdown2.markdown(
                src,
                safe_mode="escape",
                extras=["fenced-code-blocks", "tables", "strike", "task_list", "code-friendly", "break-on-newline"],
            )
        ).strip()
        rendered = re.sub(r'href\s*=\s*"\s*(?:javascript|vbscript|data):[^"]*"', 'href="#"', rendered, flags=re.IGNORECASE)
        return rendered

    lines = src.split("\n")
    blocks: list[str] = []
    i = 0
    n = len(lines)

    while i < n:
        line = lines[i]
        stripped = line.strip()
        if not stripped:
            i += 1
            continue

        # Fenced code block
        if stripped.startswith("```"):
            code_lines: list[str] = []
            i += 1
            while i < n and not lines[i].strip().startswith("```"):
                code_lines.append(lines[i])
                i += 1
            if i < n:
                i += 1
            blocks.append(f"<pre><code>{html_lib.escape(chr(10).join(code_lines))}</code></pre>")
            continue

        # Horizontal rule
        if _MD_HR_RE.match(line):
            blocks.append("<hr />")
            i += 1
            continue

        # Heading
        m_h = _MD_HEADING_RE.match(stripped)
        if m_h:
            lvl = len(m_h.group(1))
            blocks.append(f"<h{lvl}>{_render_markdown_inline(m_h.group(2))}</h{lvl}>")
            i += 1
            continue

        # Blockquote
        if stripped.startswith(">"):
            quote_lines: list[str] = []
            while i < n and lines[i].strip().startswith(">"):
                quote_lines.append(re.sub(r"^\s*>\s?", "", lines[i]))
                i += 1
            inner = "<br />".join(_render_markdown_inline(ql) for ql in quote_lines)
            blocks.append(f"<blockquote>{inner}</blockquote>")
            continue

        # GFM pipe table
        if "|" in line and i + 1 < n and _MD_TABLE_SEP_RE.match(lines[i + 1]):
            headers = _split_md_table_row(line)
            i += 2
            body_rows: list[list[str]] = []
            while i < n and lines[i].strip() and "|" in lines[i]:
                body_rows.append(_split_md_table_row(lines[i]))
                i += 1
            ths = "".join(f"<th>{_render_markdown_inline(c)}</th>" for c in headers)
            trs = "".join(
                "<tr>" + "".join(f"<td>{_render_markdown_inline(c)}</td>" for c in r) + "</tr>"
                for r in body_rows
            )
            blocks.append(f"<table><thead><tr>{ths}</tr></thead><tbody>{trs}</tbody></table>")
            continue

        # Unordered list (including [ ] / [x] task items)
        if _MD_UL_RE.match(line):
            items: list[str] = []
            while i < n:
                m_u = _MD_UL_RE.match(lines[i])
                if not m_u:
                    break
                body = m_u.group(1)
                m_chk = re.match(r"^\[([ xX])\]\s+(.*)$", body)
                if m_chk:
                    checked = " checked" if m_chk.group(1).lower() == "x" else ""
                    items.append(
                        f'<li style="list-style:none;margin-left:-16px;">'
                        f'<input type="checkbox" disabled{checked} style="margin-right:5px;" />'
                        f'{_render_markdown_inline(m_chk.group(2))}</li>'
                    )
                else:
                    items.append(f"<li>{_render_markdown_inline(body)}</li>")
                i += 1
            blocks.append(f"<ul>{''.join(items)}</ul>")
            continue

        # Ordered list
        if _MD_OL_RE.match(line):
            items = []
            while i < n:
                m_o = _MD_OL_RE.match(lines[i])
                if not m_o:
                    break
                items.append(f"<li>{_render_markdown_inline(m_o.group(1))}</li>")
                i += 1
            blocks.append(f"<ol>{''.join(items)}</ol>")
            continue

        # Paragraph (collect consecutive plain lines)
        para_lines: list[str] = []
        while i < n:
            cur = lines[i]
            cur_s = cur.strip()
            if (
                not cur_s
                or cur_s.startswith("```")
                or cur_s.startswith(">")
                or _MD_HR_RE.match(cur)
                or _MD_HEADING_RE.match(cur_s)
                or _MD_UL_RE.match(cur)
                or _MD_OL_RE.match(cur)
                or ("|" in cur and i + 1 < n and _MD_TABLE_SEP_RE.match(lines[i + 1]))
            ):
                break
            para_lines.append(_render_markdown_inline(cur_s))
            i += 1
        if para_lines:
            blocks.append(f"<p>{'<br />'.join(para_lines)}</p>")

    return "\n".join(blocks)


def _parse_gauge_area_mm2(gauge: str) -> float | None:
    """Parse AWG (e.g. 'AWG 24', '24 AWG', 'AWG24', '24AWG', '24') or mm^2 into mm^2."""
    norm = re.sub(r"[\s_]+", " ", gauge.strip().upper())
    if norm in AWG_AREA_MM2:
        return AWG_AREA_MM2[norm]
    if norm.isdigit():
        awg_key = f"AWG {int(norm)}"
        if awg_key in AWG_AREA_MM2:
            return AWG_AREA_MM2[awg_key]
    m_awg = re.fullmatch(r"(?:AWG\s*(\d+)|(\d+)\s*AWG)", norm)
    if m_awg:
        num = int(m_awg.group(1) or m_awg.group(2) or "0")
        key = f"AWG {num}"
        if key in AWG_AREA_MM2:
            return AWG_AREA_MM2[key]
    m_mm2 = re.fullmatch(r"([0-9]+(?:\.[0-9]+)?)\s*(?:MM2|MM²)", norm)
    if m_mm2:
        val = float(m_mm2.group(1))
        if val > 0:
            return val
    return None


def compute_max_resistance_ohm(
    length_m: float,
    gauge: str = "",
    base_max_ohm: float = DEFAULT_MAX_RESISTANCE_OHM,
) -> float:
    """Compute per-net max resistance threshold from single-conductor copper resistance plus margin & contact allowance."""
    safe_len = max(0.0, float(length_m))
    area_mm2 = _parse_gauge_area_mm2(gauge)
    if area_mm2 is None or safe_len <= 0.0:
        return round(max(base_max_ohm, CONTACT_RESISTANCE_ALLOWANCE_OHM), 4)
    area_m2 = area_mm2 * 1e-6
    conductor_ohm = (COPPER_RHO_20C_OHM_M * safe_len) / area_m2
    threshold = max(base_max_ohm, (conductor_ohm * 1.25) + CONTACT_RESISTANCE_ALLOWANCE_OHM)
    if math.isnan(threshold) or math.isinf(threshold):
        return base_max_ohm
    return round(threshold, 4)


def _validation_error_seqs(
    bundle: HarnessBundle,
    conns_map: dict[int, ConnectorSpec],
    wires_map: dict[int, WireSpec],
) -> set[int]:
    issues: list[ValidationIssue] = (
        validate_harness_bundle(bundle, conns_map, wires_map) if conns_map else []
    )
    return {i.seq for i in issues if i.severity == ValidationSeverity.ERROR and i.seq is not None}


def _isolation_check_label(total_nets: int, has_shield: bool) -> str:
    if total_nets <= 1 and not has_shield:
        return "NONE (SINGLE NET)"
    return "ALL_OTHER_NETS+SHIELD" if has_shield else "ALL_OTHER_NETS"


def _bundle_has_shield(bundle: HarnessBundle, wires_map: dict[int, WireSpec]) -> bool:
    return any(
        (w_spec := wires_map.get(c.wire_id)) is not None and w_spec.has_shield
        for c in bundle.cables
    )


def _resolve_validation_issues(
    bundle: HarnessBundle,
    conns_map: dict[int, ConnectorSpec],
    wires_map: dict[int, WireSpec],
    issues: Sequence[ValidationIssue] | None,
) -> list[ValidationIssue]:
    if issues is not None:
        return list(issues)
    return validate_harness_bundle(bundle, conns_map, wires_map) if conns_map else []


def _loop_signal_label(
    ep_desig: str,
    pin_a: str,
    pin_b: str,
    explicit_label: str,
    pin_labels: dict[tuple[str, str], str],
) -> str:
    clean = normalize_signal_label(explicit_label)
    if clean:
        return clean
    parts: list[str] = []
    for p in (str(pin_a).strip(), str(pin_b).strip()):
        lbl = pin_labels.get((ep_desig, p))
        if lbl and lbl not in parts:
            parts.append(lbl)
    return " / ".join(parts) if parts else f"LOOP_{ep_desig}_{pin_a}_{pin_b}"


def _format_connection_via(conn: HarnessConnection, *, include_resistor: bool = True) -> str:
    """Format the canonical 'Cable : Core' / 'LOOP' / 'DIRECT' (+ resistor) path label."""
    ck = (conn.cable_key or "").strip()
    cc = str(conn.cable_core or "").strip()
    if conn.is_loop:
        base = (f"LOOP ({ck}:{cc})" if cc else f"LOOP ({ck})") if ck else "LOOP"
    else:
        base = f"{ck}:{cc}" if ck else "DIRECT"
    if include_resistor and conn.has_resistor:
        rs = format_resistor_summary(conn.resistor_ohm, conn.resistor_tol_pct, conn.resistor_power_w, conn.resistor_pn)
        return f"{base} + R({rs})"
    return base


def _resolve_connection_wire_meta(
    conn: HarnessConnection,
    cables_by_key: dict[str, Any],
    wires_map: dict[int, WireSpec],
    harness_length_m: float,
) -> tuple[WireSpec | None, str, float]:
    """Return (wire_spec, gauge_str, effective_length_m) for a connection or loop row."""
    ck = (conn.cable_key or "").strip()
    cab = cables_by_key.get(ck) if ck else None
    w_spec = wires_map.get(cab.wire_id) if cab else None
    gauge_str = w_spec.gauge if (w_spec and w_spec.gauge) else ""
    if conn.is_loop:
        eff_len = float(cab.length_m if (cab is not None and cab.length_m is not None) else DEFAULT_LOOP_LENGTH_M)
    else:
        eff_len = float(cab.length_m if (cab is not None and cab.length_m is not None) else harness_length_m)
    return w_spec, gauge_str, eff_len


def format_dmm_resistance(ohm: float) -> str:
    """Format a resistance in ohms to realistic handheld/bench DMM display resolution (e.g. 0.10 Ω, 118.8 Ω, 47.12 kΩ)."""
    val = max(0.0, float(ohm))
    if val >= 1_000_000.0:
        return f"{val / 1_000_000.0:.2f} MΩ"
    if val >= 1_000.0:
        return f"{val / 1_000.0:.2f} kΩ"
    if val >= 100.0:
        return f"{val:.1f} Ω"
    return f"{val:.2f} Ω"


def _dmm_range_unit_and_mult(max_ohm: float) -> tuple[str, int]:
    """Return (display_unit, ohm_multiplier) for the DMM range covering max_ohm."""
    val = max(0.0, float(max_ohm))
    if val >= 1_000_000.0:
        return "MΩ", 1_000_000
    if val >= 1_000.0:
        return "kΩ", 1_000
    return "Ω", 1


def build_continuity_test_rows(
    bundle: HarnessBundle,
    connectors_by_id: dict[int, ConnectorSpec] | None = None,
    wires_by_id: dict[int, WireSpec] | None = None,
    base_max_resistance_ohm: float = DEFAULT_MAX_RESISTANCE_OHM,
) -> list[dict[str, str]]:
    """Build structured continuity & 1-to-all-others isolation rows across cables and 1:1 connector loops."""
    conns_map = connectors_by_id or {}
    wires_map = wires_by_id or {}
    error_seqs = _validation_error_seqs(bundle, conns_map, wires_map)

    cable_lookup = {c.cable_key: c for c in bundle.cables}
    has_shield = _bundle_has_shield(bundle, wires_map)
    active_rows = [
        *sorted(bundle.connections, key=lambda x: (x.seq, x.id or 0)),
    ]
    pin_labels = pin_signal_lookup(bundle)
    isolation_str = _isolation_check_label(len(build_electrical_nets(bundle)), has_shield)

    out: list[dict[str, str]] = []
    for row in active_rows:
        _w_spec, gauge_str, eff_len = _resolve_connection_wire_meta(row, cable_lookup, wires_map, bundle.harness.length_m)
        via_str = _format_connection_via(row, include_resistor=True)

        if row.is_loop:
            if gauge_str and (row.cable_key or "").strip():
                wire_max_r = compute_max_resistance_ohm(
                    eff_len, gauge=gauge_str, base_max_ohm=DEFAULT_LOOP_MAX_RESISTANCE_OHM
                )
            else:
                wire_max_r = DEFAULT_LOOP_MAX_RESISTANCE_OHM
            sig_label = _loop_signal_label(
                row.from_endpoint, row.from_pin, row.to_pin, row.signal_name, pin_labels
            )
            test_type = "LOOP RESISTANCE" if row.has_resistor else "LOOP CONTINUITY"
            to_pin_str = f"{row.to_endpoint}:{row.to_pin}"
        else:
            wire_max_r = compute_max_resistance_ohm(
                eff_len, gauge=gauge_str, base_max_ohm=base_max_resistance_ohm
            )
            sig_label = normalize_signal_label(row.signal_name) or f"NET_{row.seq}"
            if not row.to_endpoint.strip():
                test_type = "OPEN / STUB CHECK"
            elif row.has_resistor:
                test_type = "RESISTANCE CHECK"
            else:
                test_type = "CONTINUITY"
            to_pin_str = f"{row.to_endpoint}:{row.to_pin}" if row.to_endpoint.strip() else "NC / STUB"

        if row.has_resistor:
            r_nom = float(row.resistor_ohm)  # type: ignore[arg-type]
            tol_pct = float(row.resistor_tol_pct if row.resistor_tol_pct is not None else DEFAULT_RESISTOR_TOL_PCT)
            min_r_ohm = round(max(0.0, r_nom * (1.0 - tol_pct / 100.0)), 4)
            max_r_ohm = round(r_nom * (1.0 + tol_pct / 100.0) + wire_max_r, 4)
        else:
            min_r_ohm = 0.0
            max_r_ohm = wire_max_r

        out.append(
            {
                "dwg_no": bundle.harness.dwg_no,
                "rev": bundle.harness.rev,
                "seq": str(row.seq),
                "signal": sig_label,
                "test_type": test_type,
                "from_pin": f"{row.from_endpoint}:{row.from_pin}",
                "cable_core": via_str,
                "to_pin": to_pin_str,
                "gauge": gauge_str,
                "length_m": f"{eff_len:.3f}",
                "min_resistance_ohm": f"{min_r_ohm:.4f}",
                "max_resistance_ohm": f"{max_r_ohm:.4f}",
                "min_resistance_dmm": format_dmm_resistance(min_r_ohm),
                "max_resistance_dmm": format_dmm_resistance(max_r_ohm),
                "dmm_unit": _dmm_range_unit_and_mult(max_r_ohm)[0],
                "dmm_mult": str(_dmm_range_unit_and_mult(max_r_ohm)[1]),
                "isolation_check": isolation_str,
                "verdict": "FAIL (CHECK VALIDATION)" if row.seq in error_seqs else "PENDING / PASS",
            }
        )
    return out


def build_collapsed_isolation_rows(
    bundle: HarnessBundle,
    connectors_by_id: dict[int, ConnectorSpec] | None = None,
    wires_by_id: dict[int, WireSpec] | None = None,
) -> list[dict[str, str]]:
    """Collapse multi-segment wires and 1:1 connector loops into distinct electrical nets for isolation testing."""
    conns_map = connectors_by_id or {}
    wires_map = wires_by_id or {}
    error_seqs = _validation_error_seqs(bundle, conns_map, wires_map)
    has_shield = _bundle_has_shield(bundle, wires_map)
    nets = build_electrical_nets(bundle)
    if not nets:
        return []

    pin_labels = pin_signal_lookup(bundle)
    isolation_str = _isolation_check_label(len(nets), has_shield)
    out: list[dict[str, str]] = []
    for net_idx, net in enumerate(nets, start=1):
        pins_in_net = [f"{ep}:{pin}" for ep, pin in net.nodes]
        sig_names: list[str] = []
        for r in net.connections:
            s = normalize_signal_label(r.signal_name)
            if s and s not in sig_names:
                sig_names.append(s)
        if not sig_names:
            for ep, pin in net.nodes:
                lbl = pin_labels.get((ep, pin))
                if lbl and lbl not in sig_names:
                    sig_names.append(lbl)

        has_err = any(r.seq in error_seqs for r in net.connections)
        has_res = any(r.has_resistor for r in net.connections)
        nodes_str = ", ".join(pins_in_net) + (" [DC-coupled via resistor]" if has_res else "")
        out.append(
            {
                "dwg_no": bundle.harness.dwg_no,
                "rev": bundle.harness.rev,
                "seq": str(net_idx),
                "signal": " / ".join(sig_names) if sig_names else f"NET_{net_idx}",
                "probe_pin": pins_in_net[0],
                "net_nodes": nodes_str,
                "segment_count": str(len(net.connections)),
                "isolation_check": isolation_str,
                "verdict": "FAIL (CHECK VALIDATION)" if has_err else "PENDING / PASS",
            }
        )
    return out


def _build_signal_group_reference(
    bundle: HarnessBundle,
    conns_map: dict[int, Any],
    wires_map: dict[int, Any],
) -> list[dict[str, str]]:
    """Build rows for the accompanying signal-group / multi-role reference table."""
    cable_rating_map: dict[str, float] = {}
    for cab in bundle.cables:
        w = wires_map.get(cab.wire_id)
        if w is not None:
            cable_rating_map[cab.cable_key] = float(w.rated_current_a)

    ep_rating_map: dict[str, float] = {}
    for ep in bundle.endpoints:
        c = conns_map.get(ep.connector_id)
        if c is not None:
            ep_rating_map[ep.designator] = float(c.rated_current_a)

    rows: list[dict[str, str]] = []
    for conn in bundle.connections:
        sig = normalize_signal_label(conn.signal_name)
        parts = [p.strip() for p in sig.split("/") if p.strip()]
        ratings = [
            v
            for v in (
                ep_rating_map.get(conn.from_endpoint),
                cable_rating_map.get(conn.cable_key),
                ep_rating_map.get(conn.to_endpoint) if conn.to_endpoint else None,
            )
            if v is not None
        ]
        eff_a = f"{max(ratings):g} A" if ratings else "N/A"
        if len(parts) > 1 or "/" in sig or "GEN_" in sig.upper() or "SPARE" in sig.upper():
            rows.append(
                {
                    "seq": str(conn.seq),
                    "net": f"{conn.from_endpoint}:{conn.from_pin} -> {conn.cable_key}:{conn.cable_core}"
                    + (f" -> {conn.to_endpoint}:{conn.to_pin}" if conn.to_endpoint else " -> NC/STUB"),
                    "rating_a": eff_a,
                    "primary_label": sig or "-",
                    "candidate_signals": ", ".join(parts) if parts else (sig or "-"),
                }
            )
    return rows


def _build_status_banner_html(status: HarnessStatus, draft_banner_text: str = "") -> str:
    explicit = str(draft_banner_text or "").strip()
    if explicit:
        bg, border, fg, badge_bg, badge_lbl, msg = (
            "#fef3c7", "#f59e0b", "#78350f", "#f59e0b", "DRAFT", explicit
        )
    elif status == HarnessStatus.RELEASED:
        return ""
    elif status == HarnessStatus.REVIEW:
        bg, border, fg, badge_bg, badge_lbl, msg = (
            "#eff6ff", "#3b82f6", "#1e3a8a", "#2563eb", "REVIEW",
            "STATUS: IN REVIEW — NOT RELEASED FOR PRODUCTION",
        )
    elif status == HarnessStatus.REJECTED:
        bg, border, fg, badge_bg, badge_lbl, msg = (
            "#fef2f2", "#ef4444", "#991b1b", "#dc2626", "REJECTED",
            "STATUS: REJECTED — DO NOT BUILD",
        )
    else:
        bg, border, fg, badge_bg, badge_lbl, msg = (
            "#fef3c7", "#f59e0b", "#78350f", "#f59e0b", "DRAFT",
            "STATUS: DRAFT — NOT RELEASED FOR PRODUCTION",
        )
    return (
        '<div style="display:flex;align-items:center;justify-content:space-between;gap:10px;'
        f'background:{bg};border:2px solid {border};color:{fg};'
        'padding:8px 14px;border-radius:6px;font-weight:700;letter-spacing:0.05em;'
        'text-transform:uppercase;margin-bottom:14px;">'
        f'<span>{html_lib.escape(msg)}</span>'
        f'<span style="background:{badge_bg};color:#fff;padding:2px 8px;border-radius:4px;font-size:11px;">{badge_lbl}</span>'
        '</div>'
    )


def _build_report_header_html(h: Any) -> str:
    esc = html_lib.escape
    legacy_part = (
        f' &nbsp;|&nbsp; <strong>Legacy No:</strong> <span class="mono">{esc(h.legacy_pn)}</span>'
        if h.legacy_pn
        else ""
    )
    return (
        f'<div><strong>Drawing:</strong> {esc(h.dwg_no)} &nbsp;|&nbsp; '
        f'<strong>Rev:</strong> {esc(h.rev)} &nbsp;|&nbsp; '
        f'<strong>Status:</strong> <span class="mono">{esc(h.status.value.upper())}</span>'
        f'{legacy_part} &nbsp;|&nbsp; <strong>Title:</strong> {esc(h.title)}</div>'
    )


def _build_artifact_zip_link_html(h: Any, draft_banner_text: str) -> str:
    if h.id is None or draft_banner_text:
        return ""
    url = html_lib.escape(artifact_bundle_url_for_harness(int(h.id), h.dwg_no, h.rev))
    return f'<a class="btn-link btn-secondary" href="{url}" download>Download Artifacts (.zip)</a>'


def _build_findings_section_html(
    found_issues: Sequence[ValidationIssue],
    heading: str,
    *,
    section_cls: str = "alert-panel",
) -> str:
    """Render a validation findings HTML alert section when issues are present."""
    if not found_issues:
        return ""
    esc = html_lib.escape
    items = "".join(
        f"<li><strong>[{esc(i.severity.value.upper())}] <code>{esc(i.code.value)}</code>:</strong> {esc(i.message)}</li>"
        for i in found_issues
    )
    return (
        f'\n        <section class="{section_cls}">\n'
        f"          <h2>{heading} ({len(found_issues)})</h2>\n"
        f"          <ul>{items}</ul>\n"
        f"        </section>\n        "
    )


def render_continuity_html_form(
    bundle: HarnessBundle,
    connectors_by_id: dict[int, ConnectorSpec] | None = None,
    wires_by_id: dict[int, WireSpec] | None = None,
    issues: Sequence[ValidationIssue] | None = None,
    base_max_resistance_ohm: float = DEFAULT_MAX_RESISTANCE_OHM,
    include_script: bool = True,
    diagram_svg: str = "",
    draft_banner_text: str = "",
) -> str:
    """Render an interactive/printable HTML acceptance test form using 1-to-all-others isolation."""
    conns_map = connectors_by_id or {}
    wires_map = wires_by_id or {}
    found_issues = _resolve_validation_issues(bundle, conns_map, wires_map, issues)
    test_rows = build_continuity_test_rows(
        bundle,
        conns_map,
        wires_by_id,
        base_max_resistance_ohm=base_max_resistance_ohm,
    )
    h = bundle.harness
    esc = html_lib.escape

    issues_html = _build_findings_section_html(found_issues, "Validation Findings", section_cls="panel alert-panel")

    on_inp_attr = ' oninput="evalRow(this)"' if include_script else ""
    on_iso_attr = ' oninput="evalIsoRow(this)"' if include_script else ""
    cont_row_trs: list[str] = []
    iso_row_trs: list[str] = []
    for r in test_rows:
        is_fail = r["verdict"].startswith("FAIL")
        default_status = "FAIL" if is_fail else "PASS"
        pass_sel = " selected" if default_status == "PASS" else ""
        fail_sel = " selected" if default_status == "FAIL" else ""
        row_cls = ' class="row-fail"' if is_fail else ""
        cont_row_trs.append(
            f"""
            <tr{row_cls} data-min-r="{esc(r['min_resistance_ohm'])}" data-max-r="{esc(r['max_resistance_ohm'])}" data-default-mult="{esc(r['dmm_mult'])}">
              <td class="num">{esc(r['seq'])}</td>
              <td><strong>{esc(r['signal'])}</strong></td>
              <td>{esc(r['test_type'])}</td>
              <td class="mono">{esc(r['from_pin'])}</td>
              <td class="mono">{esc(r['cable_core'])}</td>
              <td class="mono">{esc(r['to_pin'])}</td>
              <td>{esc(r['gauge'] or '-')}</td>
              <td class="num">{esc(r['length_m'])}</td>
              <td class="num mono">{esc(r['min_resistance_dmm'])}</td>
              <td class="num mono">{esc(r['max_resistance_dmm'])}</td>
              <td class="num"><input type="text" inputmode="decimal" name="meas_r_{esc(r['seq'])}" class="inp-r" placeholder="{esc(r['dmm_unit'])}"{on_inp_attr} /></td>
              <td>
                <select name="verdict_{esc(r['seq'])}" class="sel-verdict">
                  <option value="PASS"{pass_sel}>PASS</option>
                  <option value="FAIL"{fail_sel}>FAIL</option>
                  <option value="HOLD">HOLD</option>
                </select>
              </td>
            </tr>
            """
        )
    collapsed_iso_rows = build_collapsed_isolation_rows(bundle, conns_map, wires_map)
    for ir in collapsed_iso_rows:
        i_is_fail = ir["verdict"].startswith("FAIL")
        i_row_cls = ' class="row-fail"' if i_is_fail else ""
        i_pass_sel = "" if i_is_fail else " selected"
        i_fail_sel = " selected" if i_is_fail else ""
        iso_row_trs.append(
            f"""
            <tr{i_row_cls} data-min-iso="{DEFAULT_MIN_INSULATION_MOHM}">
              <td class="num">{esc(ir['seq'])}</td>
              <td><strong>{esc(ir['signal'])}</strong></td>
              <td class="mono"><strong>{esc(ir['probe_pin'])}</strong> <span style="color:#64748b">({esc(ir['net_nodes'])})</span></td>
              <td class="mono">{esc(ir['isolation_check'])}</td>
              <td class="num mono">{DEFAULT_MIN_INSULATION_MOHM} M&Omega; @ {DEFAULT_INSULATION_TEST_VOLTAGE_V} V</td>
              <td class="num"><input type="number" step="0.1" min="0" name="meas_iso_{esc(ir['seq'])}" class="inp-iso" placeholder="M&Omega;"{on_iso_attr} /></td>
              <td>
                <select name="iso_verdict_{esc(ir['seq'])}" class="sel-verdict">
                  <option value="PASS"{i_pass_sel}>PASS</option>
                  <option value="FAIL"{i_fail_sel}>FAIL</option>
                  <option value="HOLD">HOLD</option>
                </select>
              </td>
            </tr>
            """
        )

    cont_rows_joined = "\n".join(cont_row_trs)
    iso_rows_joined = "\n".join(iso_row_trs)
    script_tag = (
        r"""  <script>
    function parseDmmResistance(raw, defaultMult) {
      const s = String(raw || '').trim().replace(',', '.');
      if (!s) return NaN;
      const infix = s.match(/^(\d+)\s*([rRkKmM])\s*(\d+)$/);
      if (infix) {
        const base = parseFloat(infix[1] + '.' + infix[3]);
        const u = infix[2].toLowerCase();
        return base * (u === 'k' ? 1e3 : (u === 'm' ? 1e6 : 1));
      }
      const m = s.match(/^(\d+(?:\.\d+)?)\s*([kKmMrRΩω]|mΩ|kΩ|MΩ|ohm|ohms)?$/i);
      if (!m) return NaN;
      const num = parseFloat(m[1]);
      const unit = (m[2] || '').trim();
      if (!unit) return num * (defaultMult || 1);
      if (unit === 'mΩ') return num * 1e-3;
      const ch = unit[0].toLowerCase();
      if (ch === 'k') return num * 1e3;
      if (ch === 'm') return num * 1e6;
      return num;
    }
    function evalRow(inp) {
      const tr = inp.closest('tr');
      const minR = parseFloat(tr.dataset.minR || '0');
      const maxR = parseFloat(tr.dataset.maxR || '0.1');
      const mult = parseFloat(tr.dataset.defaultMult || '1');
      const val = parseDmmResistance(inp.value, mult);
      const sel = tr.querySelector('.sel-verdict');
      if (!isNaN(val) && sel) {
        const ok = val >= minR && val <= maxR;
        sel.value = ok ? 'PASS' : 'FAIL';
        tr.classList.toggle('row-fail', !ok);
      }
    }
    function evalIsoRow(inp) {
      const tr = inp.closest('tr');
      const minIso = parseFloat(tr.dataset.minIso || '50');
      const val = parseFloat(inp.value);
      const sel = tr.querySelector('.sel-verdict');
      if (!isNaN(val) && sel) {
        const ok = val >= minIso;
        sel.value = ok ? 'PASS' : 'FAIL';
        tr.classList.toggle('row-fail', !ok);
      }
    }
  </script>
"""
        if include_script
        else ""
    )
    print_btn = '<button type="button" onclick="window.print()">Print / Save PDF</button>' if include_script else ""
    atr_zip_btn = _build_artifact_zip_link_html(h, draft_banner_text) if include_script else ""
    ref_rows = _build_signal_group_reference(bundle, conns_map, wires_map)
    ref_html = ""
    if ref_rows:
        r_body = "\n".join(
            f"<tr><td class=\"mono\">{esc(r['seq'])}</td><td class=\"mono\">{esc(r['net'])}</td><td class=\"mono\">{esc(r['rating_a'])}</td><td><strong>{esc(r['primary_label'])}</strong></td><td>{esc(r['candidate_signals'])}</td></tr>"
            for r in ref_rows
        )
        ref_html = (
            "<h2>Multi-Role / Signal Group Reference</h2>"
            "<table><thead><tr><th>#</th><th>Path</th><th>Rating</th><th>Assigned Label</th><th>Candidate Signals</th></tr></thead>"
            f"<tbody>{r_body}</tbody></table>"
        )
    return f"""<!DOCTYPE html>
<html lang="en">
<head>
  <meta charset="utf-8" />
  <title>Continuity Acceptance Test Form — {esc(h.dwg_no)} (Rev {esc(h.rev)})</title>
  <style>
{_BASE_REPORT_CSS}
    .meta-card input, .meta-card span {{ font-size: 13px; font-weight: 600; width: 100%; box-sizing: border-box; }}
    .meta-card input {{ padding: 4px 6px; border: 1px solid #cbd5e1; border-radius: 4px; background: #fff; font-weight: 500; }}
    .alert-panel {{ border: 1px solid #fca5a5; background: #fef2f2; color: #991b1b; padding: 10px 14px; border-radius: 6px; margin-bottom: 14px; }}
    tr.row-fail {{ background: #fef2f2; }}
    .inp-r {{ width: 84px; padding: 3px 5px; border: 1px solid #94a3b8; border-radius: 4px; text-align: right; font-family: ui-monospace, SFMono-Regular, Menlo, monospace; font-size: 11px; }}
    .inp-iso {{ width: 84px; padding: 3px 5px; border: 1px solid #94a3b8; border-radius: 4px; text-align: right; font-family: ui-monospace, SFMono-Regular, Menlo, monospace; font-size: 11px; }}
    .sel-verdict {{ padding: 3px 4px; border: 1px solid #94a3b8; border-radius: 4px; background: #fff; }}
    .signoff-grid {{ display: grid; grid-template-columns: repeat(3, minmax(0, 1fr)); gap: 14px; margin-top: 18px; }}
    .signoff-box {{ border: 1px solid #cbd5e1; border-radius: 6px; padding: 10px; background: #f8fafc; }}
    .signoff-box label {{ display: block; font-size: 11px; color: #475569; margin-bottom: 4px; }}
    .signoff-box input {{ width: 100%; box-sizing: border-box; padding: 5px 6px; border: 1px solid #cbd5e1; border-radius: 4px; background: #fff; }}
  </style>
{script_tag}</head>
<body>
  <form class="sheet" onsubmit="return false;">
    {_build_status_banner_html(h.status, draft_banner_text)}
    <h1>Continuity &amp; Isolation Acceptance Test Form</h1>
    {_build_report_header_html(h)}

    <div class="meta-grid">
      <div class="meta-card"><label>Nominal Length &amp; Tolerance</label><span>{h.length_m:.3f} m (&plusmn;{h.tol_m:.3f} m)</span></div>
      <div class="meta-card"><label>Serial / Batch ID</label><input type="text" name="batch_id" placeholder="e.g. LOT-2026-01" /></div>
      <div class="meta-card"><label>Conductivity / Resistance Meter ID</label><input type="text" name="continuity_meter_id" placeholder="e.g. DMM / Milliohmmeter" /></div>
      <div class="meta-card"><label>Insulation Tester / Megohmmeter ID</label><input type="text" name="insulation_meter_id" placeholder="e.g. Megohmmeter / Hipot" /></div>
    </div>

    {(f'<div class="meta-card" style="margin-bottom:14px;"><label>Manufacturing &amp; Assembly Notes</label><div class="md-notes">{render_markdown_html(h.notes)}</div></div>' if (h.notes or "").strip() else "")}

    {issues_html}

    <h2>Harness Wiring Drawing</h2>
    <div class="drawing-box">
      {diagram_svg if (diagram_svg and diagram_svg.strip()) else '<span style="color:#64748b;font-size:12px;">No harness diagram available (check harness definition).</span>'}
    </div>

    <h2>Continuity &amp; Resistance Measurements</h2>
    <table>
      <thead>
        <tr>
          <th class="num">Seq</th>
          <th>Signal</th>
          <th>Test Type</th>
          <th>From</th>
          <th>Cable Core</th>
          <th>To</th>
          <th>Gauge</th>
          <th class="num">Len (m)</th>
          <th class="num">Min R</th>
          <th class="num">Max R</th>
          <th class="num">Meas R (DMM)</th>
          <th>Result</th>
        </tr>
      </thead>
      <tbody>
        {cont_rows_joined}
      </tbody>
    </table>

    <h2>Isolation Resistance Measurements (Collapsed Nets — 1-to-All-Others)</h2>
    <table>
      <thead>
        <tr>
          <th class="num">Seq</th>
          <th>Signal</th>
          <th>Probe Pin (Collapsed Net)</th>
          <th>Isolation Ref</th>
          <th class="num">Min R_iso</th>
          <th class="num">Meas R_iso (M&Omega;)</th>
          <th>Result</th>
        </tr>
      </thead>
      <tbody>
        {iso_rows_joined}
      </tbody>
    </table>

    {ref_html}
    <h2>Acceptance Sign-Off</h2>
    <div class="signoff-grid">
      <div class="signoff-box"><label>Tested By (Name / Initials)</label><input type="text" name="tested_by" /></div>
      <div class="signoff-box"><label>Date (YYYY-MM-DD)</label><input type="date" name="test_date" /></div>
      <div class="signoff-box"><label>Quality / Engineering Disposition</label><input type="text" name="disposition" placeholder="ACCEPTED / REJECTED" /></div>
    </div>

    <div class="actions">
      {print_btn}
      {atr_zip_btn}
    </div>
  </form>
</body>
</html>
"""


def _build_harness_photo_section_html(bundle: HarnessBundle) -> str:
    """Render one or more attached reference photos/pictures for a harness."""
    h = bundle.harness
    images = [img for img in bundle.images if img.image_blob]
    rendered: list[tuple[str, str]] = []
    for idx, img in enumerate(images, start=1):
        data_uri = build_image_data_uri(img.image_blob, mime_type=str(img.image_mime or ""))
        if not data_uri:
            continue
        base_name = str(img.image_path or "").strip() or f"{h.dwg_no} (Rev {h.rev}) #{idx}"
        cap_txt = str(img.caption or "").strip()
        label = f"{cap_txt} ({base_name})" if (cap_txt and cap_txt != base_name) else base_name
        rendered.append((data_uri, label))

    if not rendered:
        return ""
    if len(rendered) == 1:
        data_uri, label = rendered[0]
        return (
            '<h2>Attached Drawing Picture / Reference Photo</h2>'
            '<div class="photo-grid-single">'
            '<div class="photo-card">'
            f'<img src="{html_lib.escape(data_uri)}" alt="{html_lib.escape(label)}" />'
            f'<div class="photo-caption">{html_lib.escape(label)}</div>'
            '</div>'
            '</div>'
        )
    cards = "".join(
        '<div class="photo-card">'
        f'<img src="{html_lib.escape(uri)}" alt="{html_lib.escape(lbl)}" />'
        f'<div class="photo-caption"><strong>#{idx}</strong> {html_lib.escape(lbl)}</div>'
        '</div>'
        for idx, (uri, lbl) in enumerate(rendered, start=1)
    )
    return (
        f'<h2>Attached Drawing Pictures / Reference Photos ({len(rendered)})</h2>'
        f'<div class="photo-grid">{cards}</div>'
    )


def format_cut_length_with_tol(length_m: float) -> str:
    """Format a wire cut length with its 10% length tolerance (e.g. '0.750 m (±0.075 m)')."""
    val = max(0.0, float(length_m))
    tol = default_length_tolerance_m(val)
    return f"{val:.3f} m (±{tol:.3f} m)"


def build_bom_rows(
    bundle: HarnessBundle,
    connectors_by_id: dict[int, ConnectorSpec] | None = None,
    wires_by_id: dict[int, WireSpec] | None = None,
) -> list[dict[str, str]]:
    """Build structured Bill of Materials rows (connectors, cables/wires, and rolled-up resistors)."""
    conns_map = connectors_by_id or {}
    wires_map = wires_by_id or {}
    h = bundle.harness
    eps = sorted(bundle.endpoints, key=lambda e: (e.sort_order, e.id or 0))
    cables = sorted(bundle.cables, key=lambda c: (c.sort_order, c.id or 0))
    conns = list(bundle.connections)

    bom_items: list[dict[str, str]] = []
    for ep in eps:
        cspec = conns_map.get(ep.connector_id)
        pn = cspec.part_number if cspec else f"CONN-ID-{ep.connector_id or 'TBD'}"
        alt_pns = ", ".join(cspec.alt_part_numbers) if (cspec and cspec.alt_part_numbers) else "-"
        desc = cspec.name if cspec else "Connector Endpoint"
        role_val = ep.role.value
        pin_cnt = str(cspec.pin_count) if cspec else "-"
        cur_txt = f"{float(cspec.rated_current_a):g} A" if (cspec and cspec.rated_current_a is not None) else "-"
        bom_items.append(
            {
                "item": str(len(bom_items) + 1),
                "ref": ep.designator,
                "category": f"Connector ({role_val})",
                "part_number": pn,
                "alt_pns": alt_pns,
                "description": desc,
                "spec": f"{pin_cnt} pins + CASE" if (cspec and cspec.has_case) else f"{pin_cnt} pins",
                "rated_current": cur_txt,
                "qty": "1",
            }
        )

    for cb in cables:
        wspec = wires_map.get(cb.wire_id)
        pn = wspec.part_number if wspec else f"WIRE-ID-{cb.wire_id or 'TBD'}"
        alt_pns = ", ".join(wspec.alt_part_numbers) if (wspec and wspec.alt_part_numbers) else "-"
        desc = wspec.name if wspec else "Wire / Cable Assembly"
        gauge = wspec.gauge if (wspec and wspec.gauge) else "-"
        wtype = wspec.wire_type if (wspec and wspec.wire_type) else "-"
        cur_txt = f"{float(wspec.rated_current_a):g} A" if (wspec and wspec.rated_current_a is not None) else "-"
        eff_cab_len = float(cb.length_m if cb.length_m is not None else h.length_m)
        qty_m = format_cut_length_with_tol(eff_cab_len)
        bom_items.append(
            {
                "item": str(len(bom_items) + 1),
                "ref": cb.cable_key,
                "category": f"Cable / Wire ({wtype})",
                "part_number": pn,
                "alt_pns": alt_pns,
                "description": desc,
                "spec": (
                    f"{gauge}, {wspec.core_count if wspec is not None else 1} cores"
                    + (" + SHLD" if (wspec and wspec.has_shield) else "")
                ),
                "rated_current": cur_txt,
                "qty": qty_m,
            }
        )

    res_groups: dict[tuple[str, float, float | None, float | None, bool], list[str]] = {}
    res_idx = 0
    for cn in conns:
        if not cn.has_resistor:
            continue
        res_idx += 1
        ref_des = f"R{res_idx}"
        key = (
            str(cn.resistor_pn or "").strip() or "RES-TBD",
            float(cn.resistor_ohm),  # type: ignore[arg-type]
            float(cn.resistor_tol_pct) if cn.resistor_tol_pct is not None else None,
            float(cn.resistor_power_w) if cn.resistor_power_w is not None else None,
            bool(cn.is_loop),
        )
        res_groups.setdefault(key, []).append(ref_des)

    for (r_pn, r_ohm, r_tol, r_pwr, r_is_loop), refs in res_groups.items():
        spec_parts = [format_resistance_ohm(r_ohm)]
        if r_tol is not None:
            spec_parts.append(f"±{r_tol:g}%")
        if r_pwr is not None and r_pwr > 0:
            spec_parts.append(f"{r_pwr:g} W")
        cur_txt = "-"
        if r_pwr is not None and r_pwr > 0 and r_ohm > 0:
            i_max = (r_pwr / r_ohm) ** 0.5
            cur_txt = f"{i_max * 1000:.1f} mA" if i_max < 1.0 else f"{i_max:.2f} A"
        bom_items.append(
            {
                "item": str(len(bom_items) + 1),
                "ref": ", ".join(refs),
                "category": "Resistor (Loop/Term)" if r_is_loop else "Resistor (Series)",
                "part_number": r_pn,
                "alt_pns": "-",
                "description": f"Resistor {format_resistance_ohm(r_ohm)}" + (f" {r_pwr:g}W" if r_pwr else ""),
                "spec": ", ".join(spec_parts),
                "rated_current": cur_txt,
                "qty": str(len(refs)),
            }
        )

    return bom_items


def render_bom_csv(
    bundle: HarnessBundle,
    connectors_by_id: dict[int, ConnectorSpec] | None = None,
    wires_by_id: dict[int, WireSpec] | None = None,
) -> str:
    """Render the harness Bill of Materials as a UTF-8 CSV string."""
    rows = build_bom_rows(bundle, connectors_by_id, wires_by_id)
    buf = io.StringIO()
    writer = csv.writer(buf)
    writer.writerow(
        ["Item", "Ref", "Category", "Part Number", "Alt Part Numbers", "Description", "Specification", "Rated Current", "Qty / Len"]
    )
    for b in rows:
        writer.writerow(
            [b["item"], b["ref"], b["category"], b["part_number"], b["alt_pns"], b["description"], b["spec"], b["rated_current"], b["qty"]]
        )
    return buf.getvalue()


def render_manufacturing_overview_html(
    bundle: HarnessBundle,
    connectors_by_id: dict[int, ConnectorSpec] | None = None,
    wires_by_id: dict[int, WireSpec] | None = None,
    issues: Sequence[ValidationIssue] | None = None,
    diagram_svg: str = "",
    draft_banner_text: str = "",
) -> str:
    """Render a standalone HTML manufacturing overview with parameters, current ratings, drawing, and BOM."""
    conns_map = connectors_by_id or {}
    wires_map = wires_by_id or {}
    found_issues = _resolve_validation_issues(bundle, conns_map, wires_map, issues)
    h = bundle.harness
    esc = html_lib.escape

    eps = sorted(bundle.endpoints, key=lambda e: (e.sort_order, e.id or 0))
    cables = sorted(bundle.cables, key=lambda c: (c.sort_order, c.id or 0))
    cables_by_key = {cb.cable_key: cb for cb in cables}
    conns = list(bundle.connections)

    conn_ratings: list[float] = []
    for ep in eps:
        cspec = conns_map.get(ep.connector_id)
        if cspec and cspec.rated_current_a is not None:
            conn_ratings.append(float(cspec.rated_current_a))

    wire_ratings: list[float] = []
    for cb in cables:
        wspec = wires_map.get(cb.wire_id)
        if wspec and wspec.rated_current_a is not None:
            wire_ratings.append(float(wspec.rated_current_a))

    all_ratings = conn_ratings + wire_ratings
    max_rated_a = f"{max(all_ratings):g} A" if all_ratings else "N/A"

    bom_items = build_bom_rows(bundle, conns_map, wires_map)

    bom_rows_html = "\n".join(
        f"""
        <tr>
          <td class="num">{esc(b['item'])}</td>
          <td class="mono"><strong>{esc(b['ref'])}</strong></td>
          <td>{esc(b['category'])}</td>
          <td class="mono"><strong>{esc(b['part_number'])}</strong></td>
          <td class="mono">{esc(b['alt_pns'])}</td>
          <td>{esc(b['description'])}</td>
          <td>{esc(b['spec'])}</td>
          <td class="num mono">{esc(b['rated_current'])}</td>
          <td class="num mono">{esc(b['qty'])}</td>
        </tr>
        """
        for b in bom_items
    )

    def _conn_sig_str(c: HarnessConnection) -> str:
        s = normalize_signal_label(c.signal_name)
        if s:
            return s
        return f"LOOP_{c.from_endpoint}_{c.from_pin}_{c.to_pin}" if c.is_loop else f"NET_{c.seq}"

    loop_count = sum(1 for c in conns if c.is_loop)
    wire_row_parts: list[str] = []
    for c in conns:
        wspec, gauge_s, eff_len = _resolve_connection_wire_meta(c, cables_by_key, wires_map, h.length_m)
        rated_s = f"{float(wspec.rated_current_a):g} A" if (wspec and wspec.rated_current_a is not None) else "-"
        wire_row_parts.append(
            f"""
        <tr>
          <td class="num">{esc(str(c.seq))}</td>
          <td><strong>{esc(_conn_sig_str(c))}</strong></td>
          <td class="mono">{esc(c.from_endpoint)}:{esc(c.from_pin)}</td>
          <td class="mono">{esc(_format_connection_via(c, include_resistor=True))}</td>
          <td class="mono">{esc(f"{c.to_endpoint}:{c.to_pin}" if c.to_endpoint else "NC/Stub")}</td>
          <td>{esc(gauge_s or "-")}</td>
          <td class="num mono">{esc(format_cut_length_with_tol(eff_len))}</td>
          <td class="num mono">{esc(rated_s)}</td>
        </tr>
        """
        )
    wire_rows_html = "\n".join(wire_row_parts)

    issues_html = _build_findings_section_html(found_issues, "Design &amp; Manufacturing Notes / Findings", section_cls="alert-panel")

    cat_l1 = str(h.cat_l1)
    cat_l2 = str(h.cat_l2)

    return f"""<!DOCTYPE html>
<html lang="en">
<head>
  <meta charset="utf-8" />
  <title>Cable Manufacturing Overview — {esc(h.dwg_no)} (Rev {esc(h.rev)})</title>
  <style>
{_BASE_REPORT_CSS}
    .meta-card span {{ font-size: 13px; font-weight: 600; display: block; }}
    .alert-panel {{ border: 1px solid #fcd34d; background: #fffbeb; color: #78350f; padding: 10px 14px; border-radius: 6px; margin-bottom: 14px; }}
    table {{ margin-bottom: 12px; }}
  </style>
</head>
<body>
  <div class="sheet">
    {_build_status_banner_html(h.status, draft_banner_text)}
    <h1>Cable &amp; Harness Manufacturing Overview</h1>
    {_build_report_header_html(h)}

    <div class="meta-grid">
      <div class="meta-card"><label>Classification</label><span>{esc(cat_l1)} / {esc(cat_l2)}</span></div>
      <div class="meta-card"><label>Nominal Length &amp; Tolerance</label><span>{h.length_m:.3f} m (&plusmn;{h.tol_m:.3f} m)</span></div>
      <div class="meta-card"><label>Max Rated Current</label><span>{esc(max_rated_a)}</span></div>
      <div class="meta-card"><label>Endpoints / Cables / Nets / Loops</label><span>{len(eps)} / {len(cables)} / {len(conns) - loop_count} / {loop_count}</span></div>
    </div>

    <div class="meta-card" style="margin-bottom:14px;"><label>Manufacturing &amp; Assembly Notes</label><div class="md-notes">{render_markdown_html(h.notes or "Standard harness fabrication and continuity check.")}</div></div>

    {issues_html}

    {(_build_harness_photo_section_html(bundle))}

    <h2>Harness Wiring Drawing</h2>
    <div class="drawing-box">
      {diagram_svg if (diagram_svg and diagram_svg.strip()) else '<span style="color:#64748b;font-size:12px;">No harness diagram available.</span>'}
    </div>

    <h2>Bill of Materials (BOM)</h2>
    <table>
      <thead>
        <tr>
          <th class="num">#</th>
          <th>Ref</th>
          <th>Category</th>
          <th>Part Number</th>
          <th>Alt Part Numbers</th>
          <th>Description</th>
          <th>Specification</th>
          <th class="num">Rated Current</th>
          <th class="num">Qty / Cut Len (&plusmn;10%)</th>
        </tr>
      </thead>
      <tbody>
        {bom_rows_html if bom_rows_html else '<tr><td colspan="9">No BOM components defined.</td></tr>'}
      </tbody>
    </table>

    <h2>Wire &amp; Net Routing Schedule</h2>
    <table>
      <thead>
        <tr>
          <th class="num">Seq</th>
          <th>Signal</th>
          <th>From</th>
          <th>Cable : Core</th>
          <th>To</th>
          <th>Gauge</th>
          <th class="num">Cut Length (&plusmn;10%)</th>
          <th class="num">Cable Rating</th>
        </tr>
      </thead>
      <tbody>
        {wire_rows_html if wire_rows_html else '<tr><td colspan="8">No wire connections or loops defined.</td></tr>'}
      </tbody>
    </table>

    <div class="actions">
      <button type="button" onclick="window.print()">Print / Save PDF</button>
      {('<button type="button" class="btn-secondary" onclick="downloadDiagramSvg()">Download SVG</button>' if (diagram_svg and diagram_svg.strip()) else '')}
      {_build_artifact_zip_link_html(h, draft_banner_text)}
    </div>
  </div>
  <script>
    function downloadDiagramSvg() {{
      const svgEl = document.querySelector('.drawing-box svg');
      if (!svgEl) return;
      const src = new XMLSerializer().serializeToString(svgEl);
      const blob = new Blob([src], {{ type: 'image/svg+xml;charset=utf-8' }});
      const a = document.createElement('a');
      a.href = URL.createObjectURL(blob);
      a.download = '{esc(harness_slug(h.dwg_no, h.rev))}_diagram.svg';
      document.body.appendChild(a);
      a.click();
      a.remove();
      setTimeout(() => URL.revokeObjectURL(a.href), 1000);
    }}
  </script>
</body>
</html>
"""
