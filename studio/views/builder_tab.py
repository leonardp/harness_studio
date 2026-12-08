"""Tab 2 (Harness Builder): 100% draft-staged editing, validation, preview, and revision commits."""

from __future__ import annotations

from dataclasses import dataclass
import json
import logging
import re
from typing import Any, Callable

from nicegui import ui

from studio.catalog import load_catalog_maps
from studio.diagram import list_diagram_renderers
from studio.harness import (
    DEFAULT_DIAGRAM_RENDERER,
    DraftHarness,
    EndpointRole,
    Harness,
    HarnessBundle,
    HarnessCable,
    HarnessEndpoint,
    HarnessRepository,
    HarnessStage,
    HarnessType,
    ValidationSeverity,
    default_length_tolerance_m,
    format_drawing_rev_label,
    get_external_link_base_url,
    is_template_cat_or_dwg,
    normalize_alpha_revision,
    normalize_diagram_renderer,
    strip_revision_suffix,
    validate_harness_bundle,
)
from studio.report_service import build_harness_artifact_zip_bytes, store_draft_preview
from studio.reports import MARKDOWN2_EXTRAS
from studio.state import (
    CAT_L1_OPTIONS,
    CAT_L2_OPTIONS,
    SessionState,
    normalize_cat_l1,
    normalize_cat_l2,
    open_confirm_modal,
    set_select_options,
)
from studio.views.builder_draft import (
    DEFAULT_REV,
    bundle_to_draft,
    infer_title_and_rev,
    make_empty_draft,
    next_dwg_for_type,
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
    view: BuilderTab | None = None


class BuilderTab:
    """Class-based controller for Tab 2 (Harness Builder).

    All interactive edits stay strictly in `state.draft_harness`; existing drawings in SQLite
    are never overwritten in place and are only persisted via Save as New Drawing or Save as New Revision.
    """

    def __init__(
        self,
        *,
        state: SessionState,
        repo: HarnessRepository,
        top_tabs: Any,
        tab_builder: Any,
        set_status: Callable[[str], None],
        set_validation_pill: Callable[[str, str], None],
        on_harnesses_changed: Callable[[], None],
        on_attach_image: Callable[..., None],
        on_change_status: Callable[..., None],
        get_selected_harness_id: Callable[[], int | None],
    ) -> None:
        if not state.caps.can_edit_harnesses:
            raise PermissionError("Harness Builder tab requires editor or admin role.")
        self.state = state
        self.db_path = state.db_path
        self.repo = repo
        self.top_tabs = top_tabs
        self.tab_builder = tab_builder
        self.set_status = set_status
        self.set_validation_pill = set_validation_pill
        self.on_harnesses_changed = on_harnesses_changed
        self.on_attach_image = on_attach_image
        self.on_change_status = on_change_status
        self.get_selected_harness_id = get_selected_harness_id
        self._loading_form = False

        self._build_panel()

    def _build_panel(self) -> None:
        with ui.tab_panel(self.tab_builder).classes("p-0 gap-3"):
            with ui.card().classes("w-full p-3 gap-2"):
                self._build_toolbar()
                self._build_metadata_fields()
                self._build_notes_section()

                with ui.row().classes("w-full items-center justify-between flex-wrap gap-2 pt-1"):
                    ui.label("Connectors & Cables").classes("font-bold text-xs uppercase tracking-wider text-slate-600")
                    with ui.row().classes("items-center gap-1"):
                        ui.button("Add Connector", icon="add_circle_outline", on_click=self.add_extra_endpoint).props("dense flat size=sm color=accent")
                        ui.button("Add Wire", icon="cable", on_click=self.add_cable).props("dense flat size=sm color=primary")

                self.endpoints_container = ui.column().classes("w-full gap-1.5")
                self.cables_container = ui.column().classes("w-full gap-1.5")

            self.validation_box = ui.column().classes("w-full gap-1")
            self.tpl_dlg = ui.dialog()
            self.save_dlg = ui.dialog()
            self.confirm_dlg = ui.dialog()

            self.pin_table = build_pin_table_section(
                state=self.state,
                get_draft=self._get_draft,
                sync_draft_meta=self._sync_draft_meta_from_inputs,
                mark_draft_dirty=self._mark_draft_dirty,
                get_current_bundle=self._current_bundle,
                refresh_validation=self._refresh_validation_banner,
                on_refresh_all=lambda reload_fields: self.refresh_all(reload_form_fields=reload_fields),
                set_status=self.set_status,
            )

    def _build_toolbar(self) -> None:
        with ui.row().classes("w-full items-center justify-between flex-wrap gap-2"):
            with ui.row().classes("items-center gap-2"):
                ui.label("Harness & Endpoints").classes("font-bold text-xs uppercase tracking-wider text-slate-600")
                self.stage_status_badge = ui.badge("Draft Mode", color="slate").props("outline")
            with ui.row().classes("items-center gap-2 flex-wrap"):
                with ui.row().classes("items-center gap-1.5 px-2.5 py-1 rounded border border-slate-200 bg-slate-50"):
                    ui.label("Create:").classes("text-[11px] font-semibold uppercase tracking-wide text-slate-500 mr-0.5")
                    ui.button("New Harness", icon="note_add", on_click=self._start_empty_new_harness).props("unelevated outline size=sm color=primary").classes("h-8 px-2.5 text-xs font-semibold").tooltip("Start an empty new harness draft in the builder")
                    ui.button("New from Template", icon="content_copy", on_click=lambda: self.open_new_from_template_dialog(open_builder=False)).props("unelevated outline size=sm color=accent").classes("h-8 px-2.5 text-xs font-semibold").tooltip("Populate a new draft from a template")
                    ui.button("Revert", icon="undo", on_click=self.discard_draft_changes).props("flat dense size=sm color=slate").classes("h-8 px-2 text-xs font-semibold").tooltip("Discard unsaved draft edits and reload the saved drawing")

                with ui.row().classes("items-center gap-1.5 px-2.5 py-1 rounded border border-sky-200 bg-sky-50/70"):
                    ui.label("Preview:").classes("text-[11px] font-semibold uppercase tracking-wide text-sky-800 mr-0.5")
                    ui.button("Preview", icon="visibility", on_click=self._open_draft_preview_modal).props("unelevated size=sm color=secondary").classes("h-8 px-2.5 text-xs font-semibold").tooltip("Preview Manufacturing Overview for the current builder draft")
                    ui.button("Preview ATR", icon="fact_check", on_click=self._open_draft_atr_preview_modal).props("unelevated size=sm color=accent").classes("h-8 px-2.5 text-xs font-semibold").tooltip("Preview Continuity Acceptance Test Report (ATR) for the current builder draft")
                    ui.button("Export ZIP", icon="folder_zip", on_click=self.download_draft_artifacts_zip).props("unelevated outline size=sm color=teal").classes("h-8 px-2.5 text-xs font-semibold").tooltip("Download a ZIP bundle (SVG, Overview HTML, ATR HTML, BOM CSV) for the current builder draft")
                    if self.state.caps.can_attach_images:
                        ui.button(
                            "Attach Image",
                            icon="add_photo_alternate",
                            on_click=lambda: self._invoke_source_drawing_action(self.on_attach_image, "attaching images"),
                        ).props("unelevated outline size=sm color=primary").classes("h-8 px-2.5 text-xs font-semibold").tooltip("Attach or update a reference picture on the saved drawing")
                    if self.state.caps.can_change_status:
                        ui.button(
                            "Change Status",
                            icon="published_with_changes",
                            on_click=lambda: self._invoke_source_drawing_action(self.on_change_status, "changing status"),
                        ).props("unelevated outline size=sm color=accent").classes("h-8 px-2.5 text-xs font-semibold").tooltip("Change the status (draft / review / released / rejected) of the saved drawing")

                with ui.card().classes("px-2.5 py-1 border border-emerald-300 bg-emerald-50 shadow-none").props("flat bordered"):
                    with ui.row().classes("items-center gap-1.5"):
                        ui.label("Save:").classes("text-[11px] font-semibold uppercase tracking-wide text-emerald-800 mr-0.5")
                        ui.button("Save as New Drawing", icon="save_as", on_click=self.prompt_save_new_drawing_modal).props("unelevated size=sm color=positive").classes("h-8 px-2.5 text-xs font-semibold").tooltip("Save the current draft as a brand-new drawing")
                        ui.button("Save as New Revision", icon="library_add", on_click=self.prompt_new_revision_modal).props("unelevated size=sm color=primary").classes("h-8 px-2.5 text-xs font-semibold").tooltip("Save the current draft as a new revision without overwriting the original drawing")

    def _build_metadata_fields(self) -> None:
        with ui.row().classes("w-full items-center gap-2 flex-wrap"):
            self.title_inp = ui.input("Title").classes("flex-1 min-w-44").props("dense outlined")
            self.cat1_sel = ui.select(CAT_L1_OPTIONS, label="Type", value="Standard").classes("w-36").props("dense outlined")
            self.cat2_sel = ui.select(CAT_L2_OPTIONS, label="Stage", value="Production").classes("w-44").props("dense outlined")
            self.len_inp = (
                ui.number("Overall Length (m)", step=0.05, min=0.01, format="%.2f")
                .classes("w-36")
                .props("dense outlined")
                .tooltip("Overall nominal harness length in meters (adjustable independently of wire lengths)")
            )
            self.tol_inp = (
                ui.number("Length Tol (±m)", step=0.01, min=0.0, format="%.3f")
                .classes("w-32")
                .props("dense outlined")
                .tooltip("Length tolerance in meters (defaults to 10% of overall length)")
            )
            self.hide_nc_pins_sw = (
                ui.switch("Hide unconnected pins", value=False)
                .props("dense")
                .tooltip("Omit unconnected (NC) connector pins from the SVG wiring diagram")
            )

        with ui.row().classes("w-full items-center gap-2 flex-wrap"):
            self.dwg_rev_inp = ui.input("Drawing / Rev").classes("w-52 font-mono").props("dense outlined readonly bg-color=grey-2").tooltip("Auto-generated Drawing No & Revision (read-only)")
            self.renderer_sel = (
                ui.select(list_diagram_renderers(), label="Renderer", value=DEFAULT_DIAGRAM_RENDERER)
                .classes("w-48")
                .props("dense outlined")
                .tooltip("Diagram renderer saved with this drawing")
            )
            self.legacy_pn_inp = (
                ui.input("Legacy Part / Drawing No", placeholder="e.g. OLD-CAB-0042")
                .classes("flex-1 min-w-72 font-mono")
                .props("dense outlined clearable")
                .tooltip("Optional legacy part or drawing number for cross-reference and search")
            )
            self.external_link_inp = (
                ui.input("Link", placeholder="e.g. STD-PROD-1000 or https://...")
                .classes("w-56 font-mono")
                .props("dense outlined clearable")
                .tooltip(f"Optional external link or relative path (default base URL: {get_external_link_base_url()})")
            )

        self.title_inp.on_value_change(self._on_meta_field_edit)
        self.renderer_sel.on_value_change(self._on_meta_field_edit)
        self.legacy_pn_inp.on_value_change(self._on_meta_field_edit)
        self.external_link_inp.on_value_change(self._on_meta_field_edit)
        self.len_inp.on_value_change(self._on_overall_len_edit)
        self.tol_inp.on_value_change(self._on_meta_field_edit)
        self.hide_nc_pins_sw.on_value_change(self._on_meta_field_edit)
        self.cat1_sel.on_value_change(self._on_builder_type_stage_change)
        self.cat2_sel.on_value_change(self._on_builder_type_stage_change)

    def _build_notes_section(self) -> None:
        with ui.column().classes("w-full gap-1 pt-1"):
            with ui.row().classes("w-full items-center justify-between"):
                ui.label("Manufacturing & Assembly Notes").classes("font-bold text-xs uppercase tracking-wider text-slate-600")
                self.notes_preview_toggle = ui.switch("Markdown Preview", value=False).props("dense")
            self.notes_editor = ui.textarea(
                placeholder="Enter manufacturing & assembly notes (Markdown supported)..."
            ).classes("w-full").props("dense outlined rows=4")
            self.notes_md_preview = ui.markdown("", extras=MARKDOWN2_EXTRAS, sanitize=True).classes("w-full min-h-24 p-2.5 rounded border border-slate-200 bg-slate-50 text-xs")
            self.notes_md_preview.set_visibility(False)
            self.notes_preview_toggle.on_value_change(self._sync_notes_preview)
            self.notes_editor.on_value_change(self._on_notes_edit)

    def _invoke_source_drawing_action(self, action_fn: Callable[..., None], action_desc: str) -> None:
        draft_now = self._ensure_draft_loaded()
        src_id = draft_now.source_harness_id if draft_now is not None else None
        if src_id is None:
            ui.notify(f"Save this draft as a drawing first before {action_desc}.", type="warning")
            return
        action_fn(int(src_id))

    def _ensure_draft_loaded(self) -> DraftHarness | None:
        """Ensure an existing state.harness_id is snapshotted into state.draft_harness before any read/edit."""
        if self.state.draft_harness is not None:
            return self.state.draft_harness
        if self.state.harness_id is not None:
            loaded = self.repo.load_bundle(int(self.state.harness_id))
            if loaded is not None:
                self.state.draft_harness = bundle_to_draft(loaded)
                return self.state.draft_harness
        return None

    def _get_draft(self) -> DraftHarness:
        draft = self._ensure_draft_loaded()
        if draft is None:
            cat1_now = normalize_cat_l1(str(self.cat1_sel.value or HarnessType.STANDARD.value))
            cat2_now = normalize_cat_l2(str(self.cat2_sel.value or HarnessStage.PRODUCTION.value))
            init_len = float(self.len_inp.value if self.len_inp.value is not None else 0.50)
            draft = make_empty_draft(
                dwg_no=str(self.state.dwg_no or next_dwg_for_type(self.repo, cat1_now, cat2_now)),
                rev=str(self.state.rev or DEFAULT_REV),
                cat_l1=cat1_now,
                cat_l2=cat2_now,
                length_m=init_len,
                tol_m=float(self.tol_inp.value) if self.tol_inp.value is not None else None,
                title=str(self.title_inp.value or "").strip(),
                legacy_pn=str(self.legacy_pn_inp.value or "").strip(),
                external_link=str(self.external_link_inp.value or "").strip(),
                notes=str(self.notes_editor.value or "").strip(),
                hide_unconnected_pins=bool(self.hide_nc_pins_sw.value),
                diagram_renderer=normalize_diagram_renderer(self.renderer_sel.value),
            )
            self.state.draft_harness = draft
        return draft

    def _notes_text(self) -> str:
        return str(self.notes_editor.value or "").strip()

    def _sync_draft_meta_from_inputs(self) -> None:
        if self.state.draft_harness is None:
            return
        h = self.state.draft_harness.bundle.harness
        h.dwg_no = str(self.state.dwg_no or h.dwg_no or "").strip()
        h.title = str(self.title_inp.value or "").strip()
        h.rev = str(self.state.rev or h.rev or DEFAULT_REV).strip()
        h.legacy_pn = str(self.legacy_pn_inp.value or "").strip()
        h.external_link = str(self.external_link_inp.value or "").strip()
        h.cat_l1 = normalize_cat_l1(str(self.cat1_sel.value or h.cat_l1 or HarnessType.STANDARD.value))
        h.cat_l2 = normalize_cat_l2(str(self.cat2_sel.value or h.cat_l2 or HarnessStage.PRODUCTION.value))
        try:
            parsed_len = round(float(self.len_inp.value), 4) if self.len_inp.value is not None and str(self.len_inp.value).strip() != "" else None
        except (TypeError, ValueError):
            parsed_len = None
        eff_len = parsed_len if (parsed_len is not None and parsed_len > 0) else float(h.length_m or 0.50)
        h.length_m = eff_len
        try:
            parsed_tol = float(self.tol_inp.value) if self.tol_inp.value is not None and str(self.tol_inp.value).strip() != "" else None
        except (TypeError, ValueError):
            parsed_tol = None
        h.tol_m = parsed_tol if (parsed_tol is not None and parsed_tol >= 0) else default_length_tolerance_m(eff_len)
        h.notes = self._notes_text()
        h.hide_unconnected_pins = bool(self.hide_nc_pins_sw.value)
        h.diagram_renderer = normalize_diagram_renderer(self.renderer_sel.value)

    def _update_stage_badge(self, draft: DraftHarness | None) -> None:
        if draft is None:
            self.stage_status_badge.text = "No Drawing Loaded"
            self.stage_status_badge.props("color=slate")
            return
        src_id = draft.source_harness_id
        h = draft.bundle.harness
        dwg_lbl = format_drawing_rev_label(h.dwg_no, h.rev)
        if draft.dirty:
            self.stage_status_badge.text = (
                "Modified Draft (Unsaved — Original Preserved)"
                if src_id is not None
                else "New Draft (Unsaved)"
            )
            self.stage_status_badge.props("color=warning")
        elif src_id is not None:
            self.stage_status_badge.text = f"Draft Copy of {dwg_lbl}"
            self.stage_status_badge.props("color=slate")
        else:
            self.stage_status_badge.text = "New Empty Draft (Unsaved)"
            self.stage_status_badge.props("color=accent")

    def _mark_draft_dirty(self) -> None:
        if self.state.draft_harness is not None:
            self.state.draft_harness.dirty = True
            self._update_stage_badge(self.state.draft_harness)

    def _current_bundle(self) -> HarnessBundle | None:
        draft = self._ensure_draft_loaded()
        return draft.bundle if draft is not None else None

    def _set_builder_dwg_rev(self, dwg_val: str, rev_val: str) -> None:
        clean_d = str(dwg_val or "").strip()
        clean_r = str(rev_val or "").strip()
        self.state.dwg_no = clean_d
        self.state.rev = clean_r
        self.dwg_rev_inp.value = format_drawing_rev_label(clean_d, clean_r)

    def _apply_preview_visibility(self, show_prev: bool) -> None:
        self.notes_md_preview.content = self._notes_text()
        self.notes_editor.set_visibility(not show_prev)
        self.notes_md_preview.set_visibility(show_prev)

    def _sync_notes_preview(self, e: Any = None) -> None:
        show_prev = bool(
            e.value if (e is not None and hasattr(e, "value")) else self.notes_preview_toggle.value
        )
        self._apply_preview_visibility(show_prev)
        if not self._loading_form:
            self._sync_draft_meta_from_inputs()

    def _on_meta_field_edit(self, _e: Any = None) -> None:
        if self._loading_form or self.state.draft_harness is None:
            return
        self._sync_draft_meta_from_inputs()
        self._mark_draft_dirty()

    def _on_notes_edit(self, _e: Any = None) -> None:
        if self._loading_form:
            return
        self._apply_preview_visibility(bool(self.notes_preview_toggle.value))
        self._on_meta_field_edit()

    def _on_overall_len_edit(self, e: Any = None) -> None:
        if self._loading_form or self.state.draft_harness is None:
            return
        raw_len = getattr(e, "value", None) if e is not None else self.len_inp.value
        if raw_len is None or str(raw_len).strip() == "":
            return
        try:
            new_len = round(float(raw_len), 4)
        except (TypeError, ValueError):
            return
        if new_len <= 0:
            return
        h = self.state.draft_harness.bundle.harness
        prev_len = float(h.length_m or new_len)
        prev_tol = float(h.tol_m)
        was_default_tol = abs(prev_tol - default_length_tolerance_m(prev_len)) < 1e-4
        if was_default_tol:
            self._loading_form = True
            try:
                self.tol_inp.value = default_length_tolerance_m(new_len)
            finally:
                self._loading_form = False
        self._on_meta_field_edit()

    def _resolve_revision_target(
        self,
        base_h: Harness,
        cat_l1: str,
        cat_l2: str,
    ) -> tuple[str, bool, str | None]:
        """Compute (clean_base_dwg, same_base, fallback_rev) consistently for preview, modal, and commit.

        Changing Type or Stage allocates the lowest unused global sequence number instead of copying
        the source drawing's sequence number across prefixes.
        """
        norm_t = HarnessType.parse(cat_l1)
        norm_s = HarnessStage.parse(cat_l2)
        same_base = (
            norm_t == HarnessType.parse(base_h.cat_l1)
            and norm_s == HarnessStage.parse(base_h.cat_l2)
        )
        if same_base:
            return strip_revision_suffix(base_h.dwg_no), True, base_h.rev
        return next_dwg_for_type(self.repo, norm_t, norm_s), False, None

    def _on_builder_type_stage_change(self, _e: Any = None) -> None:
        if self._loading_form:
            return
        chosen_t = normalize_cat_l1(str(self.cat1_sel.value or HarnessType.STANDARD.value))
        chosen_s = normalize_cat_l2(str(self.cat2_sel.value or HarnessStage.PRODUCTION.value))
        draft = self.state.draft_harness
        src_bundle = (
            self.repo.load_bundle(int(draft.source_harness_id))
            if (draft is not None and draft.source_harness_id is not None)
            else None
        )
        if src_bundle is not None:
            base_h = src_bundle.harness
            clean_base, same_base, _fb = self._resolve_revision_target(base_h, chosen_t, chosen_s)
            if same_base:
                next_r = normalize_alpha_revision(base_h.rev)
                next_d = base_h.dwg_no
            else:
                next_r = DEFAULT_REV
                next_d = clean_base
        else:
            next_d = next_dwg_for_type(self.repo, chosen_t, chosen_s)
            next_r = DEFAULT_REV
        self._set_builder_dwg_rev(next_d, next_r)
        if draft is not None:
            h = draft.bundle.harness
            h.cat_l1 = chosen_t
            h.cat_l2 = chosen_s
            h.dwg_no = next_d
            h.rev = next_r
            self._mark_draft_dirty()

    def _refresh_validation_banner(
        self,
        bundle: HarnessBundle,
        conns_by_id: dict[int, Any],
        wires_by_id: dict[int, Any],
    ) -> set[int]:
        issues = validate_harness_bundle(bundle, conns_by_id, wires_by_id)
        errors = [i for i in issues if i.severity == ValidationSeverity.ERROR]
        error_seqs = {i.seq for i in issues if i.severity == ValidationSeverity.ERROR and i.seq is not None}
        if not issues:
            self.set_validation_pill("0 issues", "positive")
        else:
            self.set_validation_pill(
                f"{len(errors)} err / {len(issues) - len(errors)} warn",
                "negative" if errors else "warning",
            )
        with self.validation_box:
            self.validation_box.clear()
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

    def _apply_draft_mutation(self, mutate_fn: Callable[[DraftHarness], None], status_msg: str) -> None:
        self._sync_draft_meta_from_inputs()
        draft = self._get_draft()
        mutate_fn(draft)
        self._mark_draft_dirty()
        self.set_status(status_msg)
        self.refresh_all(reload_form_fields=False)

    def _commit_endpoint_rename(self, ep_obj: HarnessEndpoint, inp_el: Any) -> None:
        raw_new = str(inp_el.value or "").strip()
        if not raw_new or not re.match(r"^[A-Za-z0-9_.-]+$", raw_new):
            ui.notify("Connector name must be non-empty alphanumeric (letters, digits, _, -, .).", type="warning")
            inp_el.value = ep_obj.designator
            return
        if raw_new == ep_obj.designator:
            return
        cur_b = self._current_bundle()
        existing_desigs = {x.designator for x in (cur_b.endpoints if cur_b else []) if x.designator != ep_obj.designator}
        if raw_new in existing_desigs:
            ui.notify(f"Connector '{raw_new}' already exists in this harness.", type="warning")
            inp_el.value = ep_obj.designator
            return

        old_desig = ep_obj.designator

        def _do_rename(draft: DraftHarness) -> None:
            for d_ep in draft.bundle.endpoints:
                if d_ep.designator == old_desig:
                    d_ep.designator = raw_new
            for cn in draft.bundle.connections:
                if cn.from_endpoint == old_desig:
                    cn.from_endpoint = raw_new
                if cn.to_endpoint == old_desig:
                    cn.to_endpoint = raw_new

        self._apply_draft_mutation(_do_rename, f"Renamed {old_desig} -> {raw_new} (unsaved draft)")

    def _change_endpoint_role(self, ep_obj: HarnessEndpoint, e: Any) -> None:
        if e.value is None:
            return
        new_role = str(e.value)
        if new_role == ep_obj.role.value:
            return

        def _set_role(draft: DraftHarness) -> None:
            for d_ep in draft.bundle.endpoints:
                if d_ep.designator == ep_obj.designator:
                    d_ep.role = EndpointRole(new_role)

        self._apply_draft_mutation(_set_role, f"{ep_obj.designator} role -> {new_role} (unsaved draft)")

    def _change_endpoint_connector(self, ep_obj: HarnessEndpoint, conns_by_id: dict[int, Any], e: Any) -> None:
        if e.value is None:
            return
        cid = int(e.value)
        if cid not in conns_by_id or cid == ep_obj.connector_id:
            return

        def _set_conn(draft: DraftHarness) -> None:
            for d_ep in draft.bundle.endpoints:
                if d_ep.designator == ep_obj.designator:
                    d_ep.connector_id = cid

        self._apply_draft_mutation(_set_conn, f"Updated {ep_obj.designator} (unsaved draft)")

    def _remove_endpoint(self, designator: str) -> None:
        def _do_remove(draft: DraftHarness) -> None:
            draft.bundle.endpoints = [
                d_ep for d_ep in draft.bundle.endpoints if d_ep.designator != designator
            ]
            draft.bundle.connections = [
                cn for cn in draft.bundle.connections
                if cn.from_endpoint != designator and cn.to_endpoint != designator
            ]
            reindex_draft_connections(draft)

        self._apply_draft_mutation(_do_remove, f"Removed {designator} (unsaved draft)")

    def _render_endpoint_selectors(self, bundle: HarnessBundle, conns_by_id: dict[int, Any]) -> None:
        self.endpoints_container.clear()
        with self.endpoints_container:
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
                    desig_inp.on("blur", lambda _e=None, ep_obj=ep, inp_el=desig_inp: self._commit_endpoint_rename(ep_obj, inp_el))
                    desig_inp.on("keydown.enter", lambda _e=None, ep_obj=ep, inp_el=desig_inp: self._commit_endpoint_rename(ep_obj, inp_el))

                    role_sel = (
                        ui.select({r.value: r.value for r in EndpointRole}, value=ep.role.value)
                        .classes("w-24")
                        .props("dense outlined")
                        .tooltip("Topological & default-wiring role: source (left/origin), branch (intermediate tap), endpoint (terminal)")
                    )
                    sel_ep = ui.select(
                        self.state.conn_options,
                        value=ep.connector_id if ep.connector_id in self.state.conn_options else None,
                        with_input=True,
                    ).classes("flex-1 min-w-40").props("dense outlined")

                    role_sel.on_value_change(lambda e, ep_obj=ep: self._change_endpoint_role(ep_obj, e))
                    sel_ep.on_value_change(lambda e, ep_obj=ep: self._change_endpoint_connector(ep_obj, conns_by_id, e))

                    if len(bundle.endpoints) > 1:
                        ui.button(
                            icon="close",
                            on_click=lambda _e=None, desig=ep.designator: self._remove_endpoint(desig),
                        ).props("flat dense round size=xs color=negative").tooltip(f"Remove {ep.designator}")

    def _save_cable_wire(self, cab_obj: HarnessCable, w_el: Any, e: Any = None) -> None:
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

        self._apply_draft_mutation(_set_wire, f"Updated wire {cab_obj.cable_key} (unsaved draft)")

    def _save_cable_length(self, cab_key: str, l_el: Any, e: Any = None) -> None:
        raw_len = getattr(e, "value", None) if e is not None else l_el.value
        if raw_len is None or str(raw_len).strip() == "":
            return
        try:
            new_l = round(float(raw_len), 4)
        except (TypeError, ValueError):
            return
        if new_l <= 0:
            return
        draft = self._get_draft()
        target_cab = next((c for c in draft.bundle.cables if c.cable_key == cab_key), None)
        if target_cab is None:
            return
        cur_l = float(target_cab.length_m if target_cab.length_m is not None else draft.bundle.harness.length_m)
        if abs(new_l - cur_l) < 1e-6:
            return
        self._sync_draft_meta_from_inputs()
        target_cab.length_m = new_l
        self._mark_draft_dirty()
        self.set_status(f"Updated {cab_key} length -> {new_l:.2f} m (unsaved draft)")

    def _remove_cable(self, removed_key: str) -> None:
        def _do_del(draft: DraftHarness) -> None:
            draft.bundle.cables = [c for c in draft.bundle.cables if c.cable_key != removed_key]
            for cn in draft.bundle.connections:
                if cn.cable_key == removed_key:
                    cn.cable_key = ""
                    cn.cable_core = ""

        self._apply_draft_mutation(_do_del, f"Removed wire {removed_key} (unsaved draft)")

    def _render_cable_selectors(self, bundle: HarnessBundle) -> None:
        self.cables_container.clear()
        with self.cables_container:
            if not bundle.cables:
                ui.label("No wires assigned. Click 'Add Wire' to add one.").classes("text-xs text-slate-400 italic")
            for cab in sorted(bundle.cables, key=lambda w: (w.sort_order, w.id or 0)):
                eff_cab_len = float(cab.length_m if (cab.length_m is not None and cab.length_m > 0) else bundle.harness.length_m)
                with ui.row().classes("w-full items-center gap-1.5 px-2 py-1 rounded border bg-white border-slate-200 text-xs flex-wrap"):
                    ui.badge(cab.cable_key, color="primary").props("outline")
                    sel_w = ui.select(
                        self.state.wire_options,
                        value=cab.wire_id if cab.wire_id in self.state.wire_options else None,
                        with_input=True,
                    ).classes("flex-1 min-w-44").props("dense outlined")
                    len_w = ui.number(
                        "Length (m)",
                        value=eff_cab_len,
                        step=0.05,
                        min=0.01,
                        format="%.2f",
                    ).classes("w-28").props("dense outlined")

                    sel_w.on_value_change(lambda e=None, cab_obj=cab, w_el=sel_w: self._save_cable_wire(cab_obj, w_el, e))
                    len_w.on_value_change(lambda e=None, cab_key=cab.cable_key, l_el=len_w: self._save_cable_length(cab_key, l_el, e))
                    ui.button(
                        icon="close",
                        on_click=lambda _e=None, cab_key=cab.cable_key: self._remove_cable(cab_key),
                    ).props("flat dense round size=xs color=negative").tooltip(f"Remove {cab.cable_key}")

    def refresh_all(self, reload_form_fields: bool = False) -> None:
        conns_by_id, wires_by_id = load_catalog_maps(self.db_path, include_blobs=False)
        bundle = self._current_bundle()
        if bundle is None:
            self.endpoints_container.clear()
            self.cables_container.clear()
            self.pin_table.render_empty()
            self.validation_box.clear()
            self.set_validation_pill("0 issues", "positive")
            self._update_stage_badge(None)
            if reload_form_fields:
                self._loading_form = True
                try:
                    set_select_options(self.renderer_sel, list_diagram_renderers(), value=DEFAULT_DIAGRAM_RENDERER)
                finally:
                    self._loading_form = False
            self.on_harnesses_changed()
            return

        self._update_stage_badge(self.state.draft_harness)
        self._render_endpoint_selectors(bundle, conns_by_id)
        self._render_cable_selectors(bundle)
        self.pin_table.sync_quick_add(bundle, conns_by_id, wires_by_id)

        if reload_form_fields:
            self._loading_form = True
            try:
                self._set_builder_dwg_rev(bundle.harness.dwg_no, bundle.harness.rev)
                self.title_inp.value = bundle.harness.title
                self.legacy_pn_inp.value = bundle.harness.legacy_pn or ""
                self.external_link_inp.value = bundle.harness.external_link or ""
                self.cat1_sel.value = normalize_cat_l1(bundle.harness.cat_l1)
                self.cat2_sel.value = normalize_cat_l2(bundle.harness.cat_l2)
                self.len_inp.value = bundle.harness.length_m
                self.tol_inp.value = bundle.harness.tol_m
                self.hide_nc_pins_sw.value = bool(bundle.harness.hide_unconnected_pins)
                renderer_opts = list_diagram_renderers()
                eff_renderer = normalize_diagram_renderer(bundle.harness.diagram_renderer)
                if eff_renderer not in renderer_opts:
                    renderer_opts[eff_renderer] = f"{eff_renderer} (unavailable → Built-in)"
                set_select_options(self.renderer_sel, renderer_opts, value=eff_renderer)
                self.notes_editor.value = bundle.harness.notes or ""
                self._apply_preview_visibility(bool(self.notes_preview_toggle.value))
            finally:
                self._loading_form = False

        error_seqs = self._refresh_validation_banner(bundle, conns_by_id, wires_by_id)
        self.pin_table.render_rows(bundle, conns_by_id, wires_by_id, error_seqs)
        self.on_harnesses_changed()

    def load_harness_as_draft(self, harness_id: int) -> bool:
        """Load a persisted drawing into the Builder as a safe in-memory draft copy."""
        loaded = self.repo.load_bundle(int(harness_id))
        if loaded is None:
            return False
        self.state.harness_id = int(harness_id)
        self.state.draft_harness = bundle_to_draft(loaded)
        self.refresh_all(reload_form_fields=True)
        return True

    def discard_draft_changes(self) -> bool:
        """Discard unsaved draft edits and reload the source drawing (or clear empty draft)."""
        draft = self.state.draft_harness
        src_id = draft.source_harness_id if draft is not None else self.state.harness_id
        if src_id is not None:
            ok = self.load_harness_as_draft(int(src_id))
            if ok:
                self.set_status("Reverted unsaved draft changes")
                ui.notify("Reverted unsaved draft changes", type="info")
            return ok
        self._start_empty_new_harness()
        return True

    def add_extra_endpoint(self) -> None:
        bundle = self._current_bundle()
        if not bundle:
            return
        if not self.state.conn_options:
            ui.notify("Create a connector in the Connectors tab first.", type="warning")
            return
        existing = {e.designator for e in bundle.endpoints}
        n = len(bundle.endpoints) + 1
        while f"X{n}" in existing:
            n += 1
        desig = f"X{n}"
        cid = next(iter(self.state.conn_options))

        def _do_add(draft: DraftHarness) -> None:
            draft.bundle.endpoints.append(
                HarnessEndpoint(
                    harness_id=draft.bundle.harness.id or 0,
                    designator=desig,
                    connector_id=cid,
                    role=EndpointRole.SOURCE if not draft.bundle.endpoints else EndpointRole.BRANCH,
                    sort_order=n,
                )
            )

        self._apply_draft_mutation(_do_add, f"Added connector {desig} (unsaved draft)")
        ui.notify(f"Added connector {desig}", type="positive")

    def add_cable(self) -> None:
        bundle = self._current_bundle()
        if not bundle:
            return
        if not self.state.wire_options:
            ui.notify("Create a wire spec in the Wires tab first.", type="warning")
            return
        existing = {c.cable_key for c in bundle.cables}
        n = len(bundle.cables) + 1
        while f"W{n}" in existing:
            n += 1
        ckey = f"W{n}"
        wid = next(iter(self.state.wire_options))

        def _do_add(draft: DraftHarness) -> None:
            draft.bundle.cables.append(
                HarnessCable(
                    harness_id=draft.bundle.harness.id or 0,
                    cable_key=ckey,
                    wire_id=wid,
                    length_m=float(draft.bundle.harness.length_m),
                    sort_order=n,
                )
            )

        self._apply_draft_mutation(_do_add, f"Added cable {ckey} (unsaved draft)")
        ui.notify(f"Added cable {ckey}", type="positive")

    def _start_empty_new_harness(
        self,
        *,
        cat_l1: str = HarnessType.STANDARD.value,
        cat_l2: str = HarnessStage.PRODUCTION.value,
        length_m: float = 0.50,
    ) -> None:
        norm_cat1 = normalize_cat_l1(cat_l1)
        norm_cat2 = normalize_cat_l2(cat_l2)
        dwg = next_dwg_for_type(self.repo, norm_cat1, norm_cat2)
        rev = DEFAULT_REV
        self.state.draft_harness = make_empty_draft(
            dwg_no=dwg, rev=rev, cat_l1=norm_cat1, cat_l2=norm_cat2, length_m=length_m
        )
        self.set_status(f"Started empty new harness draft ({format_drawing_rev_label(dwg, rev)})")
        self.refresh_all(reload_form_fields=True)

    def _populate_builder_from_template(self, template_id: int) -> bool:
        tpl_bundle = self.repo.load_bundle(int(template_id))
        if tpl_bundle is None:
            ui.notify("Selected template could not be loaded.", type="negative")
            return False
        norm_cat1 = "Standard"
        norm_cat2 = normalize_cat_l2(tpl_bundle.harness.cat_l2)
        dwg = next_dwg_for_type(self.repo, norm_cat1, norm_cat2)
        rev = DEFAULT_REV
        self.state.draft_harness = template_bundle_to_draft(
            tpl_bundle, dwg_no=dwg, rev=rev, cat_l1=norm_cat1, cat_l2=norm_cat2
        )
        self.set_status(
            f"Populated builder draft from template {format_drawing_rev_label(tpl_bundle.harness.dwg_no, tpl_bundle.harness.rev)} -> {format_drawing_rev_label(dwg, rev)}"
        )
        self.refresh_all(reload_form_fields=True)
        self.stage_status_badge.text = f"From Template: {tpl_bundle.harness.dwg_no} (Unsaved Draft)"
        self.stage_status_badge.props("color=accent")
        return True

    def create_new_harness(
        self,
        *,
        cat_l1: str = "Standard",
        cat_l2: str = HarnessStage.PRODUCTION.value,
        length_m: float = 0.50,
        template_id: int | None = None,
        open_builder: bool = True,
    ) -> bool:
        if template_id is not None:
            ok = self._populate_builder_from_template(int(template_id))
            if ok and open_builder:
                self.top_tabs.value = self.tab_builder
            return ok
        self._start_empty_new_harness(cat_l1=cat_l1, cat_l2=cat_l2, length_m=length_m)
        if open_builder:
            self.top_tabs.value = self.tab_builder
        return True

    def open_new_harness_dialog(self, *, open_builder: bool = True) -> None:
        self._start_empty_new_harness()
        if open_builder:
            self.top_tabs.value = self.tab_builder

    def open_new_from_template_dialog(self, *, open_builder: bool = True) -> None:
        all_h = self.repo.list_harnesses()
        tpl_opts = {
            int(h.id): f"{format_drawing_rev_label(h.dwg_no, h.rev)} — {h.title}"
            for h in all_h
            if h.id is not None and is_template_cat_or_dwg(h.cat_l1, h.dwg_no)
        }
        if not tpl_opts:
            ui.notify("No template harnesses available. Save a harness with Type = 'Template' first.", type="warning")
            return
        self.tpl_dlg.clear()
        with self.tpl_dlg, ui.card().classes("w-[28rem] max-w-full p-4 gap-3"):
            ui.label("Populate Builder from Template").classes("text-base font-bold text-slate-800")
            tpl_sel = ui.select(tpl_opts, label="Select Template", value=next(iter(tpl_opts))).classes("w-full").props("dense outlined")

            def _apply_tpl() -> None:
                if tpl_sel.value is not None:
                    chosen_id = int(tpl_sel.value)
                    self.tpl_dlg.close()
                    ok = self._populate_builder_from_template(chosen_id)
                    if ok and open_builder:
                        self.top_tabs.value = self.tab_builder

            with ui.row().classes("w-full justify-end gap-2 pt-1"):
                ui.button("Cancel", on_click=self.tpl_dlg.close).props("flat dense color=secondary")
                ui.button("Populate Builder", icon="content_copy", on_click=_apply_tpl).props("dense color=primary")
        self.tpl_dlg.open()

    def _persist_draft_as_new_row(
        self,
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
        allocate_new_dwg: bool = False,
        revision_base_dwg: str | None = None,
        revision_fallback_rev: str | None = None,
    ) -> tuple[int, str, str]:
        """Atomically persist the full in-memory DraftHarness as a brand-new SQLite row."""
        dh = draft.bundle.harness
        new_harness = Harness(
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
            diagram_renderer=normalize_diagram_renderer(dh.diagram_renderer),
        )
        return self.repo.create_bundle(
            new_harness,
            draft.bundle.endpoints,
            draft.bundle.cables,
            draft.bundle.connections,
            copy_images_from_id=copy_image_from_id,
            allocate_new_dwg=allocate_new_dwg,
            revision_base_dwg=revision_base_dwg,
            revision_fallback_rev=revision_fallback_rev,
        )

    def commit_new_revision(self) -> int | None:
        self._sync_draft_meta_from_inputs()
        draft = self._ensure_draft_loaded()
        src_id = draft.source_harness_id if draft is not None else None
        if src_id is None:
            return self.save_builder_as_new_drawing()
        src_bundle = self.repo.load_bundle(int(src_id))
        if src_bundle is None:
            return None
        assert draft is not None

        base_h = src_bundle.harness
        dh = draft.bundle.harness
        norm_cat1 = normalize_cat_l1(str(self.cat1_sel.value or dh.cat_l1 or base_h.cat_l1))
        norm_cat2 = normalize_cat_l2(str(self.cat2_sel.value or dh.cat_l2 or base_h.cat_l2))
        entered_title = (str(self.title_inp.value or "") or dh.title or base_h.title).strip() or base_h.title
        entered_len = float(dh.length_m or base_h.length_m)
        clean_base_dwg, same_base, fallback_rev = self._resolve_revision_target(
            base_h, norm_cat1, norm_cat2
        )
        notes_val = dh.notes

        try:
            new_hid, final_dwg, final_rev = self._persist_draft_as_new_row(
                draft=draft,
                dwg_no="",
                title=entered_title,
                rev="" if same_base else DEFAULT_REV,
                cat_l1=norm_cat1,
                cat_l2=norm_cat2,
                length_m=entered_len,
                notes=notes_val,
                copy_image_from_id=int(src_id),
                allocate_new_dwg=not same_base,
                revision_base_dwg=clean_base_dwg if same_base else None,
                revision_fallback_rev=fallback_rev if same_base else None,
            )
        except ValueError as exc:
            ui.notify(str(exc), type="negative")
            return None
        self.load_harness_as_draft(new_hid)
        self.stage_status_badge.text = f"Rev {final_rev} Saved (Original Preserved)"
        self.stage_status_badge.props("color=primary")
        logger.info("harness.revision.created id=%s dwg=%s source_id=%s", new_hid, format_drawing_rev_label(final_dwg, final_rev), src_id)
        msg = f"Created new revision {format_drawing_rev_label(final_dwg, final_rev)}; original drawing preserved"
        self.set_status(msg)
        ui.notify(msg, type="positive")
        return new_hid

    def _attach_source_images(self, bundle: HarnessBundle) -> None:
        if self.state.draft_harness is not None and self.state.draft_harness.source_harness_id is not None:
            src_b = self.repo.load_bundle(int(self.state.draft_harness.source_harness_id))
            if src_b is not None:
                bundle.images = list(src_b.images)
                bundle.harness.image_count = len(src_b.images)

    def _render_and_open_draft_report(self, *, kind: str, banner_text: str, toast_text: str) -> None:
        self._sync_draft_meta_from_inputs()
        bundle = self._current_bundle()
        if bundle is None:
            ui.notify("No harness data in builder to preview.", type="warning")
            return
        self._attach_source_images(bundle)
        conns_by_id, wires_by_id = load_catalog_maps(self.db_path)
        preview_url, _html = store_draft_preview(
            bundle, conns_by_id, wires_by_id, kind=kind, banner_text=banner_text
        )
        try:
            ui.run_javascript(f"window.open({json.dumps(preview_url)}, '_blank');")
        except (AttributeError, RuntimeError, TypeError):
            pass
        ui.notify(toast_text, type="positive")

    def download_draft_artifacts_zip(self) -> tuple[str, bytes] | None:
        self._sync_draft_meta_from_inputs()
        bundle = self._current_bundle()
        if bundle is None:
            ui.notify("No harness data in builder to export.", type="warning")
            return None
        conns_by_id, wires_by_id = load_catalog_maps(self.db_path)
        is_dirty_or_new = bool(
            self.state.draft_harness is not None
            and (self.state.draft_harness.dirty or self.state.draft_harness.source_harness_id is None)
        )
        banner = "DRAFT EXPORT — UNSAVED BUILDER STATE (NOT RELEASED)" if is_dirty_or_new else ""
        self._attach_source_images(bundle)
        zip_name, zip_bytes = build_harness_artifact_zip_bytes(
            bundle, conns_by_id, wires_by_id, draft_banner_text=banner
        )
        try:
            ui.download(zip_bytes, filename=zip_name)
        except (AttributeError, RuntimeError, TypeError):
            pass
        self.set_status(f"Exported artifact bundle {zip_name}")
        ui.notify(f"Downloaded {zip_name}", type="positive")
        return zip_name, zip_bytes

    def _open_draft_preview_modal(self) -> None:
        self._render_and_open_draft_report(
            kind="mfg",
            banner_text="DRAFT PREVIEW — UNSAVED DRAWING (NOT RELEASED)",
            toast_text="Opened draft Manufacturing Overview preview in new tab",
        )

    def _open_draft_atr_preview_modal(self) -> None:
        self._render_and_open_draft_report(
            kind="atr",
            banner_text="DRAFT ATR PREVIEW — UNSAVED DRAWING (NOT FOR PRODUCTION SIGN-OFF)",
            toast_text="Opened draft Continuity ATR preview in new tab",
        )

    def prompt_save_new_drawing_modal(self) -> None:
        bundle = self._current_bundle()
        norm_cat1 = normalize_cat_l1(str(self.cat1_sel.value or (bundle.harness.cat_l1 if bundle else HarnessType.STANDARD.value)))
        norm_cat2 = normalize_cat_l2(str(self.cat2_sel.value or (bundle.harness.cat_l2 if bundle else HarnessStage.PRODUCTION.value)))
        proposed_dwg = next_dwg_for_type(self.repo, norm_cat1, norm_cat2)
        open_confirm_modal(
            self.save_dlg,
            title="Confirm Save as New Drawing",
            body=(
                f"Save the current Harness Builder draft as a new drawing "
                f"({format_drawing_rev_label(proposed_dwg, DEFAULT_REV)}, Type: {norm_cat1}, Stage: {norm_cat2})?"
            ),
            confirm_label="Save as New Drawing",
            confirm_icon="save_as",
            confirm_color="positive",
            destructive=False,
            on_confirm=self.save_builder_as_new_drawing,
        )

    def prompt_new_revision_modal(self) -> None:
        draft = self._ensure_draft_loaded()
        src_id = draft.source_harness_id if draft is not None else None
        if src_id is None:
            ui.notify("Save this draft as a new drawing first before creating a revision.", type="warning")
            return
        src_bundle = self.repo.load_bundle(int(src_id))
        if src_bundle is None:
            ui.notify("Source drawing no longer exists; save as a new drawing instead.", type="warning")
            return
        base_h = src_bundle.harness
        clean_base_dwg, same_base, fallback_rev = self._resolve_revision_target(
            base_h,
            normalize_cat_l1(str(self.cat1_sel.value or base_h.cat_l1)),
            normalize_cat_l2(str(self.cat2_sel.value or base_h.cat_l2)),
        )
        if same_base:
            proposed_rev = self.repo.next_revision_for_base(clean_base_dwg, fallback_rev)
            proposed_dwg = f"{clean_base_dwg}-R{proposed_rev}"
        else:
            proposed_rev = DEFAULT_REV
            proposed_dwg = clean_base_dwg
        open_confirm_modal(
            self.confirm_dlg,
            title="Confirm Save as New Revision",
            body=(
                f"Are you sure you want to save {format_drawing_rev_label(proposed_dwg, proposed_rev)} from "
                f"{format_drawing_rev_label(base_h.dwg_no, base_h.rev)}? The existing revision will remain untouched."
            ),
            confirm_label="Save as New Revision",
            confirm_icon="library_add",
            confirm_color="primary",
            destructive=False,
            on_confirm=self.commit_new_revision,
        )

    def save_builder_as_new_drawing(self) -> int | None:
        self._sync_draft_meta_from_inputs()
        conns_by_id, wires_by_id = load_catalog_maps(self.db_path, include_blobs=False)
        draft = self._get_draft()
        dh = draft.bundle.harness
        norm_cat1 = normalize_cat_l1(str(self.cat1_sel.value or dh.cat_l1 or HarnessType.STANDARD.value))
        norm_cat2 = normalize_cat_l2(str(self.cat2_sel.value or dh.cat_l2 or HarnessStage.PRODUCTION.value))
        preview_dwg = next_dwg_for_type(self.repo, norm_cat1, norm_cat2)

        eff_len = float(dh.length_m or 0.50)
        inferred_title, inferred_rev = infer_title_and_rev(
            title=str(self.title_inp.value or ""),
            rev=DEFAULT_REV,
            dwg_no=preview_dwg,
            endpoints=draft.bundle.endpoints,
            cables=draft.bundle.cables,
            conns_by_id=conns_by_id,
            wires_by_id=wires_by_id,
            fallback_title=dh.title,
            fallback_rev=dh.rev or None,
        )
        notes_val = dh.notes

        try:
            new_hid, final_dwg, final_rev = self._persist_draft_as_new_row(
                draft=draft,
                dwg_no=preview_dwg,
                title=inferred_title,
                rev=inferred_rev,
                cat_l1=norm_cat1,
                cat_l2=norm_cat2,
                length_m=eff_len,
                notes=notes_val,
                copy_image_from_id=None,
                allocate_new_dwg=True,
            )
        except ValueError as exc:
            ui.notify(str(exc), type="negative")
            return None
        self.load_harness_as_draft(new_hid)
        self.stage_status_badge.text = f"Saved: {final_dwg}"
        self.stage_status_badge.props("color=positive")
        logger.info("harness.created id=%s dwg=%s type=%s stage=%s", new_hid, format_drawing_rev_label(final_dwg, final_rev), norm_cat1, norm_cat2)
        msg = f"Saved builder draft as new drawing {format_drawing_rev_label(final_dwg, final_rev)}"
        self.set_status(msg)
        ui.notify(msg, type="positive")
        return new_hid

    def open_active_in_builder(self) -> None:
        hid = self.get_selected_harness_id()
        if hid is None:
            ui.notify("Select a harness or template drawing first.", type="warning")
            return
        self.load_harness_as_draft(int(hid))
        self.top_tabs.value = self.tab_builder

    def to_controller(self) -> BuilderTabController:
        return BuilderTabController(
            refresh_all=self.refresh_all,
            refresh_signal_group_options=self.pin_table.refresh_signal_group_options,
            load_harness_as_draft=self.load_harness_as_draft,
            create_new_harness=self.create_new_harness,
            open_new_harness_dialog=self.open_new_harness_dialog,
            open_new_from_template_dialog=self.open_new_from_template_dialog,
            open_active_in_builder=self.open_active_in_builder,
            prompt_new_revision_modal=self.prompt_new_revision_modal,
            prompt_save_new_drawing_modal=self.prompt_save_new_drawing_modal,
            save_builder_as_new_drawing=self.save_builder_as_new_drawing,
            commit_new_revision=self.commit_new_revision,
            discard_draft_changes=self.discard_draft_changes,
            download_draft_artifacts_zip=self.download_draft_artifacts_zip,
            add_extra_endpoint=self.add_extra_endpoint,
            add_loop_row=self.pin_table.add_loop_row,
            set_row_resistor=self.pin_table.set_row_resistor,
            add_cable=self.add_cable,
            auto_map_1to1=self.pin_table.auto_map_1to1,
            view=self,
        )


def build_builder_tab(
    *,
    state: SessionState,
    repo: HarnessRepository,
    top_tabs: Any,
    tab_builder: Any,
    set_status: Callable[[str], None],
    set_validation_pill: Callable[[str, str], None],
    on_harnesses_changed: Callable[[], None],
    on_attach_image: Callable[..., None],
    on_change_status: Callable[..., None],
    get_selected_harness_id: Callable[[], int | None],
) -> BuilderTabController:
    """Instantiate Tab 2 (Harness Builder) for editor and admin sessions."""
    return BuilderTab(
        state=state,
        repo=repo,
        top_tabs=top_tabs,
        tab_builder=tab_builder,
        set_status=set_status,
        set_validation_pill=set_validation_pill,
        on_harnesses_changed=on_harnesses_changed,
        on_attach_image=on_attach_image,
        on_change_status=on_change_status,
        get_selected_harness_id=get_selected_harness_id,
    ).to_controller()
