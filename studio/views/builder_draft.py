"""Pure draft-state, pin/core lookup, signal-filtering, and drawing-numbering helpers for Harness Builder."""

from __future__ import annotations

from dataclasses import replace
from typing import Any, Sequence

from studio.harness import (
    SHIELD_CORE_LABEL,
    DraftHarness,
    Harness,
    HarnessBundle,
    HarnessCable,
    HarnessEndpoint,
    HarnessRepository,
    HarnessStage,
    HarnessStatus,
    HarnessType,
    default_length_tolerance_m,
    extract_drawing_seq,
    format_type_stage_drawing_number,
    normalize_alpha_revision,
    normalize_signal_label,
)

DEFAULT_REV = "A"


def next_dwg_for_type(
    repo: HarnessRepository,
    cat_l1_val: str | HarnessType | None,
    cat_l2_val: str | HarnessStage | None = None,
) -> str:
    norm_t = HarnessType.parse(cat_l1_val)
    norm_s = HarnessStage.parse(cat_l2_val)
    if norm_t == HarnessType.TEMPLATE:
        return repo.next_template_drawing_number(width=4, cat_l2=norm_s)
    return repo.next_drawing_number(width=4, cat_l1=norm_t, cat_l2=norm_s)


def rebuild_dwg_with_type_stage(
    repo: HarnessRepository,
    cur_dwg: str,
    cat_l1_val: str | HarnessType,
    cat_l2_val: str | HarnessStage,
) -> str:
    norm_t = HarnessType.parse(cat_l1_val)
    norm_s = HarnessStage.parse(cat_l2_val)
    parsed = extract_drawing_seq(cur_dwg)
    if parsed is not None:
        seq_num, raw_rev = parsed
        if norm_t == HarnessType.TEMPLATE and not (1 <= seq_num < 1000):
            return next_dwg_for_type(repo, norm_t, norm_s)
        if norm_t != HarnessType.TEMPLATE and seq_num < 1000:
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


def reindex_draft_connections(draft: DraftHarness) -> None:
    """Renumber draft.bundle.connections sequentially (1..N) with unique negative draft IDs."""
    conns = draft.bundle.connections
    for idx, cn in enumerate(conns, start=1):
        cn.seq = idx
        cn.id = -idx


def make_empty_draft(
    *,
    dwg_no: str,
    rev: str = DEFAULT_REV,
    cat_l1: str | HarnessType = HarnessType.STANDARD,
    cat_l2: str | HarnessStage = HarnessStage.PRODUCTION,
    length_m: float = 0.50,
    title: str = "",
    legacy_pn: str = "",
    external_link: str = "",
    notes: str = "",
    hide_unconnected_pins: bool = False,
    tol_m: float | None = None,
) -> DraftHarness:
    eff_len = round(float(length_m), 4) if (length_m and float(length_m) > 0) else 0.50
    eff_tol = float(tol_m) if tol_m is not None else default_length_tolerance_m(eff_len)
    return DraftHarness(
        bundle=HarnessBundle(
            harness=Harness(
                id=None,
                dwg_no=dwg_no,
                title=title,
                rev=rev,
                status=HarnessStatus.DRAFT,
                legacy_pn=legacy_pn,
                external_link=external_link,
                cat_l1=HarnessType.parse(cat_l1).value,
                cat_l2=HarnessStage.parse(cat_l2).value,
                length_m=eff_len,
                tol_m=eff_tol,
                notes=notes,
                hide_unconnected_pins=bool(hide_unconnected_pins),
            )
        ),
        source_harness_id=None,
        dirty=False,
    )


def bundle_to_draft(bundle: HarnessBundle) -> DraftHarness:
    """Snapshot a persisted HarnessBundle into an editable in-memory DraftHarness (never mutates DB)."""
    h = bundle.harness
    src_id = int(h.id) if h.id is not None else None
    child_hid = src_id if src_id is not None else 0
    cloned_h = replace(
        h,
        id=src_id,
        cat_l1=HarnessType.parse(h.cat_l1).value,
        cat_l2=HarnessStage.parse(h.cat_l2).value,
    )
    eps = [
        replace(ep, id=idx, harness_id=child_hid, sort_order=ep.sort_order or idx)
        for idx, ep in enumerate(sorted(bundle.endpoints, key=lambda e: (e.sort_order, e.id or 0)), start=1)
    ]
    cabs = [
        replace(
            c,
            id=idx,
            harness_id=child_hid,
            length_m=float(c.length_m if c.length_m is not None else h.length_m),
            sort_order=c.sort_order or idx,
        )
        for idx, c in enumerate(sorted(bundle.cables, key=lambda w: (w.sort_order, w.id or 0)), start=1)
    ]
    conns = [
        replace(cn, id=-idx, harness_id=child_hid, seq=idx)
        for idx, cn in enumerate(sorted(bundle.connections, key=lambda r: (r.seq, r.id or 0)), start=1)
    ]
    return DraftHarness(
        bundle=HarnessBundle(
            harness=cloned_h,
            endpoints=eps,
            cables=cabs,
            connections=conns,
            images=list(bundle.images),
        ),
        source_harness_id=src_id,
        dirty=False,
    )


def template_bundle_to_draft(
    tpl_bundle: HarnessBundle,
    *,
    dwg_no: str,
    rev: str,
    cat_l1: str | HarnessType = HarnessType.STANDARD,
    cat_l2: str | HarnessStage = HarnessStage.PRODUCTION,
) -> DraftHarness:
    """Convert a persisted template HarnessBundle into a brand-new unsaved DraftHarness."""
    base_title = tpl_bundle.harness.title
    if base_title.startswith("Template — "):
        base_title = base_title[len("Template — ") :]
    draft_title = f"{base_title} ({dwg_no})" if base_title else f"Harness ({dwg_no})"
    draft = bundle_to_draft(tpl_bundle)
    draft.source_harness_id = None
    draft.dirty = True
    h = draft.bundle.harness
    h.id = None
    h.dwg_no = dwg_no
    h.title = draft_title
    h.rev = rev
    h.status = HarnessStatus.DRAFT
    h.legacy_pn = ""
    h.external_link = ""
    h.cat_l1 = HarnessType.parse(cat_l1).value
    h.cat_l2 = HarnessStage.parse(cat_l2).value
    h.image_count = 0
    draft.bundle.images = []
    return draft


def infer_title_and_rev(
    *,
    title: str | None,
    rev: str | None,
    dwg_no: str,
    endpoints: Sequence[HarnessEndpoint],
    cables: Sequence[HarnessCable],
    conns_by_id: dict[int, Any],
    wires_by_id: dict[int, Any],
    fallback_title: str = "",
    fallback_rev: str | None = None,
) -> tuple[str, str]:
    cleaned_title = (title or "").strip() or (fallback_title or "").strip()
    if not cleaned_title:
        ep_names = []
        for ep in endpoints:
            des = (ep.designator or "").strip()
            c_spec = conns_by_id.get(int(ep.connector_id))
            if des and c_spec:
                ep_names.append(f"{des}:{c_spec.part_number}")
            elif des:
                ep_names.append(des)
        w_names = []
        for cab in cables:
            w_spec = wires_by_id.get(int(cab.wire_id))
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


def physical_cores_for_cable(
    bundle: HarnessBundle,
    cable_key: str,
    wires_by_id: dict[int, Any],
    *,
    current_token: str = "",
) -> list[str]:
    """Return non-overlapping physical conductor tokens for auto-stepping (never mixing numbers and color aliases)."""
    cab = next((c for c in bundle.cables if c.cable_key == cable_key), None)
    if cab is None:
        return ["1", "2", "3", "4"]
    wspec = wires_by_id.get(cab.wire_id)
    if wspec is None:
        return ["1", "2", "3", "4"]
    color_tokens: list[str] = []
    for col in wspec.colors:
        tok = str(col).strip().upper()
        if tok and tok not in color_tokens:
            color_tokens.append(tok)
    cur = str(current_token or "").strip().upper()
    if cur and cur in color_tokens:
        return color_tokens
    return [str(i) for i in range(1, wspec.core_count + 1)]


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
    from studio.search import expand_pin_tokens

    s = (spec_str or "").strip()
    if not s:
        return fallback_pins
    tokens = expand_pin_tokens(s)
    return tokens if tokens else fallback_pins
