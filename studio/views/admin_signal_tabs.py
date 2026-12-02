"""Tabs 5-6 (Admin Only): Signal Groups and Signal SSOT management."""

from __future__ import annotations

from dataclasses import dataclass
import logging
from typing import Any, Callable

from nicegui import ui

from studio.catalog import (
    add_signal_to_group,
    delete_signal_definition,
    delete_signal_group,
    load_signal_groups,
    set_signal_builder_group,
    update_signal_definition,
    upsert_signal_group,
)
from studio.state import SessionState, set_select_options


logger = logging.getLogger("harness_studio")


@dataclass
class AdminSignalTabsController:
    """Public hooks exposed by Tabs 5-6 (Signal Groups & Signal SSOT)."""

    clear_signal_editor: Callable[[], None]
    sync_signal_group_form: Callable[..., None]
    clear_filters: Callable[[], None]


def build_admin_signal_tabs(
    *,
    state: SessionState,
    tab_groups: Any,
    tab_signals: Any,
    set_status: Callable[[str], None],
    on_signal_groups_changed: Callable[[], None],
) -> AdminSignalTabsController:
    """Instantiate Tabs 5-6 (Signal Groups & Signal SSOT) strictly for admin sessions."""
    if not state.caps.can_admin_catalog:
        raise PermissionError("Admin signal tabs may only be constructed for admin role.")

    db_path = state.db_path
    sig_groups_cache = load_signal_groups(db_path)
    builder_groups_init = [g for g in sig_groups_cache if g.get("kind") == "builder"]

    # TAB 5: SIGNAL GROUPS
    with ui.tab_panel(tab_groups).classes("p-0 gap-3"):
        # Group definition & bounds card
        with ui.card().classes("w-full p-4 gap-3"):
            with ui.row().classes("w-full items-center justify-between flex-wrap gap-2"):
                with ui.row().classes("items-center gap-2"):
                    ui.label("Signal Groups & Current Bounds").classes("font-bold text-xs uppercase tracking-wider text-slate-600")
                    ui.badge("Group Manager", color="secondary").props("outline")
                with ui.row().classes("items-center gap-2"):
                    ui.button("New Group", icon="create_new_folder", on_click=lambda: _start_new_builder_group()).props("dense outline size=sm color=primary")
                    ui.button("Save Group", icon="save", on_click=lambda: _save_group_only()).props("dense size=sm color=primary")
                    ui.button("Delete Group", icon="delete", on_click=lambda: _delete_selected_group()).props("dense flat size=sm color=negative")

            with ui.row().classes("w-full items-center gap-2 flex-wrap"):
                sig_grp_existing_sel = ui.select(
                    {str(g["name"]): f"{g['name']} [{'Builder' if g.get('kind') == 'builder' else 'SSOT Role'}]" for g in sig_groups_cache},
                    label="Active Group",
                    value=(str(builder_groups_init[0]["name"]) if builder_groups_init else (str(sig_groups_cache[0]["name"]) if sig_groups_cache else None)),
                ).classes("w-56").props("dense outlined")
                sig_grp_kind_sel = ui.select(
                    {"builder": "Harness Builder Group", "role": "SSOT Role Group"},
                    label="Group Type",
                    value="builder" if builder_groups_init else "role",
                ).classes("w-44").props("dense outlined")
                sig_grp_name_inp = ui.input("Group Name", placeholder="e.g. Drive & CAN Bus").classes("w-44").props("dense outlined")
                sig_grp_max_a = ui.number("Max Current (A)", value=5.0, min=0.0, max=200.0, step=0.5, format="%.2f").classes("w-36").props("dense outlined")
                sig_grp_desc_inp = ui.input("Description", placeholder="Group purpose or electrical bounds").classes("flex-1 min-w-48").props("dense outlined")

            sig_grp_summary = ui.label("").classes("text-xs font-mono text-slate-600")

        # Direct Signal Assignment card inside Tab 5
        with ui.card().classes("w-full p-4 gap-3"):
            with ui.row().classes("w-full items-center justify-between flex-wrap gap-2"):
                with ui.row().classes("items-center gap-2"):
                    ui.label("Assign SSOT Signals to Active Group").classes("font-bold text-xs uppercase tracking-wider text-slate-600")
                    grp_assign_target_badge = ui.badge("No Group Selected", color="primary").props("outline")
                with ui.row().classes("items-center gap-2 flex-wrap"):
                    grp_assign_ssot_sel = ui.select(
                        {},
                        label="Pick SSOT Signal to Assign",
                        value=None,
                        clearable=True,
                    ).classes("w-64").props("dense outlined")
                    ui.button("Assign to Group", icon="playlist_add", on_click=lambda: _assign_picked_ssot_signal()).props("dense size=sm color=primary")

            with ui.row().classes("w-full items-center justify-between flex-wrap gap-2"):
                with ui.row().classes("items-center gap-2 flex-wrap"):
                    grp_sig_filter_inp = ui.input(
                        "Filter Signals",
                        placeholder="Filter signal, role, or current...",
                    ).classes("w-56").props("dense outlined clearable")
                    grp_role_filter_sel = ui.select(
                        {"__ALL__": "All SSOT Roles"},
                        label="SSOT Role Filter",
                        value="__ALL__",
                    ).classes("w-44").props("dense outlined")
                    grp_unassigned_only_sw = ui.switch(
                        "Unassigned Builder Only",
                        value=False,
                    ).props("dense")
                with ui.row().classes("items-center gap-2 flex-wrap"):
                    grp_sig_sort_sel = ui.select(
                        {
                            "order": "Catalog Order",
                            "name_asc": "Name (A → Z)",
                            "name_desc": "Name (Z → A)",
                            "current_desc": "Current (High → Low)",
                            "current_asc": "Current (Low → High)",
                        },
                        label="Sort Signals",
                        value="order",
                    ).classes("w-44").props("dense outlined")
                    grp_filter_status_lbl = ui.label("").classes("text-xs font-mono text-slate-500")

            with ui.row().classes("w-full gap-3 flex-col md:flex-row"):
                with ui.column().classes("flex-1 gap-1.5 p-2.5 rounded border border-slate-200 bg-slate-50/60"):
                    ui.label("Assigned Signals in Group").classes("text-[11px] font-bold uppercase tracking-wider text-slate-600")
                    grp_assigned_list_container = ui.column().classes("w-full gap-1.5")

                with ui.column().classes("flex-1 gap-1.5 p-2.5 rounded border border-slate-200 bg-slate-50/60"):
                    ui.label("Available SSOT Signals").classes("text-[11px] font-bold uppercase tracking-wider text-slate-600")
                    grp_available_list_container = ui.column().classes("w-full gap-1.5")


    # TAB 6: SIGNAL SSOT
    with ui.tab_panel(tab_signals).classes("p-0 gap-3"):
        with ui.card().classes("w-full p-4 gap-3"):
            with ui.row().classes("w-full items-center justify-between flex-wrap gap-2"):
                with ui.row().classes("items-center gap-2"):
                    ui.label("Signal SSOT Catalog").classes("font-bold text-xs uppercase tracking-wider text-slate-600")
                    ui.badge("Single Source of Truth", color="primary").props("outline")
                with ui.row().classes("items-center gap-2"):
                    ui.button("New Signal", icon="add", on_click=lambda: _clear_signal_editor()).props("dense outline size=sm color=primary")
                    ui.button("Save Signal", icon="playlist_add", on_click=lambda: _save_ssot_signal()).props("dense size=sm color=primary")

            with ui.row().classes("w-full items-center gap-2 flex-wrap"):
                ssot_grp_filter_sel = ui.select(
                    {"__ALL__": "All SSOT Groups"} | {str(g["name"]): str(g["name"]) for g in sig_groups_cache if g.get("kind", "role") == "role"},
                    label="Filter SSOT Group",
                    value="__ALL__",
                ).classes("w-48").props("dense outlined")
                ssot_pick_sig_sel = ui.select(
                    {},
                    label="Pick Existing SSOT Signal",
                    value=None,
                    clearable=True,
                ).classes("w-56").props("dense outlined")
                sig_edit_badge = ui.badge("New SSOT Signal", color="primary").props("outline")

            with ui.row().classes("w-full items-center gap-2 flex-wrap"):
                ssot_role_grp_sel = ui.select(
                    {int(g["id"]): str(g["name"]) for g in sig_groups_cache if g.get("kind", "role") == "role"},
                    label="SSOT Role Group",
                    value=(
                        next((int(g["id"]) for g in sig_groups_cache if g.get("kind", "role") == "role"), None)
                    ),
                ).classes("w-44").props("dense outlined")
                sig_new_name_inp = ui.input("Signal / Label Name", placeholder="e.g. CAN_H, PWR_BUS_HI").classes("w-44").props("dense outlined")
                sig_new_builder_sel = ui.select(
                    {0: "(Not in Harness Builder)"} | {
                        int(g["id"]): str(g["name"]) for g in builder_groups_init
                    },
                    label="Harness Builder Group",
                    value=0,
                ).classes("w-48").props("dense outlined")
                sig_new_cur_a = ui.number("Rated Current (A)", value=0.25, min=0.0, max=200.0, step=0.1, format="%.2f").classes("w-36").props("dense outlined")
                sig_new_notes_inp = ui.input("Notes", placeholder="Optional signal notes").classes("flex-1 min-w-44").props("dense outlined")

            sig_items_container = ui.column().classes("w-full gap-1.5")


    def _clear_signal_editor() -> None:
        state.editing_signal_id = None
        ssot_pick_sig_sel.value = None
        sig_edit_badge.text = "New SSOT Signal"
        sig_edit_badge.props("color=primary")
        sig_new_name_inp.value = ""
        sig_new_builder_sel.value = 0
        sig_new_cur_a.value = 0.25
        sig_new_notes_inp.value = ""

    def _start_new_builder_group() -> None:
        sig_grp_existing_sel.value = None
        sig_grp_kind_sel.value = "builder"
        sig_grp_name_inp.value = ""
        sig_grp_max_a.value = 5.0
        sig_grp_desc_inp.value = ""
        grp_assign_target_badge.text = "New Group (Save First)"
        sig_grp_summary.text = "Enter a new Harness Builder group name and click Save Group."

    def _all_ssot_signals(filter_by_dropdown: bool = False) -> list[dict[str, Any]]:
        role_grps = load_signal_groups(db_path, kind="role")
        filt = str(ssot_grp_filter_sel.value or "__ALL__") if filter_by_dropdown else "__ALL__"
        out_s: list[dict[str, Any]] = []
        seen_ids: set[int] = set()
        for g in role_grps:
            if filt != "__ALL__" and str(g["name"]) != filt:
                continue
            for s in g.get("signals", []):
                sid_i = int(s["id"])
                if sid_i not in seen_ids:
                    seen_ids.add(sid_i)
                    out_s.append(s)
        return out_s

    def _move_signal_to_role_group(signal_id: int, target_role_group_id: int) -> bool:
        s_row = next((s for s in _all_ssot_signals(False) if int(s["id"]) == int(signal_id)), None)
        if s_row is None:
            ui.notify("Selected SSOT signal not found.", type="warning")
            return False
        update_signal_definition(
            db_path,
            signal_id=int(signal_id),
            signal_name=str(s_row["signal_name"]),
            typical_current_a=float(s_row.get("typical_current_a", 0.2)),
            notes=str(s_row.get("notes", "")),
            group_id=int(target_role_group_id),
        )
        return True

    def _finish_group_membership_change(toast_msg: str) -> None:
        _sync_signal_group_form()
        on_signal_groups_changed()
        try:
            ui.notify(toast_msg, type="positive")
        except RuntimeError:
            pass

    def _assign_signal_to_active_group(signal_id: int, active_grp: dict[str, Any] | None) -> None:
        if not active_grp:
            ui.notify("Select or create a Signal Group first.", type="warning")
            return
        grp_id = int(active_grp["id"])
        grp_kind = str(active_grp.get("kind", "role"))
        try:
            if grp_kind == "builder":
                set_signal_builder_group(db_path, signal_id=int(signal_id), builder_group_id=grp_id)
            elif not _move_signal_to_role_group(int(signal_id), grp_id):
                return
        except ValueError as exc:
            ui.notify(str(exc), type="warning")
            return
        _finish_group_membership_change(f"Assigned signal to '{active_grp['name']}'")

    def _unassign_signal_from_active_group(signal_id: int, active_grp: dict[str, Any] | None) -> None:
        if not active_grp:
            return
        grp_kind = str(active_grp.get("kind", "role"))
        try:
            if grp_kind == "builder":
                set_signal_builder_group(db_path, signal_id=int(signal_id), builder_group_id=None)
            else:
                role_grps = load_signal_groups(db_path, kind="role")
                other_grp = next((g for g in role_grps if int(g["id"]) != int(active_grp["id"])), None)
                if other_grp is None:
                    ui.notify("At least one SSOT role group must keep this signal.", type="warning")
                    return
                if not _move_signal_to_role_group(int(signal_id), int(other_grp["id"])):
                    return
        except ValueError as exc:
            ui.notify(str(exc), type="warning")
            return
        _finish_group_membership_change(f"Removed signal from '{active_grp['name']}'")

    def _sort_assignment_signals(items: list[dict[str, Any]], sort_mode: str) -> list[dict[str, Any]]:
        mode = str(sort_mode or "order")
        if mode == "name_asc":
            return sorted(items, key=lambda x: (str(x.get("signal_name", "")).lower(), int(x.get("id", 0))))
        if mode == "name_desc":
            return sorted(items, key=lambda x: (str(x.get("signal_name", "")).lower(), -int(x.get("id", 0))), reverse=True)
        if mode == "current_desc":
            return sorted(items, key=lambda x: (-float(x.get("typical_current_a", 0.0)), str(x.get("signal_name", "")).lower()))
        if mode == "current_asc":
            return sorted(items, key=lambda x: (float(x.get("typical_current_a", 0.0)), str(x.get("signal_name", "")).lower()))
        return sorted(items, key=lambda x: (int(x.get("sort_order", 0)), int(x.get("id", 0))))

    def _filter_assignment_signals(
        items: list[dict[str, Any]],
        grp_kind: str,
        query_text: str,
        role_filter: str,
        unassigned_only: bool,
    ) -> list[dict[str, Any]]:
        q = str(query_text or "").strip().lower()
        out: list[dict[str, Any]] = []
        for s_item in items:
            if grp_kind == "builder":
                if role_filter and role_filter != "__ALL__" and str(s_item.get("role_group_name", "")) != role_filter:
                    continue
                if unassigned_only and int(s_item.get("builder_group_id") or 0) != 0:
                    continue
            if q:
                hay = " ".join([
                    str(s_item.get("signal_name", "")),
                    str(s_item.get("role_group_name", "")),
                    str(s_item.get("builder_group_name", "")),
                    str(s_item.get("notes", "")),
                    f"{float(s_item.get('typical_current_a', 0.0)):g}a",
                ]).lower()
                if q not in hay:
                    continue
            out.append(s_item)
        return out

    _rendering_grp_lists = False

    def _current_active_group(preferred_name: str | None = None) -> dict[str, Any] | None:
        """Resolve the currently selected Signal Group strictly matching both kind and name."""
        selected_kind = str(sig_grp_kind_sel.value or "builder").strip().lower() or "builder"
        picked_name = str(
            preferred_name
            if preferred_name is not None
            else (sig_grp_existing_sel.value or sig_grp_name_inp.value or "")
        ).strip()
        if not picked_name:
            return None
        groups_for_kind = load_signal_groups(db_path, kind=selected_kind)
        return next((g for g in groups_for_kind if str(g["name"]) == picked_name), None)

    def _render_group_assignment_lists(active_grp: dict[str, Any] | None) -> None:
        nonlocal _rendering_grp_lists
        if _rendering_grp_lists:
            return
        _rendering_grp_lists = True
        try:
            _render_group_assignment_lists_inner(active_grp)
        finally:
            _rendering_grp_lists = False

    def _render_group_assignment_lists_inner(active_grp: dict[str, Any] | None) -> None:
        all_sigs = _all_ssot_signals(False)
        assign_opts = {
            int(s["id"]): f"{s['signal_name']} ({float(s.get('typical_current_a', 0.2)):g}A · {s.get('role_group_name', '')})"
            for s in all_sigs
        }
        cur_assign = grp_assign_ssot_sel.value if grp_assign_ssot_sel.value in assign_opts else None
        set_select_options(grp_assign_ssot_sel, assign_opts, value=cur_assign)

        grp_assigned_list_container.clear()
        grp_available_list_container.clear()

        if not active_grp:
            grp_assign_target_badge.text = "No Group Selected"
            grp_role_filter_sel.set_visibility(False)
            grp_unassigned_only_sw.set_visibility(False)
            grp_filter_status_lbl.text = ""
            with grp_assigned_list_container:
                ui.label("Select a group above to inspect assigned signals.").classes("text-xs text-slate-400 italic")
            with grp_available_list_container:
                ui.label("No active group.").classes("text-xs text-slate-400 italic")
            return

        grp_id = int(active_grp["id"])
        grp_kind = str(active_grp.get("kind", "role"))
        is_builder_mode = grp_kind == "builder"
        grp_assign_target_badge.text = (
            f"Target: {active_grp['name']} (Builder — Cross-Role Filterable)"
            if is_builder_mode
            else f"Target: {active_grp['name']} (SSOT Role — Scoped to Role)"
        )

        grp_role_filter_sel.set_visibility(is_builder_mode)
        grp_unassigned_only_sw.set_visibility(is_builder_mode)
        if not is_builder_mode:
            if grp_role_filter_sel.value != "__ALL__":
                grp_role_filter_sel.value = "__ALL__"
            if bool(grp_unassigned_only_sw.value):
                grp_unassigned_only_sw.value = False

        query_val = str(grp_sig_filter_inp.value or "")
        role_filt_val = str(grp_role_filter_sel.value or "__ALL__")
        unassigned_val = bool(grp_unassigned_only_sw.value) if is_builder_mode else False
        sort_val = str(grp_sig_sort_sel.value or "order")

        filtered_sigs = _filter_assignment_signals(
            all_sigs,
            grp_kind=grp_kind,
            query_text=query_val,
            role_filter=role_filt_val,
            unassigned_only=unassigned_val,
        )
        ordered_sigs = _sort_assignment_signals(filtered_sigs, sort_val)

        assigned_ids: set[int] = set()
        assigned_items: list[dict[str, Any]] = []
        for s_item in ordered_sigs:
            sid_v = int(s_item["id"])
            is_member = (
                (is_builder_mode and int(s_item.get("builder_group_id") or 0) == grp_id)
                or (not is_builder_mode and int(s_item.get("group_id") or 0) == grp_id)
            )
            if is_member:
                assigned_ids.add(sid_v)
                assigned_items.append(s_item)

        if is_builder_mode:
            available_items = [s for s in ordered_sigs if int(s["id"]) not in assigned_ids]
        else:
            role_scoped_pool = _filter_assignment_signals(
                all_sigs,
                grp_kind="builder",
                query_text=query_val,
                role_filter="__ALL__",
                unassigned_only=False,
            )
            role_scoped_pool = _sort_assignment_signals(role_scoped_pool, sort_val)
            available_items = [s for s in role_scoped_pool if int(s.get("group_id") or 0) != grp_id]

        grp_filter_status_lbl.text = (
            f"Assigned: {len(assigned_items)} · Available: {len(available_items)} · Sort: {sort_val}"
        )

        with grp_assigned_list_container:
            if not assigned_items:
                ui.label("No matching signals assigned to this group.").classes("text-xs text-slate-400 italic")
            else:
                for s_item in assigned_items:
                    sid_v = int(s_item["id"])
                    with ui.row().classes("w-full items-center justify-between px-2.5 py-1.5 rounded border bg-white border-slate-200 text-xs gap-2"):
                        with ui.row().classes("items-center gap-2 flex-wrap"):
                            ui.label(str(s_item["signal_name"])).classes("font-mono font-bold text-slate-800")
                            ui.badge(f"{float(s_item.get('typical_current_a', 0.2)):g} A", color="secondary").props("outline")
                            ui.label(str(s_item.get("role_group_name", ""))).classes("text-slate-500")
                        ui.button(
                            "Unassign",
                            icon="remove_circle_outline",
                            on_click=lambda _e=None, s_id=sid_v, g_obj=active_grp: _unassign_signal_from_active_group(s_id, g_obj),
                        ).props("flat dense size=sm color=negative")

        with grp_available_list_container:
            if not available_items:
                ui.label("No matching available signals.").classes("text-xs text-slate-400 italic")
            else:
                for s_item in available_items:
                    sid_v = int(s_item["id"])
                    with ui.row().classes("w-full items-center justify-between px-2.5 py-1.5 rounded border bg-white border-slate-200 text-xs gap-2"):
                        with ui.row().classes("items-center gap-2 flex-wrap"):
                            ui.label(str(s_item["signal_name"])).classes("font-mono font-bold text-slate-800")
                            ui.badge(f"{float(s_item.get('typical_current_a', 0.2)):g} A", color="secondary").props("outline")
                            cur_b = str(s_item.get("builder_group_name") or "").strip()
                            if cur_b and is_builder_mode:
                                ui.badge(f"In: {cur_b}", color="accent").props("outline")
                            elif not is_builder_mode and s_item.get("role_group_name"):
                                ui.badge(f"Role: {s_item['role_group_name']}", color="primary").props("outline")
                        ui.button(
                            "Assign",
                            icon="add_circle_outline",
                            on_click=lambda _e=None, s_id=sid_v, g_obj=active_grp: _assign_signal_to_active_group(s_id, g_obj),
                        ).props("flat dense size=sm color=primary")

    def _assign_picked_ssot_signal() -> None:
        raw_sid = grp_assign_ssot_sel.value
        if not raw_sid:
            ui.notify("Pick an SSOT signal first.", type="warning")
            return
        active_grp = _current_active_group()
        _assign_signal_to_active_group(int(raw_sid), active_grp)
        grp_assign_ssot_sel.value = None

    def _render_ssot_signals_list(builder_groups_list: list[dict[str, Any]]) -> None:
        b_choices: dict[int, str] = {0: "(Not in Harness Builder)"} | {
            int(g["id"]): str(g["name"]) for g in builder_groups_list
        }
        next_builder_val = sig_new_builder_sel.value if sig_new_builder_sel.value in b_choices else 0
        set_select_options(sig_new_builder_sel, b_choices, value=next_builder_val)

        ssot_sigs = _all_ssot_signals(True)
        pick_opts = {
            int(s["id"]): f"{s['signal_name']} [{s.get('role_group_name', '')}]"
            for s in ssot_sigs
        }
        next_pick_val = ssot_pick_sig_sel.value if ssot_pick_sig_sel.value in pick_opts else None
        set_select_options(ssot_pick_sig_sel, pick_opts, value=next_pick_val)

        sig_items_container.clear()
        with sig_items_container:
            if not ssot_sigs:
                ui.label("No SSOT signals match the selected filter.").classes("text-xs text-slate-400 italic")
                return
            for s_item in ssot_sigs:
                sid_val = int(s_item["id"])
                sname_val = str(s_item["signal_name"])
                scur_val = float(s_item.get("typical_current_a", 0.2))
                snotes_val = str(s_item.get("notes", ""))
                srole_name_val = str(s_item.get("role_group_name", ""))
                sb_id_val = int(s_item["builder_group_id"]) if s_item.get("builder_group_id") is not None else 0
                if sb_id_val not in b_choices:
                    sb_id_val = 0
                with ui.row().classes("w-full items-center justify-between px-2.5 py-1.5 rounded border bg-slate-50 border-slate-200 text-xs flex-wrap gap-2"):
                    with ui.row().classes("items-center gap-2 flex-wrap"):
                        ui.label(sname_val).classes("font-mono font-bold text-slate-800")
                        ui.badge(f"SSOT: {srole_name_val}", color="primary").props("outline")
                        ui.badge(f"{scur_val:g} A", color="secondary").props("outline")
                        if s_item.get("builder_group_name"):
                            ui.badge(f"Group: {s_item['builder_group_name']}", color="accent").props("outline")
                        if snotes_val:
                            ui.label(snotes_val).classes("text-slate-600")
                    with ui.row().classes("items-center gap-1"):
                        def _remove_sig(_e=None, s_id=sid_val) -> None:
                            delete_signal_definition(db_path, s_id)
                            if state.editing_signal_id == s_id:
                                _clear_signal_editor()
                            _sync_signal_group_form()
                            on_signal_groups_changed()
                            logger.info("catalog.signal.deleted id=%s", s_id)
                            set_status(f"Removed signal #{s_id}")

                        ui.button(
                            icon="edit",
                            on_click=lambda _e=None, item=s_item, bid=sb_id_val: _load_signal_into_editor(item, builder_group_id=bid, sync_picker=True),
                        ).props("flat dense round size=sm color=primary").tooltip("Edit SSOT signal")
                        ui.button(icon="delete", on_click=_remove_sig).props("flat dense round size=sm color=negative").tooltip("Delete SSOT signal")

    def _load_signal_into_editor(
        s_item: dict[str, Any],
        *,
        builder_group_id: int | None = None,
        sync_picker: bool = False,
    ) -> None:
        sid_target = int(s_item["id"])
        state.editing_signal_id = sid_target
        if sync_picker:
            ssot_pick_sig_sel.value = sid_target
        sig_edit_badge.text = f"Editing #{sid_target}"
        sig_edit_badge.props("color=secondary")
        rgid = int(s_item.get("group_id") or 0)
        if rgid > 0:
            ssot_role_grp_sel.value = rgid
        sig_new_name_inp.value = str(s_item["signal_name"])
        if builder_group_id is not None:
            sig_new_builder_sel.value = builder_group_id
        else:
            raw_bid = int(s_item["builder_group_id"]) if s_item.get("builder_group_id") is not None else 0
            sig_new_builder_sel.value = raw_bid
        sig_new_cur_a.value = float(s_item.get("typical_current_a", 0.2))
        sig_new_notes_inp.value = str(s_item.get("notes", ""))

    def _on_pick_existing_ssot_signal(e=None) -> None:
        raw_sid = e.value if e is not None else ssot_pick_sig_sel.value
        if not raw_sid:
            return
        sid_target = int(raw_sid)
        s_item = next((s for s in _all_ssot_signals(False) if int(s["id"]) == sid_target), None)
        if s_item is not None:
            _load_signal_into_editor(s_item, sync_picker=False)

    _syncing_sig_grp_form = False

    def _sync_signal_group_form(e=None, *, preferred_group_name: str | None = None) -> None:
        nonlocal _syncing_sig_grp_form
        if _syncing_sig_grp_form:
            return
        _syncing_sig_grp_form = True
        try:
            _sync_signal_group_form_inner(preferred_group_name=preferred_group_name)
        finally:
            _syncing_sig_grp_form = False

    def _sync_signal_group_form_inner(*, preferred_group_name: str | None = None) -> None:
        groups_now = load_signal_groups(db_path)
        role_groups_now = [g for g in groups_now if g.get("kind", "role") == "role"]
        builder_groups_now = [g for g in groups_now if g.get("kind") == "builder"]

        selected_kind = str(sig_grp_kind_sel.value or "builder")
        kind_filtered_groups = (
            builder_groups_now if selected_kind == "builder" else role_groups_now
        )
        active_grp_opts = {
            str(g["name"]): f"{g['name']} [{'Builder' if g.get('kind') == 'builder' else 'SSOT Role'}]"
            for g in kind_filtered_groups
        }
        cur_active_name = str(preferred_group_name if preferred_group_name is not None else (sig_grp_existing_sel.value or ""))
        next_active_name = cur_active_name if cur_active_name in active_grp_opts else next(iter(active_grp_opts.keys()), None)
        set_select_options(sig_grp_existing_sel, active_grp_opts, value=next_active_name)

        filt_opts = {"__ALL__": "All SSOT Groups"} | {str(g["name"]): str(g["name"]) for g in role_groups_now}
        next_filt = ssot_grp_filter_sel.value if ssot_grp_filter_sel.value in filt_opts else "__ALL__"
        set_select_options(ssot_grp_filter_sel, filt_opts, value=next_filt)

        grp_role_filt_opts = {"__ALL__": "All SSOT Roles"} | {str(g["name"]): str(g["name"]) for g in role_groups_now}
        next_grp_role_filt = grp_role_filter_sel.value if grp_role_filter_sel.value in grp_role_filt_opts else "__ALL__"
        set_select_options(grp_role_filter_sel, grp_role_filt_opts, value=next_grp_role_filt)

        role_opts = {int(g["id"]): str(g["name"]) for g in role_groups_now}
        next_role = ssot_role_grp_sel.value if ssot_role_grp_sel.value in role_opts else (next(iter(role_opts)) if role_opts else None)
        set_select_options(ssot_role_grp_sel, role_opts, value=next_role)

        kind_by_name = {str(g["name"]): g for g in kind_filtered_groups}
        picked_name = str(sig_grp_existing_sel.value or "")
        grp = kind_by_name.get(picked_name) or (kind_filtered_groups[0] if kind_filtered_groups else None)
        if grp:
            if str(sig_grp_existing_sel.value or "") != str(grp["name"]):
                set_select_options(sig_grp_existing_sel, active_grp_opts, value=str(grp["name"]))
            sig_grp_name_inp.value = str(grp["name"])
            sig_grp_max_a.value = float(grp["max_current_a"])
            sig_grp_desc_inp.value = str(grp.get("description", ""))
            if str(grp.get("kind", "role")) == "builder":
                assigned_names = [
                    f"{s['signal_name']} ({float(s.get('typical_current_a', 0.2)):g}A)"
                    for s in _all_ssot_signals(False)
                    if int(s.get("builder_group_id") or 0) == int(grp["id"])
                ]
            else:
                assigned_names = [f"{s['signal_name']} ({float(s.get('typical_current_a', 0.2)):g}A)" for s in grp.get("signals", [])]
            kind_tag = "Builder" if grp.get("kind") == "builder" else "SSOT Role"
            sig_grp_summary.text = (
                f"[{kind_tag}] {grp['name']} (max {float(grp['max_current_a']):g}A): "
                + (", ".join(assigned_names) if assigned_names else "(no signals assigned yet)")
            )
        else:
            sig_grp_summary.text = "No signal groups defined."

        _render_group_assignment_lists(grp)
        _render_ssot_signals_list(builder_groups_now)

    def _save_group_only() -> None:
        gname = (sig_grp_name_inp.value or "").strip()
        if not gname:
            ui.notify("Enter a Group Name first.", type="warning")
            return
        gkind_val = str(sig_grp_kind_sel.value or "builder").strip().lower() or "builder"
        max_v = max(0.0, float(sig_grp_max_a.value if sig_grp_max_a.value is not None else 5.0))
        upsert_signal_group(
            db_path,
            name=gname,
            max_current_a=max_v,
            description=(sig_grp_desc_inp.value or "").strip(),
            kind=gkind_val,
        )
        _sync_signal_group_form(preferred_group_name=gname)
        on_signal_groups_changed()
        logger.info("catalog.signal_group.saved name=%s", gname)
        set_status(f"Saved group '{gname}'")
        ui.notify(f"Saved group '{gname}'", type="positive")

    def _save_ssot_signal() -> None:
        sig_label = (sig_new_name_inp.value or "").strip()
        if not sig_label:
            ui.notify("Enter a Signal / Label name to save.", type="warning")
            return
        role_gid = int(ssot_role_grp_sel.value or 0)
        if role_gid <= 0:
            role_grps = load_signal_groups(db_path, kind="role")
            if not role_grps:
                ui.notify("Create an SSOT Role Group first.", type="warning")
                return
            role_gid = int(role_grps[0]["id"])
        cur_rating = max(0.0, float(sig_new_cur_a.value if sig_new_cur_a.value is not None else 0.2))
        notes_str = (sig_new_notes_inp.value or "").strip()
        raw_b_gid = int(sig_new_builder_sel.value or 0)
        b_gid_arg = raw_b_gid if raw_b_gid > 0 else None
        edit_sid = state.editing_signal_id
        try:
            if edit_sid is not None:
                update_signal_definition(
                    db_path,
                    signal_id=int(edit_sid),
                    signal_name=sig_label,
                    typical_current_a=cur_rating,
                    notes=notes_str,
                    builder_group_id=b_gid_arg,
                    update_builder_group=True,
                    group_id=role_gid,
                )
            else:
                add_signal_to_group(
                    db_path,
                    group_id=role_gid,
                    signal_name=sig_label,
                    typical_current_a=cur_rating,
                    notes=notes_str,
                    builder_group_id=b_gid_arg,
                )
        except ValueError as exc:
            ui.notify(str(exc), type="warning")
            return
        _clear_signal_editor()
        _sync_signal_group_form()
        on_signal_groups_changed()
        logger.info("catalog.signal.saved name=%s", sig_label)
        set_status(f"Saved signal '{sig_label}'")
        ui.notify(f"Saved signal '{sig_label}'", type="positive")

    def _delete_selected_group() -> None:
        picked_name = str(sig_grp_existing_sel.value or sig_grp_name_inp.value or "").strip()
        if not picked_name:
            ui.notify("Select a group to delete.", type="warning")
            return
        target = _current_active_group(preferred_name=picked_name)
        if not target:
            ui.notify(f"Group '{picked_name}' not found.", type="warning")
            return
        delete_signal_group(db_path, int(target["id"]))
        _sync_signal_group_form(preferred_group_name="")
        on_signal_groups_changed()
        logger.info("catalog.signal_group.deleted name=%s", picked_name)
        set_status(f"Deleted group '{picked_name}'")
        ui.notify(f"Deleted group '{picked_name}'", type="positive")

    def _refresh_active_group_lists(_e=None) -> None:
        if _rendering_grp_lists or _syncing_sig_grp_form:
            return
        _render_group_assignment_lists(_current_active_group())

    ssot_grp_filter_sel.on_value_change(lambda _e=None: _sync_signal_group_form())
    ssot_pick_sig_sel.on_value_change(_on_pick_existing_ssot_signal)
    sig_grp_kind_sel.on_value_change(_sync_signal_group_form)
    sig_grp_existing_sel.on_value_change(_sync_signal_group_form)
    grp_sig_filter_inp.on_value_change(_refresh_active_group_lists)
    grp_role_filter_sel.on_value_change(_refresh_active_group_lists)
    grp_unassigned_only_sw.on_value_change(_refresh_active_group_lists)
    grp_sig_sort_sel.on_value_change(_refresh_active_group_lists)
    _sync_signal_group_form()


    def _clear_signal_filters() -> None:
        grp_sig_filter_inp.value = ""

    return AdminSignalTabsController(
        clear_signal_editor=_clear_signal_editor,
        sync_signal_group_form=_sync_signal_group_form,
        clear_filters=_clear_signal_filters,
    )
