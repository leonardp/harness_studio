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
    format_resistance_ohm,
    format_resistor_summary,
    harness_slug,
    normalize_signal_label,
    ConnectorSpec,
    HarnessBundle,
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
DEFAULT_MIN_INSULATION_MOHM = 100
DEFAULT_RESISTOR_TOL_PCT = 1.0

_BASE_REPORT_CSS = """    body { font-family: system-ui, -apple-system, sans-serif; margin: 20px; color: #0f172a; background: #f8fafc; }
    .sheet { max-width: 1240px; margin: 0 auto; background: #ffffff; padding: 24px; border: 1px solid #cbd5e1; border-radius: 8px; }
    .drawing-box { border: 1px solid #cbd5e1; border-radius: 6px; padding: 12px; background: #ffffff; overflow-x: auto; text-align: center; margin: 10px 0 16px 0; }
    .drawing-box svg { display: block; width: 100%; max-width: 100%; height: auto; margin: 0 auto; }
    .drawing-box img, .sheet img { max-width: 100%; max-height: 200px; width: auto; height: auto; object-fit: contain; }
    .photo-grid { display: grid; grid-template-columns: repeat(2, minmax(0, 1fr)); gap: 12px; margin: 10px 0 16px 0; }
    .photo-card { border: 1px solid #cbd5e1; border-radius: 6px; padding: 10px; background: #ffffff; text-align: center; break-inside: avoid; page-break-inside: avoid; }
    .photo-card img { max-width: 100%; max-height: 280px; width: auto; height: auto; object-fit: contain; display: block; margin: 0 auto; }
    .photo-caption { font-size: 11px; color: #475569; margin-top: 6px; word-break: break-word; }
    h1 { margin: 0 0 6px 0; font-size: 20px; }
    h2 { margin: 18px 0 8px 0; font-size: 13px; text-transform: uppercase; letter-spacing: 0.04em; color: #334155; }
    .meta-grid { display: grid; grid-template-columns: repeat(4, minmax(0, 1fr)); gap: 10px; margin: 14px 0; }
    .meta-card { border: 1px solid #e2e8f0; border-radius: 6px; padding: 8px 10px; background: #f8fafc; }
    .meta-card label { display: block; font-size: 11px; color: #64748b; margin-bottom: 2px; }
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


def _pin_label_lookup(bundle: HarnessBundle) -> dict[tuple[str, str], str]:
    ep_id_to_desig = {ep.id: ep.designator for ep in bundle.endpoints if ep.id is not None}
    out: dict[tuple[str, str], str] = {}
    for ep_id, lbls in (bundle.pin_labels or {}).items():
        desig = ep_id_to_desig.get(ep_id)
        if not desig:
            continue
        for lbl in lbls:
            sig = normalize_signal_label(lbl.signal_name)
            if sig:
                out[(desig, str(lbl.pin_num).strip())] = sig
    return out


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
    has_shield = any(bool((c.shield_mode or "").strip()) for c in bundle.cables)
    active_rows = [
        r for r in sorted(bundle.connections, key=lambda x: (x.seq, x.id or 0)) if r.is_active
    ]
    pin_labels = _pin_label_lookup(bundle)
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
    has_shield = any(bool((c.shield_mode or "").strip()) for c in bundle.cables)
    nets = build_electrical_nets(bundle)
    if not nets:
        return []

    pin_labels = _pin_label_lookup(bundle)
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
        if w is not None and getattr(w, "rated_current_a", None) is not None:
            cable_rating_map[cab.cable_key] = float(w.rated_current_a)

    ep_rating_map: dict[str, float] = {}
    for ep in bundle.endpoints:
        c = conns_map.get(ep.connector_id)
        if c is not None and getattr(c, "rated_current_a", None) is not None:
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


def _build_draft_banner_html(banner_text: str) -> str:
    txt = html_lib.escape((banner_text or "").strip())
    if not txt:
        return ""
    return (
        '<div style="display:flex;align-items:center;justify-content:space-between;gap:10px;'
        'background:#fef3c7;border:2px solid #f59e0b;color:#78350f;'
        'padding:8px 14px;border-radius:6px;font-weight:700;letter-spacing:0.05em;'
        'text-transform:uppercase;margin-bottom:14px;">'
        f'<span>{txt}</span>'
        '<span style="background:#f59e0b;color:#fff;padding:2px 8px;border-radius:4px;font-size:11px;">DRAFT</span>'
        '</div>'
    )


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
    found_issues = (
        list(issues)
        if issues is not None
        else (validate_harness_bundle(bundle, conns_map, wires_map) if conns_map else [])
    )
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
            <tr{row_cls} data-min-r="{esc(r['min_resistance_ohm'])}" data-max-r="{esc(r['max_resistance_ohm'])}">
              <td class="num">{esc(r['seq'])}</td>
              <td><strong>{esc(r['signal'])}</strong></td>
              <td>{esc(r['test_type'])}</td>
              <td class="mono">{esc(r['from_pin'])}</td>
              <td class="mono">{esc(r['cable_core'])}</td>
              <td class="mono">{esc(r['to_pin'])}</td>
              <td>{esc(r['gauge'] or '-')}</td>
              <td class="num">{esc(r['length_m'])}</td>
              <td class="num">{esc(r['min_resistance_ohm'])}</td>
              <td class="num">{esc(r['max_resistance_ohm'])}</td>
              <td><input type="number" step="0.001" min="0" name="meas_r_{esc(r['seq'])}" class="inp-r" placeholder="Ω"{on_inp_attr} /></td>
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
            <tr{i_row_cls}>
              <td class="num">{esc(ir['seq'])}</td>
              <td><strong>{esc(ir['signal'])}</strong></td>
              <td class="mono"><strong>{esc(ir['probe_pin'])}</strong> <span style="color:#64748b">({esc(ir['net_nodes'])})</span></td>
              <td class="mono">{esc(ir['isolation_check'])}</td>
              <td class="num">{DEFAULT_MIN_INSULATION_MOHM} M&Omega;</td>
              <td><input type="number" step="0.1" min="0" name="meas_iso_{esc(ir['seq'])}" class="inp-iso" placeholder="M&Omega;" /></td>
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
        """  <script>
    function evalRow(inp) {
      const tr = inp.closest('tr');
      const minR = parseFloat(tr.dataset.minR || '0');
      const maxR = parseFloat(tr.dataset.maxR || '0.1');
      const val = parseFloat(inp.value);
      const sel = tr.querySelector('.sel-verdict');
      if (!isNaN(val) && sel) {
        const ok = val >= minR && val <= maxR;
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
    atr_zip_btn = (
        f'<a class="btn-link btn-secondary" href="{esc(artifact_bundle_url_for_harness(int(h.id), h.dwg_no, h.rev))}" download>Download Artifacts (.zip)</a>'
        if (include_script and h.id is not None and not draft_banner_text)
        else ""
    )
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
    .inp-r {{ width: 68px; padding: 3px 4px; border: 1px solid #94a3b8; border-radius: 4px; text-align: right; }}
    .inp-iso {{ width: 76px; padding: 3px 4px; border: 1px solid #94a3b8; border-radius: 4px; }}
    .sel-verdict {{ padding: 3px 4px; border: 1px solid #94a3b8; border-radius: 4px; background: #fff; }}
    .signoff-grid {{ display: grid; grid-template-columns: repeat(3, minmax(0, 1fr)); gap: 14px; margin-top: 18px; }}
    .signoff-box {{ border: 1px solid #cbd5e1; border-radius: 6px; padding: 10px; background: #f8fafc; }}
    .signoff-box label {{ display: block; font-size: 11px; color: #475569; margin-bottom: 4px; }}
    .signoff-box input {{ width: 100%; box-sizing: border-box; padding: 5px 6px; border: 1px solid #cbd5e1; border-radius: 4px; background: #fff; }}
  </style>
{script_tag}</head>
<body>
  <form class="sheet" onsubmit="return false;">
    {_build_draft_banner_html(draft_banner_text)}
    <h1>Continuity &amp; Isolation Acceptance Test Form</h1>
    <div><strong>Drawing:</strong> {esc(h.dwg_no)} &nbsp;|&nbsp; <strong>Rev:</strong> {esc(h.rev)} &nbsp;|&nbsp; <strong>Title:</strong> {esc(h.title)}</div>

    <div class="meta-grid">
      <div class="meta-card"><label>Nominal Length &amp; Tolerance</label><span>{h.length_m:.3f} m (&plusmn;{h.tol_m:.3f} m)</span></div>
      <div class="meta-card"><label>Serial / Batch ID</label><input type="text" name="batch_id" placeholder="e.g. LOT-2026-01" /></div>
      <div class="meta-card"><label>Conductivity / Resistance Meter ID</label><input type="text" name="continuity_meter_id" placeholder="e.g. DMM / Milliohmmeter" /></div>
      <div class="meta-card"><label>Insulation Tester / Megohmmeter ID</label><input type="text" name="insulation_meter_id" placeholder="e.g. Megohmmeter / Hipot" /></div>
    </div>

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
          <th class="num">Min R (&Omega;)</th>
          <th class="num">Max R (&Omega;)</th>
          <th class="num">Meas R (&Omega;)</th>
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
    images = bundle.effective_images()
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
            '<div class="drawing-box">'
            f'<img src="{html_lib.escape(data_uri)}" alt="{html_lib.escape(label)}" style="max-height:360px;max-width:100%;object-fit:contain;" />'
            f'<div class="photo-caption">{html_lib.escape(label)}</div>'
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
    conns = [c for c in bundle.connections if getattr(c, "is_active", True)]

    bom_items: list[dict[str, str]] = []
    for ep in eps:
        cspec = conns_map.get(ep.connector_id)
        pn = cspec.part_number if cspec else f"CONN-ID-{ep.connector_id or 'TBD'}"
        alt_pns = ", ".join(cspec.alt_part_numbers) if (cspec and cspec.alt_part_numbers) else "-"
        desc = cspec.name if cspec else "Connector Endpoint"
        role_val = ep.role.value if hasattr(ep.role, "value") else str(ep.role)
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
                "spec": f"{pin_cnt} pins",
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
        qty_m = f"{cb.length_m:.3f} m" if cb.length_m is not None else f"{h.length_m:.3f} m"
        bom_items.append(
            {
                "item": str(len(bom_items) + 1),
                "ref": cb.cable_key,
                "category": f"Cable / Wire ({wtype})",
                "part_number": pn,
                "alt_pns": alt_pns,
                "description": desc,
                "spec": f"{gauge}, {cb.wirecount or (wspec.wirecount if wspec else 1)} cores",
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
    found_issues = (
        list(issues)
        if issues is not None
        else (validate_harness_bundle(bundle, conns_map, wires_map) if conns_map else [])
    )
    h = bundle.harness
    esc = html_lib.escape

    eps = sorted(bundle.endpoints, key=lambda e: (e.sort_order, e.id or 0))
    cables = sorted(bundle.cables, key=lambda c: (c.sort_order, c.id or 0))
    cables_by_key = {cb.cable_key: cb for cb in cables}
    conns = [c for c in bundle.connections if getattr(c, "is_active", True)]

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
          <td class="num mono">{eff_len:.3f}</td>
          <td class="num mono">{esc(rated_s)}</td>
        </tr>
        """
        )
    wire_rows_html = "\n".join(wire_row_parts)

    issues_html = _build_findings_section_html(found_issues, "Design &amp; Manufacturing Notes / Findings", section_cls="alert-panel")

    cat_l1 = h.cat_l1.value if hasattr(h.cat_l1, "value") else str(h.cat_l1)
    cat_l2 = h.cat_l2.value if hasattr(h.cat_l2, "value") else str(h.cat_l2)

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
    {_build_draft_banner_html(draft_banner_text)}
    <h1>Cable &amp; Harness Manufacturing Overview</h1>
    <div><strong>Drawing:</strong> {esc(h.dwg_no)} &nbsp;|&nbsp; <strong>Rev:</strong> {esc(h.rev)} &nbsp;|&nbsp; <strong>Title:</strong> {esc(h.title)}</div>

    <div class="meta-grid">
      <div class="meta-card"><label>Classification</label><span>{esc(cat_l1)} / {esc(cat_l2)}</span></div>
      <div class="meta-card"><label>Nominal Length &amp; Tolerance</label><span>{h.length_m:.3f} m (&plusmn;{h.tol_m:.3f} m)</span></div>
      <div class="meta-card"><label>Max Rated Current</label><span>{esc(max_rated_a)}</span></div>
      <div class="meta-card"><label>Endpoints / Cables / Nets / Loops</label><span>{len(eps)} / {len(cables)} / {len(conns) - loop_count} / {loop_count}</span></div>
    </div>

    <div class="meta-card" style="margin-bottom:14px;"><label>Manufacturing &amp; Assembly Notes</label><div style="font-size:13px;font-weight:500;white-space:pre-line;">{esc(h.notes or "Standard harness fabrication and continuity check.")}</div></div>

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
          <th class="num">Qty / Len</th>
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
          <th class="num">Length (m)</th>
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
      {(f'<a class="btn-link btn-secondary" href="{esc(artifact_bundle_url_for_harness(int(h.id), h.dwg_no, h.rev))}" download>Download Artifacts (.zip)</a>' if (h.id is not None and not draft_banner_text) else '')}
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
