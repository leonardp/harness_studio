"""Pin-Mapping & Netlist card (Quick-Add bar, 1:1 loops, resistors, inline rows, Auto-Map, Batch Wire)."""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any, Callable

from nicegui import ui

from studio.catalog import load_catalog_maps, load_signal_groups
from studio.harness import (
    CASE_PIN_LABEL,
    SHIELD_CORE_LABEL,
    EndpointRole,
    HarnessBundle,
    HarnessConnection,
    format_resistance_ohm,
    format_resistor_summary,
    normalize_signal_label,
    parse_resistance_ohm,
)
from studio.search import expand_pin_tokens
from studio.state import SessionState, set_select_options
from studio.views.builder_draft import (
    compatible_signal_choices,
    cores_for_cable,
    draft_propagate_signal,
    draft_sync_pin_labels,
    format_multi_signal_tokens,
    make_draft_connection,
    max_path_current_a,
    next_pin_token,
    parse_pin_range,
    pins_for_endpoint,
    reindex_draft_connections,
)


@dataclass
class PinTableSection:
    """Controller for the Pin-Mapping & Netlist section inside Harness Builder."""

    render_empty: Callable[[], None]
    sync_quick_add: Callable[[HarnessBundle, dict[int, Any], dict[int, Any]], None]
    render_rows: Callable[[HarnessBundle, dict[int, Any], dict[int, Any], set[int]], None]
    refresh_signal_group_options: Callable[..., None]
    auto_map_1to1: Callable[[], None]
    add_loop_row: Callable[..., bool]
    set_row_resistor: Callable[..., bool]


def build_pin_table_section(
    *,
    state: SessionState,
    get_draft_dict: Callable[[], dict[str, Any]],
    sync_draft_meta: Callable[[], None],
    mark_draft_dirty: Callable[[], None],
    get_current_bundle: Callable[[], HarnessBundle | None],
    refresh_validation: Callable[[HarnessBundle, dict[int, Any], dict[int, Any]], set[int]],
    on_refresh_all: Callable[[bool], None],
    on_harnesses_changed: Callable[[], None],
    set_status: Callable[[str], None],
) -> PinTableSection:
    """Build the Pin-Mapping & Netlist card; all edits stay strictly in the active draft."""
    db_path = state.db_path

    def _signal_groups() -> list[dict[str, Any]]:
        return load_signal_groups(db_path)

    with ui.card().classes("w-full p-3 gap-2"):
        with ui.row().classes("w-full items-center justify-between flex-wrap gap-2"):
            with ui.row().classes("items-center gap-2"):
                ui.label("Pin-Mapping & Netlist").classes("font-bold text-xs uppercase tracking-wider text-slate-600")
                net_count_badge = ui.badge("0 nets", color="slate").props("outline")
            with ui.row().classes("items-center gap-1.5 flex-wrap"):
                ui.button("Batch Wire", icon="account_tree", on_click=lambda: _open_batch_wire_dialog()).props("dense size=sm color=accent")
                ui.button("Auto-Map 1:1", icon="sync_alt", on_click=lambda: _auto_map_1to1()).props("dense outline size=sm color=secondary")
                ui.button("Add Net", icon="add", on_click=lambda: _add_connection_row()).props("dense size=sm color=primary")
                ui.button("Add Loop", icon="u_turn_left", on_click=lambda: _add_loop_row()).props("dense outline size=sm color=amber-8").tooltip("Add a 1:1 jumper loop between two pins on the same connector")
                ui.button("Add Stub", icon="call_split", on_click=lambda: _add_connection_row(stub=True)).props("dense outline size=sm")

        with ui.row().classes("w-full items-center gap-1.5 p-2 rounded border border-blue-200 bg-blue-50/60 flex-wrap"):
            builder_groups_init = _signal_groups()
            group_names_all = ["All"] + [str(g["name"]) for g in builder_groups_init]
            sig_group_sel = ui.select(group_names_all, label="Group", value="All").classes("w-40").props("dense outlined bg-white")
            sig_preset_sel = ui.select(
                [],
                label="Signals (Multi)",
                value=[],
                multiple=True,
                with_input=True,
                new_value_mode="add-unique",
                clearable=True,
            ).classes("w-52 shrink-0").props("dense outlined bg-white use-input input-debounce=0")
            qa_sig = ui.input(placeholder="Signal or A/B").classes("w-40").props("dense outlined bg-white")

            qa_fe = ui.select({"X1": "X1"}, label="From", value="X1").classes("w-24").props("dense outlined bg-white")
            qa_fp = ui.select(["1"], label="Pin", value="1", with_input=True, new_value_mode="add-unique").classes("w-24").props("dense outlined bg-white use-input hide-selected fill-input input-debounce=0")
            qa_ck = ui.select({"": "Direct / Loop", "W1": "W1"}, label="Cable", value="W1").classes("w-32").props("dense outlined bg-white")
            qa_cc = ui.select(["1"], label="Core", value="1", with_input=True, new_value_mode="add-unique").classes("w-24").props("dense outlined bg-white use-input hide-selected fill-input input-debounce=0")
            qa_te = ui.select({"": "NC/Stub", "X2": "X2"}, label="To", value="X2").classes("w-28").props("dense outlined bg-white")
            qa_tp = ui.select(["1"], label="Pin", value="1", with_input=True, new_value_mode="add-unique").classes("w-24").props("dense outlined bg-white use-input hide-selected fill-input input-debounce=0")

            _syncing_qa = False

            def _refresh_signal_group_options(e=None) -> None:
                nonlocal _syncing_qa
                if _syncing_qa:
                    return
                _syncing_qa = True
                try:
                    builder_groups = _signal_groups()
                    valid_names = ["All"] + [str(g["name"]) for g in builder_groups]
                    next_grp = sig_group_sel.value if sig_group_sel.value in valid_names else "All"
                    set_select_options(sig_group_sel, valid_names, value=next_grp)

                    c_map, w_map = load_catalog_maps(db_path)
                    b_now = get_current_bundle()
                    max_allowed = (
                        max_path_current_a(
                            b_now,
                            str(qa_fe.value or ""),
                            str(qa_ck.value or ""),
                            str(qa_te.value or ""),
                            c_map,
                            w_map,
                        )
                        if b_now
                        else 50.0
                    )
                    preset_map = compatible_signal_choices(
                        builder_groups,
                        max_allowed_a=max_allowed,
                        current_value="",
                        group_filter=str(next_grp or "All"),
                    )
                    kept_vals = [v for v in (sig_preset_sel.value or []) if v in preset_map]
                    set_select_options(sig_preset_sel, preset_map, value=kept_vals)
                finally:
                    _syncing_qa = False

            def _on_preset_signal_pick(e=None) -> None:
                if _syncing_qa:
                    return
                raw_sel = getattr(e, "value", None) if e is not None else sig_preset_sel.value
                qa_sig.value = format_multi_signal_tokens(raw_sel)

            def _on_qa_sig_text_edit(e=None) -> None:
                if _syncing_qa:
                    return
                txt_v = str(qa_sig.value or "").strip()
                opts_keys = set(sig_preset_sel.options.keys()) if isinstance(sig_preset_sel.options, dict) else set(sig_preset_sel.options or [])
                parsed = [
                    tok.strip()
                    for tok in txt_v.replace(",", "/").split("/")
                    if tok.strip() and tok.strip() in opts_keys
                ]
                if list(sig_preset_sel.value or []) != parsed:
                    sig_preset_sel.value = parsed

            qa_sig.on("change", _on_qa_sig_text_edit)
            qa_sig.on("blur", _on_qa_sig_text_edit)
            sig_group_sel.on_value_change(_refresh_signal_group_options)
            sig_preset_sel.on_value_change(_on_preset_signal_pick)
            _refresh_signal_group_options()
            ui.button("Add Wire", icon="add_circle", on_click=lambda: _quick_add_wire()).props("dense color=primary")

        with ui.column().classes("w-full gap-1 overflow-x-auto"):
            with ui.row(wrap=False).classes("w-full min-w-max px-2 py-1 bg-slate-100 border border-slate-200 rounded text-xs font-bold text-slate-600 items-center gap-2 flex-nowrap"):
                ui.label("#").classes("w-7 text-center shrink-0")
                ui.label("Signal").classes("flex-1 min-w-52")
                ui.label("From").classes("w-28 shrink-0")
                ui.label("Pin").classes("w-24 shrink-0")
                ui.label("Cable").classes("w-32 shrink-0")
                ui.label("Core").classes("w-24 shrink-0")
                ui.label("To").classes("w-28 shrink-0")
                ui.label("Pin").classes("w-24 shrink-0")
                ui.label("Resistor").classes("w-40 shrink-0")
                ui.label("").classes("w-8 shrink-0")

            pin_table_container = ui.column().classes("w-full min-w-max gap-1 max-h-[65vh] overflow-y-auto pr-1")
        resistor_dlg = ui.dialog()
        batch_dlg = ui.dialog()

    def _sync_quick_add(bundle: HarnessBundle, conns_by_id: dict[int, Any], wires_by_id: dict[int, Any]) -> None:
        nonlocal _syncing_qa
        if _syncing_qa:
            return
        _syncing_qa = True
        try:
            ep_desigs = [ep.designator for ep in sorted(bundle.endpoints, key=lambda e: (e.sort_order, e.id or 0))]
            cab_keys = [c.cable_key for c in sorted(bundle.cables, key=lambda w: (w.sort_order, w.id or 0))]

            fe_opts = {d: d for d in (ep_desigs or ["X1"])}
            te_opts = {"": "NC/Stub"} | {d: d for d in ep_desigs}
            ck_opts = {"": "Direct / Loop"} | {k: k for k in cab_keys}

            fe_val = qa_fe.value if qa_fe.value in fe_opts else next(iter(fe_opts))
            set_select_options(qa_fe, fe_opts, value=fe_val)

            if qa_te.value in te_opts:
                te_val = qa_te.value
            else:
                non_src = [d for d in ep_desigs if d != fe_val]
                te_val = non_src[0] if non_src else (fe_val if fe_val in te_opts else "")
            set_select_options(qa_te, te_opts, value=te_val)

            if qa_ck.value in ck_opts:
                ck_val = qa_ck.value
            else:
                ck_val = cab_keys[0] if (cab_keys and fe_val != te_val) else ""
            set_select_options(qa_ck, ck_opts, value=ck_val)

            fp_list = pins_for_endpoint(bundle, str(fe_val or ""), conns_by_id)
            cur_fp = str(qa_fp.value or "").strip()
            if cur_fp and cur_fp not in fp_list:
                fp_list = [cur_fp] + fp_list
            fp_val = cur_fp or (fp_list[0] if fp_list else "1")
            set_select_options(qa_fp, fp_list, value=fp_val)

            if str(ck_val or "").strip():
                core_list = cores_for_cable(bundle, str(ck_val), wires_by_id)
                cur_cc = str(qa_cc.value or "").strip()
                if cur_cc and cur_cc not in core_list:
                    core_list = [cur_cc] + core_list
                cc_val = cur_cc or (core_list[0] if core_list else "1")
                set_select_options(qa_cc, core_list, value=cc_val)
            else:
                set_select_options(qa_cc, [""], value="")

            if te_val:
                tp_list = pins_for_endpoint(bundle, str(te_val), conns_by_id)
                cur_tp = str(qa_tp.value or "").strip()
                if cur_tp and cur_tp not in tp_list:
                    tp_list = [cur_tp] + tp_list
                tp_val = cur_tp or (tp_list[0] if tp_list else "1")
                set_select_options(qa_tp, tp_list, value=tp_val)
            else:
                set_select_options(qa_tp, [""], value="")

            max_allowed = max_path_current_a(
                bundle,
                str(fe_val or ""),
                str(ck_val or ""),
                str(te_val or ""),
                conns_by_id,
                wires_by_id,
            )
            preset_opts = compatible_signal_choices(
                _signal_groups(),
                max_allowed_a=max_allowed,
                current_value="",
                group_filter=str(sig_group_sel.value or "All"),
            )
            set_select_options(sig_preset_sel, preset_opts, value=[])
        finally:
            _syncing_qa = False

    def _on_qa_endpoint_or_cable_change(e=None) -> None:
        if _syncing_qa:
            return
        bundle = get_current_bundle()
        if bundle is None:
            return
        conns_by_id, wires_by_id = load_catalog_maps(db_path)
        _sync_quick_add(bundle, conns_by_id, wires_by_id)

    qa_fe.on_value_change(_on_qa_endpoint_or_cable_change)
    qa_te.on_value_change(_on_qa_endpoint_or_cable_change)
    qa_ck.on_value_change(_on_qa_endpoint_or_cable_change)

    def _quick_add_wire() -> None:
        nonlocal _syncing_qa
        bundle = get_current_bundle()
        if not bundle:
            return
        conns_by_id, wires_by_id = load_catalog_maps(db_path)
        fe = str(qa_fe.value or "").strip() or (bundle.endpoints[0].designator if bundle.endpoints else "")
        fp = str(qa_fp.value or "1").strip() or "1"
        ck = str(qa_ck.value if qa_ck.value is not None else "").strip()
        cc = (str(qa_cc.value or "1").strip() or "1") if ck else ""
        te = str(qa_te.value or "").strip()
        raw_tp = str(qa_tp.value or "").strip() if te else ""
        if te:
            target_pins = expand_pin_tokens(raw_tp) if raw_tp else []
            if not target_pins:
                t_pins = pins_for_endpoint(bundle, te, conns_by_id)
                fallback_tp = next((p for p in t_pins if p != fp), fp) if te == fe else (t_pins[0] if t_pins else "1")
                target_pins = [fallback_tp]
        else:
            target_pins = [""]

        if not str(qa_sig.value or "").strip() and sig_preset_sel.value:
            qa_sig.value = format_multi_signal_tokens(sig_preset_sel.value)
        added_sig = str(qa_sig.value or "").strip()

        sync_draft_meta()
        d = get_draft_dict()
        cable_cores = cores_for_cable(bundle, ck, wires_by_id) if ck else []
        cur_cc = cc
        last_tp = target_pins[-1]
        for idx_t, one_tp in enumerate(target_pins):
            if idx_t > 0 and ck:
                cur_cc = next_pin_token(cur_cc, cable_cores)
            d.setdefault("connections", []).append(
                make_draft_connection(
                    seq=len(d.get("connections") or []) + 1,
                    signal_name=added_sig,
                    from_endpoint=fe,
                    from_pin=fp,
                    cable_key=ck,
                    cable_core=cur_cc if ck else "",
                    to_endpoint=te,
                    to_pin=one_tp,
                )
            )
            if added_sig:
                draft_propagate_signal(d, added_sig, fe, fp, te, one_tp)
        reindex_draft_connections(d)
        mark_draft_dirty()

        _syncing_qa = True
        try:
            qa_sig.value = ""
            sig_preset_sel.value = []
            qa_fp.value = next_pin_token(fp, pins_for_endpoint(bundle, fe, conns_by_id))
            if ck:
                qa_cc.value = next_pin_token(cur_cc, cable_cores)
            if te:
                qa_tp.value = next_pin_token(last_tp, pins_for_endpoint(bundle, te, conns_by_id))
        finally:
            _syncing_qa = False

        via_msg = f"{ck}:{cc}" if ck else "LOOP"
        tp_disp = ",".join(target_pins)
        set_status(f"Added {len(target_pins)} {'loop' if (fe and fe == te) else 'wire'}(s) {fe}:{fp} -> {via_msg}" + (f" -> {te}:{tp_disp}" if te else ""))
        on_refresh_all(False)

    qa_sig.on("keydown.enter", lambda _e: _quick_add_wire())

    def _delete_row(conn_id: int, seq_fallback: int | None = None) -> None:
        if not get_current_bundle():
            return
        sync_draft_meta()
        d = get_draft_dict()
        kept: list[dict[str, Any]] = []
        removed_pins: list[tuple[str, str]] = []
        for idx_c, cn in enumerate(d.get("connections") or []):
            is_match = (
                int(cn.get("id") if cn.get("id") is not None else -(idx_c + 1)) == int(conn_id)
                or (seq_fallback is not None and int(cn.get("seq") or (idx_c + 1)) == int(seq_fallback))
            )
            if is_match:
                removed_pins.append((str(cn.get("from_endpoint") or ""), str(cn.get("from_pin") or "")))
                removed_pins.append((str(cn.get("to_endpoint") or ""), str(cn.get("to_pin") or "")))
            else:
                kept.append(cn)
        d["connections"] = kept
        reindex_draft_connections(d)
        if removed_pins:
            draft_sync_pin_labels(d, removed_pins)
        mark_draft_dirty()
        on_refresh_all(False)

    def _add_connection_row(stub: bool = False) -> None:
        bundle = get_current_bundle()
        if not bundle:
            return
        conns_by_id, wires_by_id = load_catalog_maps(db_path)
        ordered_eps = sorted(bundle.endpoints, key=lambda e: (e.sort_order, e.id or 0))
        src_ep = next((e.designator for e in ordered_eps if e.role == EndpointRole.SOURCE), ordered_eps[0].designator if ordered_eps else "X1")
        dst_eps = [e.designator for e in ordered_eps if e.designator != src_ep]
        dst_ep = "" if stub else (dst_eps[0] if dst_eps else "")
        ckey = bundle.cables[0].cable_key if bundle.cables else ""

        src_pins = pins_for_endpoint(bundle, src_ep, conns_by_id)
        dst_pins = pins_for_endpoint(bundle, dst_ep, conns_by_id) if dst_ep else []
        cores = cores_for_cable(bundle, ckey, wires_by_id) if ckey else []
        idx = len(bundle.connections)

        fp = src_pins[idx] if idx < len(src_pins) else (src_pins[-1] if src_pins else "1")
        cc = (cores[idx] if idx < len(cores) else (cores[-1] if cores else "1")) if ckey else ""
        tp = (dst_pins[idx] if idx < len(dst_pins) else (dst_pins[-1] if dst_pins else "1")) if dst_ep else ""

        sync_draft_meta()
        d = get_draft_dict()
        d.setdefault("connections", []).append(
            make_draft_connection(
                seq=idx + 1,
                from_endpoint=src_ep,
                from_pin=fp,
                cable_key=ckey,
                cable_core=cc,
                to_endpoint=dst_ep,
                to_pin=tp,
            )
        )
        reindex_draft_connections(d)
        mark_draft_dirty()
        on_refresh_all(False)

    def _add_loop_row(
        *,
        endpoint: str | None = None,
        pin_a: str | None = None,
        pin_b: str | None = None,
        signal_name: str = "",
        cable_key: str = "",
        cable_core: str = "",
    ) -> bool:
        """Add a 1:1 connector loop row directly into the staged draft Pin-Mapping & Netlist."""
        bundle = get_current_bundle()
        if not bundle or not bundle.endpoints:
            ui.notify("Add at least one connector before adding a loop.", type="warning")
            return False
        conns_by_id, _ = load_catalog_maps(db_path)
        ordered_eps = sorted(bundle.endpoints, key=lambda e: (e.sort_order, e.id or 0))
        target_ep = (endpoint or "").strip() or next(
            (e.designator for e in ordered_eps if e.role == EndpointRole.SOURCE),
            ordered_eps[0].designator,
        )
        ep_pins = pins_for_endpoint(bundle, target_ep, conns_by_id)
        if len(ep_pins) < 2 and not (pin_a and pin_b):
            ui.notify(f"Connector {target_ep} needs at least 2 pins for a loop.", type="warning")
            return False

        if pin_a and pin_b:
            fp, tp = str(pin_a).strip(), str(pin_b).strip()
        else:
            used_loop_pins = {
                str(c.from_pin).strip()
                for c in bundle.connections
                if c.is_loop and c.from_endpoint == target_ep
            } | {
                str(c.to_pin).strip()
                for c in bundle.connections
                if c.is_loop and c.to_endpoint == target_ep
            }
            free_pins = [p for p in ep_pins if p not in used_loop_pins]
            fp, tp = (free_pins[0], free_pins[1]) if len(free_pins) >= 2 else (ep_pins[0], ep_pins[1])

        if not fp or not tp or fp == tp:
            ui.notify("Loop requires two distinct pins on the same connector.", type="warning")
            return False

        ck = str(cable_key or "").strip()
        cc = str(cable_core or "").strip() if ck else ""
        sig = str(signal_name or "").strip()

        sync_draft_meta()
        d = get_draft_dict()
        idx = len(d.get("connections") or [])
        d.setdefault("connections", []).append(
            make_draft_connection(
                seq=idx + 1,
                signal_name=sig,
                from_endpoint=target_ep,
                from_pin=fp,
                cable_key=ck,
                cable_core=cc,
                to_endpoint=target_ep,
                to_pin=tp,
            )
        )
        reindex_draft_connections(d)
        if sig:
            draft_propagate_signal(d, sig, target_ep, fp, target_ep, tp)
        mark_draft_dirty()
        set_status(f"Added loop {target_ep}:{fp}↔{tp} (unsaved draft)")
        on_refresh_all(False)
        return True

    def _set_row_resistor(
        row_seq: int,
        *,
        resistor_ohm: float | str | None = None,
        resistor_tol_pct: float | None = 1.0,
        resistor_power_w: float | None = None,
        resistor_pn: str = "",
        clear: bool = False,
    ) -> bool:
        """Assign or clear an inline/loop resistor on a connection row inside the active draft."""
        if not get_current_bundle():
            return False

        if clear:
            r_ohm, r_tol, r_pwr, r_pn = None, None, None, ""
        else:
            try:
                r_ohm = parse_resistance_ohm(resistor_ohm)
            except ValueError as exc:
                ui.notify(str(exc), type="warning")
                return False
            if r_ohm is None or r_ohm <= 0.0:
                ui.notify("Resistance must be a positive value (e.g. 120, 4.7k, 10k).", type="warning")
                return False
            try:
                r_pwr = float(resistor_power_w) if resistor_power_w is not None else None
            except (TypeError, ValueError):
                r_pwr = None
            if r_pwr is None or r_pwr <= 0.0:
                ui.notify("Resistor power rating (W) is required and must be > 0.", type="warning")
                return False
            r_pn = str(resistor_pn or "").strip()
            if not r_pn:
                ui.notify("Resistor Part Number is required.", type="warning")
                return False
            if resistor_tol_pct is not None:
                try:
                    r_tol = float(resistor_tol_pct)
                except (TypeError, ValueError):
                    ui.notify("Tolerance (%) must be numeric.", type="warning")
                    return False
                if not (0.0 <= r_tol < 100.0):
                    ui.notify("Tolerance (%) must be between 0 and <100.", type="warning")
                    return False
            else:
                r_tol = 1.0

        sync_draft_meta()
        d = get_draft_dict()
        updated = False
        for idx_c, cn_d in enumerate(d.get("connections") or []):
            if int(cn_d.get("seq") or (idx_c + 1)) == int(row_seq):
                cn_d["resistor_ohm"] = r_ohm
                cn_d["resistor_tol_pct"] = r_tol
                cn_d["resistor_power_w"] = r_pwr
                cn_d["resistor_pn"] = r_pn
                updated = True
                break
        if updated:
            mark_draft_dirty()
            set_status(
                f"Cleared resistor on row #{row_seq} (unsaved draft)"
                if clear
                else f"Set resistor on row #{row_seq}: {format_resistor_summary(r_ohm, r_tol, r_pwr, r_pn)} (unsaved draft)"
            )
            on_refresh_all(False)
        return updated

    def _open_resistor_dialog(row_obj: HarnessConnection) -> None:
        resistor_dlg.clear()
        with resistor_dlg, ui.card().classes("w-[28rem] max-w-full p-4 gap-3"):
            kind_lbl = "Loop / Termination Resistor" if row_obj.is_loop else "Inline Wire Resistor"
            ui.label(f"{kind_lbl} — Row #{row_obj.seq}").classes("text-base font-bold text-slate-800")
            ui.label(
                f"{row_obj.from_endpoint}:{row_obj.from_pin} → "
                f"{f'{row_obj.to_endpoint}:{row_obj.to_pin}' if row_obj.to_endpoint else 'NC/Stub'}"
            ).classes("text-xs font-mono text-slate-500")

            ohm_init = format_resistance_ohm(row_obj.resistor_ohm).replace(" Ω", "") if row_obj.has_resistor else ""
            ohm_inp = ui.input(
                label="Resistance (Ω, e.g. 120, 4.7k, 10k, 1M)",
                value=ohm_init,
                placeholder="120",
            ).classes("w-full font-mono").props("dense outlined")
            with ui.row().classes("w-full gap-2"):
                tol_inp = ui.number(
                    label="Tolerance (%)",
                    value=float(row_obj.resistor_tol_pct) if row_obj.resistor_tol_pct is not None else 1.0,
                    min=0.0,
                    max=50.0,
                    step=0.1,
                    format="%.2f",
                ).classes("flex-1").props("dense outlined")
                pwr_inp = ui.number(
                    label="Power Rating (W) *",
                    value=float(row_obj.resistor_power_w) if row_obj.resistor_power_w is not None else 0.25,
                    min=0.01,
                    max=500.0,
                    step=0.05,
                    format="%.3f",
                ).classes("flex-1").props("dense outlined")
            pn_inp = ui.input(
                label="Part Number *",
                value=str(row_obj.resistor_pn or ""),
                placeholder="e.g. YAGEO-RC0603FR-07120RL",
            ).classes("w-full font-mono").props("dense outlined")

            def _apply_res() -> None:
                ok = _set_row_resistor(
                    row_obj.seq,
                    resistor_ohm=ohm_inp.value,
                    resistor_tol_pct=tol_inp.value,
                    resistor_power_w=pwr_inp.value,
                    resistor_pn=str(pn_inp.value or ""),
                    clear=False,
                )
                if ok:
                    resistor_dlg.close()

            def _clear_res() -> None:
                resistor_dlg.close()
                _set_row_resistor(row_obj.seq, clear=True)

            with ui.row().classes("w-full items-center justify-between pt-1"):
                if row_obj.has_any_resistor_field:
                    ui.button("Remove Resistor", icon="delete_outline", on_click=_clear_res).props("flat dense size=sm color=negative")
                else:
                    ui.label("").classes("w-1")
                with ui.row().classes("items-center gap-2"):
                    ui.button("Cancel", on_click=resistor_dlg.close).props("flat dense color=secondary")
                    ui.button("Save Resistor", icon="check", on_click=_apply_res).props("unelevated size=sm color=primary")
        resistor_dlg.open()

    def _open_batch_wire_dialog() -> None:
        bundle = get_current_bundle()
        if not bundle:
            return
        conns_by_id, wires_by_id = load_catalog_maps(db_path)
        ep_list = sorted(bundle.endpoints, key=lambda e: (e.sort_order, e.id or 0))
        if not ep_list:
            ui.notify("Add at least one connector first.", type="warning")
            return
        ep_opts = {ep.designator: f"{ep.designator} ({ep.role.value})" for ep in ep_list}
        default_src = next((ep.designator for ep in ep_list if ep.role == EndpointRole.SOURCE), ep_list[0].designator)
        default_targets = [ep.designator for ep in ep_list if ep.designator != default_src]
        cab_opts = {c.cable_key: c.cable_key for c in bundle.cables} or {"": "Direct / Loop"}
        default_cab = next(iter(cab_opts))

        batch_dlg.clear()
        with batch_dlg, ui.card().classes("w-[28rem] max-w-full p-4 gap-3"):
            ui.label("Multi-Target Batch Wiring").classes("text-base font-bold text-slate-800")
            with ui.row().classes("w-full gap-2"):
                src_sel = ui.select(ep_opts, label="Source Endpoint", value=default_src).classes("flex-1").props("dense outlined")
                cab_sel = ui.select(cab_opts, label="Cable", value=default_cab).classes("w-28").props("dense outlined")
            pins_inp = ui.input(label="Source Pins (e.g. 1..4 or 1,2,3)", value="1..4").classes("w-full").props("dense outlined")
            tgt_sel = ui.select(ep_opts, label="Target Endpoints", value=default_targets, multiple=True).classes("w-full").props("dense outlined")
            with ui.row().classes("w-full gap-2"):
                to_start_inp = ui.number("Target Start Pin", value=1, min=1, step=1).classes("flex-1").props("dense outlined")
                start_core_inp = ui.number("Cable Start Core", value=1, min=1, step=1).classes("flex-1").props("dense outlined")
            with ui.row().classes("w-full items-center justify-between"):
                advance_core_chk = ui.checkbox("Advance cable core per pin", value=True)
                replace_chk = ui.checkbox("Replace existing rows", value=True)

            def _run_batch() -> None:
                src_desig = str(src_sel.value or default_src)
                src_ep = next((e for e in ep_list if e.designator == src_desig), None)
                src_spec = conns_by_id.get(src_ep.connector_id) if src_ep else None
                default_src_pins = [str(p) for p in src_spec.pins] if (src_spec and src_spec.pins) else ["1", "2", "3", "4"]
                chosen_pins = parse_pin_range(str(pins_inp.value or ""), default_src_pins)

                target_pins_map: dict[str, list[str]] = {}
                for ep in bundle.endpoints:
                    sp = conns_by_id.get(ep.connector_id)
                    if sp:
                        target_pins_map[ep.designator] = [str(p) for p in sp.pins] if sp.pins else [str(i) for i in range(1, sp.pin_count + 1)]

                chosen_targets = list(tgt_sel.value or [])
                chosen_ckey = str(cab_sel.value or "")
                c_list = cores_for_cable(bundle, chosen_ckey, wires_by_id) if chosen_ckey else [""]

                sync_draft_meta()
                d = get_draft_dict()
                new_rows: list[dict[str, Any]] = []
                core_pos = max(0, int(start_core_inp.value or 1) - 1)
                for t_ep in (chosen_targets or [""]):
                    t_pins = target_pins_map.get(t_ep) or [str(i) for i in range(1, len(chosen_pins) + 1)]
                    pin_pos = max(0, int(to_start_inp.value or 1) - 1)
                    for idx_p, f_pin in enumerate(chosen_pins):
                        c_lbl = c_list[(core_pos + (idx_p if advance_core_chk.value else 0)) % len(c_list)] if chosen_ckey else ""
                        t_p = t_pins[(pin_pos + idx_p) % len(t_pins)] if t_ep else ""
                        new_rows.append(
                            make_draft_connection(
                                seq=len(new_rows) + 1,
                                from_endpoint=src_desig,
                                from_pin=str(f_pin),
                                cable_key=chosen_ckey,
                                cable_core=str(c_lbl),
                                to_endpoint=str(t_ep),
                                to_pin=str(t_p),
                            )
                        )
                if replace_chk.value:
                    d["connections"] = new_rows
                    d["pin_labels"] = {}
                else:
                    d["connections"] = list(d.get("connections") or []) + new_rows
                reindex_draft_connections(d)
                mark_draft_dirty()
                batch_dlg.close()
                set_status(f"Batch wired {len(chosen_pins)} pin(s) (unsaved draft)")
                on_refresh_all(False)

            ui.button("Apply Batch Wiring", icon="check", on_click=_run_batch).props("dense color=primary")
        batch_dlg.open()

    def _auto_map_1to1() -> None:
        bundle = get_current_bundle()
        if not bundle:
            return
        conns_by_id, wires_by_id = load_catalog_maps(db_path)
        ordered_eps = sorted(bundle.endpoints, key=lambda e: (e.sort_order, e.id or 0))
        if not ordered_eps:
            return
        src_ep = next((e for e in ordered_eps if e.role == EndpointRole.SOURCE), ordered_eps[0])
        other_eps = [e for e in ordered_eps if e.designator != src_ep.designator]
        dst_ep = other_eps[0] if other_eps else None

        all_src_pins = pins_for_endpoint(bundle, src_ep.designator, conns_by_id)
        all_dst_pins = pins_for_endpoint(bundle, dst_ep.designator, conns_by_id) if dst_ep else []
        src_has_case = CASE_PIN_LABEL in all_src_pins
        dst_has_case = CASE_PIN_LABEL in all_dst_pins
        src_pins = [p for p in all_src_pins if p != CASE_PIN_LABEL]
        dst_pins = [p for p in all_dst_pins if p != CASE_PIN_LABEL]
        n_pins = min(len(src_pins), len(dst_pins)) if dst_ep else len(src_pins)
        ckey = bundle.cables[0].cable_key if bundle.cables else ""
        all_cores = cores_for_cable(bundle, ckey, wires_by_id) if ckey else []
        cab_has_shield = SHIELD_CORE_LABEL in all_cores
        cores = [c for c in all_cores if c != SHIELD_CORE_LABEL]

        sync_draft_meta()
        d = get_draft_dict()
        d["pin_labels"] = {}
        mapped_rows = [
            make_draft_connection(
                seq=idx + 1,
                from_endpoint=src_ep.designator,
                from_pin=src_pins[idx],
                cable_key=ckey,
                cable_core=(cores[idx] if idx < len(cores) else str(idx + 1)) if ckey else "",
                to_endpoint=dst_ep.designator if dst_ep else "",
                to_pin=dst_pins[idx] if dst_ep else "",
            )
            for idx in range(n_pins)
        ]
        if src_has_case and ((dst_ep and dst_has_case) or cab_has_shield) and (not ckey or cab_has_shield):
            mapped_rows.append(
                make_draft_connection(
                    seq=len(mapped_rows) + 1,
                    signal_name=CASE_PIN_LABEL,
                    from_endpoint=src_ep.designator,
                    from_pin=CASE_PIN_LABEL,
                    cable_key=ckey,
                    cable_core=SHIELD_CORE_LABEL if ckey else "",
                    to_endpoint=dst_ep.designator if (dst_ep and dst_has_case) else "",
                    to_pin=CASE_PIN_LABEL if (dst_ep and dst_has_case) else "",
                )
            )
        d["connections"] = mapped_rows
        reindex_draft_connections(d)
        mark_draft_dirty()
        on_refresh_all(False)

    def _render_empty() -> None:
        pin_table_container.clear()
        with pin_table_container:
            ui.label("No harness selected. Click 'New Harness' to create one.").classes("text-xs text-slate-400 italic py-2")
        net_count_badge.text = "0 rows"

    def _render_rows(
        bundle: HarnessBundle,
        conns_by_id: dict[int, Any],
        wires_by_id: dict[int, Any],
        error_seqs: set[int],
    ) -> None:
        ordered_eps = sorted(bundle.endpoints, key=lambda e: (e.sort_order, e.id or 0))
        endpoint_designators = [ep.designator for ep in ordered_eps]
        cable_keys = [c.cable_key for c in sorted(bundle.cables, key=lambda w: (w.sort_order, w.id or 0))]
        cable_choices = {"": "Direct / Loop"} | {k: k for k in cable_keys}
        to_endpoint_choices = {"": "NC/Stub"} | {d: d for d in endpoint_designators}
        from_endpoint_choices = {d: d for d in (endpoint_designators or ["X1"])}

        net_count_badge.text = f"{len(bundle.connections)} rows"
        pin_table_container.clear()
        with pin_table_container:
            if not bundle.connections:
                ui.label("No pin mappings yet. Use the Quick-Add bar above, 'Auto-Map 1:1', 'Add Net', or 'Add Loop'.").classes("text-xs text-slate-400 italic py-2")
            for row in bundle.connections:
                row_err = row.seq in error_seqs
                row_tint = (
                    "bg-red-50 border-red-300"
                    if row_err
                    else ("bg-amber-50/70 border-amber-200" if row.is_loop else "bg-white border-slate-200")
                )
                row_cls = "w-full min-w-max items-center gap-2 px-2 py-1 rounded border flex-nowrap " + row_tint
                with ui.row(wrap=False).classes(row_cls) as row_box:
                    ui.label(str(row.seq)).classes("w-7 text-center text-xs font-mono text-slate-500 shrink-0")
                    row_max_a = max_path_current_a(
                        bundle, row.from_endpoint, row.cable_key, row.to_endpoint, conns_by_id, wires_by_id
                    )
                    row_sig_opts = compatible_signal_choices(
                        _signal_groups(), max_allowed_a=row_max_a, current_value=row.signal_name, group_filter="All"
                    )
                    raw_tokens = [
                        normalize_signal_label(tok)
                        for tok in str(row.signal_name or "").replace(",", "/").split("/")
                        if normalize_signal_label(tok)
                    ]
                    for tok in raw_tokens:
                        row_sig_opts.setdefault(tok, tok)
                    sig_sel = ui.select(
                        row_sig_opts,
                        label="Signal",
                        value=raw_tokens,
                        multiple=True,
                        with_input=True,
                        new_value_mode="add-unique",
                        clearable=True,
                    ).classes("flex-1 min-w-52").props("dense outlined use-input input-debounce=0")

                    fe_val = row.from_endpoint if row.from_endpoint in from_endpoint_choices else (endpoint_designators[0] if endpoint_designators else "X1")
                    fe_sel = ui.select(from_endpoint_choices, value=fe_val).classes("w-28 shrink-0").props("dense outlined")

                    fp_opts = list(pins_for_endpoint(bundle, fe_val, conns_by_id))
                    if row.from_pin and row.from_pin not in fp_opts:
                        fp_opts = [row.from_pin] + fp_opts
                    fp_sel = ui.select(fp_opts, value=row.from_pin or (fp_opts[0] if fp_opts else "1"), with_input=True, new_value_mode="add-unique").classes("w-24 shrink-0").props("dense outlined use-input hide-selected fill-input input-debounce=0")

                    ck_val = row.cable_key if row.cable_key in cable_choices else ("" if (row.is_loop or not cable_keys) else cable_keys[0])
                    ck_sel = ui.select(cable_choices, value=ck_val).classes("w-32 shrink-0").props("dense outlined")

                    if ck_val:
                        cc_opts = list(cores_for_cable(bundle, ck_val, wires_by_id))
                        if row.cable_core and row.cable_core not in cc_opts:
                            cc_opts = [row.cable_core] + cc_opts
                        cc_val = row.cable_core or (cc_opts[0] if cc_opts else "1")
                    else:
                        cc_opts = [""]
                        cc_val = ""
                    cc_sel = ui.select(cc_opts, value=cc_val, with_input=True, new_value_mode="add-unique").classes("w-24 shrink-0").props("dense outlined use-input hide-selected fill-input input-debounce=0")

                    te_val = row.to_endpoint if row.to_endpoint in to_endpoint_choices else ""
                    te_sel = ui.select(to_endpoint_choices, value=te_val).classes("w-28 shrink-0").props("dense outlined")

                    tp_opts = list(pins_for_endpoint(bundle, te_val, conns_by_id)) if te_val else [""]
                    if te_val and row.to_pin and row.to_pin not in tp_opts:
                        tp_opts = [row.to_pin] + tp_opts
                    tp_sel = ui.select(tp_opts, value=(row.to_pin if te_val else ""), with_input=True, new_value_mode="add-unique").classes("w-24 shrink-0").props("dense outlined use-input hide-selected fill-input input-debounce=0")

                    last_saved: dict[str, Any] = {
                        "sig": row.signal_name,
                        "fe": fe_val,
                        "fp": row.from_pin,
                        "ck": ck_val,
                        "cc": cc_val,
                        "te": te_val,
                        "tp": row.to_pin if te_val else "",
                    }

                    def _make_row_saver(
                        r_seq: int,
                        s_sig,
                        s_fe,
                        s_fp,
                        s_ck,
                        s_cc,
                        s_te,
                        s_tp,
                        r_act: bool,
                        box_el,
                        snap: dict[str, Any],
                    ):
                        _saving_row = False

                        def _save_row(e=None, structural: bool = False, field_hint: str | None = None) -> None:
                            nonlocal _saving_row
                            if _saving_row:
                                return
                            _saving_row = True
                            try:
                                _save_row_inner(e=e, structural=structural, field_hint=field_hint)
                            finally:
                                _saving_row = False

                        def _save_row_inner(e=None, structural: bool = False, field_hint: str | None = None) -> None:
                            c_by_id, w_by_id = load_catalog_maps(db_path)
                            cur_b = get_current_bundle()
                            if cur_b is None:
                                return

                            ev_val = getattr(e, "value", None) if e is not None else None
                            new_fe = str((ev_val if field_hint == "fe" and ev_val is not None else s_fe.value) or "X1").strip()
                            raw_ck = ev_val if (field_hint == "ck" and ev_val is not None) else s_ck.value
                            new_ck = str(raw_ck if raw_ck is not None else "").strip()
                            new_te = str((ev_val if field_hint == "te" and ev_val is not None else s_te.value) or "").strip()

                            def _sync_token_sel(sel_el: Any, opts: list[str], *, enabled: bool = True) -> None:
                                if not enabled:
                                    set_select_options(sel_el, [""], value="")
                                    return
                                cur_tok = str(sel_el.value or "").strip()
                                eff_opts = [cur_tok] + opts if (cur_tok and cur_tok not in opts) else list(opts)
                                set_select_options(sel_el, eff_opts, value=cur_tok or (eff_opts[0] if eff_opts else "1"))

                            if structural:
                                _sync_token_sel(s_fp, pins_for_endpoint(cur_b, new_fe, c_by_id))
                                _sync_token_sel(s_cc, cores_for_cable(cur_b, new_ck, w_by_id) if new_ck else [], enabled=bool(new_ck))
                                _sync_token_sel(s_tp, pins_for_endpoint(cur_b, new_te, c_by_id) if new_te else [], enabled=bool(new_te))

                                new_max_a = max_path_current_a(cur_b, new_fe, new_ck, new_te, c_by_id, w_by_id)
                                cur_sig_str = format_multi_signal_tokens(s_sig.value)
                                updated_sig_opts = compatible_signal_choices(
                                    _signal_groups(), max_allowed_a=new_max_a, current_value=cur_sig_str, group_filter="All"
                                )
                                for tok in cur_sig_str.split("/"):
                                    tok_s = tok.strip()
                                    if tok_s:
                                        updated_sig_opts.setdefault(tok_s, tok_s)
                                set_select_options(s_sig, updated_sig_opts)

                            raw_sig_val = ev_val if (field_hint == "sig" and e is not None) else s_sig.value
                            cur_state = {
                                "sig": format_multi_signal_tokens(raw_sig_val),
                                "fe": new_fe,
                                "fp": str((ev_val if field_hint == "fp" and ev_val is not None else s_fp.value) or "").strip(),
                                "ck": new_ck,
                                "cc": str((ev_val if field_hint == "cc" and ev_val is not None else s_cc.value) or "").strip() if new_ck else "",
                                "te": new_te,
                                "tp": str((ev_val if field_hint == "tp" and ev_val is not None else s_tp.value) or "").strip() if new_te else "",
                            }
                            if cur_state == snap and not structural:
                                return
                            prev_pins = [
                                (str(snap.get("fe") or ""), str(snap.get("fp") or "")),
                                (str(snap.get("te") or ""), str(snap.get("tp") or "")),
                            ]
                            snap.update(cur_state)

                            sync_draft_meta()
                            d = get_draft_dict()
                            for idx_c, cn_d in enumerate(d.get("connections") or []):
                                if int(cn_d.get("seq") or (idx_c + 1)) == int(r_seq):
                                    cn_d.update(
                                        {
                                            "signal_name": cur_state["sig"],
                                            "from_endpoint": cur_state["fe"],
                                            "from_pin": cur_state["fp"],
                                            "cable_key": cur_state["ck"],
                                            "cable_core": cur_state["cc"],
                                            "to_endpoint": cur_state["te"],
                                            "to_pin": cur_state["tp"],
                                            "is_active": r_act,
                                        }
                                    )
                                    break
                            cur_pins = [
                                (cur_state["fe"], cur_state["fp"]),
                                (cur_state["te"], cur_state["tp"]),
                            ]
                            if cur_state["sig"]:
                                draft_propagate_signal(d, cur_state["sig"], cur_state["fe"], cur_state["fp"], cur_state["te"], cur_state["tp"])
                                moved_pins = [p for p in prev_pins if p not in cur_pins]
                                if moved_pins:
                                    draft_sync_pin_labels(d, moved_pins)
                            else:
                                draft_sync_pin_labels(d, prev_pins + cur_pins)
                            mark_draft_dirty()

                            fresh_b = get_current_bundle()
                            if fresh_b is not None:
                                err_seqs_now = refresh_validation(fresh_b, c_by_id, w_by_id)
                                is_err = r_seq in err_seqs_now
                                is_lp = bool(new_fe and new_fe == new_te)
                                add_cls = "bg-red-50 border-red-300" if is_err else ("bg-amber-50/70 border-amber-200" if is_lp else "bg-white border-slate-200")
                                all_tints = {"bg-red-50", "border-red-300", "bg-amber-50/70", "border-amber-200", "bg-white", "border-slate-200"}
                                rem_cls = " ".join(sorted(all_tints - set(add_cls.split())))
                                box_el.classes(add=add_cls, remove=rem_cls)
                                on_harnesses_changed()

                        return _save_row

                    saver = _make_row_saver(
                        row.seq, sig_sel, fe_sel, fp_sel, ck_sel, cc_sel, te_sel, tp_sel, row.is_active, row_box, last_saved
                    )
                    sig_sel.on_value_change(lambda e, fn=saver: fn(e, structural=False, field_hint="sig"))
                    fe_sel.on_value_change(lambda e, fn=saver: fn(e, structural=True, field_hint="fe"))
                    ck_sel.on_value_change(lambda e, fn=saver: fn(e, structural=True, field_hint="ck"))
                    te_sel.on_value_change(lambda e, fn=saver: fn(e, structural=True, field_hint="te"))
                    fp_sel.on_value_change(lambda e, fn=saver: fn(e, structural=False, field_hint="fp"))
                    cc_sel.on_value_change(lambda e, fn=saver: fn(e, structural=False, field_hint="cc"))
                    tp_sel.on_value_change(lambda e, fn=saver: fn(e, structural=False, field_hint="tp"))

                    res_txt = format_resistor_summary(
                        row.resistor_ohm, row.resistor_tol_pct, row.resistor_power_w, row.resistor_pn
                    )
                    if res_txt:
                        ui.button(
                            res_txt,
                            icon="bolt",
                            on_click=lambda _e=None, r_obj=row: _open_resistor_dialog(r_obj),
                        ).props("dense outline size=sm color=amber-9 no-caps").classes("w-40 shrink-0 font-mono text-[11px] truncate").tooltip(f"Edit resistor: {res_txt}")
                    else:
                        ui.button(
                            "+ R",
                            icon="add",
                            on_click=lambda _e=None, r_obj=row: _open_resistor_dialog(r_obj),
                        ).props("dense flat size=sm color=slate no-caps").classes("w-40 shrink-0 text-xs").tooltip("Add inline/termination resistor to this net")

                    rid = int(row.id if row.id is not None else -int(row.seq))
                    ui.button(
                        icon="delete",
                        on_click=lambda _, c_id=rid, r_sq=int(row.seq): _delete_row(c_id, seq_fallback=r_sq),
                    ).props("flat dense round size=sm color=negative").tooltip("Delete row")

    return PinTableSection(
        render_empty=_render_empty,
        sync_quick_add=_sync_quick_add,
        render_rows=_render_rows,
        refresh_signal_group_options=_refresh_signal_group_options,
        auto_map_1to1=_auto_map_1to1,
        add_loop_row=_add_loop_row,
        set_row_resistor=_set_row_resistor,
    )
