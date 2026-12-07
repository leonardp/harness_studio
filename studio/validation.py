"""Electrical net graph collapsing (Union-Find), revision filtering, and bundle validation."""

from __future__ import annotations

import math
from typing import Sequence

from studio.models import (
    ConnectorSpec,
    ElectricalNet,
    Harness,
    HarnessBundle,
    HarnessConnection,
    HarnessEndpoint,
    ValidationCode,
    ValidationIssue,
    ValidationSeverity,
    WireSpec,
    canonical_drawing_base,
    normalize_alpha_revision,
    normalize_signal_label,
)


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
    """Validate a HarnessBundle for missing endpoints, out-of-range pins, cables, loops, and resistors."""
    issues: list[ValidationIssue] = []
    ep_by_desig: dict[str, HarnessEndpoint] = {ep.designator: ep for ep in bundle.endpoints}
    cables_by_key = {c.cable_key: c for c in bundle.cables}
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
            cab_obj = cables_by_key.get(ck)
            if cab_obj is None:
                issues.append(
                    ValidationIssue(
                        code=ValidationCode.MISSING_CABLE,
                        severity=ValidationSeverity.ERROR,
                        message=f"Row #{row.seq}: cable '{ck}' is not defined in harness cables.",
                        seq=row.seq,
                        endpoint=ck,
                    )
                )
            elif wires_by_id is not None and cab_obj.wire_id not in wires_by_id:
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
        elif tp:
            issues.append(
                ValidationIssue(
                    code=ValidationCode.MISSING_ENDPOINT,
                    severity=ValidationSeverity.ERROR,
                    message=f"Row #{row.seq}: target pin '{tp}' specified without a target endpoint.",
                    seq=row.seq,
                    endpoint="",
                    pin=tp,
                )
            )

        if row.has_any_resistor_field:
            r_ohm_val = float(row.resistor_ohm) if row.resistor_ohm is not None else None
            if r_ohm_val is None or not math.isfinite(r_ohm_val) or r_ohm_val <= 0.0:
                issues.append(
                    ValidationIssue(
                        code=ValidationCode.INVALID_RESISTOR,
                        severity=ValidationSeverity.ERROR,
                        message=f"Row #{row.seq}: resistor requires a positive finite resistance value (> 0 Ω).",
                        seq=row.seq,
                        endpoint=fe,
                        pin=fp,
                    )
                )
            r_pwr_val = float(row.resistor_power_w) if row.resistor_power_w is not None else None
            if r_pwr_val is None or not math.isfinite(r_pwr_val) or r_pwr_val <= 0.0:
                issues.append(
                    ValidationIssue(
                        code=ValidationCode.INVALID_RESISTOR,
                        severity=ValidationSeverity.ERROR,
                        message=f"Row #{row.seq}: resistor requires a positive finite power rating (W).",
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
            if row.resistor_tol_pct is not None:
                r_tol_val = float(row.resistor_tol_pct)
                if not math.isfinite(r_tol_val) or not (0.0 <= r_tol_val < 100.0):
                    issues.append(
                        ValidationIssue(
                            code=ValidationCode.INVALID_RESISTOR,
                            severity=ValidationSeverity.ERROR,
                            message=f"Row #{row.seq}: resistor tolerance must be finite and between 0% and <100%.",
                            seq=row.seq,
                            endpoint=fe,
                            pin=fp,
                        )
                    )

    return issues
