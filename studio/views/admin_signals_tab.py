"""Tab 5 (Editor add-only / Admin full): Unified Signal Groups and Multi-Group Signals catalog."""

from __future__ import annotations

from dataclasses import dataclass
import logging
from typing import Any, Callable

from nicegui import ui

from studio.catalog import (
    add_signal_to_group,
    delete_signal_definition,
    delete_signal_group,
    load_signal_definitions,
    load_signal_groups,
    update_signal_definition,
    upsert_signal_group,
)
from studio.harness import normalize_int_ids
from studio.state import SessionState, extract_selected_id, safe_float, set_select_options


logger = logging.getLogger("harness_studio")


@dataclass
class AdminSignalsTabController:
    """Public hooks exposed by Tab 5 (Signals)."""

    refresh_signals_ui: Callable[..., None]
    clear_filters: Callable[[], None]
    view: AdminSignalsTab | None = None


class AdminSignalsTab:
    """Controller class for Tab 5 (Signal Groups and Multi-Group Signals)."""

    def __init__(
        self,
        *,
        state: SessionState,
        tab_signals: Any,
        set_status: Callable[[str], None],
        on_signal_groups_changed: Callable[[], None],
    ) -> None:
        if not state.caps.can_add_catalog:
            raise PermissionError("Signals tab requires editor or admin role.")
        self.state = state
        self.db_path = state.db_path
        self.tab_signals = tab_signals
        self.set_status = set_status
        self.on_signal_groups_changed = on_signal_groups_changed
        self.can_update = bool(state.caps.can_update_catalog)
        self.can_delete = bool(state.caps.can_delete_catalog)
        self._syncing = False
        self._loaded_grp_id: int | None = None
        self._loaded_sig_id: int | None = None
        self.del_grp_btn: Any = None
        self.del_sig_btn: Any = None

        groups_init = load_signal_groups(self.db_path)
        self._build_panel(groups_init)
        self._bind_events()
        self.refresh_signals_ui()

    def _build_panel(self, groups_init: list[dict[str, Any]]) -> None:
        with ui.tab_panel(self.tab_signals).classes("p-0 gap-3"):
            self._build_groups_card()
            self._build_signals_card(groups_init)

    def _build_groups_card(self) -> None:
        with ui.card().classes("w-full p-4 gap-3"):
            with ui.row().classes("w-full items-center justify-between flex-wrap gap-2"):
                with ui.row().classes("items-center gap-2"):
                    ui.label("Signal Groups").classes("font-bold text-xs uppercase tracking-wider text-slate-600")
                    self.grp_count_badge = ui.badge("0 groups", color="secondary").props("outline")
                    self.grp_edit_badge = ui.badge("New Group", color="primary").props("outline")
                with ui.row().classes("items-center gap-2"):
                    ui.button("Clear / New", icon="create_new_folder", on_click=self._clear_group_editor).props("dense outline size=sm color=secondary")
                    self.save_grp_btn = ui.button("Create Group", icon="save", on_click=lambda: self._save_group(as_new=False)).props("dense size=sm color=primary")
                    self.save_grp_copy_btn = ui.button("Save as New", icon="content_copy", on_click=lambda: self._save_group(as_new=True)).props("dense outline size=sm color=primary")
                    self.save_grp_copy_btn.visible = False
                    if self.can_delete:
                        self.del_grp_btn = ui.button("Delete Group", icon="delete", on_click=self._delete_editing_group).props("dense flat size=sm color=negative")
                        self.del_grp_btn.visible = False

            with ui.row().classes("w-full items-center gap-2 flex-wrap"):
                self.grp_name_inp = ui.input("Group Name", placeholder="e.g. Power Rails, CAN Bus").classes("w-52").props("dense outlined")
                self.grp_max_a_inp = ui.number("Max Current (A)", value=5.0, min=0.0, max=200.0, step=0.5, format="%.2f").classes("w-36").props("dense outlined")
                self.grp_desc_inp = ui.input("Description", placeholder="Optional group description or electrical notes").classes("flex-1 min-w-52").props("dense outlined")

            grp_columns: list[dict[str, Any]] = [
                {"name": "name", "label": "Group Name", "field": "name", "sortable": True, "align": "left"},
                {"name": "max_current_a", "label": "Max Current (A)", "field": "max_current_a", "sortable": True, "align": "right"},
                {"name": "signal_count", "label": "Signals", "field": "signal_count", "sortable": True, "align": "right"},
                {"name": "description", "label": "Description", "field": "description", "sortable": False, "align": "left"},
            ]
            if self.can_delete:
                grp_columns.append({"name": "actions", "label": "", "field": "id", "sortable": False, "align": "center"})
            self.grp_table = ui.table(
                columns=grp_columns,
                rows=[],
                row_key="id",
                selection="single",
            ).classes("w-full text-xs").props("dense flat bordered separator=cell")
            if self.can_delete:
                self.grp_table.add_slot(
                    "body-cell-actions",
                    r"""
                    <q-td :props="props">
                        <q-btn
                            flat dense round size="xs" color="negative" icon="delete"
                            @click.stop="$parent.$emit('delete_group', props.row)"
                        />
                    </q-td>
                    """,
                )

    def _build_signals_card(self, groups_init: list[dict[str, Any]]) -> None:
        with ui.card().classes("w-full p-4 gap-3"):
            with ui.row().classes("w-full items-center justify-between flex-wrap gap-2"):
                with ui.row().classes("items-center gap-2"):
                    ui.label("Signals").classes("font-bold text-xs uppercase tracking-wider text-slate-600")
                    self.sig_count_badge = ui.badge("0 signals", color="primary").props("outline")
                    self.sig_edit_badge = ui.badge("New Signal", color="primary").props("outline")
                with ui.row().classes("items-center gap-2"):
                    ui.button("Clear / New", icon="add", on_click=self._clear_signal_editor).props("dense outline size=sm color=secondary")
                    self.save_sig_btn = ui.button("Create Signal", icon="save", on_click=lambda: self._save_signal(as_new=False)).props("dense size=sm color=primary")
                    self.save_sig_copy_btn = ui.button("Save as New", icon="content_copy", on_click=lambda: self._save_signal(as_new=True)).props("dense outline size=sm color=primary")
                    self.save_sig_copy_btn.visible = False
                    if self.can_delete:
                        self.del_sig_btn = ui.button("Delete Signal", icon="delete", on_click=self._delete_editing_signal).props("dense flat size=sm color=negative")
                        self.del_sig_btn.visible = False

            with ui.row().classes("w-full items-center gap-2 flex-wrap"):
                self.sig_name_inp = ui.input("Signal Name", placeholder="e.g. CAN_H, +24V").classes("w-48").props("dense outlined")
                self.sig_grps_sel = (
                    ui.select(
                        {int(g["id"]): str(g["name"]) for g in groups_init},
                        label="Groups",
                        value=([int(groups_init[0]["id"])] if groups_init else []),
                        multiple=True,
                        with_input=True,
                    )
                    .classes("w-72")
                    .props("dense outlined use-chips input-debounce=0")
                    .tooltip("Assign this signal to one or more Signal Groups")
                )
                self.sig_cur_a_inp = ui.number("Rated Current (A)", value=0.25, min=0.0, max=200.0, step=0.1, format="%.2f").classes("w-36").props("dense outlined")
                self.sig_notes_inp = ui.input("Notes", placeholder="Optional signal notes").classes("flex-1 min-w-52").props("dense outlined")

            ui.separator()

            with ui.row().classes("w-full items-center gap-2 flex-wrap"):
                self.sig_search_inp = ui.input(
                    "Search Signals",
                    placeholder="Filter by signal name, group, current, or notes...",
                ).classes("flex-1 min-w-56").props("dense outlined clearable")
                self.sig_grp_filter_sel = ui.select(
                    {"__ALL__": "All Groups"} | {str(g["name"]): str(g["name"]) for g in groups_init},
                    label="Filter Group",
                    value="__ALL__",
                ).classes("w-52").props("dense outlined")
                ui.button("Clear Filters", icon="filter_alt_off", on_click=self.clear_filters).props("flat dense size=sm color=slate")

            sig_columns: list[dict[str, Any]] = [
                {"name": "signal_name", "label": "Signal", "field": "signal_name", "sortable": True, "align": "left"},
                {"name": "groups_disp", "label": "Groups", "field": "groups_disp", "sortable": True, "align": "left"},
                {"name": "typical_current_a", "label": "Rated (A)", "field": "typical_current_a", "sortable": True, "align": "right"},
                {"name": "notes", "label": "Notes", "field": "notes", "sortable": False, "align": "left"},
            ]
            if self.can_delete:
                sig_columns.append({"name": "actions", "label": "", "field": "id", "sortable": False, "align": "center"})
            self.sig_table = ui.table(
                columns=sig_columns,
                rows=[],
                row_key="id",
                selection="single",
            ).classes("w-full text-xs").props("dense flat bordered separator=cell")
            self.sig_table.add_slot(
                "body-cell-signal_name",
                r"""
                <q-td :props="props">
                    <span class="font-mono font-bold text-slate-800">{{ props.row.signal_name }}</span>
                </q-td>
                """,
            )
            if self.can_delete:
                self.sig_table.add_slot(
                    "body-cell-actions",
                    r"""
                    <q-td :props="props">
                        <q-btn
                            flat dense round size="xs" color="negative" icon="delete"
                            @click.stop="$parent.$emit('delete_signal', props.row)"
                        />
                    </q-td>
                    """,
                )

    def _bind_events(self) -> None:
        self.grp_table.on("selection", self._on_grp_select)
        self.grp_table.on("row-click", self._on_grp_select)
        if self.can_delete:
            self.grp_table.on(
                "delete_group",
                lambda e: self._delete_group_by_id(int(e.args["id"])) if isinstance(e.args, dict) and "id" in e.args else None,
            )
        self.sig_table.on("selection", self._on_sig_select)
        self.sig_table.on("row-click", self._on_sig_select)
        if self.can_delete:
            self.sig_table.on(
                "delete_signal",
                lambda e: self._delete_signal_by_id(int(e.args["id"])) if isinstance(e.args, dict) and "id" in e.args else None,
            )
        self.sig_search_inp.on_value_change(self._on_filter_change)
        self.sig_grp_filter_sel.on_value_change(self._on_filter_change)

    def _selected_group_ids(self) -> list[int]:
        return normalize_int_ids(self.sig_grps_sel.value, positive_only=True)

    def _reset_group_editor_chrome(self) -> None:
        self.state.editing_group_id = None
        self._loaded_grp_id = None
        self.grp_edit_badge.text = "New Group"
        self.grp_edit_badge.props("color=primary")
        self.save_grp_btn.text = "Create Group"
        self.save_grp_copy_btn.visible = False
        if self.del_grp_btn is not None:
            self.del_grp_btn.visible = False

    def _clear_group_editor(self) -> None:
        self._reset_group_editor_chrome()
        self.grp_name_inp.value = ""
        self.grp_max_a_inp.value = 5.0
        self.grp_desc_inp.value = ""
        self.grp_table.selected = []
        self.grp_table.update()

    def _clear_signal_editor(self) -> None:
        self.state.editing_signal_id = None
        self._loaded_sig_id = None
        self.sig_edit_badge.text = "New Signal"
        self.sig_edit_badge.props("color=primary")
        self.save_sig_btn.text = "Create Signal"
        self.save_sig_copy_btn.visible = False
        if self.del_sig_btn is not None:
            self.del_sig_btn.visible = False
        self.sig_name_inp.value = ""
        self.sig_cur_a_inp.value = 0.25
        self.sig_notes_inp.value = ""
        self.sig_table.selected = []
        self.sig_table.update()

    def _load_group_into_editor(self, g_item: dict[str, Any]) -> None:
        gid = int(g_item["id"])
        self._loaded_grp_id = gid
        if self.can_update:
            self.state.editing_group_id = gid
            self.grp_edit_badge.text = f"Editing #{gid}"
            self.grp_edit_badge.props("color=secondary")
            self.save_grp_btn.text = "Update Group"
            self.save_grp_copy_btn.visible = True
            if self.del_grp_btn is not None:
                self.del_grp_btn.visible = True
        else:
            self.state.editing_group_id = None
            self.grp_edit_badge.text = f"Copied from #{gid} (Add New)"
            self.grp_edit_badge.props("color=primary")
            self.save_grp_btn.text = "Create Group"
            self.save_grp_copy_btn.visible = False
        self.grp_name_inp.value = str(g_item["name"])
        self.grp_max_a_inp.value = float(g_item.get("max_current_a", 5.0))
        self.grp_desc_inp.value = str(g_item.get("description", ""))

    def _load_signal_into_editor(self, s_item: dict[str, Any]) -> None:
        sid = int(s_item["id"])
        self._loaded_sig_id = sid
        if self.can_update:
            self.state.editing_signal_id = sid
            self.sig_edit_badge.text = f"Editing #{sid}"
            self.sig_edit_badge.props("color=secondary")
            self.save_sig_btn.text = "Update Signal"
            self.save_sig_copy_btn.visible = True
            if self.del_sig_btn is not None:
                self.del_sig_btn.visible = True
        else:
            self.state.editing_signal_id = None
            self.sig_edit_badge.text = f"Copied from #{sid} (Add New)"
            self.sig_edit_badge.props("color=primary")
            self.save_sig_btn.text = "Create Signal"
            self.save_sig_copy_btn.visible = False
        self.sig_name_inp.value = str(s_item["signal_name"])
        valid_opts = self.sig_grps_sel.options or {}
        gids = [int(g) for g in (s_item.get("group_ids") or []) if int(g) in valid_opts]
        self.sig_grps_sel.value = gids
        self.sig_cur_a_inp.value = float(s_item.get("typical_current_a", 0.25))
        self.sig_notes_inp.value = str(s_item.get("notes", ""))

    def _refresh_signals_table(self) -> None:
        all_sigs = load_signal_definitions(self.db_path)
        q = str(self.sig_search_inp.value or "").strip().lower()
        grp_f = str(self.sig_grp_filter_sel.value or "__ALL__")

        rows: list[dict[str, Any]] = []
        for s_item in all_sigs:
            g_names = [str(n) for n in (s_item.get("group_names") or []) if str(n)]
            if grp_f != "__ALL__" and grp_f not in g_names:
                continue
            groups_disp = ", ".join(g_names) if g_names else "—"
            cur_a = round(float(s_item.get("typical_current_a", 0.2)), 2)
            notes_s = str(s_item.get("notes", ""))
            sname = str(s_item["signal_name"])
            if q and q not in f"{sname} {groups_disp} {cur_a:g}a {notes_s}".lower():
                continue
            rows.append(
                {
                    "id": int(s_item["id"]),
                    "signal_name": sname,
                    "groups_disp": groups_disp,
                    "group_names": g_names,
                    "typical_current_a": cur_a,
                    "notes": notes_s,
                }
            )
        self.sig_count_badge.text = f"{len(rows)} / {len(all_sigs)} signals"
        self.sig_table.rows = rows
        sel_s = next((r for r in rows if r["id"] == self.state.editing_signal_id), None)
        self.sig_table.selected = [sel_s] if sel_s else []
        self.sig_table.update()

    def refresh_signals_ui(self, _e: Any = None) -> None:
        if self._syncing:
            return
        self._syncing = True
        try:
            groups_now = load_signal_groups(self.db_path)

            grp_opts = {int(g["id"]): str(g["name"]) for g in groups_now}
            kept_gids = [gi for gi in self._selected_group_ids() if gi in grp_opts]
            if not kept_gids and grp_opts:
                kept_gids = [next(iter(grp_opts))]
            set_select_options(self.sig_grps_sel, grp_opts, value=kept_gids)

            filt_opts = {"__ALL__": "All Groups"} | {str(g["name"]): str(g["name"]) for g in groups_now}
            next_filt = self.sig_grp_filter_sel.value if self.sig_grp_filter_sel.value in filt_opts else "__ALL__"
            set_select_options(self.sig_grp_filter_sel, filt_opts, value=next_filt)

            grp_rows = [
                {
                    "id": int(g["id"]),
                    "name": str(g["name"]),
                    "max_current_a": round(float(g.get("max_current_a", 50.0)), 2),
                    "signal_count": len(g.get("signals", [])),
                    "description": str(g.get("description", "")),
                }
                for g in groups_now
            ]
            self.grp_count_badge.text = f"{len(grp_rows)} groups"
            self.grp_table.rows = grp_rows
            if self.state.editing_group_id is not None and not any(r["id"] == self.state.editing_group_id for r in grp_rows):
                self._reset_group_editor_chrome()
            sel_g = next((r for r in grp_rows if r["id"] == self.state.editing_group_id), None)
            self.grp_table.selected = [sel_g] if sel_g else []
            self.grp_table.update()

            self._refresh_signals_table()
        finally:
            self._syncing = False

    def _on_grp_select(self, e: Any) -> None:
        gid = extract_selected_id(e, self.grp_table)
        if gid is None or gid == self._loaded_grp_id:
            return
        picked = next((g for g in load_signal_groups(self.db_path) if int(g["id"]) == int(gid)), None)
        if picked is not None:
            self._load_group_into_editor(picked)
            if self.can_update:
                sel_g = next((r for r in self.grp_table.rows if r["id"] == int(gid)), None)
                if sel_g is not None:
                    self.grp_table.selected = [sel_g]
                    self.grp_table.update()

    def _on_sig_select(self, e: Any) -> None:
        sid = extract_selected_id(e, self.sig_table)
        if sid is None or sid == self._loaded_sig_id:
            return
        picked = next((s for s in load_signal_definitions(self.db_path) if int(s["id"]) == int(sid)), None)
        if picked is not None:
            self._load_signal_into_editor(picked)
            if self.can_update:
                sel_s = next((r for r in self.sig_table.rows if r["id"] == int(sid)), None)
                if sel_s is not None:
                    self.sig_table.selected = [sel_s]
                    self.sig_table.update()

    def _save_group(self, as_new: bool = False) -> None:
        if not self.state.caps.can_add_catalog:
            ui.notify("Editor or Admin role required.", type="negative")
            return
        gname = (self.grp_name_inp.value or "").strip()
        if not gname:
            ui.notify("Enter a Group Name first.", type="warning")
            return
        target_gid = None if (as_new or not self.can_update) else self.state.editing_group_id
        if target_gid is not None and not self.state.caps.can_update_catalog:
            ui.notify("Only admins can update existing signal groups.", type="negative")
            return
        max_v = max(0.0, safe_float(self.grp_max_a_inp.value, 5.0))
        try:
            saved_gid = upsert_signal_group(
                self.db_path,
                name=gname,
                max_current_a=max_v,
                description=(self.grp_desc_inp.value or "").strip(),
                group_id=target_gid,
                allow_update=(not as_new) and self.state.caps.can_update_catalog,
            )
        except ValueError as exc:
            ui.notify(str(exc), type="warning")
            return
        if self.can_update:
            self.state.editing_group_id = saved_gid
            self.refresh_signals_ui()
            picked = next((g for g in load_signal_groups(self.db_path) if int(g["id"]) == saved_gid), None)
            if picked is not None:
                self._load_group_into_editor(picked)
        else:
            self._clear_group_editor()
            self.refresh_signals_ui()
        self.on_signal_groups_changed()
        action_word = "Created" if target_gid is None else "Updated"
        logger.info("catalog.signal_group.%s id=%s name=%s", action_word.lower(), saved_gid, gname)
        self.set_status(f"{action_word} group '{gname}'")
        ui.notify(f"{action_word} group '{gname}'", type="positive")

    def _delete_group_by_id(self, gid: int) -> None:
        if not self.state.caps.can_delete_catalog:
            ui.notify("Only admins can delete signal groups.", type="negative")
            return
        picked = next((g for g in load_signal_groups(self.db_path) if int(g["id"]) == int(gid)), None)
        gname = str(picked["name"]) if picked else f"#{gid}"
        delete_signal_group(self.db_path, int(gid))
        if self.state.editing_group_id == int(gid):
            self._clear_group_editor()
        self.refresh_signals_ui()
        self.on_signal_groups_changed()
        logger.info("catalog.signal_group.deleted id=%s name=%s", gid, gname)
        self.set_status(f"Deleted group '{gname}'")
        ui.notify(f"Deleted group '{gname}'", type="info")

    def _delete_editing_group(self) -> None:
        if self.state.editing_group_id is None:
            ui.notify("Select a group row to delete.", type="warning")
            return
        self._delete_group_by_id(int(self.state.editing_group_id))

    def _save_signal(self, as_new: bool = False) -> None:
        if not self.state.caps.can_add_catalog:
            ui.notify("Editor or Admin role required.", type="negative")
            return
        sname = (self.sig_name_inp.value or "").strip()
        if not sname:
            ui.notify("Enter a Signal Name to save.", type="warning")
            return
        chosen_gids = self._selected_group_ids()
        if not chosen_gids:
            existing_grps = load_signal_groups(self.db_path)
            if not existing_grps:
                ui.notify("Create a Signal Group first.", type="warning")
                return
            chosen_gids = [int(existing_grps[0]["id"])]
        target_sid = None if (as_new or not self.can_update) else self.state.editing_signal_id
        if target_sid is not None and not self.state.caps.can_update_catalog:
            ui.notify("Only admins can update existing signals.", type="negative")
            return
        cur_a = max(0.0, safe_float(self.sig_cur_a_inp.value, 0.25))
        notes_s = (self.sig_notes_inp.value or "").strip()
        try:
            if target_sid is not None:
                update_signal_definition(
                    self.db_path,
                    signal_id=int(target_sid),
                    signal_name=sname,
                    typical_current_a=cur_a,
                    notes=notes_s,
                    group_ids=chosen_gids,
                )
            else:
                add_signal_to_group(
                    self.db_path,
                    group_id=None,
                    group_ids=chosen_gids,
                    signal_name=sname,
                    typical_current_a=cur_a,
                    notes=notes_s,
                    allow_update=(not as_new) and self.state.caps.can_update_catalog,
                )
        except ValueError as exc:
            ui.notify(str(exc), type="warning")
            return
        self._clear_signal_editor()
        self.refresh_signals_ui()
        self.on_signal_groups_changed()
        action_word = "Created" if target_sid is None else "Updated"
        logger.info("catalog.signal.%s name=%s groups=%s", action_word.lower(), sname, chosen_gids)
        self.set_status(f"{action_word} signal '{sname}'")
        ui.notify(f"{action_word} signal '{sname}'", type="positive")

    def _delete_signal_by_id(self, sid: int) -> None:
        if not self.state.caps.can_delete_catalog:
            ui.notify("Only admins can delete signals.", type="negative")
            return
        delete_signal_definition(self.db_path, int(sid))
        if self.state.editing_signal_id == int(sid):
            self._clear_signal_editor()
        self.refresh_signals_ui()
        self.on_signal_groups_changed()
        logger.info("catalog.signal.deleted id=%s", sid)
        self.set_status(f"Removed signal #{sid}")
        ui.notify(f"Removed signal #{sid}", type="info")

    def _delete_editing_signal(self) -> None:
        if self.state.editing_signal_id is None:
            ui.notify("Select a signal row to delete.", type="warning")
            return
        self._delete_signal_by_id(int(self.state.editing_signal_id))

    def _on_filter_change(self, _e: Any = None) -> None:
        if self._syncing:
            return
        self._refresh_signals_table()

    def clear_filters(self) -> None:
        self._syncing = True
        try:
            self.sig_search_inp.value = ""
            self.sig_grp_filter_sel.value = "__ALL__"
        finally:
            self._syncing = False
        self._refresh_signals_table()

    def to_controller(self) -> AdminSignalsTabController:
        return AdminSignalsTabController(
            refresh_signals_ui=self.refresh_signals_ui,
            clear_filters=self.clear_filters,
            view=self,
        )


def build_admin_signals_tab(
    *,
    state: SessionState,
    tab_signals: Any,
    set_status: Callable[[str], None],
    on_signal_groups_changed: Callable[[], None],
) -> AdminSignalsTabController:
    """Instantiate Tab 5 (Signals & Groups) for editor (add-only) and admin (full CRUD)."""
    return AdminSignalsTab(
        state=state,
        tab_signals=tab_signals,
        set_status=set_status,
        on_signal_groups_changed=on_signal_groups_changed,
    ).to_controller()
