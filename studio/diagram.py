"""Pure-Python multi-column topological SVG wiring diagram renderer (zero external dependencies)."""

from __future__ import annotations

from collections import defaultdict, deque
from dataclasses import dataclass, field
import html as html_lib
import threading
from typing import Callable

from studio.harness import (
    DEFAULT_DIAGRAM_RENDERER,
    DISABLED_DIAGRAM_RENDERER,
    SHIELD_CORE_LABEL,
    ConnectorSpec,
    EndpointRole,
    HarnessBundle,
    HarnessCable,
    HarnessConnection,
    HarnessEndpoint,
    WireSpec,
    build_electrical_nets,
    format_resistance_ohm,
    normalize_diagram_renderer,
    normalize_signal_label,
    pin_signal_lookup,
    pin_sort_key,
    probe_image_dimensions,
    resolve_image_src,
)

# IEC 60757 standard wire insulation color hex palette
_WIRE_COLOR_HEX: dict[str, str] = {
    "BK": "#1e293b",
    "BN": "#78350f",
    "RD": "#dc2626",
    "OG": "#ea580c",
    "YE": "#eab308",
    "GN": "#16a34a",
    "BU": "#2563eb",
    "VT": "#7c3aed",
    "GY": "#64748b",
    "WH": "#f8fafc",
    "PK": "#ec4899",
    "GD": "#ca8a04",
    "TQ": "#0891b2",
    "SR": "#94a3b8",
    "SL": "#94a3b8",
    "SHIELD": "#475569",
    "SHLD": "#475569",
}

_LIGHT_COLORS = {"WH", "YE", "SR", "SL"}
_FOLD_BAND_STEP = 4  # Fold wide diagrams into bands of 5 visual slots (3 connectors + 2 cables)
CONNECTOR_IMG_HEIGHT = 60     # Connectors are uniformly restrained by height (px)
WIRE_IMG_WIDTH = 140          # Wires/cables are uniformly restrained by width (px)
WIRE_IMG_MAX_HEIGHT = 140     # Safety vertical cap for unusually tall portrait wire photos
WIRE_IMG_DEFAULT_HEIGHT = 60  # Fallback height when path-only wire dimensions cannot be probed

NodeId = tuple[str, str]
ResolvedSegment = tuple[NodeId, NodeId, tuple[str, str], tuple[str, str], list[str], str, str, str]
StubSegment = tuple[NodeId, tuple[str, str], list[str]]


@dataclass(slots=True)
class _DiagramInputs:
    endpoints: list[HarnessEndpoint]
    cables: list[HarnessCable]
    all_active: list[HarnessConnection]
    active_conns: list[HarnessConnection]
    loops: list[HarnessConnection]
    cab_by_key: dict[str, HarnessCable]
    labels_by_ep: dict[str, dict[str, str]]
    pins_by_ep: dict[str, list[str]]
    full_pin_count_by_ep: dict[str, int]
    cores_by_cab: dict[str, list[str]]
    loops_by_ep: dict[str, list[HarnessConnection]]


@dataclass(slots=True)
class _FoldedPlan:
    ep_col: dict[str, int]
    cab_col: dict[str, int]
    back_edges: set[tuple[str, str]]
    folded: bool
    num_bands: int
    node_band: dict[NodeId, int]
    node_slot: dict[NodeId, int]
    band_slot_nodes: dict[tuple[int, int], list[NodeId]]
    cont_eps_by_band: dict[int, list[str]]
    continued_ep_set: set[str]
    resolved_segments: list[ResolvedSegment]
    stub_segments: list[StubSegment]
    seg_modes: list[str]
    cross_band_indices: list[int]
    slot_right_jogs: dict[tuple[int, int], int]
    slot_left_jogs: dict[tuple[int, int], int]
    band_top_lanes: dict[int, list[int]]
    band_bot_lanes: dict[int, list[int]]


@dataclass(slots=True)
class _BandGeometry:
    header_band_h: int
    band_v_gap: int
    pin_row_h: int
    core_row_h: int
    jog_base: int
    jog_step: int
    bus_lane_step: int
    used_slots: list[int]
    max_slot: int
    band_max_slot: dict[int, int]
    max_left_loops: int
    max_right_loops: int
    left_loop_allow: int
    right_loop_allow: int
    slot_x: dict[int, int]
    slot_w: dict[int, int]
    bus_x_start: int
    canvas_w: int
    canvas_h: int
    ep_img_map: dict[str, str]
    ep_img_size: dict[str, tuple[int, int]]
    cab_img_map: dict[str, str]
    cab_img_size: dict[str, tuple[int, int]]
    node_h: dict[NodeId, int]
    node_hdr_h: dict[NodeId, int]
    node_y: dict[NodeId, int]
    port_y: dict[tuple[NodeId, str], int]
    band_top_y: dict[int, int]
    band_bottom_y: dict[int, int]
    node_left_ports: set[tuple[NodeId, str]] = field(default_factory=set)
    node_right_ports: set[tuple[NodeId, str]] = field(default_factory=set)


def _esc(val: object) -> str:
    return html_lib.escape(str(val or ""), quote=True)


def _resolve_core_color_tokens(
    core_tok: str,
    wire_spec: WireSpec | None,
) -> tuple[list[str], bool]:
    """Resolve 1 or 2 IEC color codes for a cable core token and whether it matched a known color."""
    raw = str(core_tok or "").strip().upper()
    if raw in ("SHIELD", "SHLD"):
        return ["SHIELD"], True
    parts = [p.strip() for p in raw.replace("-", "/").split("/") if p.strip()]
    if parts and all(p in _WIRE_COLOR_HEX for p in parts):
        return parts[:2], True
    if wire_spec is not None and wire_spec.colors and raw.isdigit():
        idx = int(raw) - 1
        if 0 <= idx < len(wire_spec.colors):
            col_entry = str(wire_spec.colors[idx]).strip().upper()
            sub = [p.strip() for p in col_entry.replace("-", "/").split("/") if p.strip()]
            if sub and all(p in _WIRE_COLOR_HEX for p in sub):
                return sub[:2], True
    return ["BU"], False


def _color_tokens_for_core(
    core_tok: str,
    wire_spec: WireSpec | None,
) -> list[str]:
    """Resolve 1 or 2 IEC color codes for a cable core token (by color name or 1-based index)."""
    tokens, _known = _resolve_core_color_tokens(core_tok, wire_spec)
    return tokens


def _stroke_for_tokens(tokens: list[str]) -> tuple[str, bool]:
    primary = _WIRE_COLOR_HEX.get(tokens[0], "#2563eb")
    return primary, tokens[0] in _LIGHT_COLORS


def _resistor_badge_label(cn: HarnessConnection) -> str:
    if not cn.has_resistor:
        return ""
    val_txt = format_resistance_ohm(cn.resistor_ohm)
    if cn.resistor_tol_pct is not None:
        val_txt += f" ±{float(cn.resistor_tol_pct):g}%"
    return val_txt


def _assign_topological_columns(
    endpoints: list[HarnessEndpoint],
    cables: list[HarnessCable],
    connections: list[HarnessConnection],
) -> tuple[dict[str, int], dict[str, int], set[tuple[str, str]]]:
    """Assign connectors to even columns (0, 2, ...) and cables to odd columns (1, 3, ...)."""
    ep_order = {ep.designator: idx for idx, ep in enumerate(endpoints)}
    cab_order = {c.cable_key: idx for idx, c in enumerate(cables)}

    adj: dict[NodeId, list[NodeId]] = defaultdict(list)
    indeg: dict[NodeId, int] = {("ep", ep.designator): 0 for ep in endpoints}
    for c in cables:
        indeg[("cab", c.cable_key)] = 0

    seen_edges: set[tuple[NodeId, NodeId]] = set()
    for row in connections:
        fe = (row.from_endpoint or "").strip()
        ck = (row.cable_key or "").strip()
        te = (row.to_endpoint or "").strip()
        if fe and ck and ("ep", fe) in indeg and ("cab", ck) in indeg:
            e1 = (("ep", fe), ("cab", ck))
            if e1 not in seen_edges:
                seen_edges.add(e1)
                adj[e1[0]].append(e1[1])
                indeg[e1[1]] += 1
        if ck and te and ("cab", ck) in indeg and ("ep", te) in indeg:
            e2 = (("cab", ck), ("ep", te))
            if e2 not in seen_edges:
                seen_edges.add(e2)
                adj[e2[0]].append(e2[1])
                indeg[e2[1]] += 1
        elif not ck and fe and te and fe != te and ("ep", fe) in indeg and ("ep", te) in indeg:
            e_dir = (("ep", fe), ("ep", te))
            if e_dir not in seen_edges:
                seen_edges.add(e_dir)
                adj[e_dir[0]].append(e_dir[1])
                indeg[e_dir[1]] += 1

    ep_by_desig = {e.designator: e for e in endpoints}

    def _node_sort_key(n: NodeId) -> tuple[int, int, int]:
        kind, key = n
        if kind == "ep":
            ep_obj = ep_by_desig.get(key)
            role_rank = (
                0
                if (ep_obj and ep_obj.role == EndpointRole.SOURCE)
                else (1 if (ep_obj and ep_obj.role == EndpointRole.BRANCH) else 2)
            )
            return (0, role_rank, ep_order.get(key, 999))
        return (1, 0, cab_order.get(key, 999))

    all_nodes = sorted(indeg.keys(), key=_node_sort_key)
    dag_adj: dict[NodeId, list[NodeId]] = defaultdict(list)
    dag_indeg: dict[NodeId, int] = {n: 0 for n in all_nodes}
    back_edges: set[tuple[str, str]] = set()
    state_vis: dict[NodeId, int] = {}

    def _dfs(u: NodeId) -> None:
        state_vis[u] = 1
        for v in adj.get(u, []):
            st = state_vis.get(v, 0)
            if st == 1:
                back_edges.add((f"{u[0]}:{u[1]}", f"{v[0]}:{v[1]}"))
                continue
            dag_adj[u].append(v)
            dag_indeg[v] += 1
            if st == 0:
                _dfs(v)
        state_vis[u] = 2

    for n in all_nodes:
        if state_vis.get(n, 0) == 0:
            _dfs(n)

    layer: dict[NodeId, int] = {}
    q: deque[NodeId] = deque()
    for n in all_nodes:
        if dag_indeg[n] == 0:
            layer[n] = 0 if n[0] == "ep" else 1
            q.append(n)

    while q:
        u = q.popleft()
        u_col = layer[u]
        for v in dag_adj.get(u, []):
            cand = u_col + 1
            if (v[0] == "ep" and cand % 2 == 1) or (v[0] == "cab" and cand % 2 == 0):
                cand += 1
            if cand > layer.get(v, -1):
                layer[v] = cand
            dag_indeg[v] -= 1
            if dag_indeg[v] == 0:
                q.append(v)

    ep_col = {ep.designator: (layer.get(("ep", ep.designator), 0) + (layer.get(("ep", ep.designator), 0) % 2)) for ep in endpoints}
    cab_col = {cab.cable_key: (layer.get(("cab", cab.cable_key), 1) + (1 - (layer.get(("cab", cab.cable_key), 1) % 2))) for cab in cables}
    return ep_col, cab_col, back_edges


def _col_to_band_slot(c_idx: int, *, folded: bool) -> tuple[int, int]:
    """Map a logical column index to (band_index, visual_slot)."""
    if not folded or c_idx <= _FOLD_BAND_STEP:
        return (0, c_idx)
    return ((c_idx - 1) // _FOLD_BAND_STEP, ((c_idx - 1) % _FOLD_BAND_STEP) + 1)


def _build_diagram_inputs(
    bundle: HarnessBundle,
    conns_map: dict[int, ConnectorSpec],
    wires_map: dict[int, WireSpec],
    *,
    hide_unconnected_pins: bool = False,
) -> _DiagramInputs:
    """Phase 1: collect sorted endpoints, cables, pin labels, pins, cable cores, and connector loops."""
    endpoints = sorted(bundle.endpoints, key=lambda e: (e.sort_order, e.id or 0))
    cables = sorted(bundle.cables, key=lambda c: (c.sort_order, c.id or 0))
    all_active = sorted(bundle.connections, key=lambda r: (r.seq, r.id or 0))
    loops = [c for c in all_active if c.is_loop]
    active_conns = [c for c in all_active if not c.is_loop]

    labels_by_ep: dict[str, dict[str, str]] = {ep.designator: {} for ep in endpoints}
    for (ep_desig, pin_tok), sig in pin_signal_lookup(bundle).items():
        labels_by_ep.setdefault(ep_desig, {})[pin_tok] = sig

    connected_pins_by_ep: dict[str, set[str]] = defaultdict(set)
    for cn in all_active:
        if cn.from_endpoint and cn.from_pin:
            connected_pins_by_ep[cn.from_endpoint.strip()].add(str(cn.from_pin).strip())
        if cn.to_endpoint and cn.to_pin:
            connected_pins_by_ep[cn.to_endpoint.strip()].add(str(cn.to_pin).strip())

    pins_by_ep: dict[str, list[str]] = {}
    full_pin_count_by_ep: dict[str, int] = {}
    for ep in endpoints:
        spec = conns_map.get(ep.connector_id)
        connected = connected_pins_by_ep.get(ep.designator, set())
        if spec and (spec.pins or spec.pin_count):
            all_ep_pins = spec.effective_pins()
            full_pin_count_by_ep[ep.designator] = len(all_ep_pins)
            if hide_unconnected_pins and connected:
                filtered = [p for p in all_ep_pins if p in connected]
                extras = sorted((connected - set(filtered)), key=pin_sort_key)
                ep_pins = filtered + extras
            else:
                ep_pins = all_ep_pins
        else:
            ep_pins = sorted(connected, key=pin_sort_key) or ["1"]
            full_pin_count_by_ep[ep.designator] = len(ep_pins)
        pins_by_ep[ep.designator] = ep_pins

    cores_by_cab: dict[str, list[str]] = {}
    for cab in cables:
        w_spec = wires_map.get(cab.wire_id)
        used_cores: list[str] = []
        for cn in active_conns:
            if cn.cable_key == cab.cable_key:
                cc = str(cn.cable_core or "").strip()
                if cc and cc not in used_cores:
                    used_cores.append(cc)
        if used_cores:
            cores_by_cab[cab.cable_key] = used_cores
        else:
            wc = w_spec.core_count if w_spec is not None else 1
            base_cores = [str(i) for i in range(1, wc + 1)]
            if w_spec and w_spec.has_shield:
                base_cores.append(SHIELD_CORE_LABEL)
            cores_by_cab[cab.cable_key] = base_cores

    loops_by_ep: dict[str, list[HarnessConnection]] = defaultdict(list)
    for lp in loops:
        loops_by_ep[lp.from_endpoint.strip()].append(lp)

    return _DiagramInputs(
        endpoints=endpoints,
        cables=cables,
        all_active=all_active,
        active_conns=active_conns,
        loops=loops,
        cab_by_key={c.cable_key: c for c in cables},
        labels_by_ep=labels_by_ep,
        pins_by_ep=pins_by_ep,
        full_pin_count_by_ep=full_pin_count_by_ep,
        cores_by_cab=cores_by_cab,
        loops_by_ep=loops_by_ep,
    )


def _assign_folded_bands(
    inp: _DiagramInputs,
    wires_map: dict[int, WireSpec],
) -> _FoldedPlan:
    """Phase 2: assign topological columns, fold wide chains into bands, and classify wire routes."""
    ep_col, cab_col, back_edges = _assign_topological_columns(inp.endpoints, inp.cables, inp.active_conns)
    all_cols = list(ep_col.values()) + list(cab_col.values())
    max_col = max(all_cols) if all_cols else 0
    folded = max_col > _FOLD_BAND_STEP

    node_band: dict[NodeId, int] = {}
    node_slot: dict[NodeId, int] = {}
    band_slot_nodes: dict[tuple[int, int], list[NodeId]] = defaultdict(list)

    for ep in inp.endpoints:
        b_idx, s_idx = _col_to_band_slot(ep_col[ep.designator], folded=folded)
        node_band[("ep", ep.designator)] = b_idx
        node_slot[("ep", ep.designator)] = s_idx
        band_slot_nodes[(b_idx, s_idx)].append(("ep", ep.designator))
    for cab in inp.cables:
        b_idx, s_idx = _col_to_band_slot(cab_col[cab.cable_key], folded=folded)
        node_band[("cab", cab.cable_key)] = b_idx
        node_slot[("cab", cab.cable_key)] = s_idx
        band_slot_nodes[(b_idx, s_idx)].append(("cab", cab.cable_key))

    num_bands = (max(node_band.values()) + 1) if node_band else 1

    cont_eps_by_band: dict[int, list[str]] = defaultdict(list)
    continued_ep_set: set[str] = set()
    if folded:
        for cn in inp.active_conns:
            fe, ck, te = cn.from_endpoint.strip(), cn.cable_key.strip(), cn.to_endpoint.strip()
            if fe in ep_col:
                b_fe = node_band[("ep", fe)]
                target_band: int | None = None
                if ck and ck in cab_col:
                    target_band = node_band[("cab", ck)]
                elif not ck and te and te in ep_col:
                    target_band = node_band[("ep", te)]
                if target_band is not None and target_band == b_fe + 1 and ep_col[fe] == target_band * _FOLD_BAND_STEP:
                    if fe not in cont_eps_by_band[target_band]:
                        cont_eps_by_band[target_band].append(fe)
                        continued_ep_set.add(fe)
                        cont_node = ("cont_ep", f"{target_band}:{fe}")
                        node_band[cont_node] = target_band
                        node_slot[cont_node] = 0
                        band_slot_nodes[(target_band, 0)].append(cont_node)

    resolved_segments: list[ResolvedSegment] = []
    stub_segments: list[StubSegment] = []

    for cn in inp.active_conns:
        fe, fp = cn.from_endpoint.strip(), str(cn.from_pin).strip()
        ck, cc = cn.cable_key.strip(), str(cn.cable_core).strip()
        te, tp = cn.to_endpoint.strip(), str(cn.to_pin).strip()
        cab_obj = inp.cab_by_key.get(ck)
        w_spec = wires_map.get(cab_obj.wire_id) if cab_obj else None
        col_tokens = _color_tokens_for_core(cc, w_spec) if ck else ["BU"]
        res_lbl = _resistor_badge_label(cn)

        if ck and fe in ep_col and ck in cab_col:
            dst_n = ("cab", ck)
            dst_b = node_band[dst_n]
            cont_cand = ("cont_ep", f"{dst_b}:{fe}")
            src_n = cont_cand if cont_cand in node_band else ("ep", fe)
            resolved_segments.append((src_n, dst_n, (fe, fp), (ck, cc), col_tokens, res_lbl, f"ep:{fe}", f"cab:{ck}"))
        if ck and ck in cab_col:
            if te and te in ep_col:
                resolved_segments.append((("cab", ck), ("ep", te), (ck, cc), (te, tp), col_tokens, "", f"cab:{ck}", f"ep:{te}"))
            elif not te:
                stub_segments.append((("cab", ck), (ck, cc), col_tokens))
        elif not ck and fe in ep_col and te in ep_col and fe != te:
            dst_n = ("ep", te)
            dst_b = node_band[dst_n]
            cont_cand = ("cont_ep", f"{dst_b}:{fe}")
            src_n = cont_cand if cont_cand in node_band else ("ep", fe)
            resolved_segments.append((src_n, dst_n, (fe, fp), (te, tp), col_tokens, res_lbl, f"ep:{fe}", f"ep:{te}"))

    seg_modes: list[str] = []
    cross_band_indices: list[int] = []
    slot_right_jogs: dict[tuple[int, int], int] = defaultdict(int)
    slot_left_jogs: dict[tuple[int, int], int] = defaultdict(int)
    band_top_lanes: dict[int, list[int]] = defaultdict(list)
    band_bot_lanes: dict[int, list[int]] = defaultdict(list)

    for seg_idx, (src_n, dst_n, _k1, _k2, _toks, res_lbl, raw_s, raw_d) in enumerate(resolved_segments):
        b1, b2 = node_band[src_n], node_band[dst_n]
        s1, s2 = node_slot[src_n], node_slot[dst_n]
        lane_h = 24 if res_lbl else 12
        if b1 != b2:
            seg_modes.append("cross_band")
            cross_band_indices.append(seg_idx)
            slot_right_jogs[(b1, s1)] += 1
            slot_left_jogs[(b2, s2)] += 1
            band_bot_lanes[b1].append(lane_h)
            band_top_lanes[b2].append(12)
        elif (raw_s, raw_d) in back_edges or s2 < s1:
            seg_modes.append("back_bot")
            is_ep_start = src_n[0] in ("ep", "cont_ep")
            if is_ep_start:
                slot_left_jogs[(b1, s1)] += 1
                slot_right_jogs[(b1, s2)] += 1
            else:
                slot_right_jogs[(b1, s1)] += 1
                slot_left_jogs[(b1, s2)] += 1
            band_bot_lanes[b1].append(lane_h)
        elif s2 - s1 > 1:
            seg_modes.append("skip_top")
            slot_right_jogs[(b1, s1)] += 1
            slot_left_jogs[(b1, s2)] += 1
            band_top_lanes[b1].append(lane_h)
        else:
            seg_modes.append("direct")

    return _FoldedPlan(
        ep_col=ep_col,
        cab_col=cab_col,
        back_edges=back_edges,
        folded=folded,
        num_bands=num_bands,
        node_band=node_band,
        node_slot=node_slot,
        band_slot_nodes=band_slot_nodes,
        cont_eps_by_band=cont_eps_by_band,
        continued_ep_set=continued_ep_set,
        resolved_segments=resolved_segments,
        stub_segments=stub_segments,
        seg_modes=seg_modes,
        cross_band_indices=cross_band_indices,
        slot_right_jogs=slot_right_jogs,
        slot_left_jogs=slot_left_jogs,
        band_top_lanes=band_top_lanes,
        band_bot_lanes=band_bot_lanes,
    )


def _compute_band_geometry(
    inp: _DiagramInputs,
    plan: _FoldedPlan,
    conns_map: dict[int, ConnectorSpec],
    wires_map: dict[int, WireSpec],
) -> _BandGeometry:
    """Phase 3: compute margins, inter-column gaps, right bus gutter, and barycenter vertical layout."""
    header_band_h = 68
    ep_box_w = 188 if plan.folded else 210
    cab_box_w = 166 if plan.folded else 186
    base_col_gap = 56 if plan.folded else 78
    jog_base = 10
    jog_step = 7
    bus_lane_step = 11
    node_v_gap = 26
    band_v_gap = 34
    pin_row_h = 22
    core_row_h = 24

    used_slots = sorted({s for (_b, s) in plan.band_slot_nodes.keys()})
    max_slot = max(used_slots) if used_slots else 0

    band_max_slot: dict[int, int] = {}
    for b_i in range(plan.num_bands):
        b_slots = [s for (bb, s) in plan.band_slot_nodes.keys() if bb == b_i and plan.band_slot_nodes[(bb, s)]]
        band_max_slot[b_i] = max(b_slots) if b_slots else 0

    max_left_loops = max(
        (len(inp.loops_by_ep.get(ep.designator, [])) for ep in inp.endpoints if plan.node_slot[("ep", ep.designator)] == 0),
        default=0,
    )
    max_right_loops = max(
        (
            len(inp.loops_by_ep.get(ep.designator, []))
            for ep in inp.endpoints
            if plan.node_slot[("ep", ep.designator)] == max_slot and max_slot > 0
        ),
        default=0,
    )
    slot0_left_jogs = max((plan.slot_left_jogs.get((b_i, 0), 0) for b_i in range(plan.num_bands)), default=0)
    left_jog_allow = (jog_base + max(0, slot0_left_jogs - 1) * jog_step + 12) if slot0_left_jogs else 0
    left_loop_allow = (44 + max_left_loops * 22) if max_left_loops else 0
    left_margin = 22 + left_loop_allow + left_jog_allow

    slot_x: dict[int, int] = {}
    slot_w: dict[int, int] = {}
    cur_x = left_margin
    for idx_u, s_idx in enumerate(used_slots):
        is_cab_slot = s_idx % 2 == 1
        w = cab_box_w if is_cab_slot else ep_box_w
        if idx_u > 0:
            prev_s = used_slots[idx_u - 1]
            prev_r_jogs = max((plan.slot_right_jogs.get((b_i, prev_s), 0) for b_i in range(plan.num_bands)), default=0)
            cur_l_jogs = max((plan.slot_left_jogs.get((b_i, s_idx), 0) for b_i in range(plan.num_bands)), default=0)
            req_gap = base_col_gap
            if prev_r_jogs or cur_l_jogs:
                r_span = (jog_base + max(0, prev_r_jogs - 1) * jog_step) if prev_r_jogs else 0
                l_span = (jog_base + max(0, cur_l_jogs - 1) * jog_step) if cur_l_jogs else 0
                req_gap = max(req_gap, r_span + l_span + 18)
            if not is_cab_slot and 0 < s_idx < max_slot:
                interior_loops = max(
                    (
                        len(inp.loops_by_ep.get(k, []))
                        for b_i in range(plan.num_bands)
                        for kind, k in plan.band_slot_nodes.get((b_i, s_idx), [])
                        if kind == "ep" and s_idx < band_max_slot.get(b_i, max_slot)
                    ),
                    default=0,
                )
                if interior_loops:
                    req_gap = max(req_gap, 42 + interior_loops * 18)
            cur_x += req_gap
        slot_x[s_idx] = cur_x
        slot_w[s_idx] = w
        cur_x += w

    max_right_x = cur_x
    max_slot_r_jogs = max((plan.slot_right_jogs.get((b_i, max_slot), 0) for b_i in range(plan.num_bands)), default=0)
    right_loop_allow = (44 + max_right_loops * 22) if max_right_loops else 0
    right_jog_allow = (jog_base + max(0, max_slot_r_jogs - 1) * jog_step + 14) if max_slot_r_jogs else 0
    has_rightmost_stubs = any(plan.node_slot[cab_n] == max_slot for cab_n, _k1, _toks in plan.stub_segments)
    stub_allow = 52 if has_rightmost_stubs else 0

    outer_r_allow = right_loop_allow + right_jog_allow
    bus_x_start = max_right_x + max(outer_r_allow, stub_allow, 16)
    n_cross = len(plan.cross_band_indices)
    bus_span = (n_cross * bus_lane_step + 16) if n_cross else 0
    right_margin = 22 + (0 if n_cross else max(outer_r_allow, stub_allow))
    canvas_w = max(680, (bus_x_start + bus_span + 18) if n_cross else (max_right_x + right_margin))

    def _spec_image_info(spec: ConnectorSpec | WireSpec | None) -> tuple[str, tuple[float, float] | None]:
        if spec is None:
            return "", None
        src = resolve_image_src(spec.image_path, spec.image_blob, spec.image_mime)
        if not src:
            return "", None
        return src, probe_image_dimensions(spec.image_blob, spec.image_path)

    ep_img_map: dict[str, str] = {}
    ep_img_size: dict[str, tuple[int, int]] = {}
    cab_img_map: dict[str, str] = {}
    cab_img_size: dict[str, tuple[int, int]] = {}
    node_h: dict[NodeId, int] = {}
    node_hdr_h: dict[NodeId, int] = {}
    for ep in inp.endpoints:
        img_src, nat_dims = _spec_image_info(conns_map.get(ep.connector_id))
        ep_img_map[ep.designator] = img_src
        if img_src:
            max_w = slot_w[plan.node_slot[("ep", ep.designator)]] - 20
            if nat_dims is not None:
                nat_w, nat_h = nat_dims
                img_h = CONNECTOR_IMG_HEIGHT
                img_w = max(1, round(img_h * nat_w / nat_h))
                if img_w > max_w:
                    img_w = max_w
                    img_h = max(1, round(img_w * nat_h / nat_w))
            else:
                img_w, img_h = max_w, CONNECTOR_IMG_HEIGHT
            ep_img_size[ep.designator] = (img_w, img_h)
            hh = 44 + 4 + (CONNECTOR_IMG_HEIGHT + 4) + 4
        else:
            hh = 46
        node_hdr_h[("ep", ep.designator)] = hh
        node_h[("ep", ep.designator)] = hh + max(1, len(inp.pins_by_ep[ep.designator])) * pin_row_h + 8
    for b_i, desigs in plan.cont_eps_by_band.items():
        for desig in desigs:
            cnode = ("cont_ep", f"{b_i}:{desig}")
            node_hdr_h[cnode] = 36
            node_h[cnode] = 36 + max(1, len(inp.pins_by_ep[desig])) * pin_row_h + 8
    for cab in inp.cables:
        img_src, nat_dims = _spec_image_info(wires_map.get(cab.wire_id))
        cab_img_map[cab.cable_key] = img_src
        if img_src:
            max_w = slot_w[plan.node_slot[("cab", cab.cable_key)]] - 20
            target_w = min(WIRE_IMG_WIDTH, max_w)
            if nat_dims is not None:
                nat_w, nat_h = nat_dims
                img_w = target_w
                img_h = max(16, round(img_w * nat_h / nat_w))
                if img_h > WIRE_IMG_MAX_HEIGHT:
                    img_h = WIRE_IMG_MAX_HEIGHT
                    img_w = max(1, round(img_h * nat_w / nat_h))
            else:
                img_w, img_h = target_w, WIRE_IMG_DEFAULT_HEIGHT
            cab_img_size[cab.cable_key] = (img_w, img_h)
            hh = 44 + 4 + (img_h + 4) + 4
        else:
            hh = 46
        w_spec_h = wires_map.get(cab.wire_id)
        shield_extra = 20 if (w_spec_h and w_spec_h.has_shield) else 0
        node_hdr_h[("cab", cab.cable_key)] = hh
        node_h[("cab", cab.cable_key)] = hh + max(1, len(inp.cores_by_cab[cab.cable_key])) * core_row_h + shield_extra + 8

    preds_of: dict[NodeId, list[tuple[NodeId, str]]] = defaultdict(list)
    for src_n, dst_n, k1, _k2, _toks, _rl, _rs, _rd in plan.resolved_segments:
        if plan.node_band[src_n] == plan.node_band[dst_n] and plan.node_slot[src_n] < plan.node_slot[dst_n]:
            preds_of[dst_n].append((src_n, k1[1]))

    node_y: dict[NodeId, int] = {}
    port_y: dict[tuple[NodeId, str], int] = {}
    band_top_y: dict[int, int] = {}
    band_bottom_y: dict[int, int] = {}

    cur_band_y = header_band_h + 18
    for b_idx in range(plan.num_bands):
        band_top_y[b_idx] = cur_band_y
        top_pad = 10 + sum(plan.band_top_lanes[b_idx])
        y_start = cur_band_y + top_pad
        max_b_bottom = y_start + 80

        for s_idx in used_slots:
            items = list(plan.band_slot_nodes.get((b_idx, s_idx), []))
            if not items:
                continue
            if s_idx > 0 and len(items) > 1:
                orig_idx = {node: idx for idx, node in enumerate(items)}

                def _bary(node: NodeId) -> tuple[float, int]:
                    ys = [port_y[(prev_n, tok)] for prev_n, tok in preds_of.get(node, []) if (prev_n, tok) in port_y]
                    fb = orig_idx[node]
                    return (sum(ys) / len(ys), fb) if ys else (1e9, fb)

                items.sort(key=_bary)
                plan.band_slot_nodes[(b_idx, s_idx)] = items

            cur_y = y_start
            for node in items:
                node_y[node] = cur_y
                hh = node_hdr_h[node]
                kind, key = node
                if kind == "ep":
                    for p_idx, p_tok in enumerate(inp.pins_by_ep[key]):
                        port_y[(node, p_tok)] = cur_y + hh + p_idx * pin_row_h + pin_row_h // 2
                elif kind == "cont_ep":
                    orig_desig = key.split(":", 1)[1]
                    for p_idx, p_tok in enumerate(inp.pins_by_ep[orig_desig]):
                        port_y[(node, p_tok)] = cur_y + hh + p_idx * pin_row_h + pin_row_h // 2
                else:
                    for c_i, c_tok in enumerate(inp.cores_by_cab[key]):
                        port_y[(node, c_tok)] = cur_y + hh + c_i * core_row_h + core_row_h // 2
                cur_y += node_h[node] + node_v_gap
                if cur_y - node_v_gap > max_b_bottom:
                    max_b_bottom = cur_y - node_v_gap

        band_bottom_y[b_idx] = max_b_bottom
        bot_pad = 16 + sum(plan.band_bot_lanes[b_idx])
        cur_band_y = max_b_bottom + bot_pad + (band_v_gap if b_idx + 1 < plan.num_bands else 12)

    node_left_ports: set[tuple[NodeId, str]] = set()
    node_right_ports: set[tuple[NodeId, str]] = set()
    for seg_idx, (src_n, dst_n, k1, k2, _toks, _rl, _rs, _rd) in enumerate(plan.resolved_segments):
        mode = plan.seg_modes[seg_idx]
        if mode == "back_bot" and src_n[0] in ("ep", "cont_ep"):
            node_left_ports.add((src_n, k1[1]))
            node_right_ports.add((dst_n, k2[1]))
        else:
            node_right_ports.add((src_n, k1[1]))
            node_left_ports.add((dst_n, k2[1]))

    return _BandGeometry(
        header_band_h=header_band_h,
        band_v_gap=band_v_gap,
        pin_row_h=pin_row_h,
        core_row_h=core_row_h,
        jog_base=jog_base,
        jog_step=jog_step,
        bus_lane_step=bus_lane_step,
        used_slots=used_slots,
        max_slot=max_slot,
        band_max_slot=band_max_slot,
        max_left_loops=max_left_loops,
        max_right_loops=max_right_loops,
        left_loop_allow=left_loop_allow,
        right_loop_allow=right_loop_allow,
        slot_x=slot_x,
        slot_w=slot_w,
        bus_x_start=bus_x_start,
        canvas_w=canvas_w,
        canvas_h=max(240, cur_band_y),
        ep_img_map=ep_img_map,
        ep_img_size=ep_img_size,
        cab_img_map=cab_img_map,
        cab_img_size=cab_img_size,
        node_h=node_h,
        node_hdr_h=node_hdr_h,
        node_y=node_y,
        port_y=port_y,
        band_top_y=band_top_y,
        band_bottom_y=band_bottom_y,
        node_left_ports=node_left_ports,
        node_right_ports=node_right_ports,
    )


def _draw_resistor_symbol(
    cx: float,
    cy: float,
    label: str,
    target_layer: list[str],
    *,
    vertical: bool = False,
) -> None:
    if vertical:
        rw, rh = 10, 26
        target_layer.append(
            f'<g class="resistor-symbol" data-value="{_esc(label)}">'
            f'<rect x="{cx - rw / 2:.1f}" y="{cy - rh / 2:.1f}" width="{rw}" height="{rh}" rx="1.5" '
            f'fill="#fef3c7" stroke="#b45309" stroke-width="1.5"/>'
            f'</g>'
        )
    else:
        rw, rh = 34, 13
        target_layer.append(
            f'<g class="resistor-symbol" data-value="{_esc(label)}">'
            f'<rect x="{cx - rw / 2:.1f}" y="{cy - rh / 2:.1f}" width="{rw}" height="{rh}" rx="2" '
            f'fill="#fef3c7" stroke="#b45309" stroke-width="1.5"/>'
            f'<text x="{cx:.1f}" y="{cy - rh / 2 - 3:.1f}" text-anchor="middle" '
            f'font-size="8.5" font-family="monospace" font-weight="700" fill="#92400e">{_esc(label)}</text>'
            f'</g>'
        )


def _append_connector_pin_rows(
    node_layer: list[str],
    node_id: NodeId,
    pins: list[str],
    ep_lbls: dict[str, str],
    *,
    x: int,
    y: int,
    w: int,
    hh: int,
    pin_row_h: int,
    left_aligned_signal: bool,
    sig_fill: str,
    left_ports: set[tuple[NodeId, str]],
    right_ports: set[tuple[NodeId, str]],
) -> None:
    for p_idx, p_tok in enumerate(pins):
        ry = y + hh + p_idx * pin_row_h
        cy = ry + pin_row_h // 2
        if p_idx > 0:
            node_layer.append(f'<line x1="{x + 1}" y1="{ry}" x2="{x + w - 1}" y2="{ry}" stroke="#e2e8f0" stroke-width="0.8"/>')
        sig_lbl = ep_lbls.get(p_tok, "")
        if left_aligned_signal:
            node_layer.append(f'<text x="{x + 9}" y="{cy + 4}" font-size="10" fill="{sig_fill}">{_esc(sig_lbl)}</text>')
            node_layer.append(f'<text x="{x + w - 11}" y="{cy + 4}" text-anchor="end" font-size="10" font-family="monospace" font-weight="700" fill="#0f172a">{_esc(p_tok)}</text>')
        else:
            node_layer.append(f'<text x="{x + 11}" y="{cy + 4}" font-size="10" font-family="monospace" font-weight="700" fill="#0f172a">{_esc(p_tok)}</text>')
            node_layer.append(f'<text x="{x + w - 9}" y="{cy + 4}" text-anchor="end" font-size="10" fill="{sig_fill}">{_esc(sig_lbl)}</text>')
        if (node_id, p_tok) in left_ports:
            node_layer.append(f'<circle cx="{x}" cy="{cy}" r="3.5" fill="#0284c7" stroke="#ffffff" stroke-width="1"/>')
        if (node_id, p_tok) in right_ports:
            node_layer.append(f'<circle cx="{x + w}" cy="{cy}" r="3.5" fill="#0284c7" stroke="#ffffff" stroke-width="1"/>')


def _append_node_image_frame(
    node_layer: list[str],
    *,
    x: int,
    y: int,
    w: int,
    hh: int,
    img_src: str,
    img_w: int,
    img_h: int,
    frame_h: int,
    scale_mode: str,
    max_px: int,
) -> None:
    img_y = y + 48
    img_x = x + (w - img_w) / 2.0
    img_y_in = img_y + (frame_h - img_h) / 2.0
    node_layer.append(
        f'<g class="autoscaled-img" data-scale-mode="{scale_mode}" data-max-px="{max_px}">'
        f'<rect x="{x + 8}" y="{img_y}" width="{w - 16}" height="{frame_h}" rx="4" fill="#ffffff" stroke="#e2e8f0" stroke-width="0.8"/>'
        f'<image x="{img_x:.1f}" y="{img_y_in:.1f}" width="{img_w}" height="{img_h}" preserveAspectRatio="xMidYMid meet" '
        f'href="{_esc(img_src)}" xlink:href="{_esc(img_src)}"/>'
        f'</g>'
        f'<line x1="{x}" y1="{y + hh}" x2="{x + w}" y2="{y + hh}" stroke="#e2e8f0" stroke-width="1"/>'
    )


def _render_svg_layers(
    bundle: HarnessBundle,
    inp: _DiagramInputs,
    plan: _FoldedPlan,
    geo: _BandGeometry,
    conns_map: dict[int, ConnectorSpec],
    wires_map: dict[int, WireSpec],
) -> str:
    """Phase 4: emit SVG header, wires, connectors/loops, continuation anchors, and cables."""
    h = bundle.harness
    band_note = f" · {plan.num_bands} folded rows" if plan.num_bands > 1 else ""
    res_count = sum(1 for c in inp.all_active if c.has_resistor)
    net_count = len(build_electrical_nets(bundle))
    parts: list[str] = [
        f'<svg xmlns="http://www.w3.org/2000/svg" xmlns:xlink="http://www.w3.org/1999/xlink" '
        f'viewBox="0 0 {geo.canvas_w} {geo.canvas_h}" '
        f'style="width:100%;max-width:{geo.canvas_w}px;height:auto;display:block;margin:0 auto;'
        f'font-family:Inter,system-ui,-apple-system,sans-serif;background:#ffffff;border:1px solid #cbd5e1;border-radius:6px;">',
        f'<rect x="0" y="0" width="{geo.canvas_w}" height="{geo.canvas_h}" fill="#ffffff"/>',
        f'<rect x="0" y="0" width="{geo.canvas_w}" height="{geo.header_band_h - 8}" fill="#f8fafc"/>',
        f'<line x1="0" y1="{geo.header_band_h - 8}" x2="{geo.canvas_w}" y2="{geo.header_band_h - 8}" stroke="#e2e8f0" stroke-width="1"/>',
        f'<text x="18" y="25" font-size="14" font-weight="700" fill="#0f172a">'
        f'{_esc(h.dwg_no)} (Rev {_esc(h.rev)})' + (f' [Legacy: {_esc(h.legacy_pn)}]' if h.legacy_pn else '') + f' — {_esc(h.title)}</text>',
        f'<text x="18" y="45" font-size="11" fill="#475569">'
        f'Status: {_esc(h.status.value.upper())} · Length: {h.length_m:.2f} m (±{h.tol_m:.2f} m) · '
        f'Connectors: {len(inp.endpoints)} · Cables: {len(inp.cables)} · '
        f'Nets: {net_count} · Loops: {len(inp.loops)}'
        + (f' · Resistors: {res_count}' if res_count else '')
        + f'{band_note}</text>',
    ]

    div_end_x = (geo.bus_x_start - 10) if plan.cross_band_indices else (geo.canvas_w - 16)
    for b_idx in range(1, plan.num_bands):
        div_y = geo.band_top_y[b_idx] - geo.band_v_gap // 2
        parts.append(
            f'<line x1="16" y1="{div_y}" x2="{div_end_x}" y2="{div_y}" '
            f'stroke="#cbd5e1" stroke-width="1" stroke-dasharray="5 4"/>'
        )

    wire_layer: list[str] = []
    node_layer: list[str] = []
    loop_layer: list[str] = []

    def _emit_wire_path(d: str, tokens: list[str], *, css_class: str = "") -> None:
        primary, needs_outline = _stroke_for_tokens(tokens)
        cls_attr = f' class="{css_class}"' if css_class else ""
        if needs_outline:
            wire_layer.append(f'<path{cls_attr} d="{d}" fill="none" stroke="#64748b" stroke-width="4.2" stroke-linecap="round" stroke-linejoin="round"/>')
        wire_layer.append(f'<path{cls_attr} d="{d}" fill="none" stroke="{primary}" stroke-width="2.6" stroke-linecap="round" stroke-linejoin="round"/>')
        if len(tokens) >= 2:
            sec_hex = _WIRE_COLOR_HEX.get(tokens[1], "#0f172a")
            wire_layer.append(
                f'<path{cls_attr} d="{d}" fill="none" stroke="{sec_hex}" stroke-width="2.2" stroke-dasharray="6 6" stroke-linecap="round" stroke-linejoin="round"/>'
            )

    def _draw_bezier_wire(x1: int, y1: int, x2: int, y2: int, tokens: list[str], *, res_label: str = "") -> None:
        mx = (x1 + x2) / 2.0
        _emit_wire_path(f"M {x1} {y1} C {mx:.1f} {y1}, {mx:.1f} {y2}, {x2} {y2}", tokens)
        if res_label:
            _draw_resistor_symbol(mx, (y1 + y2) / 2.0, res_label, loop_layer, vertical=False)

    band_top_cursor = {b_i: geo.band_top_y[b_i] + 4 for b_i in range(plan.num_bands)}
    band_bot_cursor = {b_i: geo.band_bottom_y[b_i] + 10 for b_i in range(plan.num_bands)}
    used_r_jogs: dict[tuple[int, int], int] = defaultdict(int)
    used_l_jogs: dict[tuple[int, int], int] = defaultdict(int)
    cross_bus_idx = 0

    def _next_r_jog(b_i: int, s_i: int) -> int:
        k = used_r_jogs[(b_i, s_i)]
        used_r_jogs[(b_i, s_i)] = k + 1
        loop_pad = geo.right_loop_allow if (s_i == geo.max_slot and geo.max_right_loops) else 0
        return loop_pad + geo.jog_base + k * geo.jog_step

    def _next_l_jog(b_i: int, s_i: int) -> int:
        k = used_l_jogs[(b_i, s_i)]
        used_l_jogs[(b_i, s_i)] = k + 1
        loop_pad = geo.left_loop_allow if (s_i == 0 and geo.max_left_loops) else 0
        return loop_pad + geo.jog_base + k * geo.jog_step

    def _alloc_lane_y(cursor: dict[int, int], b_i: int, has_res: bool) -> int:
        y_val = cursor[b_i] + (12 if has_res else 4)
        cursor[b_i] += 24 if has_res else 12
        return y_val

    for seg_idx, (src_n, dst_n, k1, k2, col_tokens, res_lbl, _raw_s, _raw_d) in enumerate(plan.resolved_segments):
        if (src_n, k1[1]) not in geo.port_y or (dst_n, k2[1]) not in geo.port_y:
            continue
        mode = plan.seg_modes[seg_idx]
        b1, b2 = plan.node_band[src_n], plan.node_band[dst_n]
        s1, s2 = plan.node_slot[src_n], plan.node_slot[dst_n]
        y1, y2 = geo.port_y[(src_n, k1[1])], geo.port_y[(dst_n, k2[1])]

        if mode == "cross_band":
            x1, x2 = geo.slot_x[s1] + geo.slot_w[s1], geo.slot_x[s2]
            jx1, jx2 = x1 + _next_r_jog(b1, s1), x2 - _next_l_jog(b2, s2)
            ch_src_y = _alloc_lane_y(band_bot_cursor, b1, bool(res_lbl))
            ch_dst_y = _alloc_lane_y(band_top_cursor, b2, False)
            x_bus = geo.bus_x_start + cross_bus_idx * geo.bus_lane_step
            cross_bus_idx += 1
            d = (
                f"M {x1} {y1} L {jx1} {y1} L {jx1} {ch_src_y} "
                f"L {x_bus} {ch_src_y} L {x_bus} {ch_dst_y} "
                f"L {jx2} {ch_dst_y} L {jx2} {y2} L {x2} {y2}"
            )
            _emit_wire_path(d, col_tokens, css_class="cross-band-wire")
            if res_lbl:
                _draw_resistor_symbol((jx1 + x_bus) / 2.0, float(ch_src_y), res_lbl, loop_layer, vertical=False)
        elif mode == "back_bot":
            ch_y = _alloc_lane_y(band_bot_cursor, b1, bool(res_lbl))
            if src_n[0] in ("ep", "cont_ep"):
                x1, x2 = geo.slot_x[s1], geo.slot_x[s2] + geo.slot_w[s2]
                jx1, jx2 = x1 - _next_l_jog(b1, s1), x2 + _next_r_jog(b1, s2)
            else:
                x1, x2 = geo.slot_x[s1] + geo.slot_w[s1], geo.slot_x[s2]
                jx1, jx2 = x1 + _next_r_jog(b1, s1), x2 - _next_l_jog(b1, s2)
            _emit_wire_path(f"M {x1} {y1} L {jx1} {y1} L {jx1} {ch_y} L {jx2} {ch_y} L {jx2} {y2} L {x2} {y2}", col_tokens)
            if res_lbl:
                _draw_resistor_symbol((jx1 + jx2) / 2.0, float(ch_y), res_lbl, loop_layer, vertical=False)
        elif mode == "skip_top":
            x1, x2 = geo.slot_x[s1] + geo.slot_w[s1], geo.slot_x[s2]
            jx1, jx2 = x1 + _next_r_jog(b1, s1), x2 - _next_l_jog(b1, s2)
            ch_y = _alloc_lane_y(band_top_cursor, b1, bool(res_lbl))
            _emit_wire_path(f"M {x1} {y1} L {jx1} {y1} L {jx1} {ch_y} L {jx2} {ch_y} L {jx2} {y2} L {x2} {y2}", col_tokens)
            if res_lbl:
                _draw_resistor_symbol((jx1 + jx2) / 2.0, float(ch_y), res_lbl, loop_layer, vertical=False)
        else:
            _draw_bezier_wire(geo.slot_x[s1] + geo.slot_w[s1], y1, geo.slot_x[s2], y2, col_tokens, res_label=res_lbl)

    for cab_n, k1, col_tokens in plan.stub_segments:
        if (cab_n, k1[1]) not in geo.port_y:
            continue
        s1 = plan.node_slot[cab_n]
        x1 = geo.slot_x[s1] + geo.slot_w[s1]
        y1 = geo.port_y[(cab_n, k1[1])]
        x2 = x1 + 20
        _draw_bezier_wire(x1, y1, x2, y1, col_tokens)
        wire_layer.append(f'<line x1="{x2}" y1="{y1 - 5}" x2="{x2}" y2="{y1 + 5}" stroke="#64748b" stroke-width="2"/>')
        wire_layer.append(f'<text x="{x2 + 4}" y="{y1 + 4}" font-size="9" font-family="monospace" fill="#64748b">NC</text>')

    for ep in inp.endpoints:
        desig = ep.designator
        ep_n = ("ep", desig)
        c_idx = plan.ep_col[desig]
        b_idx = plan.node_band[ep_n]
        s_idx = plan.node_slot[ep_n]
        x, y, w = geo.slot_x[s_idx], geo.node_y[ep_n], geo.slot_w[s_idx]
        hh, bh = geo.node_hdr_h[ep_n], geo.node_h[ep_n]
        spec = conns_map.get(ep.connector_id)
        pn_txt = spec.part_number if spec else f"Conn #{ep.connector_id}"
        sub_txt = f"{spec.conn_type} · {spec.subtype}" if spec else ep.role.value
        img_src = geo.ep_img_map.get(desig, "")
        cont_tag = " (cont. ↓)" if desig in plan.continued_ep_set else ""
        shown_pins_cnt = len(inp.pins_by_ep[desig])
        full_pins_cnt = inp.full_pin_count_by_ep.get(desig, shown_pins_cnt)
        hidden_pins_note = (
            f'<text x="{x + w - 8}" y="{y + 34}" text-anchor="end" font-size="9" font-family="monospace" fill="#64748b">{shown_pins_cnt}/{full_pins_cnt} pins</text>'
            if shown_pins_cnt < full_pins_cnt
            else ""
        )

        node_layer.append(
            f'<g class="connector-node" data-designator="{_esc(desig)}" data-col="{c_idx}" data-band="{b_idx}">'
            f'<rect x="{x}" y="{y}" width="{w}" height="{bh}" rx="6" fill="#ffffff" stroke="#334155" stroke-width="1.4"/>'
            f'<rect x="{x}" y="{y}" width="{w}" height="44" rx="6" fill="#f1f5f9"/>'
            f'<line x1="{x}" y1="{y + 44}" x2="{x + w}" y2="{y + 44}" stroke="#cbd5e1" stroke-width="1"/>'
            f'<text x="{x + 9}" y="{y + 17}" font-size="12" font-weight="700" fill="#0f172a">{_esc(desig)}{_esc(cont_tag)}</text>'
            f'<text x="{x + w - 8}" y="{y + 17}" text-anchor="end" font-size="9.5" font-family="monospace" fill="#475569">{_esc(pn_txt)}</text>'
            f'<text x="{x + 9}" y="{y + 34}" font-size="10" fill="#64748b">{_esc(sub_txt)}</text>'
            f'{hidden_pins_note}'
        )
        if img_src:
            img_w, img_h = geo.ep_img_size.get(desig, (w - 20, CONNECTOR_IMG_HEIGHT))
            _append_node_image_frame(
                node_layer, x=x, y=y, w=w, hh=hh, img_src=img_src,
                img_w=img_w, img_h=img_h, frame_h=CONNECTOR_IMG_HEIGHT + 4,
                scale_mode="height", max_px=CONNECTOR_IMG_HEIGHT,
            )

        _append_connector_pin_rows(
            node_layer,
            ep_n,
            inp.pins_by_ep[desig],
            inp.labels_by_ep.get(desig, {}),
            x=x,
            y=y,
            w=w,
            hh=hh,
            pin_row_h=geo.pin_row_h,
            left_aligned_signal=(s_idx == 0),
            sig_fill="#334155",
            left_ports=geo.node_left_ports,
            right_ports=geo.node_right_ports,
        )
        node_layer.append("</g>")

        ep_loops = inp.loops_by_ep.get(desig, [])
        if ep_loops:
            draw_on_right = s_idx == geo.band_max_slot.get(b_idx, geo.max_slot) and s_idx > 0
            for l_depth, lp in enumerate(ep_loops):
                pa, pb = str(lp.from_pin).strip(), str(lp.to_pin).strip()
                ya, yb = geo.port_y.get((ep_n, pa)), geo.port_y.get((ep_n, pb))
                if ya is None or yb is None or pa == pb:
                    continue
                if ya > yb:
                    ya, yb = yb, ya
                offset = 22 + l_depth * 18
                cab_obj = inp.cab_by_key.get((lp.cable_key or "").strip())
                w_spec = wires_map.get(cab_obj.wire_id) if cab_obj else None
                if w_spec:
                    core_tok = str(lp.cable_core or "1").strip() or "1"
                    stroke_hex, needs_outline = _stroke_for_tokens(_color_tokens_for_core(core_tok, w_spec))
                else:
                    stroke_hex, needs_outline = "#0284c7", False
                ax = (x + w) if draw_on_right else x
                ox = (ax + offset) if draw_on_right else (ax - offset)
                lbl_x = (ox + 4) if draw_on_right else (ox - 4)
                anchor = "start" if draw_on_right else "end"
                d = f"M {ax} {ya} C {ox} {ya}, {ox} {yb}, {ax} {yb}"
                loop_layer.append(f'<g class="connector-loop" data-endpoint="{_esc(desig)}" data-pins="{_esc(pa)}-{_esc(pb)}">')
                if needs_outline:
                    loop_layer.append(f'<path d="{d}" fill="none" stroke="#64748b" stroke-width="3.8"/>')
                loop_layer.append(f'<path d="{d}" fill="none" stroke="{stroke_hex}" stroke-width="2.2"/>')
                loop_layer.append(f'<circle cx="{ax}" cy="{ya}" r="3" fill="{stroke_hex}"/>')
                loop_layer.append(f'<circle cx="{ax}" cy="{yb}" r="3" fill="{stroke_hex}"/>')
                res_lbl = _resistor_badge_label(lp)
                if res_lbl:
                    apex_x = ax + (0.75 * offset if draw_on_right else -0.75 * offset)
                    _draw_resistor_symbol(apex_x, (ya + yb) / 2.0, res_lbl, loop_layer, vertical=True)
                sig_txt = normalize_signal_label(lp.signal_name)
                loop_txt_parts = [t for t in (res_lbl, sig_txt, w_spec.gauge if w_spec else "") if t]
                if loop_txt_parts:
                    lbl_fill = "#92400e" if res_lbl else "#0369a1"
                    loop_layer.append(
                        f'<text x="{lbl_x}" y="{(ya + yb) / 2.0 + 3:.1f}" text-anchor="{anchor}" '
                        f'font-size="9" font-family="monospace" fill="{lbl_fill}">{_esc(" · ".join(loop_txt_parts))}</text>'
                    )
                loop_layer.append("</g>")

    for b_i, desigs in plan.cont_eps_by_band.items():
        for desig in desigs:
            cnode = ("cont_ep", f"{b_i}:{desig}")
            x, y, w = geo.slot_x[0], geo.node_y[cnode], geo.slot_w[0]
            hh, bh = geo.node_hdr_h[cnode], geo.node_h[cnode]
            node_layer.append(
                f'<g class="connector-continuation" data-designator="{_esc(desig)}" data-band="{b_i}">'
                f'<rect x="{x}" y="{y}" width="{w}" height="{bh}" rx="6" fill="#f8fafc" stroke="#64748b" stroke-dasharray="5 3" stroke-width="1.2"/>'
                f'<rect x="{x}" y="{y}" width="{w}" height="{hh}" rx="6" fill="#e2e8f0"/>'
                f'<line x1="{x}" y1="{y + hh}" x2="{x + w}" y2="{y + hh}" stroke="#cbd5e1" stroke-width="1"/>'
                f'<text x="{x + 9}" y="{y + 22}" font-size="11" font-weight="700" fill="#334155">↳ {_esc(desig)} (cont.)</text>'
                + (
                    f'<text x="{x + w - 8}" y="{y + 22}" text-anchor="end" font-size="9" font-family="monospace" fill="#64748b">{len(inp.pins_by_ep[desig])}/{inp.full_pin_count_by_ep.get(desig, len(inp.pins_by_ep[desig]))} pins</text>'
                    if len(inp.pins_by_ep[desig]) < inp.full_pin_count_by_ep.get(desig, len(inp.pins_by_ep[desig]))
                    else ""
                )
            )
            _append_connector_pin_rows(
                node_layer,
                cnode,
                inp.pins_by_ep[desig],
                inp.labels_by_ep.get(desig, {}),
                x=x,
                y=y,
                w=w,
                hh=hh,
                pin_row_h=geo.pin_row_h,
                left_aligned_signal=True,
                sig_fill="#475569",
                left_ports=set(),
                right_ports=geo.node_right_ports,
            )
            node_layer.append("</g>")

    for cab in inp.cables:
        ckey = cab.cable_key
        cab_n = ("cab", ckey)
        c_idx = plan.cab_col[ckey]
        b_idx = plan.node_band[cab_n]
        s_idx = plan.node_slot[cab_n]
        x, y, w = geo.slot_x[s_idx], geo.node_y[cab_n], geo.slot_w[s_idx]
        hh, bh = geo.node_hdr_h[cab_n], geo.node_h[cab_n]
        w_spec = wires_map.get(cab.wire_id)
        eff_len = float(cab.length_m if cab.length_m is not None else h.length_m)
        gauge_txt = w_spec.gauge if w_spec else ""
        meta_txt = f"{gauge_txt} · {eff_len:.2f} m".strip(" ·")
        pn_txt = w_spec.part_number if w_spec else f"Wire #{cab.wire_id}"
        img_src = geo.cab_img_map.get(ckey, "")

        node_layer.append(
            f'<g class="cable-node" data-cable="{_esc(ckey)}" data-col="{c_idx}" data-band="{b_idx}">'
            f'<rect x="{x}" y="{y}" width="{w}" height="{bh}" rx="6" fill="#ffffff" stroke="#475569" stroke-width="1.3"/>'
            f'<rect x="{x}" y="{y}" width="{w}" height="44" rx="6" fill="#eff6ff"/>'
            f'<line x1="{x}" y1="{y + 44}" x2="{x + w}" y2="{y + 44}" stroke="#bfdbfe" stroke-width="1"/>'
            f'<text x="{x + 9}" y="{y + 17}" font-size="12" font-weight="700" fill="#1e3a8a">{_esc(ckey)}</text>'
            f'<text x="{x + w - 8}" y="{y + 17}" text-anchor="end" font-size="9.5" font-family="monospace" fill="#475569">{_esc(pn_txt)}</text>'
            f'<text x="{x + 9}" y="{y + 34}" font-size="10" fill="#475569">{_esc(meta_txt)}</text>'
        )
        if img_src:
            img_w, img_h = geo.cab_img_size.get(ckey, (min(WIRE_IMG_WIDTH, w - 20), WIRE_IMG_DEFAULT_HEIGHT))
            _append_node_image_frame(
                node_layer, x=x, y=y, w=w, hh=hh, img_src=img_src,
                img_w=img_w, img_h=img_h, frame_h=img_h + 4,
                scale_mode="width", max_px=WIRE_IMG_WIDTH,
            )

        for c_i, c_tok in enumerate(inp.cores_by_cab[ckey]):
            ry = y + hh + c_i * geo.core_row_h
            cy = ry + geo.core_row_h // 2
            tokens, is_known_color = _resolve_core_color_tokens(c_tok, w_spec)
            primary, needs_outline = _stroke_for_tokens(tokens)
            if c_i > 0:
                node_layer.append(f'<line x1="{x + 1}" y1="{ry}" x2="{x + w - 1}" y2="{ry}" stroke="#e2e8f0" stroke-width="0.8"/>')
            band_x, band_w = x + 36, w - 72
            node_layer.append(
                f'<rect x="{band_x}" y="{cy - 4}" width="{band_w}" height="8" rx="2" '
                f'fill="{primary}" stroke="{"#64748b" if needs_outline else "none"}" stroke-width="0.8"/>'
            )
            if len(tokens) >= 2:
                sec_hex = _WIRE_COLOR_HEX.get(tokens[1], "#0f172a")
                node_layer.append(
                    f'<line x1="{band_x + 2}" y1="{cy}" x2="{band_x + band_w - 2}" y2="{cy}" '
                    f'stroke="{sec_hex}" stroke-width="3" stroke-dasharray="7 5"/>'
                )
            col_lbl = "/".join(tokens) if is_known_color else ""
            node_layer.append(f'<text x="{x + 8}" y="{cy + 4}" font-size="10" font-family="monospace" font-weight="700" fill="#0f172a">{_esc(c_tok)}</text>')
            node_layer.append(f'<text x="{x + w - 8}" y="{cy + 4}" text-anchor="end" font-size="9.5" font-family="monospace" fill="#475569">{_esc(col_lbl)}</text>')
            node_layer.append(f'<circle cx="{x}" cy="{cy}" r="3" fill="{primary}" stroke="#475569" stroke-width="0.8"/>')
            node_layer.append(f'<circle cx="{x + w}" cy="{cy}" r="3" fill="{primary}" stroke="#475569" stroke-width="0.8"/>')

        if w_spec and w_spec.has_shield:
            sy = y + hh + len(inp.cores_by_cab[ckey]) * geo.core_row_h + 2
            node_layer.append(
                f'<rect x="{x + 6}" y="{sy}" width="{w - 12}" height="15" rx="3" fill="#e2e8f0" stroke="#64748b" stroke-dasharray="4 2" stroke-width="0.9"/>'
                f'<text x="{x + w // 2}" y="{sy + 11}" text-anchor="middle" font-size="9" font-family="monospace" fill="#334155">SHLD</text>'
            )
        node_layer.append("</g>")

    parts.extend(wire_layer)
    parts.extend(node_layer)
    parts.extend(loop_layer)
    parts.append("</svg>")
    return "".join(parts)


DiagramRendererFn = Callable[
    [HarnessBundle, dict[int, ConnectorSpec] | None, dict[int, WireSpec] | None],
    str,
]


@dataclass(frozen=True, slots=True)
class DiagramRendererSpec:
    """Registered diagram renderer entry (key persisted per drawing, label shown in UI)."""

    key: str
    label: str
    render: DiagramRendererFn
    version: int = 0


def _render_builtin_diagram_svg(
    bundle: HarnessBundle,
    connectors_by_id: dict[int, ConnectorSpec] | None = None,
    wires_by_id: dict[int, WireSpec] | None = None,
    *,
    hide_unconnected_pins: bool | None = None,
) -> str:
    """Render the built-in multi-column topological SVG wiring diagram."""
    conns_map = connectors_by_id or {}
    wires_map = wires_by_id or {}
    eff_hide_nc = (
        bool(bundle.harness.hide_unconnected_pins)
        if hide_unconnected_pins is None
        else bool(hide_unconnected_pins)
    )
    inp = _build_diagram_inputs(bundle, conns_map, wires_map, hide_unconnected_pins=eff_hide_nc)
    h = bundle.harness
    if not inp.endpoints and not inp.cables and not inp.all_active:
        return (
            '<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 640 120" '
            'style="width:100%;max-width:640px;height:auto;display:block;margin:0 auto;font-family:Inter,system-ui,sans-serif;background:#ffffff;border:1px solid #cbd5e1;border-radius:6px;">'
            '<rect x="0" y="0" width="640" height="120" fill="#ffffff"/>'
            f'<text x="20" y="34" font-size="15" font-weight="700" fill="#0f172a">{_esc(h.dwg_no)} (Rev {_esc(h.rev)}) — {_esc(h.title)}</text>'
            '<text x="20" y="68" font-size="12" fill="#64748b">No connectors, cables, or loops defined yet.</text>'
            "</svg>"
        )
    plan = _assign_folded_bands(inp, wires_map)
    geo = _compute_band_geometry(inp, plan, conns_map, wires_map)
    return _render_svg_layers(bundle, inp, plan, geo, conns_map, wires_map)


def _render_disabled_diagram(
    _bundle: HarnessBundle,
    _connectors_by_id: dict[int, ConnectorSpec] | None = None,
    _wires_by_id: dict[int, WireSpec] | None = None,
) -> str:
    return ""


_RENDERER_LOCK = threading.RLock()
_RENDERER_VERSION = 2
_DIAGRAM_RENDERERS: dict[str, DiagramRendererSpec] = {
    DEFAULT_DIAGRAM_RENDERER: DiagramRendererSpec(
        key=DEFAULT_DIAGRAM_RENDERER,
        label="Built-in SVG (Default)",
        render=_render_builtin_diagram_svg,
        version=1,
    ),
    DISABLED_DIAGRAM_RENDERER: DiagramRendererSpec(
        key=DISABLED_DIAGRAM_RENDERER,
        label="Disabled (None)",
        render=_render_disabled_diagram,
        version=2,
    ),
}


def register_diagram_renderer(key: str, label: str, render_fn: DiagramRendererFn) -> None:
    """Register (or replace) a pluggable diagram renderer by key without touching other studio logic."""
    global _RENDERER_VERSION
    if not callable(render_fn):
        raise TypeError("Diagram renderer render_fn must be callable.")
    raw = str(key or "").strip().lower()
    if not raw:
        raise ValueError("Diagram renderer key must be non-empty.")
    norm_key = normalize_diagram_renderer(raw)
    if raw != norm_key:
        raise ValueError(f"Renderer key {key!r} is a reserved alias for {norm_key!r}; register under {norm_key!r} directly.")
    if norm_key == DISABLED_DIAGRAM_RENDERER:
        raise ValueError(f"Cannot override built-in disabled diagram renderer '{norm_key}'.")
    with _RENDERER_LOCK:
        _RENDERER_VERSION += 1
        _DIAGRAM_RENDERERS[norm_key] = DiagramRendererSpec(
            key=norm_key,
            label=str(label or norm_key).strip() or norm_key,
            render=render_fn,
            version=_RENDERER_VERSION,
        )


def unregister_diagram_renderer(key: str) -> bool:
    """Unregister a custom diagram renderer (built-in 'builtin' and 'none' entries cannot be removed)."""
    raw = str(key or "").strip().lower()
    if not raw:
        raise ValueError("Diagram renderer key must be non-empty.")
    norm_key = normalize_diagram_renderer(raw)
    if norm_key in {DEFAULT_DIAGRAM_RENDERER, DISABLED_DIAGRAM_RENDERER}:
        raise ValueError(f"Cannot unregister built-in diagram renderer '{norm_key}'.")
    with _RENDERER_LOCK:
        return _DIAGRAM_RENDERERS.pop(norm_key, None) is not None


def list_diagram_renderers() -> dict[str, str]:
    """Return ordered {renderer_key: display_label} options for UI dropdowns."""
    with _RENDERER_LOCK:
        return {spec.key: spec.label for spec in _DIAGRAM_RENDERERS.values()}


def resolve_diagram_renderer(renderer: str | None) -> DiagramRendererSpec:
    """Resolve a persisted renderer key to a registered DiagramRendererSpec (falling back to builtin)."""
    norm_key = normalize_diagram_renderer(renderer)
    with _RENDERER_LOCK:
        return _DIAGRAM_RENDERERS.get(norm_key) or _DIAGRAM_RENDERERS[DEFAULT_DIAGRAM_RENDERER]


def render_harness_diagram_svg(
    bundle: HarnessBundle,
    connectors_by_id: dict[int, ConnectorSpec] | None = None,
    wires_by_id: dict[int, WireSpec] | None = None,
    *,
    hide_unconnected_pins: bool | None = None,
    renderer: str | DiagramRendererSpec | None = None,
) -> str:
    """Render a harness wiring diagram using the drawing's selected renderer (or an explicit override)."""
    spec = (
        renderer
        if isinstance(renderer, DiagramRendererSpec)
        else resolve_diagram_renderer(bundle.harness.diagram_renderer if renderer is None else renderer)
    )
    if spec.render is _render_builtin_diagram_svg:
        return _render_builtin_diagram_svg(
            bundle,
            connectors_by_id,
            wires_by_id,
            hide_unconnected_pins=hide_unconnected_pins,
        )
    out = spec.render(bundle, connectors_by_id or {}, wires_by_id or {})
    return "" if out is None else str(out)
