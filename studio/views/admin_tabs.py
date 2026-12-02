"""Tabs 3-6 (Admin Only): coordinator delegating to admin_catalog_tabs and admin_signal_tabs."""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any, Callable

from studio.state import SessionState
from studio.views.admin_catalog_tabs import build_admin_catalog_tabs
from studio.views.admin_signal_tabs import build_admin_signal_tabs


@dataclass
class AdminTabsController:
    """Public hooks exposed by the admin-only catalog & signal SSOT tabs."""

    refresh_catalog_ui: Callable[[], None]
    populate_connector_editor: Callable[[int | None], None]
    populate_wire_editor: Callable[[int | None], None]
    start_new_connector: Callable[[], None]
    save_connector: Callable[..., None]
    start_new_wire: Callable[[], None]
    save_wire: Callable[..., None]
    clear_signal_editor: Callable[[], None]
    clear_filters: Callable[[], None]


def build_admin_tabs(
    *,
    state: SessionState,
    top_tabs: Any,
    tab_connectors: Any,
    tab_wires: Any,
    tab_groups: Any,
    tab_signals: Any,
    set_status: Callable[[str], None],
    reload_catalog_options: Callable[[], tuple[dict[int, str], dict[int, str]]],
    on_catalog_mutated: Callable[[], None],
    on_signal_groups_changed: Callable[[], None],
) -> AdminTabsController:
    """Instantiate Tabs 3-6 strictly for admin sessions."""
    if not state.caps.can_admin_catalog:
        raise PermissionError("Admin tabs may only be constructed for admin role.")

    cat_ctrl = build_admin_catalog_tabs(
        state=state,
        top_tabs=top_tabs,
        tab_connectors=tab_connectors,
        tab_wires=tab_wires,
        set_status=set_status,
        reload_catalog_options=reload_catalog_options,
        on_catalog_mutated=on_catalog_mutated,
    )
    sig_ctrl = build_admin_signal_tabs(
        state=state,
        tab_groups=tab_groups,
        tab_signals=tab_signals,
        set_status=set_status,
        on_signal_groups_changed=on_signal_groups_changed,
    )

    def _refresh_all_admin_ui() -> None:
        cat_ctrl.refresh_catalog_ui()
        sig_ctrl.sync_signal_group_form()

    def _clear_all_admin_filters() -> None:
        cat_ctrl.clear_filters()
        sig_ctrl.clear_filters()

    return AdminTabsController(
        refresh_catalog_ui=_refresh_all_admin_ui,
        populate_connector_editor=cat_ctrl.populate_connector_editor,
        populate_wire_editor=cat_ctrl.populate_wire_editor,
        start_new_connector=cat_ctrl.start_new_connector,
        save_connector=cat_ctrl.save_connector,
        start_new_wire=cat_ctrl.start_new_wire,
        save_wire=cat_ctrl.save_wire,
        clear_signal_editor=sig_ctrl.clear_signal_editor,
        clear_filters=_clear_all_admin_filters,
    )
