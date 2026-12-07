"""Per-session state, role capabilities, and shared UI utilities for Harness Studio."""

from __future__ import annotations

from dataclasses import dataclass, field
from enum import Enum
import inspect
from pathlib import Path
import time
from typing import Any, Callable

from studio.models import DraftHarness, HarnessStage, HarnessType

CAT_L1_OPTIONS = [t.value for t in HarnessType]
CAT_L2_OPTIONS = [s.value for s in HarnessStage]
MAX_IMAGE_UPLOAD_BYTES = 10 * 1024 * 1024  # 10 MiB per uploaded image


class AppRole(str, Enum):
    VIEWER = "viewer"
    EDITOR = "editor"
    ADMIN = "admin"


@dataclass(frozen=True, slots=True)
class RoleCapabilities:
    """Explicit permission matrix derived from the active launch role.

    - viewer: read-only Tab 1 (search, view pictures, open reports/ZIPs)
    - editor: add-only across all 5 tabs (new harnesses/revisions, add images, add catalog/signals; no updates or deletes)
    - admin:  full add, update, and delete across all 5 tabs
    """

    role: AppRole
    is_viewer: bool
    is_editor: bool
    can_edit_harnesses: bool
    can_attach_images: bool
    can_change_status: bool
    can_add_catalog: bool
    can_update_catalog: bool
    can_delete_drawings: bool
    can_delete_catalog: bool

    @classmethod
    def for_role(cls, role: str | AppRole) -> RoleCapabilities:
        norm = role if isinstance(role, AppRole) else AppRole(str(role or "admin").strip().lower())
        return cls(
            role=norm,
            is_viewer=norm == AppRole.VIEWER,
            is_editor=norm == AppRole.EDITOR,
            can_edit_harnesses=norm in {AppRole.EDITOR, AppRole.ADMIN},
            can_attach_images=norm in {AppRole.EDITOR, AppRole.ADMIN},
            can_change_status=norm in {AppRole.EDITOR, AppRole.ADMIN},
            can_add_catalog=norm in {AppRole.EDITOR, AppRole.ADMIN},
            can_update_catalog=norm == AppRole.ADMIN,
            can_delete_drawings=norm == AppRole.ADMIN,
            can_delete_catalog=norm == AppRole.ADMIN,
        )


@dataclass(slots=True)
class SessionState:
    """Per-client UI state (replaces untyped dict and global main_page attributes)."""

    db_path: Path
    caps: RoleCapabilities
    harness_id: int | None = None
    conn_id: int | None = None
    wire_id: int | None = None
    draft_harness: DraftHarness | None = None
    status_msg: str = "Ready"
    conn_img_blob: bytes = b""
    conn_img_mime: str = ""
    wire_img_blob: bytes = b""
    wire_img_mime: str = ""
    editing_group_id: int | None = None
    editing_signal_id: int | None = None
    conn_options: dict[int, str] = field(default_factory=dict)
    wire_options: dict[int, str] = field(default_factory=dict)
    dwg_no: str = ""
    rev: str = "A"


def normalize_cat_l1(val: str | HarnessType | None) -> str:
    return HarnessType.parse(val).value


def normalize_cat_l2(val: str | HarnessStage | None) -> str:
    return HarnessStage.parse(val).value


async def resolve_upload_to_bytes(obj: Any) -> bytes:
    """Read raw bytes from NiceGUI upload event payloads across NiceGUI 2.x/3.x."""
    if obj is None:
        return b""
    if isinstance(obj, (bytes, bytearray)):
        return bytes(obj)
    if isinstance(obj, memoryview):
        return obj.tobytes()
    if hasattr(obj, "read") and callable(obj.read):
        if hasattr(obj, "seek") and callable(obj.seek):
            try:
                seek_res = obj.seek(0)
                if inspect.isawaitable(seek_res):
                    await seek_res
            except (AttributeError, OSError, TypeError, ValueError):
                pass
        res = obj.read()
        if inspect.isawaitable(res):
            res = await res
        if isinstance(res, (bytes, bytearray, memoryview)):
            return bytes(res)
    if hasattr(obj, "getvalue") and callable(obj.getvalue):
        res = obj.getvalue()
        if isinstance(res, (bytes, bytearray, memoryview)):
            return bytes(res)
    return b""


def check_upload_size(raw_bytes: bytes, *, max_bytes: int = MAX_IMAGE_UPLOAD_BYTES) -> str | None:
    """Return a user-facing error message if raw_bytes exceeds max_bytes, else None."""
    if len(raw_bytes) > max_bytes:
        limit_mb = max_bytes / (1024 * 1024)
        actual_mb = len(raw_bytes) / (1024 * 1024)
        return f"Image is too large ({actual_mb:.1f} MB). Maximum allowed size is {limit_mb:g} MB."
    return None


async def extract_upload_payload(e: Any) -> tuple[bytes, str, str]:
    """Extract (raw_bytes, mime_type, filename) from a NiceGUI upload event."""
    fname = str(getattr(e, "name", "") or "")
    mtype = str(getattr(e, "type", "") or "")
    raw_content = getattr(e, "content", None)
    if raw_content is not None:
        data = await resolve_upload_to_bytes(raw_content)
        return data, mtype, fname
    raw_file = getattr(e, "file", None)
    if raw_file is not None:
        fname = fname or str(getattr(raw_file, "name", "") or "")
        mtype = mtype or str(
            getattr(raw_file, "content_type", "") or getattr(raw_file, "type", "") or ""
        )
        data = await resolve_upload_to_bytes(raw_file)
        return data, mtype, fname
    return b"", mtype, fname


def _id_from_items(items: Any) -> int | None:
    if not isinstance(items, list) or not items:
        return None
    first = items[0]
    if isinstance(first, dict) and "id" in first:
        return int(first["id"])
    if isinstance(first, (int, str)) and str(first).isdigit():
        return int(first)
    return None


def extract_selected_id(e: Any, table_el: Any = None) -> int | None:
    """Extract integer row id from a NiceGUI ui.table selection or row-click event."""
    if (hit := _id_from_items(getattr(e, "selection", None))) is not None:
        return hit
    args = getattr(e, "args", None)
    if isinstance(args, list):
        for item in args:
            if isinstance(item, dict) and "id" in item:
                return int(item["id"])
    elif isinstance(args, dict):
        for key in ("rows", "added", "selection"):
            if (hit := _id_from_items(args.get(key))) is not None:
                return hit
        row_arg = args.get("row")
        if isinstance(row_arg, dict) and "id" in row_arg:
            return int(row_arg["id"])
        if "id" in args:
            return int(args["id"])
    if table_el is not None:
        return selected_table_row_id(table_el)
    return None


def selected_table_row_id(table_el: Any, fallback_id: int | None = None) -> int | None:
    """Return the selected row id from a NiceGUI ui.table, falling back to fallback_id."""
    hit = _id_from_items(getattr(table_el, "selected", None))
    if hit is not None:
        return hit
    return int(fallback_id) if fallback_id is not None else None


def safe_int(val: Any, default: int) -> int:
    try:
        return int(float(val))
    except (TypeError, ValueError):
        return default


def safe_float(val: Any, default: float) -> float:
    try:
        return float(val)
    except (TypeError, ValueError):
        return default


_UNSET = object()


def set_select_options(sel: Any, options: Any, value: Any = _UNSET) -> None:
    """Safely update a NiceGUI ui.select's options (and optionally value) without stale-_values resets."""
    if hasattr(sel, "set_options"):
        if value is _UNSET:
            sel.set_options(options)
        else:
            sel.set_options(options, value=value)
        return
    sel.options = options
    if hasattr(sel, "update"):
        sel.update()
    if value is not _UNSET and sel.value != value:
        sel.value = value
        if hasattr(sel, "update"):
            sel.update()


class RowSelectDedup:
    """Suppress back-to-back duplicate row-click/selection events while letting deliberate re-clicks pass."""

    def __init__(self, window_s: float = 0.15) -> None:
        self._window_s = float(window_s)
        self._last: tuple[int, float] | None = None

    def accept(self, row_id: int) -> bool:
        now = time.monotonic()
        if self._last is not None and self._last[0] == row_id and (now - self._last[1]) < self._window_s:
            return False
        self._last = (row_id, now)
        return True

    def reset(self) -> None:
        self._last = None


def apply_editor_mode(
    *,
    item_id: int | None,
    can_update: bool,
    entity_label: str,
    badge_el: Any,
    save_btn: Any,
    copy_btn: Any,
    del_btn: Any = None,
) -> int | None:
    """Update editor header badge/button chrome for Editing vs Add-New/Copy mode."""
    editing = item_id is not None and can_update
    badge_el.text = (
        f"Editing #{item_id}"
        if editing
        else (f"Copied from #{item_id} (Add New)" if item_id is not None else f"New {entity_label}")
    )
    badge_el.props("color=secondary" if editing else "color=primary")
    save_btn.text = f"{'Update' if editing else 'Create'} {entity_label}"
    copy_btn.visible = editing
    if del_btn is not None:
        del_btn.visible = editing
    return int(item_id) if editing else None


def sync_table_rows(table: Any, rows: list[dict[str, Any]], selected_id: int | None) -> None:
    """Update ui.table rows and synchronize single-row selection with selected_id."""
    table.rows = rows
    sel = next((r for r in rows if r["id"] == selected_id), None) if selected_id is not None else None
    table.selected = [sel] if sel else []
    table.update()


def open_confirm_modal(
    dlg: Any,
    *,
    title: str,
    body: str,
    confirm_label: str,
    on_confirm: Callable[[], None],
    confirm_icon: str = "delete_forever",
    confirm_color: str = "negative",
    destructive: bool = True,
) -> None:
    """Render and open a standard Cancel / Confirm dialog inside a persistent ui.dialog container."""
    from nicegui import ui

    dlg.clear()
    card_cls = "w-[440px] max-w-[95vw] p-4 gap-3" if destructive else "w-[30rem] max-w-full p-4 gap-3"
    title_cls = "font-bold text-base text-red-700" if destructive else "text-base font-bold text-slate-800"
    body_cls = "text-sm text-slate-700" if destructive else "text-xs text-slate-600"
    confirm_props = f"dense size=sm color={confirm_color}" if destructive else f"unelevated color={confirm_color}"
    with dlg, ui.card().classes(card_cls):
        ui.label(title).classes(title_cls)
        ui.label(body).classes(body_cls)
        with ui.row().classes("w-full justify-end gap-2 mt-1"):
            ui.button("Cancel", on_click=dlg.close).props("flat dense size=sm color=secondary")

            def _confirm() -> None:
                dlg.close()
                on_confirm()

            ui.button(confirm_label, icon=confirm_icon, on_click=_confirm).props(confirm_props)
    dlg.open()
