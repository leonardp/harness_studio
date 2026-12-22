"""Pin-Mapping & Netlist card (Quick-Add bar, 1:1 loops, resistors, inline rows, Auto-Map, Batch Wire)."""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any, Callable

from nicegui import ui

from studio.catalog import load_catalog_maps, load_signal_groups
from studio.harness import (
    CASE_PIN_LABEL,
    SHIELD_CORE_LABEL,
    DraftHarness,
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
    core_options_for_cable,
    cores_for_cable,
    format_multi_signal_tokens,
    max_path_current_a,
    next_pin_token,
    parse_pin_range,
    physical_cores_for_cable,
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
    view: PinTableView | None = None


@dataclass
class _PinRowWidgets:
    """Widget references and snapshot state for a single inline pin-mapping row."""

    seq: int
    sig_sel: Any
    fe_sel: Any
    fp_sel: Any
    ck_sel: Any
    cc_sel: Any
    te_sel: Any
    tp_sel: Any
    row_box: Any
    snapshot: dict[str, Any]
    saving: bool = False


class PinTableView:
    """Class-based controller for the Pin-Mapping & Netlist card."""

    def __init__(
        self,
        *,
        state: SessionState,
        get_draft: Callable[[], DraftHarness],
        sync_draft_meta: Callable[[], None],
        mark_draft_dirty: Callable[[], None],
        get_current_bundle: Callable[[], HarnessBundle | None],
        refresh_validation: Callable[[HarnessBundle, dict[int, Any], dict[int, Any]], set[int]],
        on_refresh_all: Callable[[bool], None],
        set_status: Callable[[str], None],
    ) -> None:
        self.state = state
        self.db_path = state.db_path
        self.get_draft = get_draft
        self.sync_draft_meta = sync_draft_meta
        self.mark_draft_dirty = mark_draft_dirty
        self.get_current_bundle = get_current_bundle
        self.refresh_validation = refresh_validation
        self.on_refresh_all = on_refresh_all
        self.set_status = set_status
        self._syncing_qa = False

        self._build_ui()

    def _signal_groups(self) -> list[dict[str, Any]]:
        return load_signal_groups(self.db_path)

    def _build_ui(self) -> None:
        with ui.card().classes("w-full p-3 gap-2"):
            with ui.row().classes("w-full items-center justify-between flex-wrap gap-2"):
                with ui.row().classes("items-center gap-2"):
                    ui.label("Pin-Mapping & Netlist").classes("font-bold text-xs uppercase tracking-wider text-slate-600")
                    self.net_count_badge = ui.badge("0 nets", color="slate").props("outline")
                with ui.row().classes("items-center gap-1.5 flex-wrap"):
                    ui.button("Batch Wire", icon="account_tree", on_click=self._open_batch_wire_dialog).props("dense size=sm color=accent")
                    ui.button("Auto-Map 1:1", icon="sync_alt", on_click=self.auto_map_1to1).props("dense outline size=sm color=secondary")
                    ui.button("Add Net", icon="add", on_click=self._add_connection_row).props("dense size=sm color=primary")
                    ui.button("Add Loop", icon="u_turn_left", on_click=self.add_loop_row).props("dense outline size=sm color=amber-8").tooltip("Add a 1:1 jumper loop between two pins on the same connector")
                    ui.button("Add Stub", icon="call_split", on_click=lambda: self._add_connection_row(stub=True)).props("dense outline size=sm")

            self._build_quick_add_bar()

            with ui.column().classes("w-full gap-1 overflow-x-auto"):
                with ui.row(wrap=False).classes("w-full min-w-max px-2 py-1 bg-slate-100 border border-slate-200 rounded text-xs font-bold text-slate-600 items-center gap-2 flex-nowrap"):
                    ui.label("#").classes("w-7 text-center shrink-0")
                    ui.label("Signal").classes("flex-1 min-w-52")
                    ui.label("From").classes("w-28 shrink-0")
                    ui.label("Pin").classes("w-24 shrink-0")
                    ui.label("Cable").classes("w-32 shrink-0")
                    ui.label("Core").classes("w-28 shrink-0")
                    ui.label("To").classes("w-28 shrink-0")
                    ui.label("Pin").classes("w-24 shrink-0")
                    ui.label("Resistor").classes("w-40 shrink-0")
                    ui.label("").classes("w-8 shrink-0")

                self.pin_table_container = ui.column().classes("w-full min-w-max gap-1 max-h-[65vh] overflow-y-auto pr-1")
            self.resistor_dlg = ui.dialog()
            self.batch_dlg = ui.dialog()

    def _build_quick_add_bar(self) -> None:
        with ui.row().classes("w-full items-center gap-1.5 p-2 rounded border border-blue-200 bg-blue-50/60 flex-wrap"):
            builder_groups_init = self._signal_groups()
            group_names_all = ["All"] + [str(g["name"]) for g in builder_groups_init]
            self.sig_group_sel = ui.select(group_names_all, label="Group", value="All").classes("w-40").props("dense outlined bg-white")
            self.sig_preset_sel = ui.select(
                [],
                label="Signals (Multi)",
                value=[],
                multiple=True,
                with_input=True,
                new_value_mode="add-unique",
                clearable=True,
            ).classes("w-52 shrink-0").props("dense outlined bg-white use-input input-debounce=0")
            self.qa_sig = ui.input(placeholder="Signal or A/B").classes("w-40").props("dense outlined bg-white")

            self.qa_fe = ui.select({"X1": "X1"}, label="From", value="X1").classes("w-24").props("dense outlined bg-white")
            self.qa_fp = ui.select(["1"], label="Pin", value="1", with_input=True, new_value_mode="add-unique").classes("w-24").props("dense outlined bg-white use-input hide-selected fill-input input-debounce=0")
            self.qa_ck = ui.select({"": "Direct / Loop", "W1": "W1"}, label="Cable", value="W1").classes("w-32").props("dense outlined bg-white")
            self.qa_cc = ui.select({"1": "1"}, label="Core", value="1").classes("w-28").props("dense outlined bg-white")
            self.qa_te = ui.select({"": "NC/Stub", "X2": "X2"}, label="To", value="X2").classes("w-28").props("dense outlined bg-white")
            self.qa_tp = ui.select(["1"], label="Pin", value="1", with_input=True, new_value_mode="add-unique").classes("w-24").props("dense outlined bg-white use-input hide-selected fill-input input-debounce=0")

            self.qa_sig.on("change", self._on_qa_sig_text_edit)
            self.qa_sig.on("blur", self._on_qa_sig_text_edit)
            self.qa_sig.on("keydown.enter", lambda _e: self._quick_add_wire())
            self.sig_group_sel.on_value_change(self.refresh_signal_group_options)
            self.sig_preset_sel.on_value_change(self._on_preset_signal_pick)
            self.qa_fe.on_value_change(self._on_qa_endpoint_or_cable_change)
            self.qa_te.on_value_change(self._on_qa_endpoint_or_cable_change)
            self.qa_ck.on_value_change(self._on_qa_endpoint_or_cable_change)

            self.refresh_signal_group_options()
            ui.button("Add Wire", icon="add_circle", on_click=self._quick_add_wire).props("dense color=primary")

    def refresh_signal_group_options(self, _e: Any = None) -> None:
        if self._syncing_qa:
            return
        self._syncing_qa = True
        try:
            builder_groups = self._signal_groups()
            valid_names = ["All"] + [str(g["name"]) for g in builder_groups]
            next_grp = self.sig_group_sel.value if self.sig_group_sel.value in valid_names else "All"
            set_select_options(self.sig_group_sel, valid_names, value=next_grp)

            c_map, w_map = load_catalog_maps(self.db_path, include_blobs=False)
            b_now = self.get_current_bundle()
            max_allowed = (
                max_path_current_a(
                    b_now,
                    str(self.qa_fe.value or ""),
                    str(self.qa_ck.value or ""),
                    str(self.qa_te.value or ""),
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
            kept_vals = [v for v in (self.sig_preset_sel.value or []) if v in preset_map]
            set_select_options(self.sig_preset_sel, preset_map, value=kept_vals)
        finally:
            self._syncing_qa = False

    def _on_preset_signal_pick(self, e: Any = None) -> None:
        if self._syncing_qa:
            return
        raw_sel = getattr(e, "value", None) if e is not None else self.sig_preset_sel.value
        self.qa_sig.value = format_multi_signal_tokens(raw_sel)

    def _on_qa_sig_text_edit(self, _e: Any = None) -> None:
        if self._syncing_qa:
            return
        txt_v = str(self.qa_sig.value or "").strip()
        opts_keys = (
            set(self.sig_preset_sel.options.keys())
            if isinstance(self.sig_preset_sel.options, dict)
            else set(self.sig_preset_sel.options or [])
        )
        parsed = [
            tok.strip()
            for tok in txt_v.replace(",", "/").split("/")
            if tok.strip() and tok.strip() in opts_keys
        ]
        if list(self.sig_preset_sel.value or []) != parsed:
            self.sig_preset_sel.value = parsed

    def sync_quick_add(self, bundle: HarnessBundle, conns_by_id: dict[int, Any], wires_by_id: dict[int, Any]) -> None:
        if self._syncing_qa:
            return
        self._syncing_qa = True
        try:
            ep_desigs = [ep.designator for ep in sorted(bundle.endpoints, key=lambda e: (e.sort_order, e.id or 0))]
            cab_keys = [c.cable_key for c in sorted(bundle.cables, key=lambda w: (w.sort_order, w.id or 0))]

            fe_opts = {d: d for d in (ep_desigs or ["X1"])}
            te_opts = {"": "NC/Stub"} | {d: d for d in ep_desigs}
            ck_opts = {"": "Direct / Loop"} | {k: k for k in cab_keys}

            fe_val = self.qa_fe.value if self.qa_fe.value in fe_opts else next(iter(fe_opts))
            set_select_options(self.qa_fe, fe_opts, value=fe_val)

            if self.qa_te.value in te_opts:
                te_val = self.qa_te.value
            else:
                non_src = [d for d in ep_desigs if d != fe_val]
                te_val = non_src[0] if non_src else (fe_val if fe_val in te_opts else "")
            set_select_options(self.qa_te, te_opts, value=te_val)

            if self.qa_ck.value in ck_opts:
                ck_val = self.qa_ck.value
            else:
                ck_val = cab_keys[0] if (cab_keys and fe_val != te_val) else ""
            set_select_options(self.qa_ck, ck_opts, value=ck_val)

            fp_list = pins_for_endpoint(bundle, str(fe_val or ""), conns_by_id)
            cur_fp = str(self.qa_fp.value or "").strip()
            if cur_fp and cur_fp not in fp_list:
                fp_list = [cur_fp] + fp_list
            fp_val = cur_fp or (fp_list[0] if fp_list else "1")
            set_select_options(self.qa_fp, fp_list, value=fp_val)

            if str(ck_val or "").strip():
                core_opts = core_options_for_cable(bundle, str(ck_val), wires_by_id)
                cur_cc = str(self.qa_cc.value or "").strip()
                cc_val = cur_cc if cur_cc in core_opts else next(iter(core_opts), "1")
                set_select_options(self.qa_cc, core_opts, value=cc_val)
            else:
                set_select_options(self.qa_cc, {"": ""}, value="")

            if te_val:
                tp_list = pins_for_endpoint(bundle, str(te_val), conns_by_id)
                cur_tp = str(self.qa_tp.value or "").strip()
                if cur_tp and cur_tp not in tp_list:
                    tp_list = [cur_tp] + tp_list
                tp_val = cur_tp or (tp_list[0] if tp_list else "1")
                set_select_options(self.qa_tp, tp_list, value=tp_val)
            else:
                set_select_options(self.qa_tp, [""], value="")

            max_allowed = max_path_current_a(
                bundle,
                str(fe_val or ""),
                str(ck_val or ""),
                str(te_val or ""),
                conns_by_id,
                wires_by_id,
            )
            preset_opts = compatible_signal_choices(
                self._signal_groups(),
                max_allowed_a=max_allowed,
                current_value="",
                group_filter=str(self.sig_group_sel.value or "All"),
            )
            kept_presets = [v for v in (self.sig_preset_sel.value or []) if v in preset_opts]
            set_select_options(self.sig_preset_sel, preset_opts, value=kept_presets)
        finally:
            self._syncing_qa = False

    def _on_qa_endpoint_or_cable_change(self, _e: Any = None) -> None:
        if self._syncing_qa:
            return
        bundle = self.get_current_bundle()
        if bundle is None:
            return
        conns_by_id, wires_by_id = load_catalog_maps(self.db_path, include_blobs=False)
        self.sync_quick_add(bundle, conns_by_id, wires_by_id)

    def _quick_add_wire(self) -> None:
        bundle = self.get_current_bundle()
        if not bundle:
            return
        conns_by_id, wires_by_id = load_catalog_maps(self.db_path, include_blobs=False)
        fe = str(self.qa_fe.value or "").strip() or (bundle.endpoints[0].designator if bundle.endpoints else "")
        fp = str(self.qa_fp.value or "1").strip() or "1"
        ck = str(self.qa_ck.value if self.qa_ck.value is not None else "").strip()
        cc = (str(self.qa_cc.value or "1").strip() or "1") if ck else ""
        te = str(self.qa_te.value or "").strip()
        raw_tp = str(self.qa_tp.value or "").strip() if te else ""
        if te:
            target_pins = expand_pin_tokens(raw_tp) if raw_tp else []
            if not target_pins:
                t_pins = pins_for_endpoint(bundle, te, conns_by_id)
                fallback_tp = next((p for p in t_pins if p != fp), fp) if te == fe else (t_pins[0] if t_pins else "1")
                target_pins = [fallback_tp]
        else:
            target_pins = [""]

        if not str(self.qa_sig.value or "").strip() and self.sig_preset_sel.value:
            self.qa_sig.value = format_multi_signal_tokens(self.sig_preset_sel.value)
        added_sig = str(self.qa_sig.value or "").strip()

        self.sync_draft_meta()
        draft = self.get_draft()
        conns = draft.bundle.connections
        hid_val = draft.bundle.harness.id or 0
        cable_cores = physical_cores_for_cable(bundle, ck, wires_by_id) if ck else []
        cur_cc = cc
        last_tp = target_pins[-1]
        for idx_t, one_tp in enumerate(target_pins):
            if idx_t > 0 and ck:
                cur_cc = next_pin_token(cur_cc, cable_cores)
            conns.append(
                HarnessConnection(
                    harness_id=hid_val,
                    seq=len(conns) + 1,
                    signal_name=added_sig,
                    from_endpoint=fe,
                    from_pin=fp,
                    cable_key=ck,
                    cable_core=cur_cc if ck else "",
                    to_endpoint=te,
                    to_pin=one_tp,
                )
            )
        reindex_draft_connections(draft)
        self.mark_draft_dirty()

        self._syncing_qa = True
        try:
            self.qa_sig.value = ""
            self.sig_preset_sel.value = []
            self.qa_fp.value = next_pin_token(fp, pins_for_endpoint(bundle, fe, conns_by_id))
            if ck:
                self.qa_cc.value = next_pin_token(cur_cc, cable_cores)
            if te:
                self.qa_tp.value = next_pin_token(last_tp, pins_for_endpoint(bundle, te, conns_by_id))
        finally:
            self._syncing_qa = False

        via_msg = f"{ck}:{cc}" if ck else "LOOP"
        tp_disp = ",".join(target_pins)
        self.set_status(
            f"Added {len(target_pins)} {'loop' if (fe and fe == te) else 'wire'}(s) {fe}:{fp} -> {via_msg}"
            + (f" -> {te}:{tp_disp}" if te else "")
        )
        self.on_refresh_all(False)

    def _delete_row(self, conn_id: int, seq_fallback: int | None = None) -> None:
        if not self.get_current_bundle():
            return
        self.sync_draft_meta()
        draft = self.get_draft()
        if seq_fallback is not None:
            draft.bundle.connections = [
                cn
                for idx_c, cn in enumerate(draft.bundle.connections, start=1)
                if (cn.seq or idx_c) != int(seq_fallback)
            ]
        else:
            draft.bundle.connections = [
                cn
                for idx_c, cn in enumerate(draft.bundle.connections, start=1)
                if (cn.id if cn.id is not None else -idx_c) != int(conn_id)
            ]
        reindex_draft_connections(draft)
        self.mark_draft_dirty()
        self.on_refresh_all(False)

    def _add_connection_row(self, stub: bool = False) -> None:
        bundle = self.get_current_bundle()
        if not bundle:
            return
        conns_by_id, wires_by_id = load_catalog_maps(self.db_path, include_blobs=False)
        ordered_eps = sorted(bundle.endpoints, key=lambda e: (e.sort_order, e.id or 0))
        src_ep = next((e.designator for e in ordered_eps if e.role == EndpointRole.SOURCE), ordered_eps[0].designator if ordered_eps else "X1")
        dst_eps = [e.designator for e in ordered_eps if e.designator != src_ep]
        dst_ep = "" if stub else (dst_eps[0] if dst_eps else "")
        ckey = bundle.cables[0].cable_key if bundle.cables else ""

        src_pins = pins_for_endpoint(bundle, src_ep, conns_by_id)
        dst_pins = pins_for_endpoint(bundle, dst_ep, conns_by_id) if dst_ep else []
        cores = physical_cores_for_cable(bundle, ckey, wires_by_id) if ckey else []
        idx = len(bundle.connections)

        fp = src_pins[idx] if idx < len(src_pins) else (src_pins[-1] if src_pins else "1")
        cc = (cores[idx] if idx < len(cores) else (cores[-1] if cores else "1")) if ckey else ""
        tp = (dst_pins[idx] if idx < len(dst_pins) else (dst_pins[-1] if dst_pins else "1")) if dst_ep else ""

        self.sync_draft_meta()
        draft = self.get_draft()
        draft.bundle.connections.append(
            HarnessConnection(
                harness_id=draft.bundle.harness.id or 0,
                seq=idx + 1,
                from_endpoint=src_ep,
                from_pin=fp,
                cable_key=ckey,
                cable_core=cc,
                to_endpoint=dst_ep,
                to_pin=tp,
            )
        )
        reindex_draft_connections(draft)
        self.mark_draft_dirty()
        self.on_refresh_all(False)

    def add_loop_row(
        self,
        *,
        endpoint: str | None = None,
        pin_a: str | None = None,
        pin_b: str | None = None,
        signal_name: str = "",
        cable_key: str = "",
        cable_core: str = "",
    ) -> bool:
        """Add a 1:1 connector loop row directly into the staged draft Pin-Mapping & Netlist."""
        bundle = self.get_current_bundle()
        if not bundle or not bundle.endpoints:
            ui.notify("Add at least one connector before adding a loop.", type="warning")
            return False
        conns_by_id, _ = load_catalog_maps(self.db_path, include_blobs=False)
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

        self.sync_draft_meta()
        draft = self.get_draft()
        draft.bundle.connections.append(
            HarnessConnection(
                harness_id=draft.bundle.harness.id or 0,
                seq=len(draft.bundle.connections) + 1,
                signal_name=sig,
                from_endpoint=target_ep,
                from_pin=fp,
                cable_key=ck,
                cable_core=cc,
                to_endpoint=target_ep,
                to_pin=tp,
            )
        )
        reindex_draft_connections(draft)
        self.mark_draft_dirty()
        self.set_status(f"Added loop {target_ep}:{fp}↔{tp} (unsaved draft)")
        self.on_refresh_all(False)
        return True

    def set_row_resistor(
        self,
        row_seq: int,
        *,
        resistor_ohm: float | str | None = None,
        resistor_tol_pct: float | None = 1.0,
        resistor_power_w: float | None = None,
        resistor_pn: str = "",
        clear: bool = False,
    ) -> bool:
        """Assign or clear an inline/loop resistor on a connection row inside the active draft."""
        if not self.get_current_bundle():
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

        self.sync_draft_meta()
        draft = self.get_draft()
        updated = False
        for idx_c, cn in enumerate(draft.bundle.connections, start=1):
            if (cn.seq or idx_c) == int(row_seq):
                cn.resistor_ohm = r_ohm
                cn.resistor_tol_pct = r_tol
                cn.resistor_power_w = r_pwr
                cn.resistor_pn = r_pn
                updated = True
                break
        if updated:
            self.mark_draft_dirty()
            self.set_status(
                f"Cleared resistor on row #{row_seq} (unsaved draft)"
                if clear
                else f"Set resistor on row #{row_seq}: {format_resistor_summary(r_ohm, r_tol, r_pwr, r_pn)} (unsaved draft)"
            )
            self.on_refresh_all(False)
        return updated

    def _open_resistor_dialog(self, row_obj: HarnessConnection) -> None:
        self.resistor_dlg.clear()
        with self.resistor_dlg, ui.card().classes("w-[28rem] max-w-full p-4 gap-3"):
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
                ok = self.set_row_resistor(
                    row_obj.seq,
                    resistor_ohm=ohm_inp.value,
                    resistor_tol_pct=tol_inp.value,
                    resistor_power_w=pwr_inp.value,
                    resistor_pn=str(pn_inp.value or ""),
                    clear=False,
                )
                if ok:
                    self.resistor_dlg.close()

            def _clear_res() -> None:
                self.resistor_dlg.close()
                self.set_row_resistor(row_obj.seq, clear=True)

            with ui.row().classes("w-full items-center justify-between pt-1"):
                if row_obj.has_any_resistor_field:
                    ui.button("Remove Resistor", icon="delete_outline", on_click=_clear_res).props("flat dense size=sm color=negative")
                else:
                    ui.label("").classes("w-1")
                with ui.row().classes("items-center gap-2"):
                    ui.button("Cancel", on_click=self.resistor_dlg.close).props("flat dense color=secondary")
                    ui.button("Save Resistor", icon="check", on_click=_apply_res).props("unelevated size=sm color=primary")
        self.resistor_dlg.open()

    def _open_batch_wire_dialog(self) -> None:
        bundle = self.get_current_bundle()
        if not bundle:
            return
        conns_by_id, wires_by_id = load_catalog_maps(self.db_path, include_blobs=False)
        ep_list = sorted(bundle.endpoints, key=lambda e: (e.sort_order, e.id or 0))
        if not ep_list:
            ui.notify("Add at least one connector first.", type="warning")
            return
        ep_opts = {ep.designator: f"{ep.designator} ({ep.role.value})" for ep in ep_list}
        default_src = next((ep.designator for ep in ep_list if ep.role == EndpointRole.SOURCE), ep_list[0].designator)
        default_targets = [ep.designator for ep in ep_list if ep.designator != default_src]
        cab_opts = {c.cable_key: c.cable_key for c in bundle.cables} or {"": "Direct / Loop"}
        default_cab = next(iter(cab_opts))

        self.batch_dlg.clear()
        with self.batch_dlg, ui.card().classes("w-[28rem] max-w-full p-4 gap-3"):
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
                default_src_pins = pins_for_endpoint(bundle, src_desig, conns_by_id)
                chosen_pins = parse_pin_range(str(pins_inp.value or ""), default_src_pins)

                target_pins_map: dict[str, list[str]] = {
                    ep.designator: pins_for_endpoint(bundle, ep.designator, conns_by_id)
                    for ep in bundle.endpoints
                }

                chosen_targets = list(tgt_sel.value or [])
                chosen_ckey = str(cab_sel.value or "")
                c_list = physical_cores_for_cable(bundle, chosen_ckey, wires_by_id) if chosen_ckey else [""]

                self.sync_draft_meta()
                draft = self.get_draft()
                hid_val = draft.bundle.harness.id or 0
                new_rows: list[HarnessConnection] = []
                core_pos = max(0, int(start_core_inp.value or 1) - 1)
                for t_ep in (chosen_targets or [""]):
                    t_pins = target_pins_map.get(t_ep) or [str(i) for i in range(1, len(chosen_pins) + 1)]
                    pin_pos = max(0, int(to_start_inp.value or 1) - 1)
                    for idx_p, f_pin in enumerate(chosen_pins):
                        c_lbl = c_list[(core_pos + (idx_p if advance_core_chk.value else 0)) % len(c_list)] if chosen_ckey else ""
                        t_p = t_pins[(pin_pos + idx_p) % len(t_pins)] if t_ep else ""
                        new_rows.append(
                            HarnessConnection(
                                harness_id=hid_val,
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
                    draft.bundle.connections = new_rows
                else:
                    draft.bundle.connections.extend(new_rows)
                reindex_draft_connections(draft)
                self.mark_draft_dirty()
                self.batch_dlg.close()
                self.set_status(f"Batch wired {len(chosen_pins)} pin(s) (unsaved draft)")
                self.on_refresh_all(False)

            ui.button("Apply Batch Wiring", icon="check", on_click=_run_batch).props("dense color=primary")
        self.batch_dlg.open()

    def auto_map_1to1(self) -> None:
        bundle = self.get_current_bundle()
        if not bundle:
            return
        conns_by_id, wires_by_id = load_catalog_maps(self.db_path, include_blobs=False)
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
        cores = physical_cores_for_cable(bundle, ckey, wires_by_id) if ckey else []

        self.sync_draft_meta()
        draft = self.get_draft()
        hid_val = draft.bundle.harness.id or 0
        mapped_rows = [
            HarnessConnection(
                harness_id=hid_val,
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
                HarnessConnection(
                    harness_id=hid_val,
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
        draft.bundle.connections = mapped_rows
        reindex_draft_connections(draft)
        self.mark_draft_dirty()
        self.on_refresh_all(False)

    def render_empty(self) -> None:
        self.pin_table_container.clear()
        with self.pin_table_container:
            ui.label("No harness selected. Click 'New Harness' to create one.").classes("text-xs text-slate-400 italic py-2")
        self.net_count_badge.text = "0 rows"

    @staticmethod
    def _sync_token_select(sel_el: Any, opts: list[str] | dict[str, str], *, enabled: bool = True) -> None:
        if isinstance(opts, dict):
            if not enabled:
                set_select_options(sel_el, {"": ""}, value="")
                return
            cur_tok = str(sel_el.value or "").strip()
            eff_dict = ({cur_tok: cur_tok} | opts) if (cur_tok and cur_tok not in opts) else dict(opts)
            set_select_options(sel_el, eff_dict, value=cur_tok or next(iter(eff_dict), "1"))
            return
        if not enabled:
            set_select_options(sel_el, [""], value="")
            return
        cur_tok = str(sel_el.value or "").strip()
        eff_opts = [cur_tok] + opts if (cur_tok and cur_tok not in opts) else list(opts)
        set_select_options(sel_el, eff_opts, value=cur_tok or (eff_opts[0] if eff_opts else "1"))

    def _save_inline_row(
        self,
        row_w: _PinRowWidgets,
        e: Any = None,
        *,
        structural: bool = False,
        field_hint: str | None = None,
    ) -> None:
        if row_w.saving:
            return
        row_w.saving = True
        try:
            self._save_inline_row_inner(row_w, e=e, structural=structural, field_hint=field_hint)
        finally:
            row_w.saving = False

    def _save_inline_row_inner(
        self,
        row_w: _PinRowWidgets,
        *,
        e: Any = None,
        structural: bool = False,
        field_hint: str | None = None,
    ) -> None:
        c_by_id, w_by_id = load_catalog_maps(self.db_path, include_blobs=False)
        cur_b = self.get_current_bundle()
        if cur_b is None:
            return

        ev_val = getattr(e, "value", None) if e is not None else None
        new_fe = str((ev_val if field_hint == "fe" and ev_val is not None else row_w.fe_sel.value) or "X1").strip()
        raw_ck = ev_val if (field_hint == "ck" and ev_val is not None) else row_w.ck_sel.value
        new_ck = str(raw_ck if raw_ck is not None else "").strip()
        new_te = str((ev_val if field_hint == "te" and ev_val is not None else row_w.te_sel.value) or "").strip()

        if structural:
            self._sync_token_select(row_w.fp_sel, pins_for_endpoint(cur_b, new_fe, c_by_id))
            self._sync_token_select(row_w.cc_sel, core_options_for_cable(cur_b, new_ck, w_by_id) if new_ck else {}, enabled=bool(new_ck))
            self._sync_token_select(row_w.tp_sel, pins_for_endpoint(cur_b, new_te, c_by_id) if new_te else [], enabled=bool(new_te))

            new_max_a = max_path_current_a(cur_b, new_fe, new_ck, new_te, c_by_id, w_by_id)
            cur_sig_str = format_multi_signal_tokens(row_w.sig_sel.value)
            updated_sig_opts = compatible_signal_choices(
                self._signal_groups(), max_allowed_a=new_max_a, current_value=cur_sig_str, group_filter="All"
            )
            for tok in cur_sig_str.split("/"):
                tok_s = tok.strip()
                if tok_s:
                    updated_sig_opts.setdefault(tok_s, tok_s)
            set_select_options(row_w.sig_sel, updated_sig_opts)

        raw_sig_val = ev_val if (field_hint == "sig" and e is not None) else row_w.sig_sel.value
        cur_state = {
            "sig": format_multi_signal_tokens(raw_sig_val),
            "fe": new_fe,
            "fp": str((ev_val if field_hint == "fp" and ev_val is not None else row_w.fp_sel.value) or "").strip(),
            "ck": new_ck,
            "cc": str((ev_val if field_hint == "cc" and ev_val is not None else row_w.cc_sel.value) or "").strip() if new_ck else "",
            "te": new_te,
            "tp": str((ev_val if field_hint == "tp" and ev_val is not None else row_w.tp_sel.value) or "").strip() if new_te else "",
        }
        if cur_state == row_w.snapshot and not structural:
            return
        row_w.snapshot.update(cur_state)

        self.sync_draft_meta()
        draft = self.get_draft()
        for idx_c, cn in enumerate(draft.bundle.connections, start=1):
            if (cn.seq or idx_c) == int(row_w.seq):
                cn.signal_name = cur_state["sig"]
                cn.from_endpoint = cur_state["fe"]
                cn.from_pin = cur_state["fp"]
                cn.cable_key = cur_state["ck"]
                cn.cable_core = cur_state["cc"]
                cn.to_endpoint = cur_state["te"]
                cn.to_pin = cur_state["tp"]
                break
        self.mark_draft_dirty()

        fresh_b = self.get_current_bundle()
        if fresh_b is not None:
            err_seqs_now = self.refresh_validation(fresh_b, c_by_id, w_by_id)
            is_err = row_w.seq in err_seqs_now
            is_lp = bool(new_fe and new_fe == new_te)
            add_cls = "bg-red-50 border-red-300" if is_err else ("bg-amber-50/70 border-amber-200" if is_lp else "bg-white border-slate-200")
            all_tints = {"bg-red-50", "border-red-300", "bg-amber-50/70", "border-amber-200", "bg-white", "border-slate-200"}
            rem_cls = " ".join(sorted(all_tints - set(add_cls.split())))
            row_w.row_box.classes(add=add_cls, remove=rem_cls)

    def render_rows(
        self,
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

        self.net_count_badge.text = f"{len(bundle.connections)} rows"
        signal_groups_now = self._signal_groups()
        self.pin_table_container.clear()
        with self.pin_table_container:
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
                        signal_groups_now, max_allowed_a=row_max_a, current_value=row.signal_name, group_filter="All"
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
                        cc_opts = core_options_for_cable(bundle, ck_val, wires_by_id)
                        if row.cable_core and row.cable_core not in cc_opts:
                            cc_opts = {row.cable_core: row.cable_core} | cc_opts
                        cc_val = row.cable_core or next(iter(cc_opts), "1")
                    else:
                        cc_opts = {"": ""}
                        cc_val = ""
                    cc_sel = ui.select(cc_opts, value=cc_val).classes("w-28 shrink-0").props("dense outlined")

                    te_val = row.to_endpoint if row.to_endpoint in to_endpoint_choices else ""
                    te_sel = ui.select(to_endpoint_choices, value=te_val).classes("w-28 shrink-0").props("dense outlined")

                    tp_opts = list(pins_for_endpoint(bundle, te_val, conns_by_id)) if te_val else [""]
                    if te_val and row.to_pin and row.to_pin not in tp_opts:
                        tp_opts = [row.to_pin] + tp_opts
                    tp_sel = ui.select(tp_opts, value=(row.to_pin if te_val else ""), with_input=True, new_value_mode="add-unique").classes("w-24 shrink-0").props("dense outlined use-input hide-selected fill-input input-debounce=0")

                    row_w = _PinRowWidgets(
                        seq=row.seq,
                        sig_sel=sig_sel,
                        fe_sel=fe_sel,
                        fp_sel=fp_sel,
                        ck_sel=ck_sel,
                        cc_sel=cc_sel,
                        te_sel=te_sel,
                        tp_sel=tp_sel,
                        row_box=row_box,
                        snapshot={
                            "sig": row.signal_name,
                            "fe": fe_val,
                            "fp": row.from_pin,
                            "ck": ck_val,
                            "cc": cc_val,
                            "te": te_val,
                            "tp": row.to_pin if te_val else "",
                        },
                    )
                    sig_sel.on_value_change(lambda e, rw=row_w: self._save_inline_row(rw, e, structural=False, field_hint="sig"))
                    fe_sel.on_value_change(lambda e, rw=row_w: self._save_inline_row(rw, e, structural=True, field_hint="fe"))
                    ck_sel.on_value_change(lambda e, rw=row_w: self._save_inline_row(rw, e, structural=True, field_hint="ck"))
                    te_sel.on_value_change(lambda e, rw=row_w: self._save_inline_row(rw, e, structural=True, field_hint="te"))
                    fp_sel.on_value_change(lambda e, rw=row_w: self._save_inline_row(rw, e, structural=False, field_hint="fp"))
                    cc_sel.on_value_change(lambda e, rw=row_w: self._save_inline_row(rw, e, structural=False, field_hint="cc"))
                    tp_sel.on_value_change(lambda e, rw=row_w: self._save_inline_row(rw, e, structural=False, field_hint="tp"))

                    res_txt = format_resistor_summary(
                        row.resistor_ohm, row.resistor_tol_pct, row.resistor_power_w, row.resistor_pn
                    )
                    if res_txt:
                        ui.button(
                            res_txt,
                            icon="bolt",
                            on_click=lambda _e=None, r_obj=row: self._open_resistor_dialog(r_obj),
                        ).props("dense outline size=sm color=amber-9 no-caps").classes("w-40 shrink-0 font-mono text-[11px] truncate").tooltip(f"Edit resistor: {res_txt}")
                    else:
                        ui.button(
                            "+ R",
                            icon="add",
                            on_click=lambda _e=None, r_obj=row: self._open_resistor_dialog(r_obj),
                        ).props("dense flat size=sm color=slate no-caps").classes("w-40 shrink-0 text-xs").tooltip("Add inline/termination resistor to this net")

                    rid = int(row.id if row.id is not None else -int(row.seq))
                    ui.button(
                        icon="delete",
                        on_click=lambda _, c_id=rid, r_sq=int(row.seq): self._delete_row(c_id, seq_fallback=r_sq),
                    ).props("flat dense round size=sm color=negative").tooltip("Delete row")

    def to_section(self) -> PinTableSection:
        return PinTableSection(
            render_empty=self.render_empty,
            sync_quick_add=self.sync_quick_add,
            render_rows=self.render_rows,
            refresh_signal_group_options=self.refresh_signal_group_options,
            auto_map_1to1=self.auto_map_1to1,
            add_loop_row=self.add_loop_row,
            set_row_resistor=self.set_row_resistor,
            view=self,
        )


def build_pin_table_section(
    *,
    state: SessionState,
    get_draft: Callable[[], DraftHarness],
    sync_draft_meta: Callable[[], None],
    mark_draft_dirty: Callable[[], None],
    get_current_bundle: Callable[[], HarnessBundle | None],
    refresh_validation: Callable[[HarnessBundle, dict[int, Any], dict[int, Any]], set[int]],
    on_refresh_all: Callable[[bool], None],
    set_status: Callable[[str], None],
) -> PinTableSection:
    """Build the Pin-Mapping & Netlist card; all edits stay strictly in the active draft."""
    return PinTableView(
        state=state,
        get_draft=get_draft,
        sync_draft_meta=sync_draft_meta,
        mark_draft_dirty=mark_draft_dirty,
        get_current_bundle=get_current_bundle,
        refresh_validation=refresh_validation,
        on_refresh_all=on_refresh_all,
        set_status=set_status,
    ).to_section()
