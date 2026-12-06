"""Pure draft-state, pin/core lookup, signal-filtering, and drawing-numbering helpers for Harness Builder."""

from __future__ import annotations

from typing import Any

from studio.harness import (
    SHIELD_CORE_LABEL,
    EndpointRole,
    Harness,
    HarnessBundle,
    HarnessCable,
    HarnessConnection,
    HarnessEndpoint,
    HarnessPinLabel,
    HarnessRepository,
    default_length_tolerance_m,
    extract_drawing_seq,
    format_type_stage_drawing_number,
    normalize_alpha_revision,
    normalize_signal_label,
)
from studio.state import normalize_cat_l1, normalize_cat_l2


DEFAULT_REV = "A"


def next_dwg_for_type(
    repo: HarnessRepository,
    cat_l1_val: str | None,
    cat_l2_val: str | None = None,
) -> str:
    norm_t = normalize_cat_l1(cat_l1_val)
    norm_s = normalize_cat_l2(cat_l2_val)
    if norm_t == "Template":
        return repo.next_template_drawing_number(width=4, cat_l2=norm_s)
    return repo.next_drawing_number(width=4, cat_l1=norm_t, cat_l2=norm_s)


def rebuild_dwg_with_type_stage(
    repo: HarnessRepository,
    cur_dwg: str,
    cat_l1_val: str,
    cat_l2_val: str,
) -> str:
    norm_t = normalize_cat_l1(cat_l1_val)
    norm_s = normalize_cat_l2(cat_l2_val)
    parsed = extract_drawing_seq(cur_dwg)
    if parsed is not None:
        seq_num, raw_rev = parsed
        if norm_t == "Template" and not (1 <= seq_num < 1000):
            return next_dwg_for_type(repo, norm_t, norm_s)
        if norm_t != "Template" and seq_num < 1000:
            return next_dwg_for_type(repo, norm_t, norm_s)
        base = format_type_stage_drawing_number(norm_t, norm_s, seq_num, width=4)
        rev_tok = normalize_alpha_revision(raw_rev, default="") if raw_rev else ""
        return f"{base}-R{rev_tok}" if rev_tok else base
    return next_dwg_for_type(repo, norm_t, norm_s)


def format_multi_signal_tokens(raw_val: Any) -> str:
    """Normalize a single string or list of signal tokens into a deduplicated '/'-joined label."""
    if isinstance(raw_val, (list, tuple, set)):
        tokens = [normalize_signal_label(x) for x in raw_val if normalize_signal_label(x)]
    elif raw_val:
        tokens = [normalize_signal_label(raw_val)]
    else:
        tokens = []
    deduped: list[str] = []
    for tok in tokens:
        if tok not in deduped:
            deduped.append(tok)
    return "/".join(deduped)


def make_draft_connection(
    *,
    seq: int,
    from_endpoint: str,
    from_pin: str,
    cable_key: str = "",
    cable_core: str = "",
    to_endpoint: str = "",
    to_pin: str = "",
    signal_name: str = "",
    is_active: bool = True,
    resistor_ohm: float | None = None,
    resistor_tol_pct: float | None = None,
    resistor_power_w: float | None = None,
    resistor_pn: str = "",
    row_id: int | None = None,
) -> dict[str, Any]:
    """Construct a normalized draft connection dictionary with consistent resistor keys."""
    return {
        "id": row_id if row_id is not None else -int(seq),
        "seq": int(seq),
        "signal_name": str(signal_name or ""),
        "from_endpoint": str(from_endpoint or ""),
        "from_pin": str(from_pin or ""),
        "cable_key": str(cable_key if cable_key is not None else ""),
        "cable_core": str(cable_core if cable_core is not None else ""),
        "to_endpoint": str(to_endpoint or ""),
        "to_pin": str(to_pin or ""),
        "is_active": bool(is_active),
        "resistor_ohm": resistor_ohm,
        "resistor_tol_pct": resistor_tol_pct,
        "resistor_power_w": resistor_power_w,
        "resistor_pn": str(resistor_pn or ""),
    }


def reindex_draft_connections(draft: dict[str, Any]) -> None:
    conns = list(draft.get("connections") or [])
    for idx, cn in enumerate(conns):
        cn["seq"] = idx + 1
        if cn.get("id") is None:
            cn["id"] = -(idx + 1)
    draft["connections"] = conns


def draft_propagate_signal(
    draft: dict[str, Any],
    sig_str: str,
    fe: str,
    fp: str,
    te: str,
    tp: str,
) -> None:
    tokens = [t.strip() for t in str(sig_str or "").replace(",", "/").split("/") if t.strip()]
    if not tokens:
        return
    joined = "/".join(dict.fromkeys(tokens))
    pin_labels = draft.setdefault("pin_labels", {})
    if fe and fp:
        pin_labels.setdefault(fe, {})[str(fp).strip()] = joined
    if te and tp:
        pin_labels.setdefault(te, {})[str(tp).strip()] = joined


def draft_sync_pin_labels(
    draft: dict[str, Any],
    pins: list[tuple[str, str]],
) -> None:
    """Recompute or clear draft['pin_labels'] for the specified (endpoint, pin) pairs from active connections."""
    pin_labels = draft.get("pin_labels")
    if not isinstance(pin_labels, dict):
        return
    conns = draft.get("connections") or []
    seen: set[tuple[str, str]] = set()
    for raw_ep, raw_pin in pins:
        ep = str(raw_ep or "").strip()
        pin = str(raw_pin or "").strip()
        if not ep or not pin or (ep, pin) in seen:
            continue
        seen.add((ep, pin))
        derived_sig = ""
        for cn in conns:
            if not cn.get("is_active", True):
                continue
            fe = str(cn.get("from_endpoint") or "").strip()
            fp = str(cn.get("from_pin") or "").strip()
            te = str(cn.get("to_endpoint") or "").strip()
            tp = str(cn.get("to_pin") or "").strip()
            if (fe == ep and fp == pin) or (te == ep and tp == pin):
                sig_val = normalize_signal_label(cn.get("signal_name"))
                if sig_val:
                    derived_sig = sig_val
                    break
        if derived_sig:
            pin_labels.setdefault(ep, {})[pin] = derived_sig
        else:
            ep_map = pin_labels.get(ep)
            if isinstance(ep_map, dict):
                ep_map.pop(pin, None)
                if not ep_map:
                    pin_labels.pop(ep, None)


def _extract_bundle_pin_labels(bundle: HarnessBundle) -> dict[str, dict[str, str]]:
    out: dict[str, dict[str, str]] = {}
    ep_id_to_desig = {ep.id: ep.designator for ep in bundle.endpoints if ep.id is not None}
    for ep_id, lbls in (bundle.pin_labels or {}).items():
        desig = ep_id_to_desig.get(ep_id)
        if not desig:
            continue
        ep_map: dict[str, str] = {}
        for lbl in lbls:
            sig = str(lbl.signal_name or "").strip()
            if sig:
                ep_map[str(lbl.pin_num).strip()] = sig
        if ep_map:
            out[desig] = ep_map
    return out


def bundle_to_draft(bundle: HarnessBundle) -> dict[str, Any]:
    """Snapshot a persisted HarnessBundle into an editable in-memory draft (never mutates DB)."""
    h = bundle.harness
    return {
        "source_harness_id": int(h.id) if h.id is not None else None,
        "dirty": False,
        "dwg_no": str(h.dwg_no or ""),
        "title": str(h.title or ""),
        "rev": str(h.rev or "A"),
        "legacy_pn": str(h.legacy_pn or ""),
        "external_link": str(h.external_link or ""),
        "cat_l1": normalize_cat_l1(str(h.cat_l1 or "Standard")),
        "cat_l2": normalize_cat_l2(str(h.cat_l2 or "Production")),
        "length_m": float(h.length_m),
        "tol_m": float(h.tol_m),
        "notes": str(h.notes or ""),
        "hide_unconnected_pins": bool(h.hide_unconnected_pins),
        "endpoints": [
            {
                "designator": ep.designator,
                "connector_id": ep.connector_id,
                "role": ep.role.value,
                "sort_order": ep.sort_order,
            }
            for ep in sorted(bundle.endpoints, key=lambda e: (e.sort_order, e.id or 0))
        ],
        "pin_labels": _extract_bundle_pin_labels(bundle),
        "cables": [
            {
                "cable_key": c.cable_key,
                "wire_id": c.wire_id,
                "length_m": c.length_m,
                "sort_order": c.sort_order,
            }
            for c in sorted(bundle.cables, key=lambda w: (w.sort_order, w.id or 0))
        ],
        "connections": [
            make_draft_connection(
                seq=idx,
                signal_name=cn.signal_name,
                from_endpoint=cn.from_endpoint,
                from_pin=cn.from_pin,
                cable_key=cn.cable_key,
                cable_core=cn.cable_core,
                to_endpoint=cn.to_endpoint,
                to_pin=cn.to_pin,
                is_active=cn.is_active,
                resistor_ohm=cn.resistor_ohm,
                resistor_tol_pct=cn.resistor_tol_pct,
                resistor_power_w=cn.resistor_power_w,
                resistor_pn=cn.resistor_pn,
                row_id=-idx,
            )
            for idx, cn in enumerate(sorted(bundle.connections, key=lambda r: (r.seq, r.id or 0)), start=1)
        ],
    }


def draft_connection_to_model(
    cn: dict[str, Any],
    *,
    harness_id: int,
    seq: int,
    row_id: int | None = None,
) -> HarnessConnection:
    """Convert a staged draft connection dictionary into a HarnessConnection dataclass."""
    return HarnessConnection(
        id=row_id,
        harness_id=harness_id,
        seq=seq,
        signal_name=str(cn.get("signal_name") or ""),
        from_endpoint=str(cn.get("from_endpoint") or ""),
        from_pin=str(cn.get("from_pin") or ""),
        cable_key=str(cn.get("cable_key") if cn.get("cable_key") is not None else ""),
        cable_core=str(cn.get("cable_core") if cn.get("cable_core") is not None else ""),
        to_endpoint=str(cn.get("to_endpoint") or ""),
        to_pin=str(cn.get("to_pin") or ""),
        is_active=bool(cn.get("is_active", True)),
        resistor_ohm=float(cn["resistor_ohm"]) if cn.get("resistor_ohm") is not None else None,
        resistor_tol_pct=float(cn["resistor_tol_pct"]) if cn.get("resistor_tol_pct") is not None else None,
        resistor_power_w=float(cn["resistor_power_w"]) if cn.get("resistor_power_w") is not None else None,
        resistor_pn=str(cn.get("resistor_pn") or ""),
    )


def longest_cable_length_m(
    cables: list[dict[str, Any]] | None,
    *,
    fallback: float = 0.50,
) -> float:
    """Return the longest positive cable length in meters, or fallback when no cables are present."""
    lengths = [
        float(c["length_m"])
        for c in (cables or [])
        if c.get("length_m") is not None and float(c["length_m"]) > 0
    ]
    if lengths:
        return round(max(lengths), 4)
    return round(float(fallback if fallback and float(fallback) > 0 else 0.50), 4)


def draft_to_bundle(draft: dict[str, Any], repo: HarnessRepository) -> HarnessBundle:
    src_hid = draft.get("source_harness_id")
    h_obj = Harness(
        id=int(src_hid) if src_hid is not None else None,
        dwg_no=str(draft.get("dwg_no") or next_dwg_for_type(repo, draft.get("cat_l1"), draft.get("cat_l2"))),
        title=str(draft.get("title") or ""),
        rev=str(draft.get("rev") or DEFAULT_REV),
        legacy_pn=str(draft.get("legacy_pn") or "").strip(),
        external_link=str(draft.get("external_link") or "").strip(),
        cat_l1=normalize_cat_l1(str(draft.get("cat_l1") or "Standard")),
        cat_l2=normalize_cat_l2(str(draft.get("cat_l2") or "Production")),
        length_m=(
            _eff_len := longest_cable_length_m(
                draft.get("cables"),
                fallback=float(draft.get("length_m") if draft.get("length_m") is not None else 0.50),
            )
        ),
        tol_m=float(draft["tol_m"]) if draft.get("tol_m") is not None else default_length_tolerance_m(_eff_len),
        notes=str(draft.get("notes") or "").strip(),
        hide_unconnected_pins=bool(draft.get("hide_unconnected_pins", False)),
    )
    eps = [
        HarnessEndpoint(
            id=idx + 1,
            harness_id=h_obj.id,
            designator=str(ep.get("designator") or f"X{idx + 1}"),
            connector_id=int(ep["connector_id"]),
            role=EndpointRole(str(ep.get("role") or EndpointRole.BRANCH.value)),
            sort_order=int(ep.get("sort_order") or (idx + 1)),
        )
        for idx, ep in enumerate(draft.get("endpoints") or [])
    ]
    pin_labels_dict: dict[int, list[HarnessPinLabel]] = {}
    raw_pin_labels = draft.get("pin_labels") if isinstance(draft.get("pin_labels"), dict) else {}
    for ep in eps:
        assert ep.id is not None
        ep_lbls = raw_pin_labels.get(ep.designator) or {}
        if isinstance(ep_lbls, dict) and ep_lbls:
            pin_labels_dict[ep.id] = [
                HarnessPinLabel(endpoint_id=ep.id, pin_num=str(p_num), signal_name=str(p_sig))
                for p_num, p_sig in ep_lbls.items()
                if str(p_sig or "").strip()
            ]
    cabs = [
        HarnessCable(
            id=idx + 1,
            harness_id=h_obj.id,
            cable_key=str(c.get("cable_key") or f"W{idx + 1}"),
            wire_id=int(c["wire_id"]),
            length_m=float(c.get("length_m") if c.get("length_m") is not None else h_obj.length_m),
            sort_order=int(c.get("sort_order") or (idx + 1)),
        )
        for idx, c in enumerate(draft.get("cables") or [])
    ]
    conns = [
        draft_connection_to_model(
            cn,
            harness_id=h_obj.id if h_obj.id is not None else 0,
            seq=int(cn.get("seq") or (idx + 1)),
            row_id=int(cn.get("id") if cn.get("id") is not None else -(idx + 1)),
        )
        for idx, cn in enumerate(draft.get("connections") or [])
    ]
    return HarnessBundle(
        harness=h_obj,
        endpoints=eps,
        pin_labels=pin_labels_dict,
        cables=cabs,
        connections=conns,
    )


def template_bundle_to_draft(
    tpl_bundle: HarnessBundle,
    *,
    dwg_no: str,
    rev: str,
    cat_l1: str = "Standard",
    cat_l2: str = "Production",
) -> dict[str, Any]:
    """Convert a persisted template HarnessBundle into a brand-new unsaved builder draft dictionary."""
    base_title = tpl_bundle.harness.title
    if base_title.startswith("Template — "):
        base_title = base_title[len("Template — ") :]
    draft_title = f"{base_title} ({dwg_no})" if base_title else f"Harness ({dwg_no})"
    draft = bundle_to_draft(tpl_bundle)
    draft["source_harness_id"] = None
    draft["dirty"] = True
    draft["dwg_no"] = dwg_no
    draft["title"] = draft_title
    draft["rev"] = rev
    draft["legacy_pn"] = ""
    draft["external_link"] = ""
    draft["cat_l1"] = normalize_cat_l1(cat_l1)
    draft["cat_l2"] = normalize_cat_l2(cat_l2)
    return draft


def infer_title_and_rev(
    *,
    title: str | None,
    rev: str | None,
    dwg_no: str,
    endpoints: list[dict[str, Any]],
    cables: list[dict[str, Any]],
    conns_by_id: dict[int, Any],
    wires_by_id: dict[int, Any],
    fallback_title: str = "",
    fallback_rev: str | None = None,
) -> tuple[str, str]:
    cleaned_title = (title or "").strip() or (fallback_title or "").strip()
    if not cleaned_title:
        ep_names = []
        for ep in endpoints:
            des = str(ep.get("designator") or "").strip()
            c_spec = conns_by_id.get(int(ep["connector_id"])) if ep.get("connector_id") is not None else None
            if des and c_spec:
                ep_names.append(f"{des}:{c_spec.part_number}")
            elif des:
                ep_names.append(des)
        w_names = []
        for cab in cables:
            w_spec = wires_by_id.get(int(cab["wire_id"])) if cab.get("wire_id") is not None else None
            if w_spec:
                w_names.append(w_spec.part_number)
        parts = []
        if ep_names:
            parts.append(" -> ".join(ep_names))
        if w_names:
            parts.append(f"[{', '.join(w_names)}]")
        cleaned_title = f"{' '.join(parts)} ({dwg_no})" if parts else f"Draft Harness {dwg_no}"

    cleaned_rev = normalize_alpha_revision(rev or fallback_rev or DEFAULT_REV)
    return cleaned_title, cleaned_rev


def max_path_current_a(
    bundle: HarnessBundle,
    fe_desig: str,
    ckey: str,
    te_desig: str,
    conns_by_id: dict[int, Any],
    wires_by_id: dict[int, Any],
) -> float:
    avail_currents: list[float] = []
    ep_map = {ep.designator: ep for ep in bundle.endpoints}
    cab_map = {c.cable_key: c for c in bundle.cables}
    fe_ep = ep_map.get(str(fe_desig or ""))
    te_ep = ep_map.get(str(te_desig or ""))
    cab_obj = cab_map.get(str(ckey or ""))
    if fe_ep and fe_ep.connector_id in conns_by_id:
        avail_currents.append(float(conns_by_id[fe_ep.connector_id].rated_current_a))
    if te_ep and te_ep.connector_id in conns_by_id:
        avail_currents.append(float(conns_by_id[te_ep.connector_id].rated_current_a))
    if cab_obj and cab_obj.wire_id in wires_by_id:
        avail_currents.append(float(wires_by_id[cab_obj.wire_id].rated_current_a))
    return min(avail_currents) if avail_currents else 50.0


def compatible_signal_choices(
    groups_now: list[dict[str, Any]],
    max_allowed_a: float,
    current_value: str = "",
    group_filter: str = "All",
) -> dict[str, str]:
    chosen_grp = str(group_filter or "All")
    compatible_groups = [
        g for g in groups_now if (chosen_grp == "All" or str(g["name"]) == chosen_grp)
    ]
    choices: dict[str, str] = {}
    sig_groups_seen: dict[str, list[str]] = {}
    sig_current: dict[str, float] = {}
    for g in compatible_groups:
        gname_s = str(g["name"])
        gmax_s = float(g.get("max_current_a", 50.0))
        if gmax_s <= max_allowed_a + 1e-6 or chosen_grp != "All":
            choices[gname_s] = f"{gname_s} (Group, ≤{gmax_s:g}A)"
        for s_item in g.get("signals", []):
            sname_s = str(s_item["signal_name"])
            styp_s = float(s_item.get("typical_current_a", 0.1))
            if chosen_grp == "All" and styp_s > max_allowed_a + 1e-6:
                continue
            g_list = sig_groups_seen.setdefault(sname_s, [])
            if gname_s not in g_list:
                g_list.append(gname_s)
            sig_current[sname_s] = styp_s
    for sname_s, g_list in sig_groups_seen.items():
        choices[sname_s] = f"{sname_s} ({', '.join(g_list)}, {sig_current[sname_s]:g}A)"
    val_clean = normalize_signal_label(current_value)
    if val_clean and val_clean not in choices:
        choices[val_clean] = val_clean
    return choices


def pins_for_endpoint(bundle: HarnessBundle, desig: str, conns_by_id: dict[int, Any]) -> list[str]:
    ep = next((e for e in bundle.endpoints if e.designator == desig), None)
    if ep is None:
        return ["1", "2", "3", "4"]
    spec = conns_by_id.get(ep.connector_id)
    if spec is None:
        return ["1", "2", "3", "4"]
    return spec.effective_pins()


def cores_for_cable(bundle: HarnessBundle, cable_key: str, wires_by_id: dict[int, Any]) -> list[str]:
    cab = next((c for c in bundle.cables if c.cable_key == cable_key), None)
    if cab is None:
        return ["1", "2", "3", "4"]
    wspec = wires_by_id.get(cab.wire_id)
    cores: list[str] = []
    if wspec and wspec.colors:
        cores.extend([str(i) for i in range(1, len(wspec.colors) + 1)])
        for col in wspec.colors:
            tok = str(col).strip().upper()
            if tok and tok not in cores:
                cores.append(tok)
    else:
        wc = wspec.core_count if wspec is not None else 4
        cores.extend([str(i) for i in range(1, wc + 1)])
    has_shield = bool(wspec and wspec.has_shield)
    if has_shield and SHIELD_CORE_LABEL not in cores:
        cores.append(SHIELD_CORE_LABEL)
    return cores


def next_pin_token(cur_val: str, valid_pins: list[str]) -> str:
    """Advance to the next pin token within valid_pins (clamping to the last pin so selects stay valid)."""
    cur = str(cur_val or "").strip()
    if valid_pins:
        if cur in valid_pins:
            idx = valid_pins.index(cur)
            return valid_pins[idx + 1] if idx + 1 < len(valid_pins) else valid_pins[-1]
        return valid_pins[0]
    if cur.isdigit():
        return str(int(cur) + 1)
    return "1"


def parse_pin_range(spec_str: str, fallback_pins: list[str]) -> list[str]:
    s = (spec_str or "").strip()
    if not s:
        return fallback_pins
    if ".." in s:
        parts = s.split("..", 1)
        try:
            a, b = int(parts[0].strip()), int(parts[1].strip())
            step = 1 if b >= a else -1
            return [str(x) for x in range(a, b + step, step)]
        except ValueError:
            pass
    tokens = [tok.strip() for tok in s.split(",") if tok.strip()]
    return tokens if tokens else fallback_pins
