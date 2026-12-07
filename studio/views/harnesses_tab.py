"""Tab 1 (Harnesses): unified searchable catalog, pin-pair filter, picture modals, and admin delete."""

from __future__ import annotations

import json
import logging
from typing import Any, Callable

from nicegui import ui

from studio.harness import (
    HarnessImage,
    HarnessRepository,
    HarnessStatus,
    build_image_data_uri,
    filter_newest_revisions,
    format_drawing_rev_label,
    is_viewer_visible_harness,
    normalize_int_ids,
    primary_image_url_for_harness,
    report_urls_for_harness,
    resolve_external_link,
    validate_uploaded_image,
)
from studio.search import (
    build_pin_pair_graph_svg,
    expand_pin_tokens,
    filter_harnesses_by_pin_spec,
    format_quick_pin_spec,
    parse_quick_pin_spec,
)
from studio.report_service import clear_report_cache
from studio.state import (
    MAX_IMAGE_UPLOAD_BYTES,
    SessionState,
    check_upload_size,
    extract_selected_id,
    extract_upload_payload,
    normalize_cat_l1,
    normalize_cat_l2,
    open_confirm_modal,
    selected_table_row_id,
    set_select_options,
)


logger = logging.getLogger("harness_studio")


class HarnessesTab:
    """Unified Harnesses table view shared across viewer, editor, and admin roles."""

    def __init__(
        self,
        *,
        state: SessionState,
        repo: HarnessRepository,
        set_status: Callable[[str], None],
        on_after_mutation: Callable[[bool], None],
        on_open_new_harness: Callable[[], None] | None = None,
        on_open_from_template: Callable[[], None] | None = None,
        on_open_in_builder: Callable[[], None] | None = None,
        on_select_harness: Callable[[int], None] | None = None,
    ) -> None:
        self.state = state
        self.repo = repo
        self._set_status = set_status
        self._on_after_mutation = on_after_mutation
        self._on_open_new_harness = on_open_new_harness
        self._on_open_from_template = on_open_from_template
        self._on_open_in_builder = on_open_in_builder
        self._on_select_harness = on_select_harness

        self._node_graph_links: list[tuple[str, str]] = []
        self._node_graph_loops: list[tuple[str, str]] = []
        self._syncing_filters: bool = False
        self.node_graph_exp: Any = None
        self.node_pins_inp: Any = None
        self.exact_match_sw: Any = None
        self.node_search_status: Any = None
        self.node_graph_svg: Any = None
        self.links_container: Any = None

        if self.state.caps.is_viewer:
            self._build_pin_pair_search_panel()

        self._build_table_card()
        self._pic_dlg = ui.dialog()
        self._att_dlg = ui.dialog()
        self._status_dlg = ui.dialog()
        self._del_dlg = ui.dialog()

    def _build_pin_pair_search_panel(self) -> None:
        self.node_graph_exp = ui.expansion(
            "Pin-Pair Compatibility Search (1-to-1, 1-to-N & Loops)",
            icon="hub",
            value=False,
        ).classes("w-full border border-slate-200 rounded bg-white text-xs")
        self.node_graph_exp.on_value_change(lambda _e=None: self.refresh())

        with self.node_graph_exp:
            with ui.row().classes("w-full p-2.5 gap-3 items-start flex-wrap"):
                # Left column: fast keyboard-friendly controls, Quick Syntax, and chips
                with ui.column().classes("flex-1 min-w-[20rem] gap-2"):
                    with ui.row().classes("w-full items-center gap-1.5 flex-wrap"):
                        pin_a_inp = (
                            ui.input(label="Pin A", placeholder="1")
                            .classes("w-24 font-mono")
                            .props("dense outlined")
                            .tooltip("Local pin on the perspective connector (also holds any loops)")
                        )
                        pin_b_inp = (
                            ui.input(label="Pin B", placeholder="2,4 or 2..4")
                            .classes("w-36 font-mono")
                            .props("dense outlined")
                            .tooltip("Connected remote pin(s) seen from the Pin A connector: e.g. 4, 2,4, or 2..5")
                        )

                        def _connect_pins(_e=None) -> None:
                            srcs = expand_pin_tokens(pin_a_inp.value)
                            dsts = expand_pin_tokens(pin_b_inp.value)
                            if not srcs or not dsts:
                                self.node_search_status.text = "Enter Pin A and one or more Pin B targets (e.g. 1 and 2,4)."
                                return
                            for a in srcs:
                                for b in dsts:
                                    if (a, b) not in self._node_graph_links:
                                        self._node_graph_links.append((a, b))
                            pin_a_inp.value = ""
                            pin_b_inp.value = ""
                            self._sync_graph_ui(run_filter=True)

                        def _add_loop_filter(_e=None) -> None:
                            srcs = expand_pin_tokens(pin_a_inp.value)
                            dsts = expand_pin_tokens(pin_b_inp.value)
                            added = False
                            for a in srcs:
                                for b in dsts:
                                    if a != b:
                                        pair = (a, b) if a <= b else (b, a)
                                        if pair not in self._node_graph_loops:
                                            self._node_graph_loops.append(pair)
                                            added = True
                            if not added:
                                self.node_search_status.text = "Enter two distinct pins (Pin A and Pin B) for a connector loop."
                                return
                            pin_a_inp.value = ""
                            pin_b_inp.value = ""
                            self._sync_graph_ui(run_filter=True)

                        def _clear_graph() -> None:
                            self._node_graph_links.clear()
                            self._node_graph_loops.clear()
                            pin_a_inp.value = ""
                            pin_b_inp.value = ""
                            self._sync_graph_ui(run_filter=True)

                        def _copy_api_json() -> None:
                            payload = json.dumps(
                                {
                                    "pairs": [[a, b] for a, b in self._node_graph_links],
                                    "loops": [[a, b] for a, b in self._node_graph_loops],
                                    "exact": bool(self.exact_match_sw.value) if self.exact_match_sw is not None else False,
                                }
                            )
                            try:
                                ui.run_javascript(f"navigator.clipboard && navigator.clipboard.writeText({json.dumps(payload)});")
                            except (AttributeError, RuntimeError, TypeError):
                                pass
                            ui.notify("Copied search API JSON payload.", type="info")

                        pin_a_inp.on("keydown.enter", _connect_pins)
                        pin_b_inp.on("keydown.enter", _connect_pins)

                        ui.button("Connect", icon="link", on_click=_connect_pins).props("dense size=sm color=primary")
                        ui.button("Add Loop", icon="u_turn_left", on_click=_add_loop_filter).props("dense outline size=sm color=amber-8")
                        ui.button("Clear", icon="link_off", on_click=_clear_graph).props("dense flat size=sm color=slate")

                    with ui.row().classes("w-full items-center gap-2 flex-wrap"):
                        self.node_pins_inp = (
                            ui.input(
                                label="Quick Syntax (or JSON)",
                                value="",
                                placeholder="e.g. 1:1 2:4,5 L:7:8  or  1..9",
                            )
                            .classes("flex-1 min-w-52 font-mono")
                            .props("dense outlined clearable")
                            .tooltip("Space-separated pairs (1:2,4), straight ranges (1..9), loops (L:4:6), or JSON")
                        )
                        self.node_pins_inp.on_value_change(lambda _e=None: self.refresh())
                        self.exact_match_sw = (
                            ui.switch("Exact match", value=False)
                            .props("dense")
                            .tooltip("Require the matched perspective connector to have only these pairs & loops")
                            .on_value_change(lambda _e=None: self.refresh())
                        )
                        ui.button(icon="content_copy", on_click=_copy_api_json).props("flat dense round size=sm color=slate").tooltip("Copy REST API JSON payload")

                    self.links_container = ui.row().classes("w-full items-center gap-1.5 flex-wrap")
                    self.node_search_status = ui.label("").classes("text-xs font-mono text-slate-500")

                # Right column: live SVG preview (auto-hidden when no links/loops are defined)
                self.node_graph_svg = ui.html(build_pin_pair_graph_svg(self._node_graph_links)).classes("w-full md:w-[26rem] shrink-0")
                self.node_graph_svg.set_visibility(False)
                self._rebuild_link_chips()

    def _disconnect_pin(self, pair: tuple[str, str]) -> None:
        self._node_graph_links = [p for p in self._node_graph_links if p != pair]
        self._sync_graph_ui(run_filter=True)

    def _remove_loop_filter(self, loop_pair: tuple[str, str]) -> None:
        self._node_graph_loops = [lp for lp in self._node_graph_loops if lp != loop_pair]
        self._sync_graph_ui(run_filter=True)

    def _rebuild_link_chips(self) -> None:
        if self.links_container is None:
            return
        self.links_container.clear()
        with self.links_container:
            if not self._node_graph_links and not self._node_graph_loops:
                ui.label("Type Pin A & Pin B (e.g. 1 and 2,4) or Quick Syntax like '1:1 2:4,5 L:7:8'.").classes("text-slate-400 italic")
                return
            for lp, rp in self._node_graph_links:
                with ui.row().classes("items-center gap-1 px-2 py-0.5 rounded bg-sky-50 border border-sky-200 font-mono"):
                    ui.label(f"Pin {lp} ↔ Pin {rp}").classes("text-sky-900")
                    ui.button(
                        icon="close",
                        on_click=lambda _e=None, pair=(lp, rp): self._disconnect_pin(pair),
                    ).props("flat dense round size=xs color=negative").tooltip(f"Remove {lp}↔{rp}")
            for la, lb in self._node_graph_loops:
                with ui.row().classes("items-center gap-1 px-2 py-0.5 rounded bg-amber-50 border border-amber-300 font-mono"):
                    ui.label(f"Loop {la} ↔ {lb}").classes("text-amber-900")
                    ui.button(
                        icon="close",
                        on_click=lambda _e=None, pair=(la, lb): self._remove_loop_filter(pair),
                    ).props("flat dense round size=xs color=negative").tooltip(f"Remove loop {la}↔{lb}")

    def _refresh_graph_preview(self) -> None:
        if self.node_graph_svg is not None:
            self.node_graph_svg.content = build_pin_pair_graph_svg(
                self._node_graph_links,
                loops=self._node_graph_loops,
            )
            self.node_graph_svg.set_visibility(bool(self._node_graph_links or self._node_graph_loops))
        self._rebuild_link_chips()

    def _sync_graph_ui(self, run_filter: bool = False) -> None:
        self._syncing_filters = True
        try:
            if self.node_pins_inp is not None:
                self.node_pins_inp.value = format_quick_pin_spec(self._node_graph_links, self._node_graph_loops)
            self._refresh_graph_preview()
        finally:
            self._syncing_filters = False
        if run_filter:
            self.refresh()

    def _build_table_card(self) -> None:
        caps = self.state.caps
        with ui.card().classes("w-full p-3 gap-2"):
            with ui.row().classes("w-full items-center justify-between flex-wrap gap-2"):
                ui.label("Harnesses").classes("font-bold text-xs uppercase tracking-wider text-slate-600")
                if not caps.is_viewer:
                    with ui.row().classes("items-center gap-2 flex-wrap"):
                        if caps.can_attach_images:
                            ui.button(
                                "Attach Image",
                                icon="add_photo_alternate",
                                on_click=lambda: self.open_image_attach_modal(),
                            ).props("dense outline size=sm color=primary")
                        if caps.can_change_status:
                            ui.button(
                                "Change Status",
                                icon="published_with_changes",
                                on_click=lambda: self.open_status_modal(),
                            ).props("dense outline size=sm color=accent")
                        if caps.can_edit_harnesses:
                            if self._on_open_new_harness is not None:
                                ui.button(
                                    "New Harness",
                                    icon="note_add",
                                    on_click=self._on_open_new_harness,
                                ).props("dense outline size=sm color=primary")
                            if self._on_open_from_template is not None:
                                ui.button(
                                    "New from Template",
                                    icon="content_copy",
                                    on_click=self._on_open_from_template,
                                ).props("dense outline size=sm color=accent")
                            if self._on_open_in_builder is not None:
                                ui.button(
                                    "Open in Builder",
                                    icon="edit",
                                    on_click=self._on_open_in_builder,
                                ).props("dense size=sm color=primary")
                        if caps.can_delete_drawings:
                            ui.button(
                                "Delete Drawing / Template",
                                icon="delete",
                                on_click=lambda: self.prompt_delete_harness_modal(),
                            ).props("dense outline size=sm color=negative")

            with ui.row().classes("w-full items-center gap-2 flex-wrap"):
                self.f_conn_sel = (
                    ui.select(
                        dict(self.state.conn_options),
                        label="Connectors",
                        value=[],
                        multiple=True,
                        with_input=True,
                        clearable=True,
                    )
                    .classes("w-72")
                    .props("dense outlined use-input use-chips input-debounce=0")
                    .tooltip("Filter harnesses that include all selected connector(s)")
                )
                self.f_dwg_inp = ui.input(label="Drawing / Rev", placeholder="Filter...").classes("w-44").props("dense outlined clearable")
                self.f_legacy_inp = ui.input(label="Legacy No", placeholder="Filter...").classes("w-44").props("dense outlined clearable")
                self.f_title_inp = ui.input(label="Title", placeholder="Filter...").classes("w-48").props("dense outlined clearable")
                cat1_filter_opts = (
                    {"": "All (Standard / Custom)", "Standard": "Standard", "Custom": "Custom"}
                    if caps.is_viewer
                    else {"": "All (Standard / Custom / Template)", "Standard": "Standard", "Custom": "Custom", "Template": "Template"}
                )
                self.f_cat1_sel = ui.select(
                    cat1_filter_opts,
                    label="Type",
                    value="",
                ).classes("w-64").props("dense outlined")
                self.f_cat2_sel = ui.select(
                    {"": "All (Production / Development / Testing)", "Production": "Production", "Development": "Development", "Testing": "Testing"},
                    label="Stage",
                    value="",
                ).classes("w-72").props("dense outlined")
                self.f_status_sel: Any = None
                if not caps.is_viewer:
                    self.f_status_sel = ui.select(
                        {
                            "": "All Statuses",
                            HarnessStatus.DRAFT.value: "Draft",
                            HarnessStatus.REVIEW.value: "Review",
                            HarnessStatus.RELEASED.value: "Released",
                            HarnessStatus.REJECTED.value: "Rejected",
                        },
                        label="Status",
                        value="",
                    ).classes("w-40").props("dense outlined")
                self.newest_rev_sw = (
                    ui.switch("Newest revisions only", value=False)
                    .props("dense")
                    .tooltip("Hide older revisions and show only the latest revision of each drawing")
                )
                ui.button(
                    "Clear Filters",
                    icon="filter_alt_off",
                    on_click=self.clear_filters,
                ).props("flat dense size=sm color=slate")

            cols = [
                *(
                    []
                    if caps.is_viewer
                    else [{"name": "status", "label": "Status", "field": "status", "sortable": True, "align": "center"}]
                ),
                {"name": "title", "label": "Title", "field": "title", "sortable": True, "align": "left"},
                {"name": "legacy_pn", "label": "Legacy No", "field": "legacy_pn", "sortable": True, "align": "left"},
                {"name": "dwg_rev", "label": "Drawing / Rev", "field": "dwg_rev", "sortable": True, "align": "left"},
                {"name": "cat_l1", "label": "Type", "field": "cat_l1", "sortable": True, "align": "left"},
                {"name": "cat_l2", "label": "Stage", "field": "cat_l2", "sortable": True, "align": "left"},
                {
                    "name": "length_m",
                    "label": "Length",
                    "field": "length_m",
                    "sortable": True,
                    "align": "right",
                    "style": "width: 72px; max-width: 72px; white-space: nowrap;",
                    "headerStyle": "width: 72px; max-width: 72px; white-space: nowrap;",
                },
                {"name": "image_count", "label": "Picture", "field": "image_count", "sortable": False, "align": "center"},
                {"name": "html_url", "label": "ATR", "field": "html_url", "sortable": False, "align": "left"},
                {"name": "mfg_url", "label": "Manufacturing Overview", "field": "mfg_url", "sortable": False, "align": "left"},
                {"name": "external_link_url", "label": "Link", "field": "external_link_url", "sortable": False, "align": "left"},
            ]
            self.table = ui.table(
                columns=cols,
                rows=[],
                row_key="id",
                selection="single",
            ).classes("w-full text-xs").props("dense flat bordered separator=cell")

            if not caps.is_viewer:
                self.table.add_slot(
                    "body-cell-status",
                    r"""
                    <q-td :props="props">
                        <q-badge
                            :color="props.value === 'released' ? 'positive' : (props.value === 'review' ? 'info' : (props.value === 'rejected' ? 'negative' : 'warning'))"
                            :label="String(props.value || 'draft').toUpperCase()"
                            outline
                            class="font-mono font-bold text-[10px]"
                        />
                    </q-td>
                    """,
                )
            self.table.add_slot(
                "body-cell-length_m",
                r"""
                <q-td :props="props" class="font-mono whitespace-nowrap">
                    {{ Number(props.value).toFixed(2) }} m
                </q-td>
                """,
            )
            self.table.add_slot(
                "body-cell-image_count",
                r"""
                <q-td :props="props">
                    <q-btn
                        v-if="props.row.image_count > 0"
                        flat dense size="xs" color="primary" icon="collections"
                        :label="props.row.image_count > 1 ? ('View (' + props.row.image_count + ')') : 'View'"
                        @click.stop="$parent.$emit('view_picture', props.row)"
                    >
                        <q-tooltip
                            v-if="props.row.thumb_url"
                            anchor="top middle"
                            self="bottom middle"
                            class="bg-white text-slate-800 shadow-lg border border-slate-300 p-1.5"
                        >
                            <img
                                :src="props.row.thumb_url"
                                alt="Primary harness picture"
                                style="max-width: 240px; max-height: 180px; object-fit: contain; display: block; border-radius: 4px;"
                            />
                        </q-tooltip>
                    </q-btn>
                    <span v-else class="text-slate-400">—</span>
                </q-td>
                """,
            )
            self.table.on(
                "view_picture",
                lambda e: self.open_image_viewer_modal(
                    int(e.args["id"]) if isinstance(e.args, dict) and "id" in e.args else None
                ),
            )
            self.table.add_slot(
                "body-cell-html_url",
                r"""
                <q-td :props="props">
                    <a :href="props.row.html_url" target="_blank" rel="noopener noreferrer" class="text-blue-700 underline font-medium" @click.stop>
                        Open ATR
                    </a>
                </q-td>
                """,
            )
            self.table.add_slot(
                "body-cell-mfg_url",
                r"""
                <q-td :props="props">
                    <a :href="props.row.mfg_url" target="_blank" rel="noopener noreferrer" class="text-blue-700 underline font-medium" @click.stop>
                        Open Overview
                    </a>
                </q-td>
                """,
            )
            self.table.add_slot(
                "body-cell-external_link_url",
                r"""
                <q-td :props="props">
                    <a
                        v-if="props.row.external_link_url"
                        :href="props.row.external_link_url"
                        target="_blank"
                        rel="noopener noreferrer"
                        :title="props.row.external_link_url"
                        class="text-teal-700 underline font-medium"
                        @click.stop
                    >
                        Open Link
                    </a>
                    <span v-else class="text-slate-400">—</span>
                </q-td>
                """,
            )

            filter_els = [self.f_dwg_inp, self.f_legacy_inp, self.f_title_inp, self.f_cat1_sel, self.f_cat2_sel, self.f_conn_sel, self.newest_rev_sw]
            if self.f_status_sel is not None:
                filter_els.append(self.f_status_sel)
            for el in filter_els:
                el.on_value_change(lambda _e=None: self.refresh())

            if self._on_select_harness is not None:
                self.table.on("selection", self._on_table_event)
                self.table.on("row-click", self._on_table_event)

    def _on_table_event(self, e: Any) -> None:
        hid = extract_selected_id(e, self.table)
        if hid is not None and self._on_select_harness is not None:
            self._on_select_harness(hid)
            active_row = next((r for r in self.table.rows if r["id"] == hid), None)
            if active_row is not None and self.table.selected != [active_row]:
                self.table.selected = [active_row]
                self.table.update()

    def selected_or_active_harness_id(self) -> int | None:
        return selected_table_row_id(self.table, self.state.harness_id)

    def clear_filters(self) -> None:
        self._syncing_filters = True
        try:
            self.f_dwg_inp.value = ""
            self.f_legacy_inp.value = ""
            self.f_title_inp.value = ""
            self.f_cat1_sel.value = ""
            self.f_cat2_sel.value = ""
            if self.f_status_sel is not None:
                self.f_status_sel.value = ""
            self.f_conn_sel.value = []
            self.newest_rev_sw.value = False
            self._node_graph_links.clear()
            self._node_graph_loops.clear()
            if self.exact_match_sw is not None:
                self.exact_match_sw.value = False
            if self.node_pins_inp is not None:
                self.node_pins_inp.value = ""
            self._refresh_graph_preview()
        finally:
            self._syncing_filters = False
        self.refresh()

    def _selected_connector_ids(self) -> set[int]:
        return set(normalize_int_ids(self.f_conn_sel.value, positive_only=False))

    def refresh(self) -> None:
        if self._syncing_filters:
            return
        latest_conn_opts = dict(self.state.conn_options)
        if getattr(self.f_conn_sel, "options", None) != latest_conn_opts:
            self._syncing_filters = True
            try:
                kept_conns = [cid for cid in self._selected_connector_ids() if cid in latest_conn_opts]
                set_select_options(self.f_conn_sel, latest_conn_opts, value=kept_conns)
            finally:
                self._syncing_filters = False

        f_dwg = str(self.f_dwg_inp.value or "").strip().lower()
        f_legacy = str(self.f_legacy_inp.value or "").strip().lower()
        f_title = str(self.f_title_inp.value or "").strip().lower()
        f_cat1 = str(self.f_cat1_sel.value or "").strip().lower()
        f_cat2 = str(self.f_cat2_sel.value or "").strip().lower()
        f_status = str(self.f_status_sel.value or "").strip().lower() if self.f_status_sel is not None else ""
        f_conn_ids = self._selected_connector_ids()

        source_harnesses = self.repo.list_harnesses()
        if self.state.caps.is_viewer:
            source_harnesses = [h for h in source_harnesses if is_viewer_visible_harness(h)]
        if bool(self.newest_rev_sw.value):
            source_harnesses = filter_newest_revisions(source_harnesses)

        filtered = [
            h
            for h in source_harnesses
            if h.id is not None
            and (
                not f_dwg
                or f_dwg in format_drawing_rev_label(h.dwg_no, h.rev).lower()
                or f_dwg in h.dwg_no.lower()
            )
            and (not f_legacy or f_legacy in h.legacy_pn.lower())
            and (not f_title or f_title in h.title.lower())
            and (not f_cat1 or normalize_cat_l1(h.cat_l1).lower() == f_cat1)
            and (not f_cat2 or normalize_cat_l2(h.cat_l2).lower() == f_cat2)
            and (not f_status or h.status.value == f_status)
        ]

        if f_conn_ids and filtered:
            conn_map = self.repo.connector_ids_by_harness([int(h.id) for h in filtered if h.id is not None])
            filtered = [h for h in filtered if h.id is not None and f_conn_ids.issubset(conn_map.get(int(h.id), set()))]

        if self.node_graph_exp is not None and bool(self.node_graph_exp.value):
            raw_spec_val = str(self.node_pins_inp.value or "").strip() if self.node_pins_inp is not None else ""
            parse_err: str | None = None
            if not raw_spec_val or raw_spec_val in ("{}", "[]"):
                if self._node_graph_links or self._node_graph_loops:
                    self._node_graph_links.clear()
                    self._node_graph_loops.clear()
                    self._refresh_graph_preview()
            else:
                try:
                    parsed_pairs, parsed_loops = parse_quick_pin_spec(raw_spec_val)
                    if parsed_pairs != self._node_graph_links or parsed_loops != self._node_graph_loops:
                        self._node_graph_links = list(parsed_pairs)
                        self._node_graph_loops = list(parsed_loops)
                        self._refresh_graph_preview()
                except (json.JSONDecodeError, ValueError) as exc:
                    parse_err = f"Invalid pin/loop syntax: {exc}"

            if parse_err:
                filtered = []
                pin_err = parse_err
                effective_pins = raw_spec_val
            else:
                effective_pins = self._node_graph_links if self._node_graph_links else ""
                filtered, pin_err = filter_harnesses_by_pin_spec(
                    self.repo,
                    filtered,
                    pins_raw=effective_pins,
                    loops_raw=self._node_graph_loops if self._node_graph_loops else None,
                    exact=bool(self.exact_match_sw.value) if self.exact_match_sw is not None else False,
                )
            if self.node_search_status is not None:
                if pin_err:
                    self.node_search_status.text = pin_err
                elif effective_pins or self._node_graph_loops:
                    mode_lbl = "exact" if (self.exact_match_sw is not None and self.exact_match_sw.value) else "subset"
                    self.node_search_status.text = f"Matched {len(filtered)} harness(es) ({mode_lbl} pin-pair match)"
                else:
                    self.node_search_status.text = ""
        elif self.node_search_status is not None:
            self.node_search_status.text = ""

        rows: list[dict[str, Any]] = []
        for h in filtered:
            hid = int(h.id)  # type: ignore[arg-type]
            atr_url, mfg_url = report_urls_for_harness(hid, h.dwg_no, h.rev)
            rows.append(
                {
                    "id": hid,
                    "dwg_no": h.dwg_no,
                    "dwg_rev": format_drawing_rev_label(h.dwg_no, h.rev),
                    "legacy_pn": h.legacy_pn,
                    "title": h.title,
                    "rev": h.rev,
                    "status": h.status.value,
                    "cat_l1": normalize_cat_l1(h.cat_l1),
                    "cat_l2": normalize_cat_l2(h.cat_l2),
                    "length_m": round(float(h.length_m), 2),
                    "image_count": int(h.image_count),
                    "thumb_url": primary_image_url_for_harness(hid, version=h.updated_at or h.image_count) if h.image_count > 0 else "",
                    "html_url": atr_url,
                    "mfg_url": mfg_url,
                    "external_link": h.external_link,
                    "external_link_url": resolve_external_link(h.external_link),
                }
            )

        self.table.rows = rows
        if not self.state.caps.is_viewer:
            if rows and self.state.harness_id is None:
                self.state.harness_id = rows[0]["id"]
            active_row = next((r for r in rows if r["id"] == self.state.harness_id), None)
            self.table.selected = [active_row] if active_row else []
        self.table.update()


    def _resolve_selected_bundle(
        self,
        harness_id: int | None = None,
        *,
        empty_msg: str = "Select a harness or template drawing first.",
    ) -> tuple[int, Any] | None:
        hid = int(harness_id) if harness_id is not None else self.selected_or_active_harness_id()
        if hid is None:
            ui.notify(empty_msg, type="warning")
            return None
        b = self.repo.load_bundle(hid)
        if b is None or (self.state.caps.is_viewer and not is_viewer_visible_harness(b.harness)):
            ui.notify("Drawing not found.", type="warning")
            return None
        return hid, b

    def open_image_viewer_modal(self, harness_id: int | None = None) -> None:
        """Open a gallery modal showing all attached pictures (visible to viewers, editors, admins)."""
        resolved = self._resolve_selected_bundle(harness_id)
        if resolved is None:
            return
        hid, b = resolved
        h = b.harness
        images = list(b.images)
        pic_dlg = self._pic_dlg
        pic_dlg.clear()
        with pic_dlg, ui.card().classes("w-[860px] max-w-[95vw] p-4 gap-3"):
            with ui.row().classes("w-full items-center justify-between"):
                title_lbl = (
                    f"Drawing Pictures ({len(images)}) — {format_drawing_rev_label(h.dwg_no, h.rev)} ({h.title})"
                    if len(images) > 1
                    else f"Drawing Picture — {format_drawing_rev_label(h.dwg_no, h.rev)} ({h.title})"
                )
                ui.label(title_lbl).classes("font-bold text-sm text-slate-800")
                ui.button(icon="close", on_click=pic_dlg.close).props("flat round dense color=secondary")
            if images:
                with ui.column().classes("w-full max-h-[72vh] overflow-y-auto gap-3 pr-1"):
                    for idx, img in enumerate(images, start=1):
                        data_uri = build_image_data_uri(img.image_blob, mime_type=str(img.image_mime or ""))
                        fname = str(img.image_path or "").strip() or f"Image #{idx}"
                        cap = str(img.caption or "").strip()
                        with ui.column().classes("w-full p-2.5 rounded border border-slate-200 bg-slate-50 gap-1.5"):
                            ui.image(data_uri).classes(
                                "w-full h-80 object-contain rounded bg-white border border-slate-100"
                            ).props("fit=contain")
                            meta_txt = f"#{idx} · {cap + ' — ' if cap else ''}{fname} ({len(img.image_blob):,} bytes)"
                            ui.label(meta_txt).classes("text-xs font-mono text-slate-600")
            else:
                ui.label("No pictures are attached to this drawing yet.").classes("text-xs text-slate-500 italic py-4")
            with ui.row().classes("w-full justify-end gap-2"):
                if self.state.caps.can_attach_images:
                    ui.button(
                        "Manage Images",
                        icon="add_photo_alternate",
                        on_click=lambda: (pic_dlg.close(), self.open_image_attach_modal(hid)),
                    ).props("dense outline size=sm color=primary")
                ui.button("Close", on_click=pic_dlg.close).props("flat dense color=secondary")
        pic_dlg.open()

    def open_image_attach_modal(self, harness_id: int | None = None) -> None:
        """Open a modal to attach images (editor: add-only; admin: add, caption, reorder, delete)."""
        if not self.state.caps.can_attach_images:
            ui.notify("Viewer mode cannot attach images.", type="warning")
            return
        resolved = self._resolve_selected_bundle(harness_id)
        if resolved is None:
            return
        hid, b = resolved
        h = b.harness
        can_modify_existing = bool(self.state.caps.can_update_catalog)
        existing_db_imgs = list(b.images)
        staged_imgs: list[dict[str, Any]] = [
            {
                "blob": bytes(img.image_blob),
                "mime": str(img.image_mime or ""),
                "path": str(img.image_path or ""),
                "caption": str(img.caption or ""),
                "is_existing": True,
            }
            for img in existing_db_imgs
        ]

        att_dlg = self._att_dlg
        att_dlg.clear()
        with att_dlg, ui.card().classes("w-[760px] max-w-[95vw] p-4 gap-3"):
            with ui.row().classes("w-full items-center justify-between"):
                hdr_title = "Manage Pictures" if can_modify_existing else "Add Pictures"
                ui.label(f"{hdr_title} — {format_drawing_rev_label(h.dwg_no, h.rev)}").classes("font-bold text-sm text-slate-800")
                ui.button(icon="close", on_click=att_dlg.close).props("flat round dense color=secondary")

            ui.label(f"{h.title} ({normalize_cat_l1(h.cat_l1)} / {normalize_cat_l2(h.cat_l2)})").classes("text-xs text-slate-600")
            preview_box = ui.column().classes("w-full gap-2 p-2 rounded border border-slate-200 bg-slate-50 max-h-[48vh] overflow-y-auto")

            def _move_img(idx: int, delta: int) -> None:
                if not can_modify_existing:
                    return
                tgt = idx + delta
                if 0 <= idx < len(staged_imgs) and 0 <= tgt < len(staged_imgs):
                    staged_imgs[idx], staged_imgs[tgt] = staged_imgs[tgt], staged_imgs[idx]
                    _render_staged_preview()

            def _remove_img(idx: int) -> None:
                if 0 <= idx < len(staged_imgs):
                    if staged_imgs[idx].get("is_existing") and not can_modify_existing:
                        ui.notify("Only admins can remove existing images.", type="warning")
                        return
                    staged_imgs.pop(idx)
                    _render_staged_preview()

            def _render_staged_preview() -> None:
                preview_box.clear()
                with preview_box:
                    if not staged_imgs:
                        ui.label("No images attached yet. Upload one or more image files below.").classes("text-xs text-slate-400 italic py-6 text-center w-full")
                        return
                    for idx, item in enumerate(staged_imgs):
                        cur_blob = item.get("blob") or b""
                        is_locked = bool(item.get("is_existing")) and not can_modify_existing
                        data_uri = build_image_data_uri(cur_blob, mime_type=str(item.get("mime") or ""))
                        with ui.row().classes("w-full items-center gap-3 p-2 rounded border border-slate-200 bg-white flex-nowrap"):
                            ui.image(data_uri).classes("w-24 h-20 object-contain rounded border border-slate-100 bg-slate-50 shrink-0").props("fit=contain")
                            with ui.column().classes("flex-1 gap-1 min-w-0"):
                                badge_txt = f"#{idx + 1} (Primary)" if idx == 0 else f"#{idx + 1}"
                                if is_locked:
                                    badge_txt += " · Saved"
                                ui.label(f"{badge_txt} · {item.get('path') or 'Uploaded image'} ({len(cur_blob):,} B)").classes("text-[11px] font-mono text-slate-600 truncate")
                                if is_locked:
                                    if item.get("caption"):
                                        ui.label(f"Caption: {item['caption']}").classes("text-xs text-slate-600")
                                else:
                                    cap_inp = ui.input(
                                        label="Caption (optional)",
                                        value=str(item.get("caption") or ""),
                                        placeholder="e.g. Connector X1 pinout close-up",
                                    ).classes("w-full").props("dense outlined")
                                    cap_inp.on_value_change(
                                        lambda e, target=item: target.__setitem__("caption", str(getattr(e, "value", "") or ""))
                                    )
                            with ui.column().classes("items-center gap-0.5 shrink-0"):
                                if can_modify_existing and idx > 0:
                                    ui.button(icon="arrow_upward", on_click=lambda _e=None, i=idx: _move_img(i, -1)).props("flat dense round size=xs color=slate").tooltip("Move up")
                                if can_modify_existing and idx + 1 < len(staged_imgs):
                                    ui.button(icon="arrow_downward", on_click=lambda _e=None, i=idx: _move_img(i, 1)).props("flat dense round size=xs color=slate").tooltip("Move down")
                                if not is_locked:
                                    ui.button(icon="delete", on_click=lambda _e=None, i=idx: _remove_img(i)).props("flat dense round size=xs color=negative").tooltip("Remove image")

            async def _on_modal_upload(e: Any) -> None:
                raw_bytes, mtype, fname = await extract_upload_payload(e)
                if not raw_bytes:
                    ui.notify("Uploaded image is empty.", type="warning")
                    return
                size_err = check_upload_size(raw_bytes)
                if size_err:
                    ui.notify(size_err, type="warning")
                    return
                safe_mime, mime_err = validate_uploaded_image(raw_bytes, mtype)
                if mime_err or not safe_mime:
                    ui.notify(mime_err or "Unsupported image format.", type="warning")
                    return
                staged_imgs.append(
                    {
                        "blob": raw_bytes,
                        "mime": safe_mime,
                        "path": fname or f"drawing_{hid}_{len(staged_imgs) + 1}.png",
                        "caption": "",
                        "is_existing": False,
                    }
                )
                _render_staged_preview()
                ui.notify(f"Added {fname or 'image'} ({len(raw_bytes):,} B). Click Save Images to store.", type="info")

            def _on_modal_clear_all() -> None:
                if not can_modify_existing:
                    ui.notify("Only admins can remove existing images.", type="warning")
                    return
                staged_imgs.clear()
                _render_staged_preview()

            def _item_to_image(item: dict[str, Any], sort_order: int = 0) -> HarnessImage:
                return HarnessImage(
                    harness_id=hid,
                    image_blob=bytes(item["blob"]),
                    image_mime=str(item.get("mime") or ""),
                    image_path=str(item.get("path") or ""),
                    caption=str(item.get("caption") or "").strip(),
                    sort_order=sort_order,
                )

            def _on_modal_save() -> None:
                try:
                    if can_modify_existing:
                        to_save = [
                            _item_to_image(item, idx)
                            for idx, item in enumerate(staged_imgs, start=1)
                            if item.get("blob")
                        ]
                        saved_imgs = self.repo.replace_harness_images(hid, to_save)
                    else:
                        # Editor add-only: atomically append new uploads after current DB images
                        new_uploads = [
                            _item_to_image(item)
                            for item in staged_imgs
                            if not item.get("is_existing") and item.get("blob")
                        ]
                        saved_imgs = self.repo.append_harness_images(hid, new_uploads)
                except ValueError as exc:
                    ui.notify(str(exc), type="negative")
                    return
                logger.info("harness.images.updated id=%s dwg=%s count=%d", hid, format_drawing_rev_label(h.dwg_no, h.rev), len(saved_imgs))
                clear_report_cache()
                att_dlg.close()
                self._on_after_mutation(False)
                if saved_imgs:
                    ui.notify(f"Saved {len(saved_imgs)} picture(s) on {format_drawing_rev_label(h.dwg_no, h.rev)}.", type="positive")
                else:
                    ui.notify(f"Removed all pictures from {format_drawing_rev_label(h.dwg_no, h.rev)}.", type="info")

            _render_staged_preview()
            ui.upload(
                label="Add Image File(s) (PNG / JPG / SVG / WEBP, max 10 MB each)",
                on_upload=_on_modal_upload,
                auto_upload=True,
                multiple=True,
                max_file_size=MAX_IMAGE_UPLOAD_BYTES,
            ).classes("w-full").props("dense outlined accept=image/*")

            with ui.row().classes("w-full items-center justify-between pt-1"):
                if can_modify_existing:
                    ui.button("Remove All", icon="hide_image", on_click=_on_modal_clear_all).props("flat dense size=sm color=negative")
                else:
                    ui.label("Editor mode: existing pictures are locked; upload to add more.").classes("text-xs text-slate-400 italic")
                with ui.row().classes("items-center gap-2"):
                    ui.button("Cancel", on_click=att_dlg.close).props("flat dense color=secondary")
                    ui.button("Save Images", icon="save", on_click=_on_modal_save).props("unelevated size=sm color=positive")
        att_dlg.open()

    def change_harness_status(
        self,
        new_status: str | HarnessStatus,
        harness_id: int | None = None,
    ) -> bool:
        """Update the saved drawing's status in place (editor or admin only)."""
        if not self.state.caps.can_change_status:
            ui.notify("Editor or Admin role required to change drawing status.", type="negative")
            return False
        resolved = self._resolve_selected_bundle(harness_id, empty_msg="Select a drawing first.")
        if resolved is None:
            return False
        hid, b = resolved
        try:
            updated = self.repo.update_harness_status(hid, new_status)
        except ValueError:
            ui.notify(f"Invalid status '{new_status}'.", type="negative")
            return False
        if updated is None:
            ui.notify("Drawing not found.", type="warning")
            return False
        label = format_drawing_rev_label(b.harness.dwg_no, b.harness.rev)
        if self.state.draft_harness is not None and self.state.draft_harness.source_harness_id == hid:
            self.state.draft_harness.bundle.harness.status = updated
        logger.info("harness.status.updated id=%s dwg=%s status=%s", hid, label, updated.value)
        clear_report_cache()
        self._on_after_mutation(False)
        msg = f"Updated status of {label} to {updated.value.upper()}"
        self._set_status(msg)
        ui.notify(msg, type="positive")
        return True

    def open_status_modal(self, harness_id: int | None = None) -> None:
        """Open a modal allowing Editors and Admins to change the selected drawing's status."""
        if not self.state.caps.can_change_status:
            ui.notify("Editor or Admin role required to change drawing status.", type="negative")
            return
        resolved = self._resolve_selected_bundle(harness_id, empty_msg="Select a drawing first.")
        if resolved is None:
            return
        hid, b = resolved
        h = b.harness
        status_opts = {
            HarnessStatus.DRAFT.value: "Draft",
            HarnessStatus.REVIEW.value: "Review",
            HarnessStatus.RELEASED.value: "Released",
            HarnessStatus.REJECTED.value: "Rejected",
        }
        status_dlg = self._status_dlg
        status_dlg.clear()
        with status_dlg, ui.card().classes("w-[420px] max-w-[95vw] p-4 gap-3"):
            with ui.row().classes("w-full items-center justify-between"):
                ui.label(f"Change Status — {format_drawing_rev_label(h.dwg_no, h.rev)}").classes("font-bold text-sm text-slate-800")
                ui.button(icon="close", on_click=status_dlg.close).props("flat round dense color=secondary")
            ui.label(h.title).classes("text-xs text-slate-500")
            status_sel = (
                ui.select(status_opts, label="Status", value=h.status.value)
                .classes("w-full")
                .props("dense outlined")
            )

            def _on_save_status() -> None:
                chosen = str(status_sel.value or h.status.value)
                status_dlg.close()
                self.change_harness_status(chosen, hid)

            with ui.row().classes("w-full justify-end gap-2 pt-1"):
                ui.button("Cancel", on_click=status_dlg.close).props("flat dense color=secondary")
                ui.button("Save Status", icon="save", on_click=_on_save_status).props("unelevated size=sm color=positive")
        status_dlg.open()

    def delete_harness_by_id(self, harness_id: int | None = None) -> bool:
        """Admin-only backend guard and deletion helper for drawings and templates."""
        if not self.state.caps.can_delete_drawings:
            ui.notify("Only admins can delete drawings or templates.", type="negative")
            return False
        hid = int(harness_id) if harness_id is not None else self.selected_or_active_harness_id()
        if hid is None:
            ui.notify("Select a drawing or template to delete.", type="warning")
            return False
        b = self.repo.load_bundle(hid)
        label = format_drawing_rev_label(b.harness.dwg_no, b.harness.rev) if b else f"ID {hid}"
        if not self.repo.delete_harness(hid):
            ui.notify("Drawing was already removed.", type="warning")
            return False
        logger.info("harness.deleted id=%s dwg=%s", hid, label)
        clear_report_cache()
        draft_matches = (
            self.state.draft_harness is not None
            and self.state.draft_harness.source_harness_id == hid
        )
        if self.state.harness_id == hid:
            remaining = self.repo.list_harnesses()
            self.state.harness_id = remaining[0].id if remaining else None
        if draft_matches:
            self.state.draft_harness = None
        self._on_after_mutation(draft_matches)
        msg = f"Deleted drawing {label}"
        self._set_status(msg)
        ui.notify(msg, type="warning")
        return True

    def prompt_delete_harness_modal(self, harness_id: int | None = None) -> None:
        """Open confirmation modal before deleting a drawing or template (admin only)."""
        if not self.state.caps.can_delete_drawings:
            ui.notify("Only admins can delete drawings or templates.", type="negative")
            return
        resolved = self._resolve_selected_bundle(harness_id, empty_msg="Select a drawing or template to delete.")
        if resolved is None:
            return
        hid, b = resolved
        h = b.harness
        kind_lbl = "Template" if normalize_cat_l1(h.cat_l1).lower() == "template" else "Drawing"
        open_confirm_modal(
            self._del_dlg,
            title=f"Delete {kind_lbl}?",
            body=f"Permanently delete {format_drawing_rev_label(h.dwg_no, h.rev)} — '{h.title}'? This cannot be undone.",
            confirm_label=f"Delete {kind_lbl}",
            on_confirm=lambda: self.delete_harness_by_id(hid),
        )
