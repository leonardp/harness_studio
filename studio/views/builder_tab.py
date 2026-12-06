"""Tab 2 (Harness Builder): 100% draft-staged editing, validation, preview, and revision commits."""

from __future__ import annotations

from dataclasses import dataclass
import logging
import re
from typing import Any, Callable

from nicegui import ui

from studio.catalog import load_catalog_maps
from studio.harness import (
    DEFAULT_EXTERNAL_LINK_BASE_URL,
    DraftHarness,
    EndpointRole,
    Harness,
    HarnessBundle,
    HarnessCable,
    HarnessConnection,
    HarnessEndpoint,
    HarnessRepository,
    HarnessStage,
    HarnessType,
    ValidationSeverity,
    default_length_tolerance_m,
    extract_drawing_seq,
    format_drawing_rev_label,
    is_template_cat_or_dwg,
    normalize_alpha_revision,
    strip_revision_suffix,
    validate_harness_bundle,
)
from studio.report_service import build_harness_artifact_zip_bytes, store_draft_preview
from studio.state import (
    CAT_L1_OPTIONS,
    CAT_L2_OPTIONS,
    SessionState,
    normalize_cat_l1,
    normalize_cat_l2,
)
from studio.views.builder_draft import (
    DEFAULT_REV,
    bundle_to_draft,
    infer_title_and_rev,
    make_empty_draft,
    next_dwg_for_type,
    rebuild_dwg_with_type_stage,
    reindex_draft_connections,
    template_bundle_to_draft,
)
from studio.views.builder_pin_table import build_pin_table_section


logger = logging.getLogger("harness_studio")


@dataclass
class BuilderTabController:
    """Public hooks exposed by Tab 2 (Harness Builder)."""

    refresh_all: Callable[..., None]
    refresh_signal_group_options: Callable[..., None]
    load_harness_as_draft: Callable[[int], bool]
    create_new_harness: Callable[..., bool]
    open_new_harness_dialog: Callable[..., None]
    open_new_from_template_dialog: Callable[..., None]
    open_active_in_builder: Callable[[], None]
    prompt_new_revision_modal: Callable[[], None]
    prompt_save_new_drawing_modal: Callable[[], None]
    save_builder_as_new_drawing: Callable[[], int | None]
    commit_new_revision: Callable[[], int | None]
    discard_draft_changes: Callable[[], bool]
    download_draft_artifacts_zip: Callable[[], tuple[str, bytes] | None]
    add_extra_endpoint: Callable[[], None]
    add_loop_row: Callable[..., bool]
    set_row_resistor: Callable[..., bool]
    add_cable: Callable[[], None]
    auto_map_1to1: Callable[[], None]


def build_builder_tab(
    *,
    state: SessionState,
    repo: HarnessRepository,
    top_tabs: Any,
    tab_builder: Any,
    set_status: Callable[[str], None],
    set_validation_pill: Callable[[str, str], None],
    on_harnesses_changed: Callable[[], None],
    on_attach_image: Callable[[], None],
    on_change_status: Callable[[], None],
    get_selected_harness_id: Callable[[], int | None],
) -> BuilderTabController:
    """Instantiate Tab 2 (Harness Builder) for editor and admin sessions.

    All interactive edits stay strictly in `state.draft_harness`; existing drawings in SQLite
    are never overwritten in place and are only persisted via Save as New Drawing or Save as New Revision.
    """
    if not state.caps.can_edit_harnesses:
        raise PermissionError("Harness Builder tab requires editor or admin role.")

    db_path = state.db_path
    _loading_form = False

    def _ensure_draft_loaded() -> DraftHarness | None:
        """Ensure an existing state.harness_id is snapshotted into state.draft_harness before any read/edit."""
        if state.draft_harness is not None:
            return state.draft_harness
        if state.harness_id is not None:
            loaded = repo.load_bundle(int(state.harness_id))
            if loaded is not None:
                state.draft_harness = bundle_to_draft(loaded)
                return state.draft_harness
        return None

    def _get_draft() -> DraftHarness:
        draft = _ensure_draft_loaded()
        if draft is None:
            cat1_now = normalize_cat_l1(str(cat1_sel.value or HarnessType.STANDARD.value))
            cat2_now = normalize_cat_l2(str(cat2_sel.value or HarnessStage.PRODUCTION.value))
            init_len = float(len_inp.value if len_inp.value is not None else 0.50)
            draft = make_empty_draft(
                dwg_no=str(state.dwg_no or next_dwg_for_type(repo, cat1_now, cat2_now)),
                rev=str(state.rev or DEFAULT_REV),
                cat_l1=cat1_now,
                cat_l2=cat2_now,
                length_m=init_len,
                tol_m=float(tol_inp.value) if tol_inp.value is not None else None,
                title=str(title_inp.value or "").strip(),
                legacy_pn=str(legacy_pn_inp.value or "").strip(),
                external_link=str(external_link_inp.value or "").strip(),
                notes=str(notes_editor.value or "").strip(),
                hide_unconnected_pins=bool(hide_nc_pins_sw.value),
            )
            state.draft_harness = draft
        return draft

    def _notes_text() -> str:
        return str(notes_editor.value or "").strip()

    def _sync_draft_meta_from_inputs() -> None:
        if state.draft_harness is None:
            return
        h = state.draft_harness.bundle.harness
        h.dwg_no = str(state.dwg_no or h.dwg_no or "").strip()
        h.title = str(title_inp.value or "").strip()
        h.rev = str(state.rev or h.rev or DEFAULT_REV).strip()
        h.legacy_pn = str(legacy_pn_inp.value or "").strip()
        h.external_link = str(external_link_inp.value or "").strip()
        h.cat_l1 = normalize_cat_l1(str(cat1_sel.value or h.cat_l1 or HarnessType.STANDARD.value))
        h.cat_l2 = normalize_cat_l2(str(cat2_sel.value or h.cat_l2 or HarnessStage.PRODUCTION.value))
        try:
            parsed_len = round(float(len_inp.value), 4) if len_inp.value is not None and str(len_inp.value).strip() != "" else None
        except (TypeError, ValueError):
            parsed_len = None
        eff_len = parsed_len if (parsed_len is not None and parsed_len > 0) else float(h.length_m or 0.50)
        h.length_m = eff_len
        try:
            parsed_tol = float(tol_inp.value) if tol_inp.value is not None and str(tol_inp.value).strip() != "" else None
        except (TypeError, ValueError):
            parsed_tol = None
        h.tol_m = parsed_tol if (parsed_tol is not None and parsed_tol >= 0) else default_length_tolerance_m(eff_len)
        h.notes = _notes_text()
        h.hide_unconnected_pins = bool(hide_nc_pins_sw.value)

    def _update_stage_badge(draft: DraftHarness | None) -> None:
        if draft is None:
            stage_status_badge.text = "No Drawing Loaded"
            stage_status_badge.props("color=slate")
            return
        src_id = draft.source_harness_id
        h = draft.bundle.harness
        dwg_lbl = format_drawing_rev_label(h.dwg_no, h.rev)
        if draft.dirty:
            stage_status_badge.text = (
                "Modified Draft (Unsaved — Original Preserved)"
                if src_id is not None
                else "New Draft (Unsaved)"
            )
            stage_status_badge.props("color=warning")
        elif src_id is not None:
            stage_status_badge.text = f"Draft Copy of {dwg_lbl}"
            stage_status_badge.props("color=slate")
        else:
            stage_status_badge.text = "New Empty Draft (Unsaved)"
            stage_status_badge.props("color=accent")

    def _mark_draft_dirty() -> None:
        if state.draft_harness is not None:
            state.draft_harness.dirty = True
            _update_stage_badge(state.draft_harness)

    def _current_bundle() -> HarnessBundle | None:
        draft = _ensure_draft_loaded()
        return draft.bundle if draft is not None else None

    def _set_builder_dwg_rev(dwg_val: str, rev_val: str) -> None:
        clean_d = str(dwg_val or "").strip()
        clean_r = str(rev_val or "").strip()
        state.dwg_no = clean_d
        state.rev = clean_r
        dwg_rev_inp.value = format_drawing_rev_label(clean_d, clean_r)

    def _refresh_validation_banner(
        bundle: HarnessBundle,
        conns_by_id: dict[int, Any],
        wires_by_id: dict[int, Any],
    ) -> set[int]:
        issues = validate_harness_bundle(bundle, conns_by_id, wires_by_id)
        errors = [i for i in issues if i.severity == ValidationSeverity.ERROR]
        error_seqs = {i.seq for i in issues if i.severity == ValidationSeverity.ERROR and i.seq is not None}
        if not issues:
            set_validation_pill("0 issues", "positive")
        else:
            set_validation_pill(
                f"{len(errors)} err / {len(issues) - len(errors)} warn",
                "negative" if errors else "warning",
            )
        with validation_box:
            validation_box.clear()
            for iss in issues:
                icon_name = "error" if iss.severity == ValidationSeverity.ERROR else "warning"
                col_cls = (
                    "text-red-700 bg-red-50 border-red-200"
                    if iss.severity == ValidationSeverity.ERROR
                    else "text-amber-800 bg-amber-50 border-amber-200"
                )
                with ui.row().classes(f"w-full items-center gap-2 px-2.5 py-1 rounded border text-xs {col_cls}"):
                    ui.icon(icon_name, size="16px")
                    ui.label(iss.message)
        return error_seqs

    with ui.tab_panel(tab_builder).classes("p-0 gap-3"):
        with ui.card().classes("w-full p-3 gap-2"):
            with ui.row().classes("w-full items-center justify-between flex-wrap gap-2"):
                with ui.row().classes("items-center gap-2"):
                    ui.label("Harness & Endpoints").classes("font-bold text-xs uppercase tracking-wider text-slate-600")
                    stage_status_badge = ui.badge("Draft Mode", color="slate").props("outline")
                with ui.row().classes("items-center gap-2 flex-wrap"):
                    with ui.row().classes("items-center gap-1.5 px-2.5 py-1 rounded border border-slate-200 bg-slate-50"):
                        ui.label("Create:").classes("text-[11px] font-semibold uppercase tracking-wide text-slate-500 mr-0.5")
                        ui.button("New Harness", icon="note_add", on_click=lambda: _start_empty_new_harness()).props("unelevated outline size=sm color=primary").classes("h-8 px-2.5 text-xs font-semibold").tooltip("Start an empty new harness draft in the builder")
                        ui.button("New from Template", icon="content_copy", on_click=lambda: _open_new_from_template_dialog(open_builder=False)).props("unelevated outline size=sm color=accent").classes("h-8 px-2.5 text-xs font-semibold").tooltip("Populate a new draft from a template")
                        ui.button("Revert", icon="undo", on_click=lambda: _discard_draft_changes()).props("flat dense size=sm color=slate").classes("h-8 px-2 text-xs font-semibold").tooltip("Discard unsaved draft edits and reload the saved drawing")
                    with ui.row().classes("items-center gap-1.5 px-2.5 py-1 rounded border border-sky-200 bg-sky-50/70"):
                        ui.label("Preview:").classes("text-[11px] font-semibold uppercase tracking-wide text-sky-800 mr-0.5")
                        ui.button("Preview", icon="visibility", on_click=lambda: _open_draft_preview_modal()).props("unelevated size=sm color=secondary").classes("h-8 px-2.5 text-xs font-semibold").tooltip("Preview Manufacturing Overview for the current builder draft")
                        ui.button("Preview ATR", icon="fact_check", on_click=lambda: _open_draft_atr_preview_modal()).props("unelevated size=sm color=accent").classes("h-8 px-2.5 text-xs font-semibold").tooltip("Preview Continuity Acceptance Test Report (ATR) for the current builder draft")
                        ui.button("Export ZIP", icon="folder_zip", on_click=lambda: _download_draft_artifacts_zip()).props("unelevated outline size=sm color=teal").classes("h-8 px-2.5 text-xs font-semibold").tooltip("Download a ZIP bundle (SVG, Overview HTML, ATR HTML, BOM CSV) for the current builder draft")
                        if state.caps.can_attach_images:
                            ui.button("Attach Image", icon="add_photo_alternate", on_click=lambda: on_attach_image()).props("unelevated outline size=sm color=primary").classes("h-8 px-2.5 text-xs font-semibold").tooltip("Attach or update a reference picture on the saved drawing")
                        if state.caps.can_change_status:
                            ui.button("Change Status", icon="published_with_changes", on_click=lambda: on_change_status()).props("unelevated outline size=sm color=accent").classes("h-8 px-2.5 text-xs font-semibold").tooltip("Change the status (draft / review / released / rejected) of the saved drawing")
                    with ui.card().classes("px-2.5 py-1 border border-emerald-300 bg-emerald-50 shadow-none").props("flat bordered"):
                        with ui.row().classes("items-center gap-1.5"):
                            ui.label("Save:").classes("text-[11px] font-semibold uppercase tracking-wide text-emerald-800 mr-0.5")
                            ui.button("Save as New Drawing", icon="save_as", on_click=lambda: _prompt_save_new_drawing_modal()).props("unelevated size=sm color=positive").classes("h-8 px-2.5 text-xs font-semibold").tooltip("Save the current draft as a brand-new drawing")
                            ui.button("Save as New Revision", icon="library_add", on_click=lambda: _prompt_new_revision_modal()).props("unelevated size=sm color=primary").classes("h-8 px-2.5 text-xs font-semibold").tooltip("Save the current draft as a new revision without overwriting the original drawing")

            with ui.row().classes("w-full items-center gap-2 flex-wrap"):
                title_inp = ui.input("Title").classes("flex-1 min-w-44").props("dense outlined")
                cat1_sel = ui.select(CAT_L1_OPTIONS, label="Type", value="Standard").classes("w-36").props("dense outlined")
                cat2_sel = ui.select(CAT_L2_OPTIONS, label="Stage", value="Production").classes("w-44").props("dense outlined")
                len_inp = (
                    ui.number("Overall Length (m)", step=0.05, min=0.01, format="%.2f")
                    .classes("w-36")
                    .props("dense outlined")
                    .tooltip("Overall nominal harness length in meters (adjustable independently of wire lengths)")
                )
                tol_inp = (
                    ui.number("Length Tol (±m)", step=0.01, min=0.0, format="%.3f")
                    .classes("w-32")
                    .props("dense outlined")
                    .tooltip("Length tolerance in meters (defaults to 10% of overall length)")
                )
                hide_nc_pins_sw = (
                    ui.switch("Hide unconnected pins", value=False)
                    .props("dense")
                    .tooltip("Omit unconnected (NC) connector pins from the SVG wiring diagram")
                )

            with ui.row().classes("w-full items-center gap-2 flex-wrap"):
                dwg_rev_inp = ui.input("Drawing / Rev").classes("w-52 font-mono").props("dense outlined readonly bg-color=grey-2").tooltip("Auto-generated Drawing No & Revision (read-only)")
                legacy_pn_inp = (
                    ui.input("Legacy Part / Drawing No", placeholder="e.g. OLD-CAB-0042")
                    .classes("flex-1 min-w-72 font-mono")
                    .props("dense outlined clearable")
                    .tooltip("Optional legacy part or drawing number for cross-reference and search")
                )
                external_link_inp = (
                    ui.input("Link", placeholder="e.g. STD-PROD-1000 or https://...")
                    .classes("w-56 font-mono")
                    .props("dense outlined clearable")
                    .tooltip(f"Optional external link or relative path (default base URL: {DEFAULT_EXTERNAL_LINK_BASE_URL})")
                )

            with ui.column().classes("w-full gap-1 pt-1"):
                with ui.row().classes("w-full items-center justify-between"):
                    ui.label("Manufacturing & Assembly Notes").classes("font-bold text-xs uppercase tracking-wider text-slate-600")
                    notes_preview_toggle = ui.switch("Markdown Preview", value=False).props("dense")
                notes_editor = ui.textarea(
                    placeholder="Enter manufacturing & assembly notes (Markdown supported)..."
                ).classes("w-full").props("dense outlined rows=4")
                notes_md_preview = ui.markdown("").classes("w-full min-h-24 p-2.5 rounded border border-slate-200 bg-slate-50 text-xs")
                notes_md_preview.set_visibility(False)

                def _apply_preview_visibility(show_prev: bool) -> None:
                    notes_md_preview.content = _notes_text()
                    notes_editor.set_visibility(not show_prev)
                    notes_md_preview.set_visibility(show_prev)

                def _sync_notes_preview(e=None) -> None:
                    show_prev = bool(
                        e.value if (e is not None and hasattr(e, "value")) else notes_preview_toggle.value
                    )
                    _apply_preview_visibility(show_prev)
                    if not _loading_form:
                        _sync_draft_meta_from_inputs()

                def _on_meta_field_edit(_e=None) -> None:
                    if _loading_form or state.draft_harness is None:
                        return
                    _sync_draft_meta_from_inputs()
                    _mark_draft_dirty()

                def _on_overall_len_edit(e=None) -> None:
                    nonlocal _loading_form
                    if _loading_form or state.draft_harness is None:
                        return
                    raw_len = getattr(e, "value", None) if e is not None else len_inp.value
                    if raw_len is None or str(raw_len).strip() == "":
                        return
                    try:
                        new_len = round(float(raw_len), 4)
                    except (TypeError, ValueError):
                        return
                    if new_len <= 0:
                        return
                    h = state.draft_harness.bundle.harness
                    prev_len = float(h.length_m or new_len)
                    prev_tol = float(h.tol_m)
                    was_default_tol = abs(prev_tol - default_length_tolerance_m(prev_len)) < 1e-4
                    if was_default_tol:
                        _loading_form = True
                        try:
                            tol_inp.value = default_length_tolerance_m(new_len)
                        finally:
                            _loading_form = False
                    _on_meta_field_edit()

                title_inp.on_value_change(_on_meta_field_edit)
                legacy_pn_inp.on_value_change(_on_meta_field_edit)
                external_link_inp.on_value_change(_on_meta_field_edit)
                len_inp.on_value_change(_on_overall_len_edit)
                tol_inp.on_value_change(_on_meta_field_edit)
                hide_nc_pins_sw.on_value_change(_on_meta_field_edit)
                notes_preview_toggle.on_value_change(_sync_notes_preview)
                def _on_notes_edit(_e=None) -> None:
                    _apply_preview_visibility(bool(notes_preview_toggle.value))
                    _on_meta_field_edit()

                notes_editor.on_value_change(_on_notes_edit)

            with ui.row().classes("w-full items-center justify-between flex-wrap gap-2 pt-1"):
                ui.label("Connectors & Cables").classes("font-bold text-xs uppercase tracking-wider text-slate-600")
                with ui.row().classes("items-center gap-1"):
                    ui.button("Add Connector", icon="add_circle_outline", on_click=lambda: _add_extra_endpoint()).props("dense flat size=sm color=accent")
                    ui.button("Add Wire", icon="cable", on_click=lambda: _add_cable()).props("dense flat size=sm color=primary")

            endpoints_container = ui.column().classes("w-full gap-1.5")
            cables_container = ui.column().classes("w-full gap-1.5")

        validation_box = ui.column().classes("w-full gap-1")
        tpl_dlg = ui.dialog()
        save_dlg = ui.dialog()
        confirm_dlg = ui.dialog()

        pin_table = build_pin_table_section(
            state=state,
            get_draft=_get_draft,
            sync_draft_meta=_sync_draft_meta_from_inputs,
            mark_draft_dirty=_mark_draft_dirty,
            get_current_bundle=_current_bundle,
            refresh_validation=_refresh_validation_banner,
            on_refresh_all=lambda reload_fields: _refresh_all(reload_form_fields=reload_fields),
            on_harnesses_changed=on_harnesses_changed,
            set_status=set_status,
        )

    def _apply_draft_mutation(mutate_fn: Callable[[DraftHarness], None], status_msg: str) -> None:
        _sync_draft_meta_from_inputs()
        draft = _get_draft()
        mutate_fn(draft)
        _mark_draft_dirty()
        set_status(status_msg)
        _refresh_all(reload_form_fields=False)

    def _render_endpoint_selectors(bundle: HarnessBundle, conns_by_id: dict[int, Any]) -> None:
        endpoints_container.clear()
        with endpoints_container:
            if not bundle.endpoints:
                ui.label("No connectors assigned. Click 'Add Connector' to add one.").classes("text-xs text-slate-400 italic")
            for ep in sorted(bundle.endpoints, key=lambda e: (e.sort_order, e.id or 0)):
                with ui.row().classes("w-full items-center gap-1.5 px-2 py-1 rounded border bg-white border-slate-200 text-xs flex-wrap"):
                    desig_inp = (
                        ui.input(value=ep.designator, placeholder="X1")
                        .classes("w-24 font-mono text-xs")
                        .props("dense outlined")
                        .tooltip("Connector designator (e.g. X1, J1, P2)")
                    )

                    def _on_ep_desig_commit(e=None, ep_obj=ep, inp_el=desig_inp) -> None:
                        raw_new = str(inp_el.value or "").strip()
                        if not raw_new or not re.match(r"^[A-Za-z0-9_.-]+$", raw_new):
                            ui.notify("Connector name must be non-empty alphanumeric (letters, digits, _, -, .).", type="warning")
                            inp_el.value = ep_obj.designator
                            return
                        if raw_new == ep_obj.designator:
                            return
                        cur_b = _current_bundle()
                        existing_desigs = {x.designator for x in (cur_b.endpoints if cur_b else []) if x.designator != ep_obj.designator}
                        if raw_new in existing_desigs:
                            ui.notify(f"Connector '{raw_new}' already exists in this harness.", type="warning")
                            inp_el.value = ep_obj.designator
                            return

                        def _do_rename(draft: DraftHarness) -> None:
                            for d_ep in draft.bundle.endpoints:
                                if d_ep.designator == ep_obj.designator:
                                    d_ep.designator = raw_new
                            for cn in draft.bundle.connections:
                                if cn.from_endpoint == ep_obj.designator:
                                    cn.from_endpoint = raw_new
                                if cn.to_endpoint == ep_obj.designator:
                                    cn.to_endpoint = raw_new

                        _apply_draft_mutation(_do_rename, f"Renamed {ep_obj.designator} -> {raw_new} (unsaved draft)")

                    desig_inp.on("blur", _on_ep_desig_commit)
                    desig_inp.on("keydown.enter", _on_ep_desig_commit)

                    role_sel = (
                        ui.select({r.value: r.value for r in EndpointRole}, value=ep.role.value)
                        .classes("w-24")
                        .props("dense outlined")
                        .tooltip("Topological & default-wiring role: source (left/origin), branch (intermediate tap), endpoint (terminal)")
                    )
                    sel_ep = ui.select(
                        state.conn_options,
                        value=ep.connector_id if ep.connector_id in state.conn_options else None,
                        with_input=True,
                    ).classes("flex-1 min-w-40").props("dense outlined")

                    def _on_role_change(e, ep_obj=ep) -> None:
                        if e.value is None:
                            return
                        new_role = str(e.value)
                        if new_role == ep_obj.role.value:
                            return
                        def _set_role(draft: DraftHarness) -> None:
                            for d_ep in draft.bundle.endpoints:
                                if d_ep.designator == ep_obj.designator:
                                    d_ep.role = EndpointRole(new_role)

                        _apply_draft_mutation(_set_role, f"{ep_obj.designator} role -> {new_role} (unsaved draft)")

                    role_sel.on_value_change(_on_role_change)

                    def _on_ep_conn_change(e, ep_obj=ep) -> None:
                        if e.value is None:
                            return
                        cid = int(e.value)
                        if cid not in conns_by_id or cid == ep_obj.connector_id:
                            return
                        def _set_conn(draft: DraftHarness) -> None:
                            for d_ep in draft.bundle.endpoints:
                                if d_ep.designator == ep_obj.designator:
                                    d_ep.connector_id = cid

                        _apply_draft_mutation(_set_conn, f"Updated {ep_obj.designator} (unsaved draft)")

                    sel_ep.on_value_change(_on_ep_conn_change)

                    if len(bundle.endpoints) > 1:
                        def _on_remove_ep(ep_obj=ep) -> None:
                            def _do_remove(draft: DraftHarness) -> None:
                                draft.bundle.endpoints = [
                                    d_ep for d_ep in draft.bundle.endpoints if d_ep.designator != ep_obj.designator
                                ]
                                draft.bundle.connections = [
                                    cn for cn in draft.bundle.connections
                                    if cn.from_endpoint != ep_obj.designator and cn.to_endpoint != ep_obj.designator
                                ]
                                reindex_draft_connections(draft)

                            _apply_draft_mutation(_do_remove, f"Removed {ep_obj.designator} (unsaved draft)")

                        ui.button(icon="close", on_click=_on_remove_ep).props("flat dense round size=xs color=negative").tooltip(f"Remove {ep.designator}")

    def _render_cable_selectors(bundle: HarnessBundle) -> None:
        cables_container.clear()
        with cables_container:
            if not bundle.cables:
                ui.label("No wires assigned. Click 'Add Wire' to add one.").classes("text-xs text-slate-400 italic")
            for cab in sorted(bundle.cables, key=lambda w: (w.sort_order, w.id or 0)):
                eff_cab_len = float(cab.length_m if (cab.length_m is not None and cab.length_m > 0) else bundle.harness.length_m)
                with ui.row().classes("w-full items-center gap-1.5 px-2 py-1 rounded border bg-white border-slate-200 text-xs flex-wrap"):
                    ui.badge(cab.cable_key, color="primary").props("outline")
                    sel_w = ui.select(
                        state.wire_options,
                        value=cab.wire_id if cab.wire_id in state.wire_options else None,
                        with_input=True,
                    ).classes("flex-1 min-w-44").props("dense outlined")
                    len_w = ui.number(
                        "Length (m)",
                        value=eff_cab_len,
                        step=0.05,
                        min=0.01,
                        format="%.2f",
                    ).classes("w-28").props("dense outlined")

                    def _save_cab_row(e=None, cab_obj=cab, w_el=sel_w) -> None:
                        raw_val = getattr(e, "value", None) if e is not None else w_el.value
                        if raw_val is None:
                            return
                        try:
                            new_wid = int(raw_val)
                        except (TypeError, ValueError):
                            return
                        if new_wid == cab_obj.wire_id:
                            return
                        def _set_wire(draft: DraftHarness) -> None:
                            for d_cab in draft.bundle.cables:
                                if d_cab.cable_key == cab_obj.cable_key:
                                    d_cab.wire_id = new_wid

                        _apply_draft_mutation(_set_wire, f"Updated wire {cab_obj.cable_key} (unsaved draft)")

                    def _save_cab_len(e=None, cab_key=cab.cable_key, l_el=len_w) -> None:
                        raw_len = getattr(e, "value", None) if e is not None else l_el.value
                        if raw_len is None or str(raw_len).strip() == "":
                            return
                        try:
                            new_l = round(float(raw_len), 4)
                        except (TypeError, ValueError):
                            return
                        if new_l <= 0:
                            return
                        draft = _get_draft()
                        target_cab = next((c for c in draft.bundle.cables if c.cable_key == cab_key), None)
                        if target_cab is None:
                            return
                        cur_l = float(target_cab.length_m if target_cab.length_m is not None else draft.bundle.harness.length_m)
                        if abs(new_l - cur_l) < 1e-6:
                            return
                        _sync_draft_meta_from_inputs()
                        target_cab.length_m = new_l
                        _mark_draft_dirty()
                        set_status(f"Updated {cab_key} length -> {new_l:.2f} m (unsaved draft)")

                    sel_w.on_value_change(_save_cab_row)
                    len_w.on_value_change(_save_cab_len)

                    if len(bundle.cables) > 1:
                        def _on_del_cab(cab_obj=cab) -> None:
                            def _do_del(draft: DraftHarness) -> None:
                                draft.bundle.cables = [c for c in draft.bundle.cables if c.cable_key != cab_obj.cable_key]

                            _apply_draft_mutation(_do_del, f"Removed wire {cab_obj.cable_key} (unsaved draft)")

                        ui.button(icon="close", on_click=_on_del_cab).props("flat dense round size=xs color=negative").tooltip(f"Remove {cab.cable_key}")

    def _refresh_all(reload_form_fields: bool = False) -> None:
        nonlocal _loading_form
        conns_by_id, wires_by_id = load_catalog_maps(db_path)
        bundle = _current_bundle()
        if bundle is None:
            endpoints_container.clear()
            cables_container.clear()
            pin_table.render_empty()
            validation_box.clear()
            set_validation_pill("0 issues", "positive")
            _update_stage_badge(None)
            on_harnesses_changed()
            return

        _update_stage_badge(state.draft_harness)
        _render_endpoint_selectors(bundle, conns_by_id)
        _render_cable_selectors(bundle)
        pin_table.sync_quick_add(bundle, conns_by_id, wires_by_id)

        if reload_form_fields:
            _loading_form = True
            try:
                _set_builder_dwg_rev(bundle.harness.dwg_no, bundle.harness.rev)
                title_inp.value = bundle.harness.title
                legacy_pn_inp.value = bundle.harness.legacy_pn or ""
                external_link_inp.value = bundle.harness.external_link or ""
                cat1_sel.value = normalize_cat_l1(bundle.harness.cat_l1)
                cat2_sel.value = normalize_cat_l2(bundle.harness.cat_l2)
                len_inp.value = bundle.harness.length_m
                tol_inp.value = bundle.harness.tol_m
                hide_nc_pins_sw.value = bool(bundle.harness.hide_unconnected_pins)
                notes_editor.value = bundle.harness.notes or ""
                _apply_preview_visibility(bool(notes_preview_toggle.value))
            finally:
                _loading_form = False

        error_seqs = _refresh_validation_banner(bundle, conns_by_id, wires_by_id)
        pin_table.render_rows(bundle, conns_by_id, wires_by_id, error_seqs)
        on_harnesses_changed()

    def _load_harness_as_draft(harness_id: int) -> bool:
        """Load a persisted drawing into the Builder as a safe in-memory draft copy."""
        loaded = repo.load_bundle(int(harness_id))
        if loaded is None:
            return False
        state.harness_id = int(harness_id)
        state.draft_harness = bundle_to_draft(loaded)
        _refresh_all(reload_form_fields=True)
        return True

    def _discard_draft_changes() -> bool:
        """Discard unsaved draft edits and reload the source drawing (or clear empty draft)."""
        draft = state.draft_harness
        src_id = draft.source_harness_id if draft is not None else state.harness_id
        if src_id is not None:
            ok = _load_harness_as_draft(int(src_id))
            if ok:
                set_status("Reverted unsaved draft changes")
                ui.notify("Reverted unsaved draft changes", type="info")
            return ok
        _start_empty_new_harness()
        return True

    def _add_extra_endpoint() -> None:
        bundle = _current_bundle()
        if not bundle:
            return
        if not state.conn_options:
            ui.notify("Create a connector in the Connectors tab first.", type="warning")
            return
        existing = {e.designator for e in bundle.endpoints}
        n = len(bundle.endpoints) + 1
        while f"X{n}" in existing:
            n += 1
        desig = f"X{n}"
        cid = next(iter(state.conn_options))
        _sync_draft_meta_from_inputs()
        draft = _get_draft()
        draft.bundle.endpoints.append(
            HarnessEndpoint(
                harness_id=draft.bundle.harness.id,
                designator=desig,
                connector_id=cid,
                role=EndpointRole.SOURCE if not bundle.endpoints else EndpointRole.BRANCH,
                sort_order=n,
            )
        )
        _mark_draft_dirty()
        set_status(f"Added connector {desig} (unsaved draft)")
        ui.notify(f"Added connector {desig}", type="positive")
        _refresh_all(reload_form_fields=False)

    def _add_cable() -> None:
        bundle = _current_bundle()
        if not bundle:
            return
        if not state.wire_options:
            ui.notify("Create a wire spec in the Wires tab first.", type="warning")
            return
        existing = {c.cable_key for c in bundle.cables}
        n = len(bundle.cables) + 1
        while f"W{n}" in existing:
            n += 1
        ckey = f"W{n}"
        wid = next(iter(state.wire_options))
        _sync_draft_meta_from_inputs()
        draft = _get_draft()
        draft.bundle.cables.append(
            HarnessCable(
                harness_id=draft.bundle.harness.id,
                cable_key=ckey,
                wire_id=wid,
                length_m=float(bundle.harness.length_m),
                sort_order=n,
            )
        )
        _mark_draft_dirty()
        set_status(f"Added cable {ckey} (unsaved draft)")
        ui.notify(f"Added cable {ckey}", type="positive")
        _refresh_all(reload_form_fields=False)

    def _on_builder_type_stage_change(e=None) -> None:
        if _loading_form:
            return
        chosen_t = normalize_cat_l1(str(cat1_sel.value or HarnessType.STANDARD.value))
        chosen_s = normalize_cat_l2(str(cat2_sel.value or HarnessStage.PRODUCTION.value))
        cur_dwg = str(state.dwg_no or "").strip()
        cur_rev = str(state.rev or "").strip()
        next_d = rebuild_dwg_with_type_stage(repo, cur_dwg, chosen_t, chosen_s)
        old_seq = extract_drawing_seq(cur_dwg)
        new_seq = extract_drawing_seq(next_d)
        same_seq = bool(old_seq and new_seq and old_seq[0] == new_seq[0])
        next_r = normalize_alpha_revision(cur_rev) if same_seq else DEFAULT_REV
        _set_builder_dwg_rev(next_d, next_r)
        if state.draft_harness is not None:
            h = state.draft_harness.bundle.harness
            h.cat_l1 = chosen_t
            h.cat_l2 = chosen_s
            h.dwg_no = next_d
            h.rev = next_r
            _mark_draft_dirty()

    cat1_sel.on_value_change(_on_builder_type_stage_change)
    cat2_sel.on_value_change(_on_builder_type_stage_change)

    def _start_empty_new_harness(
        *,
        cat_l1: str = HarnessType.STANDARD.value,
        cat_l2: str = HarnessStage.PRODUCTION.value,
        length_m: float = 0.50,
    ) -> None:
        norm_cat1 = normalize_cat_l1(cat_l1)
        norm_cat2 = normalize_cat_l2(cat_l2)
        dwg = next_dwg_for_type(repo, norm_cat1, norm_cat2)
        rev = DEFAULT_REV
        state.draft_harness = make_empty_draft(
            dwg_no=dwg, rev=rev, cat_l1=norm_cat1, cat_l2=norm_cat2, length_m=length_m
        )
        set_status(f"Started empty new harness draft ({format_drawing_rev_label(dwg, rev)})")
        _refresh_all(reload_form_fields=True)

    def _populate_builder_from_template(template_id: int) -> bool:
        tpl_bundle = repo.load_bundle(int(template_id))
        if tpl_bundle is None:
            ui.notify("Selected template could not be loaded.", type="negative")
            return False
        norm_cat1 = "Standard"
        norm_cat2 = normalize_cat_l2(tpl_bundle.harness.cat_l2)
        dwg = next_dwg_for_type(repo, norm_cat1, norm_cat2)
        rev = DEFAULT_REV
        state.draft_harness = template_bundle_to_draft(
            tpl_bundle, dwg_no=dwg, rev=rev, cat_l1=norm_cat1, cat_l2=norm_cat2
        )
        set_status(
            f"Populated builder draft from template {format_drawing_rev_label(tpl_bundle.harness.dwg_no, tpl_bundle.harness.rev)} -> {format_drawing_rev_label(dwg, rev)}"
        )
        _refresh_all(reload_form_fields=True)
        stage_status_badge.text = f"From Template: {tpl_bundle.harness.dwg_no} (Unsaved Draft)"
        stage_status_badge.props("color=accent")
        return True

    def _create_new_harness(
        *,
        cat_l1: str = "Standard",
        cat_l2: str = HarnessStage.PRODUCTION.value,
        length_m: float = 0.50,
        template_id: int | None = None,
        open_builder: bool = True,
    ) -> bool:
        if template_id is not None:
            ok = _populate_builder_from_template(int(template_id))
            if ok and open_builder:
                top_tabs.value = tab_builder
            return ok
        _start_empty_new_harness(cat_l1=cat_l1, cat_l2=cat_l2, length_m=length_m)
        if open_builder:
            top_tabs.value = tab_builder
        return True

    def _open_new_harness_dialog(*, open_builder: bool = True) -> None:
        _start_empty_new_harness()
        if open_builder:
            top_tabs.value = tab_builder

    def _open_new_from_template_dialog(*, open_builder: bool = True) -> None:
        all_h = repo.list_harnesses()
        tpl_opts = {
            int(h.id): f"{format_drawing_rev_label(h.dwg_no, h.rev)} — {h.title}"
            for h in all_h
            if h.id is not None and is_template_cat_or_dwg(h.cat_l1, h.dwg_no)
        }
        if not tpl_opts:
            ui.notify("No template harnesses available. Save a harness with Type = 'Template' first.", type="warning")
            return
        tpl_dlg.clear()
        with tpl_dlg, ui.card().classes("w-[28rem] max-w-full p-4 gap-3"):
            ui.label("Populate Builder from Template").classes("text-base font-bold text-slate-800")
            tpl_sel = ui.select(tpl_opts, label="Select Template", value=next(iter(tpl_opts))).classes("w-full").props("dense outlined")

            def _apply_tpl() -> None:
                if tpl_sel.value is not None:
                    chosen_id = int(tpl_sel.value)
                    tpl_dlg.close()
                    ok = _populate_builder_from_template(chosen_id)
                    if ok and open_builder:
                        top_tabs.value = tab_builder

            with ui.row().classes("w-full justify-end gap-2 pt-1"):
                ui.button("Cancel", on_click=tpl_dlg.close).props("flat dense color=secondary")
                ui.button("Populate Builder", icon="content_copy", on_click=_apply_tpl).props("dense color=primary")
        tpl_dlg.open()

    def _persist_draft_as_new_row(
        *,
        draft: DraftHarness,
        dwg_no: str,
        title: str,
        rev: str,
        cat_l1: str,
        cat_l2: str,
        length_m: float,
        notes: str,
        copy_image_from_id: int | None = None,
    ) -> int:
        """Persist the full in-memory DraftHarness as a brand-new SQLite row without mutating any existing row."""
        copied_images = []
        if copy_image_from_id is not None:
            src_b = repo.load_bundle(int(copy_image_from_id))
            if src_b is not None:
                copied_images = list(src_b.images)

        dh = draft.bundle.harness
        new_hid = repo.upsert_harness(
            Harness(
                dwg_no=dwg_no,
                title=title,
                rev=rev,
                legacy_pn=(dh.legacy_pn or "").strip(),
                external_link=(dh.external_link or "").strip(),
                cat_l1=cat_l1,
                cat_l2=cat_l2,
                length_m=length_m,
                tol_m=float(dh.tol_m),
                notes=notes,
                hide_unconnected_pins=bool(dh.hide_unconnected_pins),
            )
        )
        if copied_images:
            repo.replace_harness_images(new_hid, copied_images)

        for idx, ep in enumerate(draft.bundle.endpoints, start=1):
            repo.upsert_endpoint(
                HarnessEndpoint(
                    harness_id=new_hid,
                    designator=ep.designator or f"X{idx}",
                    connector_id=int(ep.connector_id),
                    role=ep.role,
                    sort_order=int(ep.sort_order or idx),
                )
            )

        for idx, cab in enumerate(draft.bundle.cables, start=1):
            repo.upsert_cable(
                HarnessCable(
                    harness_id=new_hid,
                    cable_key=cab.cable_key or f"W{idx}",
                    wire_id=int(cab.wire_id),
                    length_m=float(cab.length_m if cab.length_m is not None else length_m),
                    sort_order=int(cab.sort_order or idx),
                )
            )

        conn_rows_to_save = [
            HarnessConnection(
                harness_id=new_hid,
                seq=idx,
                signal_name=cn.signal_name,
                from_endpoint=cn.from_endpoint,
                from_pin=cn.from_pin,
                cable_key=cn.cable_key,
                cable_core=cn.cable_core,
                to_endpoint=cn.to_endpoint,
                to_pin=cn.to_pin,
                resistor_ohm=cn.resistor_ohm,
                resistor_tol_pct=cn.resistor_tol_pct,
                resistor_power_w=cn.resistor_power_w,
                resistor_pn=cn.resistor_pn,
            )
            for idx, cn in enumerate(draft.bundle.connections, start=1)
        ]
        if conn_rows_to_save:
            repo.replace_connections(new_hid, conn_rows_to_save)

        return new_hid

    def _commit_new_revision_from_form() -> int | None:
        _sync_draft_meta_from_inputs()
        draft = _ensure_draft_loaded()
        src_id = draft.source_harness_id if draft is not None else None
        if src_id is None:
            return _save_builder_as_new_drawing()
        src_bundle = repo.load_bundle(int(src_id))
        if src_bundle is None:
            return None
        assert draft is not None

        base_h = src_bundle.harness
        dh = draft.bundle.harness
        norm_cat1 = normalize_cat_l1(str(cat1_sel.value or dh.cat_l1 or base_h.cat_l1))
        norm_cat2 = normalize_cat_l2(str(cat2_sel.value or dh.cat_l2 or base_h.cat_l2))
        entered_title = (str(title_inp.value or "") or dh.title or base_h.title).strip() or base_h.title
        entered_len = float(dh.length_m or base_h.length_m)
        rebuilt_dwg = rebuild_dwg_with_type_stage(repo, base_h.dwg_no, norm_cat1, norm_cat2)
        clean_base_dwg = strip_revision_suffix(rebuilt_dwg)
        target_rev = repo.next_revision_for_base(clean_base_dwg, base_h.rev)
        new_dwg_override = f"{clean_base_dwg}-R{target_rev}"
        notes_val = _notes_text() or (dh.notes or base_h.notes or "").strip()

        new_hid = _persist_draft_as_new_row(
            draft=draft,
            dwg_no=new_dwg_override,
            title=entered_title,
            rev=target_rev,
            cat_l1=norm_cat1,
            cat_l2=norm_cat2,
            length_m=entered_len,
            notes=notes_val,
            copy_image_from_id=int(src_id),
        )
        _load_harness_as_draft(new_hid)
        stage_status_badge.text = f"Rev {target_rev} Saved (Original Preserved)"
        stage_status_badge.props("color=primary")
        logger.info("harness.revision.created id=%s dwg=%s source_id=%s", new_hid, format_drawing_rev_label(new_dwg_override, target_rev), src_id)
        msg = f"Created new revision {format_drawing_rev_label(new_dwg_override, target_rev)}; original drawing preserved"
        set_status(msg)
        ui.notify(msg, type="positive")
        return new_hid

    def _attach_source_images(bundle: HarnessBundle) -> None:
        if state.draft_harness is not None and state.draft_harness.source_harness_id is not None:
            src_b = repo.load_bundle(int(state.draft_harness.source_harness_id))
            if src_b is not None and src_b.images:
                bundle.images = list(src_b.images)
                bundle.harness.image_count = len(src_b.images)

    def _render_and_open_draft_report(*, kind: str, banner_text: str, toast_text: str) -> None:
        _sync_draft_meta_from_inputs()
        bundle = _current_bundle()
        if bundle is None:
            ui.notify("No harness data in builder to preview.", type="warning")
            return
        _attach_source_images(bundle)
        conns_by_id, wires_by_id = load_catalog_maps(db_path)
        preview_url, _html = store_draft_preview(
            bundle, conns_by_id, wires_by_id, kind=kind, banner_text=banner_text
        )
        try:
            ui.run_javascript(f"window.open({preview_url!r}, '_blank');")
        except (AttributeError, RuntimeError, TypeError):
            pass
        ui.notify(toast_text, type="positive")

    def _download_draft_artifacts_zip() -> tuple[str, bytes] | None:
        _sync_draft_meta_from_inputs()
        bundle = _current_bundle()
        if bundle is None:
            ui.notify("No harness data in builder to export.", type="warning")
            return None
        conns_by_id, wires_by_id = load_catalog_maps(db_path)
        is_dirty_or_new = bool(
            state.draft_harness is not None
            and (state.draft_harness.dirty or state.draft_harness.source_harness_id is None)
        )
        banner = "DRAFT EXPORT — UNSAVED BUILDER STATE (NOT RELEASED)" if is_dirty_or_new else ""
        _attach_source_images(bundle)
        zip_name, zip_bytes = build_harness_artifact_zip_bytes(
            bundle, conns_by_id, wires_by_id, draft_banner_text=banner
        )
        try:
            ui.download(zip_bytes, filename=zip_name)
        except (AttributeError, RuntimeError, TypeError):
            pass
        set_status(f"Exported artifact bundle {zip_name}")
        ui.notify(f"Downloaded {zip_name}", type="positive")
        return zip_name, zip_bytes

    def _open_draft_preview_modal() -> None:
        _render_and_open_draft_report(
            kind="mfg",
            banner_text="DRAFT PREVIEW — UNSAVED DRAWING (NOT RELEASED)",
            toast_text="Opened draft Manufacturing Overview preview in new tab",
        )

    def _open_draft_atr_preview_modal() -> None:
        _render_and_open_draft_report(
            kind="atr",
            banner_text="DRAFT ATR PREVIEW — UNSAVED DRAWING (NOT FOR PRODUCTION SIGN-OFF)",
            toast_text="Opened draft Continuity ATR preview in new tab",
        )

    def _prompt_save_new_drawing_modal() -> None:
        bundle = _current_bundle()
        norm_cat1 = normalize_cat_l1(str(cat1_sel.value or (bundle.harness.cat_l1 if bundle else HarnessType.STANDARD.value)))
        norm_cat2 = normalize_cat_l2(str(cat2_sel.value or (bundle.harness.cat_l2 if bundle else HarnessStage.PRODUCTION.value)))
        proposed_dwg = next_dwg_for_type(repo, norm_cat1, norm_cat2)
        proposed_rev = DEFAULT_REV
        save_dlg.clear()
        with save_dlg, ui.card().classes("w-[30rem] max-w-full p-4 gap-3"):
            ui.label("Confirm Save as New Drawing").classes("text-base font-bold text-slate-800")
            ui.label(
                f"Save the current Harness Builder draft as a new drawing ({format_drawing_rev_label(proposed_dwg, proposed_rev)}, Type: {norm_cat1}, Stage: {norm_cat2})?"
            ).classes("text-xs text-slate-600")

            def _confirm_save_new() -> None:
                save_dlg.close()
                _save_builder_as_new_drawing()

            with ui.row().classes("w-full justify-end gap-2 pt-1"):
                ui.button("Cancel", on_click=save_dlg.close).props("flat dense color=secondary")
                ui.button("Save as New Drawing", icon="save_as", on_click=_confirm_save_new).props("unelevated color=positive")
        save_dlg.open()

    def _prompt_new_revision_modal() -> None:
        draft = _ensure_draft_loaded()
        src_id = draft.source_harness_id if draft is not None else None
        if src_id is None:
            ui.notify("Save this draft as a new drawing first before creating a revision.", type="warning")
            return
        src_bundle = repo.load_bundle(int(src_id))
        if src_bundle is None:
            ui.notify("Source drawing no longer exists; save as a new drawing instead.", type="warning")
            return
        base_h = src_bundle.harness
        rebuilt_dwg = rebuild_dwg_with_type_stage(
            repo,
            base_h.dwg_no,
            normalize_cat_l1(str(cat1_sel.value or base_h.cat_l1)),
            normalize_cat_l2(str(cat2_sel.value or base_h.cat_l2)),
        )
        clean_base_dwg = strip_revision_suffix(rebuilt_dwg)
        proposed_rev = repo.next_revision_for_base(clean_base_dwg, base_h.rev)
        proposed_dwg = f"{clean_base_dwg}-R{proposed_rev}"
        confirm_dlg.clear()
        with confirm_dlg, ui.card().classes("w-[30rem] max-w-full p-4 gap-3"):
            ui.label("Confirm Save as New Revision").classes("text-base font-bold text-slate-800")
            ui.label(
                f"Are you sure you want to save {format_drawing_rev_label(proposed_dwg, proposed_rev)} from "
                f"{format_drawing_rev_label(base_h.dwg_no, base_h.rev)}? The existing revision will remain untouched."
            ).classes("text-xs text-slate-600")

            def _confirm_yes() -> None:
                confirm_dlg.close()
                _commit_new_revision_from_form()

            with ui.row().classes("w-full justify-end gap-2 pt-1"):
                ui.button("Cancel", on_click=confirm_dlg.close).props("flat dense color=secondary")
                ui.button("Save as New Revision", icon="library_add", on_click=_confirm_yes).props("unelevated color=primary")
        confirm_dlg.open()

    def _save_builder_as_new_drawing() -> int | None:
        _sync_draft_meta_from_inputs()
        conns_by_id, wires_by_id = load_catalog_maps(db_path)
        draft = _get_draft()
        dh = draft.bundle.harness
        norm_cat1 = normalize_cat_l1(str(cat1_sel.value or dh.cat_l1 or HarnessType.STANDARD.value))
        norm_cat2 = normalize_cat_l2(str(cat2_sel.value or dh.cat_l2 or HarnessStage.PRODUCTION.value))
        new_dwg = next_dwg_for_type(repo, norm_cat1, norm_cat2)

        eff_len = float(dh.length_m or 0.50)
        inferred_title, inferred_rev = infer_title_and_rev(
            title=str(title_inp.value or ""),
            rev=DEFAULT_REV,
            dwg_no=new_dwg,
            endpoints=draft.bundle.endpoints,
            cables=draft.bundle.cables,
            conns_by_id=conns_by_id,
            wires_by_id=wires_by_id,
            fallback_title=dh.title,
            fallback_rev=dh.rev or None,
        )
        notes_val = _notes_text() or (dh.notes or "").strip()

        new_hid = _persist_draft_as_new_row(
            draft=draft,
            dwg_no=new_dwg,
            title=inferred_title,
            rev=inferred_rev,
            cat_l1=norm_cat1,
            cat_l2=norm_cat2,
            length_m=eff_len,
            notes=notes_val,
            copy_image_from_id=None,
        )
        _load_harness_as_draft(new_hid)
        stage_status_badge.text = f"Saved: {new_dwg}"
        stage_status_badge.props("color=positive")
        logger.info("harness.created id=%s dwg=%s type=%s stage=%s", new_hid, format_drawing_rev_label(new_dwg, inferred_rev), norm_cat1, norm_cat2)
        msg = f"Saved builder draft as new drawing {format_drawing_rev_label(new_dwg, inferred_rev)}"
        set_status(msg)
        ui.notify(msg, type="positive")
        return new_hid

    def _open_active_in_builder() -> None:
        hid = get_selected_harness_id()
        if hid is not None:
            _load_harness_as_draft(int(hid))
            top_tabs.value = tab_builder

    return BuilderTabController(
        refresh_all=_refresh_all,
        refresh_signal_group_options=pin_table.refresh_signal_group_options,
        load_harness_as_draft=_load_harness_as_draft,
        create_new_harness=_create_new_harness,
        open_new_harness_dialog=_open_new_harness_dialog,
        open_new_from_template_dialog=_open_new_from_template_dialog,
        open_active_in_builder=_open_active_in_builder,
        prompt_new_revision_modal=_prompt_new_revision_modal,
        prompt_save_new_drawing_modal=_prompt_save_new_drawing_modal,
        save_builder_as_new_drawing=_save_builder_as_new_drawing,
        commit_new_revision=_commit_new_revision_from_form,
        discard_draft_changes=_discard_draft_changes,
        download_draft_artifacts_zip=_download_draft_artifacts_zip,
        add_extra_endpoint=_add_extra_endpoint,
        add_loop_row=pin_table.add_loop_row,
        set_row_resistor=pin_table.set_row_resistor,
        add_cable=_add_cable,
        auto_map_1to1=pin_table.auto_map_1to1,
    )
