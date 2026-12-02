"""Tabs 3-4 (Admin Only): Connectors and Wires catalog editors, tables, and image uploaders."""

from __future__ import annotations

from dataclasses import dataclass
import logging
import sqlite3
from typing import Any, Callable

from nicegui import ui

from studio.catalog import (
    catalog_connection,
    ensure_catalog_tables,
    load_catalog_maps,
    normalize_numeric_pins,
    parse_alt_part_numbers,
    upsert_connector,
    upsert_wire,
)
from studio.state import (
    MAX_IMAGE_UPLOAD_BYTES,
    SessionState,
    check_upload_size,
    extract_selected_id,
    extract_upload_payload,
    safe_float,
    safe_int,
)


logger = logging.getLogger("harness_studio")


@dataclass
class AdminCatalogTabsController:
    """Public hooks exposed by Tabs 3-4 (Connectors & Wires)."""

    refresh_catalog_ui: Callable[[], None]
    populate_connector_editor: Callable[[int | None], None]
    populate_wire_editor: Callable[[int | None], None]
    start_new_connector: Callable[[], None]
    save_connector: Callable[..., None]
    start_new_wire: Callable[[], None]
    save_wire: Callable[..., None]
    clear_filters: Callable[[], None]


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
    """Instantiate Tabs 3-4 (Connectors & Wires) strictly for admin sessions."""
    if not state.caps.can_admin_catalog:
        raise PermissionError("Admin catalog tabs may only be constructed for admin role.")

    db_path = state.db_path

    def _make_image_handlers(kind_label: str, blob_attr: str, mime_attr: str, get_inp: Callable[[], Any]):
        async def _on_upload(e: Any) -> None:
            raw_bytes, mtype, fname = await extract_upload_payload(e)
            if not raw_bytes:
                ui.notify(f"Uploaded {kind_label} image is empty.", type="warning")
                return
            size_err = check_upload_size(raw_bytes)
            if size_err:
                ui.notify(size_err, type="warning")
                return
            setattr(state, blob_attr, raw_bytes)
            setattr(state, mime_attr, mtype)
            get_inp().value = fname or f"db://image/{len(raw_bytes)}B"
            ui.notify(f"Loaded {kind_label} image ({len(raw_bytes)} B) for DB storage.", type="positive")

        def _on_clear() -> None:
            setattr(state, blob_attr, b"")
            setattr(state, mime_attr, "")
            get_inp().value = ""

        return _on_upload, _on_clear

    _on_conn_image_upload, _on_clear_conn_image = _make_image_handlers(
        "connector", "conn_img_blob", "conn_img_mime", lambda: comp_conn_img
    )
    _on_wire_image_upload, _on_clear_wire_image = _make_image_handlers(
        "wire", "wire_img_blob", "wire_img_mime", lambda: comp_wire_img
    )

    # TAB 3: CONNECTORS
    with ui.tab_panel(tab_connectors).classes("p-0 gap-3"):
        # Connector Builder Card
                        with ui.card().classes("w-full p-4 gap-3"):
                            with ui.row().classes("w-full items-center justify-between flex-wrap gap-2"):
                                with ui.row().classes("items-center gap-2"):
                                    ui.label("Connector / Termination Builder").classes("font-bold text-xs uppercase tracking-wider text-slate-600")
                                    conn_mode_badge = ui.badge("New Connector", color="primary").props("outline")
                                with ui.row().classes("items-center gap-2"):
                                    ui.button("Clear Form", icon="backspace", on_click=lambda: _start_new_connector()).props("dense outline size=sm color=secondary").tooltip("Clear fields to create a new connector")
                                    save_conn_btn = ui.button("Create Connector", icon="save", on_click=lambda: _save_connector(as_new=False)).props("dense size=sm color=primary")
                                    save_conn_copy_btn = ui.button("Save as New", icon="content_copy", on_click=lambda: _save_connector(as_new=True)).props("dense outline size=sm color=primary")
                                    save_conn_copy_btn.visible = False
                                    ui.button("Delete", icon="delete", on_click=lambda: _delete_selected_connector()).props("dense flat size=sm color=negative")

                            with ui.row().classes("w-full items-center gap-2 flex-wrap"):
                                comp_conn_pn = ui.input("Part Number", placeholder="e.g. CONN-DE9-M").classes("w-48").props("dense outlined")
                                comp_conn_alt_pn = ui.input(
                                    "Alternative Part Numbers",
                                    placeholder="Comma-separated (e.g. AMP-1734248-1, TE-747904-2)",
                                ).classes("flex-1 min-w-64").props("dense outlined clearable")
                                comp_conn_name = ui.input("Name", placeholder="e.g. D-Sub DE-9 Male").classes("flex-1 min-w-52").props("dense outlined")

                            with ui.row().classes("w-full items-center gap-2 flex-wrap"):
                                comp_conn_type = ui.input("Type", value="D-Sub").classes("w-40").props("dense outlined")
                                comp_conn_sub = ui.input("Subtype / Gender", value="male").classes("w-40").props("dense outlined")
                                comp_conn_pins_cnt = ui.number("Pin Count", value=4, min=1, max=128, step=1).classes("w-28").props("dense outlined")
                                comp_conn_cur_a = ui.number("Rated Current (A)", value=3.0, min=0.0, max=200.0, step=0.25, format="%.2f").classes("w-36").props("dense outlined")
                                comp_conn_pins_csv = ui.input(
                                    "Pin Labels (comma-separated)",
                                    placeholder="Blank for 1..N (e.g. T, R, S)",
                                ).classes("flex-1 min-w-52").props("dense outlined")
                                comp_conn_img = ui.input(
                                    "Stored Image Ref",
                                    placeholder="Uploaded DB image ref or path",
                                ).classes("w-52").props("dense outlined clearable readonly")
                                comp_conn_upload = ui.upload(
                                    label="Upload Connector Image",
                                    on_upload=lambda e: _on_conn_image_upload(e),
                                    auto_upload=True,
                                    max_files=1,
                                    max_file_size=MAX_IMAGE_UPLOAD_BYTES,
                                ).classes("w-60").props("dense outlined accept=image/*")
                                comp_conn_clear_img_btn = ui.button(
                                    "Clear Image",
                                    icon="hide_image",
                                    on_click=lambda: _on_clear_conn_image(),
                                ).props("dense flat size=sm color=negative")

        # Connectors Table
                        with ui.card().classes("w-full p-3 gap-2"):
                            with ui.row().classes("w-full items-center justify-between flex-wrap gap-2"):
                                ui.label("Connectors & Terminations").classes("font-bold text-xs uppercase tracking-wider text-slate-600")
                                with ui.row().classes("items-center gap-2"):
                                    ui.button("New Connector", icon="add", on_click=lambda: _new_connector_and_open()).props("dense outline size=sm color=primary")
                                    ui.button("Edit in Builder", icon="edit", on_click=lambda: _edit_selected_connector_in_builder()).props("dense size=sm color=primary")

                            with ui.row().classes("w-full items-center gap-2 flex-wrap"):
                                fc_pn_inp = ui.input(label="Part Number", placeholder="Filter PN or Alt PN...").classes("w-44").props("dense outlined clearable")
                                fc_name_inp = ui.input(label="Name", placeholder="Filter name...").classes("w-48").props("dense outlined clearable")
                                fc_type_inp = ui.input(label="Type", placeholder="Filter type...").classes("w-36").props("dense outlined clearable")

                            conn_columns = [
                                {"name": "part_number", "label": "Part Number", "field": "part_number", "sortable": True, "align": "left"},
                                {"name": "alt_part_numbers_str", "label": "Alt Part Numbers", "field": "alt_part_numbers_str", "sortable": True, "align": "left"},
                                {"name": "name", "label": "Name", "field": "name", "sortable": True, "align": "left"},
                                {"name": "conn_type", "label": "Type", "field": "conn_type", "sortable": True, "align": "left"},
                                {"name": "subtype", "label": "Gender / Subtype", "field": "subtype", "sortable": True, "align": "left"},
                                {"name": "pin_count", "label": "Pins", "field": "pin_count", "sortable": True, "align": "right"},
                                {"name": "rated_current_a", "label": "Rated (A)", "field": "rated_current_a", "sortable": True, "align": "right"},
                                {"name": "pins_str", "label": "Pin Labels", "field": "pins_str", "sortable": False, "align": "left"},
                                {"name": "image_path", "label": "Image", "field": "image_path", "sortable": True, "align": "left"},
                            ]
                            conn_table = ui.table(
                                columns=conn_columns,
                                rows=[],
                                row_key="id",
                                selection="single",
                            ).classes("w-full text-xs").props("dense flat bordered separator=cell")



    # TAB 4: WIRES & CABLES
    with ui.tab_panel(tab_wires).classes("p-0 gap-3"):
        # Wire / Cable Builder Card
                            wire_builder_card = ui.card().classes("w-full p-4 gap-3 scroll-mt-16")
                            with wire_builder_card:
                                with ui.row().classes("w-full items-center justify-between flex-wrap gap-2"):
                                    with ui.row().classes("items-center gap-2"):
                                        ui.label("Wire / Cable Builder").classes("font-bold text-xs uppercase tracking-wider text-slate-600")
                                        wire_mode_badge = ui.badge("New Wire Spec", color="primary").props("outline")
                                    with ui.row().classes("items-center gap-2"):
                                        ui.button("Clear Form", icon="backspace", on_click=lambda: _start_new_wire()).props("dense outline size=sm color=secondary").tooltip("Clear fields to create a new wire spec")
                                        save_wire_btn = ui.button("Create Wire Spec", icon="save", on_click=lambda: _save_wire(as_new=False)).props("dense size=sm color=primary")
                                        save_wire_copy_btn = ui.button("Save as New", icon="content_copy", on_click=lambda: _save_wire(as_new=True)).props("dense outline size=sm color=primary")
                                        save_wire_copy_btn.visible = False
                                        ui.button("Delete", icon="delete", on_click=lambda: _delete_selected_wire()).props("dense flat size=sm color=negative")

                                with ui.row().classes("w-full items-center gap-2 flex-wrap"):
                                    comp_wire_pn = ui.input("Part Number", placeholder="e.g. WIRE-4C-0.25").classes("w-48").props("dense outlined")
                                    comp_wire_alt_pn = ui.input(
                                        "Alternative Part Numbers",
                                        placeholder="Comma-separated (e.g. LAPP-0026101, HELU-1234)",
                                    ).classes("flex-1 min-w-64").props("dense outlined clearable")
                                    comp_wire_name = ui.input("Name", placeholder="e.g. 4-Core Sensor Cable").classes("flex-1 min-w-52").props("dense outlined")

                                with ui.row().classes("w-full items-center gap-2 flex-wrap"):
                                    comp_wire_gauge = ui.input("Gauge", value="0.25 mm2").classes("w-36").props("dense outlined")
                                    comp_wire_type = ui.input("Cable Type", value="Multi-core").classes("w-40").props("dense outlined")
                                    comp_wire_cur_a = ui.number("Rated Current (A)", value=3.0, min=0.0, max=200.0, step=0.25, format="%.2f").classes("w-36").props("dense outlined")
                                    comp_wire_colors = ui.input(
                                        "Core Colors (comma-separated)",
                                        value="BN, WH, BU, BK",
                                        placeholder="e.g. WH, BN, GN, YE",
                                    ).classes("flex-1 min-w-52").props("dense outlined")
                                    comp_wire_img = ui.input(
                                        "Stored Image Ref",
                                        placeholder="Uploaded DB image ref or path",
                                    ).classes("w-52").props("dense outlined clearable readonly")
                                    comp_wire_upload = ui.upload(
                                        label="Upload Wire Image",
                                        on_upload=lambda e: _on_wire_image_upload(e),
                                        auto_upload=True,
                                        max_files=1,
                                        max_file_size=MAX_IMAGE_UPLOAD_BYTES,
                                    ).classes("w-60").props("dense outlined accept=image/*")
                                    comp_wire_clear_img_btn = ui.button(
                                        "Clear Image",
                                        icon="hide_image",
                                        on_click=lambda: _on_clear_wire_image(),
                                    ).props("dense flat size=sm color=negative")

        # Wires / Cables Table
                            with ui.card().classes("w-full p-3 gap-2"):
                                with ui.row().classes("w-full items-center justify-between flex-wrap gap-2"):
                                    ui.label("Wires & Cables").classes("font-bold text-xs uppercase tracking-wider text-slate-600")
                                    with ui.row().classes("items-center gap-2"):
                                        ui.button("New Wire Spec", icon="add", on_click=lambda: _new_wire_and_open()).props("dense outline size=sm color=primary")
                                        ui.button("Edit in Builder", icon="edit", on_click=lambda: _edit_selected_wire_in_builder()).props("dense size=sm color=primary")

                                with ui.row().classes("w-full items-center gap-2 flex-wrap"):
                                    fw_pn_inp = ui.input(label="Part Number", placeholder="Filter PN or Alt PN...").classes("w-44").props("dense outlined clearable")
                                    fw_name_inp = ui.input(label="Name", placeholder="Filter name...").classes("w-48").props("dense outlined clearable")
                                    fw_gauge_inp = ui.input(label="Gauge", placeholder="Filter gauge...").classes("w-36").props("dense outlined clearable")

                                wire_columns = [
                                    {"name": "part_number", "label": "Part Number", "field": "part_number", "sortable": True, "align": "left"},
                                    {"name": "alt_part_numbers_str", "label": "Alt Part Numbers", "field": "alt_part_numbers_str", "sortable": True, "align": "left"},
                                    {"name": "name", "label": "Name", "field": "name", "sortable": True, "align": "left"},
                                    {"name": "gauge", "label": "Gauge", "field": "gauge", "sortable": True, "align": "left"},
                                    {"name": "wire_type", "label": "Cable Type", "field": "wire_type", "sortable": True, "align": "left"},
                                    {"name": "rated_current_a", "label": "Rated (A)", "field": "rated_current_a", "sortable": True, "align": "right"},
                                    {"name": "colors_str", "label": "Core Colors", "field": "colors_str", "sortable": False, "align": "left"},
                                    {"name": "image_path", "label": "Image", "field": "image_path", "sortable": True, "align": "left"},
                                ]
                                wire_table = ui.table(
                                    columns=wire_columns,
                                    rows=[],
                                    row_key="id",
                                    selection="single",
                                ).classes("w-full text-xs").props("dense flat bordered separator=cell")




    def _populate_connector_editor(cid: int | None) -> None:
        conns_map, _ = load_catalog_maps(db_path)
        if cid is not None and cid in conns_map:
            c = conns_map[cid]
            state.conn_id = cid
            conn_mode_badge.text = f"Editing #{cid}"
            conn_mode_badge.props("color=secondary")
            save_conn_btn.text = "Update Connector"
            save_conn_copy_btn.visible = True
            comp_conn_pn.value = c.part_number
            comp_conn_alt_pn.value = ", ".join(c.alt_part_numbers)
            comp_conn_name.value = c.name
            comp_conn_type.value = c.conn_type
            comp_conn_sub.value = c.subtype
            comp_conn_pins_cnt.value = c.pin_count
            comp_conn_cur_a.value = float(getattr(c, "rated_current_a", 3.0))
            comp_conn_pins_csv.value = ", ".join(normalize_numeric_pins(c.pins, c.pin_count))
            state.conn_img_blob = bytes(getattr(c, "image_blob", b"") or b"")
            state.conn_img_mime = str(getattr(c, "image_mime", "") or "")
            comp_conn_img.value = str(getattr(c, "image_path", "") or "")
        else:
            state.conn_id = None
            conn_mode_badge.text = "New Connector"
            conn_mode_badge.props("color=primary")
            save_conn_btn.text = "Create Connector"
            save_conn_copy_btn.visible = False
            comp_conn_pn.value = ""
            comp_conn_alt_pn.value = ""
            comp_conn_name.value = ""
            comp_conn_type.value = "D-Sub"
            comp_conn_sub.value = "female"
            comp_conn_pins_cnt.value = 4
            comp_conn_cur_a.value = 3.0
            comp_conn_pins_csv.value = ""
            state.conn_img_blob = b""
            state.conn_img_mime = ""
            comp_conn_img.value = ""

    def _populate_wire_editor(wid: int | None) -> None:
        _, wires_map = load_catalog_maps(db_path)
        if wid is not None and wid in wires_map:
            w = wires_map[wid]
            state.wire_id = wid
            wire_mode_badge.text = f"Editing #{wid}"
            wire_mode_badge.props("color=secondary")
            save_wire_btn.text = "Update Wire Spec"
            save_wire_copy_btn.visible = True
            comp_wire_pn.value = w.part_number
            comp_wire_alt_pn.value = ", ".join(w.alt_part_numbers)
            comp_wire_name.value = w.name
            comp_wire_gauge.value = w.gauge
            comp_wire_type.value = w.wire_type or "Multi-core"
            comp_wire_cur_a.value = float(getattr(w, "rated_current_a", 3.0))
            comp_wire_colors.value = ", ".join(w.colors)
            state.wire_img_blob = bytes(getattr(w, "image_blob", b"") or b"")
            state.wire_img_mime = str(getattr(w, "image_mime", "") or "")
            comp_wire_img.value = str(getattr(w, "image_path", "") or "")
        else:
            state.wire_id = None
            wire_mode_badge.text = "New Wire Spec"
            wire_mode_badge.props("color=primary")
            save_wire_btn.text = "Create Wire Spec"
            save_wire_copy_btn.visible = False
            comp_wire_pn.value = ""
            comp_wire_alt_pn.value = ""
            comp_wire_name.value = ""
            comp_wire_gauge.value = "0.25 mm2"
            comp_wire_type.value = "Multi-core"
            comp_wire_cur_a.value = 3.0
            comp_wire_colors.value = "BN, WH, BU, BK"
            state.wire_img_blob = b""
            state.wire_img_mime = ""
            comp_wire_img.value = ""

    def _refresh_catalog_tables() -> None:
        conns_map, wires_map = load_catalog_maps(db_path)

        f_cpn = str(fc_pn_inp.value or "").strip().lower()
        f_cname = str(fc_name_inp.value or "").strip().lower()
        f_ctype = str(fc_type_inp.value or "").strip().lower()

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
                    "rated_current_a": round(float(getattr(c, "rated_current_a", 3.0)), 2),
                    "pins_str": ", ".join(c.pins),
                    "image_path": str(getattr(c, "image_path", "") or ""),
                }
            )
        conn_table.rows = c_rows
        sel_c = next((r for r in c_rows if r["id"] == state.conn_id), None)
        conn_table.selected = [sel_c] if sel_c else []
        conn_table.update()

        f_wpn = str(fw_pn_inp.value or "").strip().lower()
        f_wname = str(fw_name_inp.value or "").strip().lower()
        f_wgauge = str(fw_gauge_inp.value or "").strip().lower()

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
                    "rated_current_a": round(float(getattr(w, "rated_current_a", 3.0)), 2),
                    "colors_str": ", ".join(w.colors),
                    "image_path": str(getattr(w, "image_path", "") or ""),
                }
            )
        wire_table.rows = w_rows
        sel_w = next((r for r in w_rows if r["id"] == state.wire_id), None)
        wire_table.selected = [sel_w] if sel_w else []
        wire_table.update()

    def _refresh_catalog_ui() -> None:
        reload_catalog_options()
        _refresh_catalog_tables()

    def _start_new_connector() -> None:
        _populate_connector_editor(None)
        conn_table.selected = []
        conn_table.update()

    def _new_connector_and_open() -> None:
        _start_new_connector()
        top_tabs.value = tab_connectors


    def _selected_table_id(table_el: Any, fallback_id: int | None) -> int | None:
        t_sel = getattr(table_el, "selected", None) or []
        if t_sel and isinstance(t_sel[0], dict) and "id" in t_sel[0]:
            return int(t_sel[0]["id"])
        return fallback_id

    def _edit_selected_connector_in_builder() -> None:
        cid = _selected_table_id(conn_table, state.conn_id)
        if cid is None:
            ui.notify("Select a connector row first.", type="warning")
            return
        _populate_connector_editor(int(cid))
        _refresh_catalog_tables()
        top_tabs.value = tab_connectors

    def _save_connector(as_new: bool = False) -> None:
        if not state.caps.can_admin_catalog:
            ui.notify("Admin role required.", type="negative")
            return
        pn = (comp_conn_pn.value or "").strip()
        name = (comp_conn_name.value or "").strip()
        if not pn or not name:
            ui.notify("Connector Part Number and Name are required.", type="warning")
            return
        pin_cnt_val = max(1, safe_int(comp_conn_pins_cnt.value, 4))
        raw_pins = [p.strip() for p in (comp_conn_pins_csv.value or "").split(",") if p.strip()]
        pins = normalize_numeric_pins(raw_pins, pin_cnt_val)
        cur_a_val = max(0.0, safe_float(comp_conn_cur_a.value, 3.0))
        alts = parse_alt_part_numbers(comp_conn_alt_pn.value)
        conn_img_val = (comp_conn_img.value or "").strip()
        target_conn_id = None if as_new else state.conn_id
        ensure_catalog_tables(db_path)
        try:
            with catalog_connection(db_path) as conn:
                saved_id = upsert_connector(
                    conn,
                    pn,
                    name,
                    (comp_conn_type.value or "Generic").strip() or "Generic",
                    (comp_conn_sub.value or "female").strip() or "female",
                    pins,
                    alt_part_numbers=alts,
                    connector_id=target_conn_id,
                    rated_current_a=cur_a_val,
                    image_path=conn_img_val,
                    image_blob=state.conn_img_blob or None,
                    image_mime=str(state.conn_img_mime or ""),
                )
        except ValueError as exc:
            ui.notify(str(exc), type="negative")
            return
        state.conn_id = saved_id
        _refresh_catalog_ui()
        _populate_connector_editor(saved_id)
        on_catalog_mutated()
        action_word = "Created" if target_conn_id is None else "Updated"
        logger.info("catalog.connector.%s id=%s pn=%s", action_word.lower(), saved_id, pn)
        set_status(f"{action_word} connector {pn}")
        ui.notify(f"{action_word} connector {pn}", type="positive")

    def _delete_selected_connector() -> None:
        if not state.caps.can_admin_catalog:
            ui.notify("Admin role required.", type="negative")
            return
        cid = state.conn_id
        if cid is None:
            ui.notify("Select a connector row to delete.", type="warning")
            return
        try:
            with catalog_connection(db_path) as conn:
                in_use = conn.execute("SELECT COUNT(*) FROM harness_endpoints WHERE connector_id = ?", (int(cid),)).fetchone()[0]
                if in_use:
                    ui.notify("Connector is referenced by one or more harness endpoints.", type="warning")
                    return
                conn.execute("DELETE FROM connectors WHERE id = ?", (int(cid),))
        except sqlite3.IntegrityError:
            ui.notify("Connector is referenced by one or more harness endpoints.", type="warning")
            return
        logger.info("catalog.connector.deleted id=%s", cid)
        _populate_connector_editor(None)
        _refresh_catalog_ui()
        set_status(f"Deleted connector #{cid}")

    def _start_new_wire() -> None:
        _populate_wire_editor(None)
        wire_table.selected = []
        wire_table.update()

    def _new_wire_and_open() -> None:
        _start_new_wire()
        top_tabs.value = tab_wires

    def _edit_selected_wire_in_builder() -> None:
        wid = _selected_table_id(wire_table, state.wire_id)
        if wid is None:
            ui.notify("Select a wire row first.", type="warning")
            return
        _populate_wire_editor(int(wid))
        _refresh_catalog_tables()
        top_tabs.value = tab_wires
        wire_builder_card.classes(add="ring-2 ring-blue-500 bg-blue-50/20")
        try:
            ui.run_javascript(
                f"const el = document.getElementById('c{wire_builder_card.id}'); "
                f"if (el) el.scrollIntoView({{behavior: 'smooth', block: 'center'}});"
            )
        except (AttributeError, RuntimeError, TypeError):
            pass

    def _save_wire(as_new: bool = False) -> None:
        if not state.caps.can_admin_catalog:
            ui.notify("Admin role required.", type="negative")
            return
        pn = (comp_wire_pn.value or "").strip()
        name = (comp_wire_name.value or "").strip()
        if not pn or not name:
            ui.notify("Wire Part Number and Name are required.", type="warning")
            return
        colors = [c.strip() for c in (comp_wire_colors.value or "").split(",") if c.strip()]
        cur_a_val = max(0.0, safe_float(comp_wire_cur_a.value, 3.0))
        alts = parse_alt_part_numbers(comp_wire_alt_pn.value)
        wire_img_val = (comp_wire_img.value or "").strip()
        target_wire_id = None if as_new else state.wire_id
        ensure_catalog_tables(db_path)
        try:
            with catalog_connection(db_path) as conn:
                saved_id = upsert_wire(
                    conn,
                    pn,
                    name,
                    (comp_wire_gauge.value or "0.25 mm2").strip() or "0.25 mm2",
                    (comp_wire_type.value or "Multi-core").strip() or "Multi-core",
                    colors,
                    alt_part_numbers=alts,
                    wire_id=target_wire_id,
                    rated_current_a=cur_a_val,
                    image_path=wire_img_val,
                    image_blob=state.wire_img_blob or None,
                    image_mime=str(state.wire_img_mime or ""),
                )
        except ValueError as exc:
            ui.notify(str(exc), type="negative")
            return
        state.wire_id = saved_id
        _refresh_catalog_ui()
        _populate_wire_editor(saved_id)
        on_catalog_mutated()
        action_word = "Created" if target_wire_id is None else "Updated"
        logger.info("catalog.wire.%s id=%s pn=%s", action_word.lower(), saved_id, pn)
        set_status(f"{action_word} wire {pn}")
        ui.notify(f"{action_word} wire {pn}", type="positive")

    def _delete_selected_wire() -> None:
        if not state.caps.can_admin_catalog:
            ui.notify("Admin role required.", type="negative")
            return
        wid = state.wire_id
        if wid is None:
            ui.notify("Select a wire row to delete.", type="warning")
            return
        try:
            with catalog_connection(db_path) as conn:
                in_use = conn.execute("SELECT COUNT(*) FROM harness_cables WHERE wire_id = ?", (int(wid),)).fetchone()[0]
                if in_use:
                    ui.notify("Wire spec is referenced by one or more harness cables.", type="warning")
                    return
                conn.execute("DELETE FROM wires WHERE id = ?", (int(wid),))
        except sqlite3.IntegrityError:
            ui.notify("Wire spec is referenced by one or more harness cables.", type="warning")
            return
        logger.info("catalog.wire.deleted id=%s", wid)
        _populate_wire_editor(None)
        _refresh_catalog_ui()
        set_status(f"Deleted wire #{wid}")

    def _on_conn_filter_change(e=None) -> None:
        _refresh_catalog_tables()

    def _on_conn_select(e) -> None:
        cid = extract_selected_id(e, conn_table)
        if cid is not None:
            _populate_connector_editor(cid)

    def _on_wire_filter_change(e=None) -> None:
        _refresh_catalog_tables()

    def _on_wire_select(e) -> None:
        wid = extract_selected_id(e, wire_table)
        if wid is not None:
            _populate_wire_editor(wid)

    for _fc_inp in (fc_pn_inp, fc_name_inp, fc_type_inp):
        _fc_inp.on_value_change(_on_conn_filter_change)
    conn_table.on("selection", _on_conn_select)
    conn_table.on("row-click", _on_conn_select)

    for _fw_inp in (fw_pn_inp, fw_name_inp, fw_gauge_inp):
        _fw_inp.on_value_change(_on_wire_filter_change)
    wire_table.on("selection", _on_wire_select)
    wire_table.on("row-click", _on_wire_select)

    def _clear_filters() -> None:
        for _el in (fc_pn_inp, fc_name_inp, fc_type_inp, fw_pn_inp, fw_name_inp, fw_gauge_inp):
            _el.value = ""


    return AdminCatalogTabsController(
        refresh_catalog_ui=_refresh_catalog_ui,
        populate_connector_editor=_populate_connector_editor,
        populate_wire_editor=_populate_wire_editor,
        start_new_connector=_start_new_connector,
        save_connector=_save_connector,
        start_new_wire=_start_new_wire,
        save_wire=_save_wire,
        clear_filters=_clear_filters,
    )
