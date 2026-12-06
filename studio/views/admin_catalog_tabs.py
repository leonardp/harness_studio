"""Tabs 3-4 (Editor/Admin): Connectors and Wires catalog editors, tables, and image uploaders."""

from __future__ import annotations

from dataclasses import dataclass
import logging
from typing import Any, Callable

from nicegui import ui

from studio.catalog import (
    delete_connector,
    delete_wire,
    load_catalog_maps,
    normalize_pin_labels,
    parse_alt_part_numbers,
    save_connector,
    save_wire,
)
from studio.report_service import clear_report_cache
from studio.state import (
    MAX_IMAGE_UPLOAD_BYTES,
    SessionState,
    check_upload_size,
    extract_selected_id,
    extract_upload_payload,
    safe_float,
    safe_int,
    selected_table_row_id,
)


logger = logging.getLogger("harness_studio")


@dataclass
class AdminCatalogTabsController:
    """Public hooks exposed by Tabs 3-4 (Connectors & Wires)."""

    refresh_catalog_ui: Callable[[], None]
    start_new_connector: Callable[[], None]
    save_connector: Callable[..., None]
    start_new_wire: Callable[[], None]
    save_wire: Callable[..., None]
    clear_filters: Callable[[], None]
    view: AdminCatalogTabs | None = None


class AdminCatalogTabs:
    """Controller class for Tabs 3-4 (Connectors and Wires catalog)."""

    _EDIT_CARD_HIGHLIGHT = "ring-2 ring-blue-500 bg-blue-50/20"

    def __init__(
        self,
        *,
        state: SessionState,
        top_tabs: Any,
        tab_connectors: Any,
        tab_wires: Any,
        set_status: Callable[[str], None],
        reload_catalog_options: Callable[[], tuple[dict[int, str], dict[int, str]]],
        on_catalog_mutated: Callable[[], None],
    ) -> None:
        if not state.caps.can_add_catalog:
            raise PermissionError("Catalog tabs require editor or admin role.")
        self.state = state
        self.db_path = state.db_path
        self.top_tabs = top_tabs
        self.tab_connectors = tab_connectors
        self.tab_wires = tab_wires
        self.set_status = set_status
        self.reload_catalog_options = reload_catalog_options
        self.on_catalog_mutated = on_catalog_mutated
        self.can_update = bool(state.caps.can_update_catalog)
        self.can_delete = bool(state.caps.can_delete_catalog)
        self._syncing_filters = False
        self._loaded_conn_id: int | None = None
        self._loaded_wire_id: int | None = None
        self._del_dlg = ui.dialog()

        self._build_connectors_panel()
        self._build_wires_panel()
        self._bind_events()

    def _make_image_handlers(
        self,
        kind_label: str,
        blob_attr: str,
        mime_attr: str,
        get_inp: Callable[[], Any],
    ) -> tuple[Callable[[Any], Any], Callable[[], None]]:
        async def _on_upload(e: Any) -> None:
            raw_bytes, mtype, fname = await extract_upload_payload(e)
            if not raw_bytes:
                ui.notify(f"Uploaded {kind_label} image is empty.", type="warning")
                return
            size_err = check_upload_size(raw_bytes)
            if size_err:
                ui.notify(size_err, type="warning")
                return
            setattr(self.state, blob_attr, raw_bytes)
            setattr(self.state, mime_attr, mtype)
            get_inp().value = fname or f"db://image/{len(raw_bytes)}B"
            ui.notify(f"Loaded {kind_label} image ({len(raw_bytes)} B) for DB storage.", type="positive")

        def _on_clear() -> None:
            setattr(self.state, blob_attr, b"")
            setattr(self.state, mime_attr, "")
            get_inp().value = ""

        return _on_upload, _on_clear

    def _build_connectors_panel(self) -> None:
        on_conn_upload, on_clear_conn_img = self._make_image_handlers(
            "connector", "conn_img_blob", "conn_img_mime", lambda: self.comp_conn_img
        )
        with ui.tab_panel(self.tab_connectors).classes("p-0 gap-3"):
            self.conn_builder_card = ui.card().classes("w-full p-4 gap-3 scroll-mt-16")
            with self.conn_builder_card:
                with ui.row().classes("w-full items-center justify-between flex-wrap gap-2"):
                    with ui.row().classes("items-center gap-2"):
                        ui.label("Connector / Termination Builder").classes("font-bold text-xs uppercase tracking-wider text-slate-600")
                        self.conn_mode_badge = ui.badge("New Connector", color="primary").props("outline")
                    with ui.row().classes("items-center gap-2"):
                        ui.button("Clear Form", icon="backspace", on_click=self.start_new_connector).props("dense outline size=sm color=secondary").tooltip("Clear fields to create a new connector")
                        self.save_conn_btn = ui.button("Create Connector", icon="save", on_click=lambda: self.save_connector(as_new=False)).props("dense size=sm color=primary")
                        self.save_conn_copy_btn = ui.button("Save as New", icon="content_copy", on_click=lambda: self.save_connector(as_new=True)).props("dense outline size=sm color=primary")
                        self.save_conn_copy_btn.visible = False
                        if self.can_delete:
                            ui.button("Delete", icon="delete", on_click=self._confirm_delete_selected_connector).props("dense flat size=sm color=negative")

                with ui.row().classes("w-full items-center gap-2 flex-wrap"):
                    self.comp_conn_name = ui.input("Name", placeholder="e.g. D-Sub DE-9 Male").classes("flex-1 min-w-52").props("dense outlined")
                    self.comp_conn_pn = ui.input("Part Number", placeholder="e.g. CONN-DE9-M").classes("w-48").props("dense outlined")
                    self.comp_conn_alt_pn = ui.input(
                        "Alternative Part Numbers",
                        placeholder="Comma-separated (e.g. AMP-1734248-1, TE-747904-2)",
                    ).classes("flex-1 min-w-64").props("dense outlined clearable")

                with ui.row().classes("w-full items-center gap-2 flex-wrap"):
                    self.comp_conn_type = ui.input("Type", value="D-Sub").classes("w-40").props("dense outlined")
                    self.comp_conn_sub = ui.input("Subtype / Gender", value="male").classes("w-40").props("dense outlined")
                    self.comp_conn_pins_cnt = ui.number("Pin Count", value=4, min=1, max=128, step=1).classes("w-28").props("dense outlined")
                    self.comp_conn_cur_a = ui.number("Rated Current (A)", value=3.0, min=0.0, max=200.0, step=0.25, format="%.2f").classes("w-36").props("dense outlined")
                    self.comp_conn_pins_csv = ui.input(
                        "Pin Labels (comma-separated)",
                        placeholder="Blank for 1..N (e.g. T, R, S)",
                    ).classes("flex-1 min-w-52").props("dense outlined")
                    self.comp_conn_has_case = (
                        ui.checkbox("CASE / SHLD", value=False)
                        .props("dense")
                        .tooltip("Include a CASE / shell shield terminal on this connector")
                    )
                    self.comp_conn_img = ui.input(
                        "Stored Image Ref",
                        placeholder="Uploaded DB image ref or path",
                    ).classes("w-52").props("dense outlined clearable readonly")
                    ui.upload(
                        label="Upload Connector Image",
                        on_upload=on_conn_upload,
                        auto_upload=True,
                        max_files=1,
                        max_file_size=MAX_IMAGE_UPLOAD_BYTES,
                    ).classes("w-60").props("dense outlined accept=image/*")
                    ui.button(
                        "Clear Image",
                        icon="hide_image",
                        on_click=on_clear_conn_img,
                    ).props("dense flat size=sm color=negative")

            with ui.card().classes("w-full p-3 gap-2"):
                with ui.row().classes("w-full items-center justify-between flex-wrap gap-2"):
                    ui.label("Connectors & Terminations").classes("font-bold text-xs uppercase tracking-wider text-slate-600")
                    with ui.row().classes("items-center gap-2"):
                        ui.button("New Connector", icon="add", on_click=self._new_connector_and_open).props("dense outline size=sm color=primary")
                        if self.can_update:
                            ui.button("Edit in Builder", icon="edit", on_click=self._edit_selected_connector_in_builder).props("dense size=sm color=primary")

                with ui.row().classes("w-full items-center gap-2 flex-wrap"):
                    self.fc_name_inp = ui.input(label="Name", placeholder="Filter name...").classes("w-48").props("dense outlined clearable")
                    self.fc_type_inp = ui.input(label="Type", placeholder="Filter type...").classes("w-36").props("dense outlined clearable")
                    self.fc_pn_inp = ui.input(label="Part Number", placeholder="Filter PN or Alt PN...").classes("w-44").props("dense outlined clearable")

                conn_columns = [
                    {"name": "name", "label": "Name", "field": "name", "sortable": True, "align": "left"},
                    {"name": "conn_type", "label": "Type", "field": "conn_type", "sortable": True, "align": "left"},
                    {"name": "subtype", "label": "Gender / Subtype", "field": "subtype", "sortable": True, "align": "left"},
                    {"name": "pin_count", "label": "Pins", "field": "pin_count", "sortable": True, "align": "right"},
                    {"name": "rated_current_a", "label": "Rated (A)", "field": "rated_current_a", "sortable": True, "align": "right"},
                    {"name": "pins_str", "label": "Pin Labels", "field": "pins_str", "sortable": False, "align": "left"},
                    {"name": "has_case_str", "label": "CASE / SHLD", "field": "has_case_str", "sortable": True, "align": "center"},
                    {"name": "image_path", "label": "Image", "field": "image_path", "sortable": True, "align": "left"},
                    {"name": "part_number", "label": "Part Number", "field": "part_number", "sortable": True, "align": "left"},
                    {"name": "alt_part_numbers_str", "label": "Alt Part Numbers", "field": "alt_part_numbers_str", "sortable": True, "align": "left"},
                ]
                self.conn_table = ui.table(
                    columns=conn_columns,
                    rows=[],
                    row_key="id",
                    selection="single",
                ).classes("w-full text-xs").props("dense flat bordered separator=cell")

    def _build_wires_panel(self) -> None:
        on_wire_upload, on_clear_wire_img = self._make_image_handlers(
            "wire", "wire_img_blob", "wire_img_mime", lambda: self.comp_wire_img
        )
        with ui.tab_panel(self.tab_wires).classes("p-0 gap-3"):
            self.wire_builder_card = ui.card().classes("w-full p-4 gap-3 scroll-mt-16")
            with self.wire_builder_card:
                with ui.row().classes("w-full items-center justify-between flex-wrap gap-2"):
                    with ui.row().classes("items-center gap-2"):
                        ui.label("Wire / Cable Builder").classes("font-bold text-xs uppercase tracking-wider text-slate-600")
                        self.wire_mode_badge = ui.badge("New Wire Spec", color="primary").props("outline")
                    with ui.row().classes("items-center gap-2"):
                        ui.button("Clear Form", icon="backspace", on_click=self.start_new_wire).props("dense outline size=sm color=secondary").tooltip("Clear fields to create a new wire spec")
                        self.save_wire_btn = ui.button("Create Wire Spec", icon="save", on_click=lambda: self.save_wire(as_new=False)).props("dense size=sm color=primary")
                        self.save_wire_copy_btn = ui.button("Save as New", icon="content_copy", on_click=lambda: self.save_wire(as_new=True)).props("dense outline size=sm color=primary")
                        self.save_wire_copy_btn.visible = False
                        if self.can_delete:
                            ui.button("Delete", icon="delete", on_click=self._confirm_delete_selected_wire).props("dense flat size=sm color=negative")

                with ui.row().classes("w-full items-center gap-2 flex-wrap"):
                    self.comp_wire_name = ui.input("Name", placeholder="e.g. 4-Core Sensor Cable").classes("flex-1 min-w-52").props("dense outlined")
                    self.comp_wire_pn = ui.input("Part Number", placeholder="e.g. WIRE-4C-0.25").classes("w-48").props("dense outlined")
                    self.comp_wire_alt_pn = ui.input(
                        "Alternative Part Numbers",
                        placeholder="Comma-separated (e.g. LAPP-0026101, HELU-1234)",
                    ).classes("flex-1 min-w-64").props("dense outlined clearable")

                with ui.row().classes("w-full items-center gap-2 flex-wrap"):
                    self.comp_wire_gauge = ui.input("Gauge", value="0.25 mm2").classes("w-36").props("dense outlined")
                    self.comp_wire_type = ui.input("Cable Type", value="Multi-core").classes("w-40").props("dense outlined")
                    self.comp_wire_cur_a = ui.number("Rated Current (A)", value=3.0, min=0.0, max=200.0, step=0.25, format="%.2f").classes("w-36").props("dense outlined")
                    self.comp_wire_colors = ui.input(
                        "Core Colors (comma-separated)",
                        value="BN, WH, BU, BK",
                        placeholder="e.g. WH, BN, GN, YE",
                    ).classes("flex-1 min-w-52").props("dense outlined")
                    self.comp_wire_has_shield = (
                        ui.checkbox("CASE / SHLD", value=False)
                        .props("dense")
                        .tooltip("Include a SHLD (shield) core on this wire/cable")
                    )
                    self.comp_wire_img = ui.input(
                        "Stored Image Ref",
                        placeholder="Uploaded DB image ref or path",
                    ).classes("w-52").props("dense outlined clearable readonly")
                    ui.upload(
                        label="Upload Wire Image",
                        on_upload=on_wire_upload,
                        auto_upload=True,
                        max_files=1,
                        max_file_size=MAX_IMAGE_UPLOAD_BYTES,
                    ).classes("w-60").props("dense outlined accept=image/*")
                    ui.button(
                        "Clear Image",
                        icon="hide_image",
                        on_click=on_clear_wire_img,
                    ).props("dense flat size=sm color=negative")

            with ui.card().classes("w-full p-3 gap-2"):
                with ui.row().classes("w-full items-center justify-between flex-wrap gap-2"):
                    ui.label("Wires & Cables").classes("font-bold text-xs uppercase tracking-wider text-slate-600")
                    with ui.row().classes("items-center gap-2"):
                        ui.button("New Wire Spec", icon="add", on_click=self._new_wire_and_open).props("dense outline size=sm color=primary")
                        if self.can_update:
                            ui.button("Edit in Builder", icon="edit", on_click=self._edit_selected_wire_in_builder).props("dense size=sm color=primary")

                with ui.row().classes("w-full items-center gap-2 flex-wrap"):
                    self.fw_name_inp = ui.input(label="Name", placeholder="Filter name...").classes("w-48").props("dense outlined clearable")
                    self.fw_gauge_inp = ui.input(label="Gauge", placeholder="Filter gauge...").classes("w-36").props("dense outlined clearable")
                    self.fw_pn_inp = ui.input(label="Part Number", placeholder="Filter PN or Alt PN...").classes("w-44").props("dense outlined clearable")

                wire_columns = [
                    {"name": "name", "label": "Name", "field": "name", "sortable": True, "align": "left"},
                    {"name": "gauge", "label": "Gauge", "field": "gauge", "sortable": True, "align": "left"},
                    {"name": "wire_type", "label": "Cable Type", "field": "wire_type", "sortable": True, "align": "left"},
                    {"name": "rated_current_a", "label": "Rated (A)", "field": "rated_current_a", "sortable": True, "align": "right"},
                    {"name": "colors_str", "label": "Core Colors", "field": "colors_str", "sortable": False, "align": "left"},
                    {"name": "has_shield_str", "label": "CASE / SHLD", "field": "has_shield_str", "sortable": True, "align": "center"},
                    {"name": "image_path", "label": "Image", "field": "image_path", "sortable": True, "align": "left"},
                    {"name": "part_number", "label": "Part Number", "field": "part_number", "sortable": True, "align": "left"},
                    {"name": "alt_part_numbers_str", "label": "Alt Part Numbers", "field": "alt_part_numbers_str", "sortable": True, "align": "left"},
                ]
                self.wire_table = ui.table(
                    columns=wire_columns,
                    rows=[],
                    row_key="id",
                    selection="single",
                ).classes("w-full text-xs").props("dense flat bordered separator=cell")

    def _bind_events(self) -> None:
        self._bind_img_ref_clear(self.comp_conn_img, "conn_img_blob", "conn_img_mime")
        self._bind_img_ref_clear(self.comp_wire_img, "wire_img_blob", "wire_img_mime")
        for f_inp in (
            self.fc_pn_inp,
            self.fc_name_inp,
            self.fc_type_inp,
            self.fw_pn_inp,
            self.fw_name_inp,
            self.fw_gauge_inp,
        ):
            f_inp.on_value_change(lambda _e=None: self._refresh_catalog_tables())
        self.conn_table.on("selection", self._on_conn_select)
        self.conn_table.on("row-click", self._on_conn_select)
        self.wire_table.on("selection", self._on_wire_select)
        self.wire_table.on("row-click", self._on_wire_select)

    def _bind_img_ref_clear(self, inp: Any, blob_attr: str, mime_attr: str) -> None:
        def _on_change(_e: Any = None) -> None:
            if not str(inp.value or "").strip():
                setattr(self.state, blob_attr, b"")
                setattr(self.state, mime_attr, "")

        inp.on_value_change(_on_change)

    def _set_builder_card_highlight(self, card: Any, *, active: bool) -> None:
        if active:
            card.classes(add=self._EDIT_CARD_HIGHLIGHT)
            try:
                ui.run_javascript(
                    f"const el = document.getElementById('c{card.id}'); "
                    f"if (el) el.scrollIntoView({{behavior: 'smooth', block: 'center'}});"
                )
            except (AttributeError, RuntimeError, TypeError):
                pass
        else:
            card.classes(remove=self._EDIT_CARD_HIGHLIGHT)

    def _set_editor_mode(
        self,
        *,
        item_id: int | None,
        entity_label: str,
        badge_el: Any,
        save_btn: Any,
        copy_btn: Any,
    ) -> int | None:
        if item_id is not None and self.can_update:
            badge_el.text = f"Editing #{item_id}"
            badge_el.props("color=secondary")
            save_btn.text = f"Update {entity_label}"
            copy_btn.visible = True
            return item_id
        badge_el.text = f"Copied from #{item_id} (Add New)" if item_id is not None else f"New {entity_label}"
        badge_el.props("color=primary")
        save_btn.text = f"Create {entity_label}"
        copy_btn.visible = False
        return None

    def _populate_connector_editor(self, cid: int | None) -> None:
        conns_map, _ = load_catalog_maps(self.db_path)
        c = conns_map.get(cid) if cid is not None else None
        self._loaded_conn_id = int(cid) if c is not None else None
        self.state.conn_id = self._set_editor_mode(
            item_id=cid if c is not None else None,
            entity_label="Connector",
            badge_el=self.conn_mode_badge,
            save_btn=self.save_conn_btn,
            copy_btn=self.save_conn_copy_btn,
        )
        if c is None:
            self._set_builder_card_highlight(self.conn_builder_card, active=False)
        self.comp_conn_pn.value = c.part_number if c else ""
        self.comp_conn_alt_pn.value = ", ".join(c.alt_part_numbers) if c else ""
        self.comp_conn_name.value = c.name if c else ""
        self.comp_conn_type.value = c.conn_type if c else "D-Sub"
        self.comp_conn_sub.value = c.subtype if c else "female"
        self.comp_conn_pins_cnt.value = c.pin_count if c else 4
        self.comp_conn_cur_a.value = float(c.rated_current_a) if c else 3.0
        self.comp_conn_pins_csv.value = ", ".join(normalize_pin_labels(c.pins, c.pin_count)) if c else ""
        self.comp_conn_has_case.value = bool(c.has_case) if c else False
        self.state.conn_img_blob = bytes(c.image_blob) if c else b""
        self.state.conn_img_mime = c.image_mime if c else ""
        self.comp_conn_img.value = c.image_path if c else ""

    def _populate_wire_editor(self, wid: int | None) -> None:
        _, wires_map = load_catalog_maps(self.db_path)
        w = wires_map.get(wid) if wid is not None else None
        self._loaded_wire_id = int(wid) if w is not None else None
        self.state.wire_id = self._set_editor_mode(
            item_id=wid if w is not None else None,
            entity_label="Wire Spec",
            badge_el=self.wire_mode_badge,
            save_btn=self.save_wire_btn,
            copy_btn=self.save_wire_copy_btn,
        )
        if w is None:
            self._set_builder_card_highlight(self.wire_builder_card, active=False)
        self.comp_wire_pn.value = w.part_number if w else ""
        self.comp_wire_alt_pn.value = ", ".join(w.alt_part_numbers) if w else ""
        self.comp_wire_name.value = w.name if w else ""
        self.comp_wire_gauge.value = w.gauge if w else "0.25 mm2"
        self.comp_wire_type.value = (w.wire_type or "Multi-core") if w else "Multi-core"
        self.comp_wire_cur_a.value = float(w.rated_current_a) if w else 3.0
        self.comp_wire_colors.value = ", ".join(w.colors) if w else "BN, WH, BU, BK"
        self.comp_wire_has_shield.value = bool(w.has_shield) if w else False
        self.state.wire_img_blob = bytes(w.image_blob) if w else b""
        self.state.wire_img_mime = w.image_mime if w else ""
        self.comp_wire_img.value = w.image_path if w else ""

    def _refresh_catalog_tables(self) -> None:
        if self._syncing_filters:
            return
        conns_map, wires_map = load_catalog_maps(self.db_path)

        f_cpn = str(self.fc_pn_inp.value or "").strip().lower()
        f_cname = str(self.fc_name_inp.value or "").strip().lower()
        f_ctype = str(self.fc_type_inp.value or "").strip().lower()

        c_rows: list[dict[str, Any]] = []
        for cid, c in conns_map.items():
            alts_str = ", ".join(c.alt_part_numbers)
            if f_cpn and (f_cpn not in c.part_number.lower() and f_cpn not in alts_str.lower()):
                continue
            if f_cname and f_cname not in c.name.lower():
                continue
            if f_ctype and f_ctype not in c.conn_type.lower():
                continue
            c_rows.append(
                {
                    "id": int(cid),
                    "part_number": c.part_number,
                    "alt_part_numbers_str": alts_str,
                    "name": c.name,
                    "conn_type": c.conn_type,
                    "subtype": c.subtype,
                    "pin_count": int(c.pin_count),
                    "rated_current_a": round(float(c.rated_current_a), 2),
                    "pins_str": ", ".join(c.pins),
                    "has_case_str": "CASE" if c.has_case else "—",
                    "image_path": c.image_path,
                }
            )
        self.conn_table.rows = c_rows
        sel_c = next((r for r in c_rows if r["id"] == self.state.conn_id), None)
        self.conn_table.selected = [sel_c] if sel_c else []
        self.conn_table.update()

        f_wpn = str(self.fw_pn_inp.value or "").strip().lower()
        f_wname = str(self.fw_name_inp.value or "").strip().lower()
        f_wgauge = str(self.fw_gauge_inp.value or "").strip().lower()

        w_rows: list[dict[str, Any]] = []
        for wid, w in wires_map.items():
            alts_str = ", ".join(w.alt_part_numbers)
            if f_wpn and (f_wpn not in w.part_number.lower() and f_wpn not in alts_str.lower()):
                continue
            if f_wname and f_wname not in w.name.lower():
                continue
            if f_wgauge and f_wgauge not in w.gauge.lower():
                continue
            w_rows.append(
                {
                    "id": int(wid),
                    "part_number": w.part_number,
                    "alt_part_numbers_str": alts_str,
                    "name": w.name,
                    "gauge": w.gauge,
                    "wire_type": w.wire_type,
                    "rated_current_a": round(float(w.rated_current_a), 2),
                    "colors_str": ", ".join(w.colors),
                    "has_shield_str": "SHLD" if w.has_shield else "—",
                    "image_path": w.image_path,
                }
            )
        self.wire_table.rows = w_rows
        sel_w = next((r for r in w_rows if r["id"] == self.state.wire_id), None)
        self.wire_table.selected = [sel_w] if sel_w else []
        self.wire_table.update()

    def refresh_catalog_ui(self) -> None:
        self.reload_catalog_options()
        self._refresh_catalog_tables()

    def _start_new_catalog_item(self, populate_fn: Callable[[int | None], None], table: Any) -> None:
        populate_fn(None)
        table.selected = []
        table.update()

    def _edit_catalog_item_in_builder(
        self,
        *,
        table: Any,
        fallback_id: int | None,
        populate_fn: Callable[[int | None], None],
        tab_el: Any,
        card_el: Any,
        kind_label: str,
    ) -> None:
        item_id = selected_table_row_id(table, fallback_id)
        if item_id is None:
            ui.notify(f"Select a {kind_label} row first.", type="warning")
            return
        populate_fn(int(item_id))
        self._refresh_catalog_tables()
        self.top_tabs.value = tab_el
        self._set_builder_card_highlight(card_el, active=True)

    def _finish_catalog_save(
        self,
        *,
        kind_label: str,
        state_attr: str,
        saved_id: int,
        target_id: int | None,
        pn: str,
        populate_fn: Callable[[int | None], None],
        start_new_fn: Callable[[], None],
    ) -> None:
        clear_report_cache()
        if self.can_update:
            setattr(self.state, state_attr, saved_id)
            self.refresh_catalog_ui()
            populate_fn(saved_id)
        else:
            start_new_fn()
            self.refresh_catalog_ui()
        self.on_catalog_mutated()
        action_word = "Created" if target_id is None else "Updated"
        logger.info("catalog.%s.%s id=%s pn=%s", kind_label, action_word.lower(), saved_id, pn)
        self.set_status(f"{action_word} {kind_label} {pn}")
        ui.notify(f"{action_word} {kind_label} {pn}", type="positive")

    def _execute_delete_catalog_row(
        self,
        *,
        row_id: int,
        kind_label: str,
        delete_fn: Callable[[Any, int], None],
        on_deleted: Callable[[], None],
    ) -> None:
        if not self.state.caps.can_delete_catalog:
            ui.notify(f"Only admins can delete {kind_label}s.", type="negative")
            return
        try:
            delete_fn(self.db_path, int(row_id))
        except ValueError as exc:
            ui.notify(str(exc), type="warning")
            return
        logger.info("catalog.%s.deleted id=%s", kind_label, row_id)
        clear_report_cache()
        on_deleted()
        self.refresh_catalog_ui()
        self.on_catalog_mutated()
        self.set_status(f"Deleted {kind_label} #{row_id}")

    def _open_delete_confirm_modal(
        self,
        *,
        row_id: int | None,
        kind_label: str,
        item_desc: str,
        delete_fn: Callable[[Any, int], None],
        on_deleted: Callable[[], None],
    ) -> None:
        if not self.state.caps.can_delete_catalog:
            ui.notify(f"Only admins can delete {kind_label}s.", type="negative")
            return
        if row_id is None:
            ui.notify(f"Select a {kind_label} row to delete.", type="warning")
            return
        self._del_dlg.clear()
        with self._del_dlg, ui.card().classes("w-[420px] max-w-[95vw] p-4 gap-3"):
            ui.label(f"Delete {kind_label.title()}").classes("font-bold text-base text-red-700")
            ui.label(f"Permanently delete {item_desc}? This cannot be undone.").classes("text-sm text-slate-700")
            with ui.row().classes("w-full justify-end gap-2 mt-1"):
                ui.button("Cancel", on_click=self._del_dlg.close).props("flat dense size=sm")

                def _confirm() -> None:
                    self._del_dlg.close()
                    self._execute_delete_catalog_row(
                        row_id=int(row_id),
                        kind_label=kind_label,
                        delete_fn=delete_fn,
                        on_deleted=on_deleted,
                    )

                ui.button(f"Delete {kind_label.title()}", icon="delete_forever", on_click=_confirm).props(
                    "dense size=sm color=negative"
                )
        self._del_dlg.open()

    def start_new_connector(self) -> None:
        self._start_new_catalog_item(self._populate_connector_editor, self.conn_table)

    def _new_connector_and_open(self) -> None:
        self.start_new_connector()
        self.top_tabs.value = self.tab_connectors

    def _edit_selected_connector_in_builder(self) -> None:
        self._edit_catalog_item_in_builder(
            table=self.conn_table,
            fallback_id=self.state.conn_id,
            populate_fn=self._populate_connector_editor,
            tab_el=self.tab_connectors,
            card_el=self.conn_builder_card,
            kind_label="connector",
        )

    def save_connector(self, as_new: bool = False) -> None:
        if not self.state.caps.can_add_catalog:
            ui.notify("Editor or Admin role required.", type="negative")
            return
        pn = (self.comp_conn_pn.value or "").strip()
        name = (self.comp_conn_name.value or "").strip()
        if not pn or not name:
            ui.notify("Connector Part Number and Name are required.", type="warning")
            return
        pin_cnt_val = max(1, safe_int(self.comp_conn_pins_cnt.value, 4))
        raw_pins = [p.strip() for p in (self.comp_conn_pins_csv.value or "").split(",") if p.strip()]
        pins = normalize_pin_labels(raw_pins, pin_cnt_val)
        cur_a_val = max(0.0, safe_float(self.comp_conn_cur_a.value, 3.0))
        alts = parse_alt_part_numbers(self.comp_conn_alt_pn.value)
        conn_img_val = (self.comp_conn_img.value or "").strip()
        target_conn_id = None if as_new else self.state.conn_id
        if target_conn_id is not None and not self.state.caps.can_update_catalog:
            ui.notify("Only admins can update existing connectors.", type="negative")
            return
        try:
            saved_id = save_connector(
                self.db_path,
                pn,
                name,
                (self.comp_conn_type.value or "Generic").strip() or "Generic",
                (self.comp_conn_sub.value or "female").strip() or "female",
                pins,
                alt_part_numbers=alts,
                connector_id=target_conn_id,
                rated_current_a=cur_a_val,
                image_path=conn_img_val,
                image_blob=(self.state.conn_img_blob or None) if conn_img_val else None,
                image_mime=str(self.state.conn_img_mime or "") if conn_img_val else "",
                has_case=bool(self.comp_conn_has_case.value),
                allow_update=(not as_new) and self.state.caps.can_update_catalog,
            )
        except ValueError as exc:
            ui.notify(str(exc), type="negative")
            return
        self._finish_catalog_save(
            kind_label="connector",
            state_attr="conn_id",
            saved_id=saved_id,
            target_id=target_conn_id,
            pn=pn,
            populate_fn=self._populate_connector_editor,
            start_new_fn=self.start_new_connector,
        )

    def _confirm_delete_selected_connector(self) -> None:
        pn = (self.comp_conn_pn.value or "").strip()
        desc = f"connector #{self.state.conn_id} ({pn})" if pn else f"connector #{self.state.conn_id}"
        self._open_delete_confirm_modal(
            row_id=self.state.conn_id,
            kind_label="connector",
            item_desc=desc,
            delete_fn=delete_connector,
            on_deleted=lambda: self._populate_connector_editor(None),
        )

    def start_new_wire(self) -> None:
        self._start_new_catalog_item(self._populate_wire_editor, self.wire_table)

    def _new_wire_and_open(self) -> None:
        self.start_new_wire()
        self.top_tabs.value = self.tab_wires

    def _edit_selected_wire_in_builder(self) -> None:
        self._edit_catalog_item_in_builder(
            table=self.wire_table,
            fallback_id=self.state.wire_id,
            populate_fn=self._populate_wire_editor,
            tab_el=self.tab_wires,
            card_el=self.wire_builder_card,
            kind_label="wire",
        )

    def save_wire(self, as_new: bool = False) -> None:
        if not self.state.caps.can_add_catalog:
            ui.notify("Editor or Admin role required.", type="negative")
            return
        pn = (self.comp_wire_pn.value or "").strip()
        name = (self.comp_wire_name.value or "").strip()
        if not pn or not name:
            ui.notify("Wire Part Number and Name are required.", type="warning")
            return
        colors = [c.strip() for c in (self.comp_wire_colors.value or "").split(",") if c.strip()]
        cur_a_val = max(0.0, safe_float(self.comp_wire_cur_a.value, 3.0))
        alts = parse_alt_part_numbers(self.comp_wire_alt_pn.value)
        wire_img_val = (self.comp_wire_img.value or "").strip()
        target_wire_id = None if as_new else self.state.wire_id
        if target_wire_id is not None and not self.state.caps.can_update_catalog:
            ui.notify("Only admins can update existing wires.", type="negative")
            return
        try:
            saved_id = save_wire(
                self.db_path,
                pn,
                name,
                (self.comp_wire_gauge.value or "0.25 mm2").strip() or "0.25 mm2",
                (self.comp_wire_type.value or "Multi-core").strip() or "Multi-core",
                colors,
                alt_part_numbers=alts,
                wire_id=target_wire_id,
                rated_current_a=cur_a_val,
                image_path=wire_img_val,
                image_blob=(self.state.wire_img_blob or None) if wire_img_val else None,
                image_mime=str(self.state.wire_img_mime or "") if wire_img_val else "",
                has_shield=bool(self.comp_wire_has_shield.value),
                allow_update=(not as_new) and self.state.caps.can_update_catalog,
            )
        except ValueError as exc:
            ui.notify(str(exc), type="negative")
            return
        self._finish_catalog_save(
            kind_label="wire",
            state_attr="wire_id",
            saved_id=saved_id,
            target_id=target_wire_id,
            pn=pn,
            populate_fn=self._populate_wire_editor,
            start_new_fn=self.start_new_wire,
        )

    def _confirm_delete_selected_wire(self) -> None:
        pn = (self.comp_wire_pn.value or "").strip()
        desc = f"wire spec #{self.state.wire_id} ({pn})" if pn else f"wire spec #{self.state.wire_id}"
        self._open_delete_confirm_modal(
            row_id=self.state.wire_id,
            kind_label="wire",
            item_desc=desc,
            delete_fn=delete_wire,
            on_deleted=lambda: self._populate_wire_editor(None),
        )

    def _on_conn_select(self, e: Any) -> None:
        cid = extract_selected_id(e, self.conn_table)
        if cid is not None and cid != self._loaded_conn_id:
            self._populate_connector_editor(cid)

    def _on_wire_select(self, e: Any) -> None:
        wid = extract_selected_id(e, self.wire_table)
        if wid is not None and wid != self._loaded_wire_id:
            self._populate_wire_editor(wid)

    def clear_filters(self) -> None:
        self._syncing_filters = True
        try:
            for el in (
                self.fc_pn_inp,
                self.fc_name_inp,
                self.fc_type_inp,
                self.fw_pn_inp,
                self.fw_name_inp,
                self.fw_gauge_inp,
            ):
                el.value = ""
        finally:
            self._syncing_filters = False
        self._refresh_catalog_tables()

    def to_controller(self) -> AdminCatalogTabsController:
        return AdminCatalogTabsController(
            refresh_catalog_ui=self.refresh_catalog_ui,
            start_new_connector=self.start_new_connector,
            save_connector=self.save_connector,
            start_new_wire=self.start_new_wire,
            save_wire=self.save_wire,
            clear_filters=self.clear_filters,
            view=self,
        )


def build_admin_catalog_tabs(
    *,
    state: SessionState,
    top_tabs: Any,
    tab_connectors: Any,
    tab_wires: Any,
    set_status: Callable[[str], None],
    reload_catalog_options: Callable[[], tuple[dict[int, str], dict[int, str]]],
    on_catalog_mutated: Callable[[], None],
) -> AdminCatalogTabsController:
    """Instantiate Tabs 3-4 (Connectors & Wires) for editor (add-only) and admin (full CRUD)."""
    return AdminCatalogTabs(
        state=state,
        top_tabs=top_tabs,
        tab_connectors=tab_connectors,
        tab_wires=tab_wires,
        set_status=set_status,
        reload_catalog_options=reload_catalog_options,
        on_catalog_mutated=on_catalog_mutated,
    ).to_controller()
