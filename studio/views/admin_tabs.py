"""Tabs 3-5 (Editor add-only / Admin full): coordinator delegating to catalog and signals tabs."""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any, Callable

from studio.state import SessionState
from studio.views.admin_catalog_tabs import build_admin_catalog_tabs
from studio.views.admin_signals_tab import build_admin_signals_tab


@dataclass
class AdminTabsController:
    """Public hooks exposed by Tabs 3-5 (Connectors, Wires & Signals)."""

    refresh_catalog_ui: Callable[[], None]
    start_new_connector: Callable[[], None]
    save_connector: Callable[..., None]
    start_new_wire: Callable[[], None]
    save_wire: Callable[..., None]
    clear_filters: Callable[[], None]
    catalog_view: Any = None
    signals_view: Any = None


def build_admin_tabs(
    *,
    state: SessionState,
    top_tabs: Any,
    tab_connectors: Any,
    tab_wires: Any,
    tab_signals: Any,
    set_status: Callable[[str], None],
    reload_catalog_options: Callable[[], tuple[dict[int, str], dict[int, str]]],
    on_catalog_mutated: Callable[[], None],
    on_signal_groups_changed: Callable[[], None],
) -> AdminTabsController:
    """Instantiate Tabs 3-5 for editor (add-only) and admin (full CRUD)."""
    if not state.caps.can_add_catalog:
        raise PermissionError("Catalog tabs require editor or admin role.")

    cat_ctrl = build_admin_catalog_tabs(
        state=state,
        top_tabs=top_tabs,
        tab_connectors=tab_connectors,
        tab_wires=tab_wires,
        set_status=set_status,
        reload_catalog_options=reload_catalog_options,
        on_catalog_mutated=on_catalog_mutated,
    )
    sig_ctrl = build_admin_signals_tab(
        state=state,
        tab_signals=tab_signals,
        set_status=set_status,
        on_signal_groups_changed=on_signal_groups_changed,
    )

    def _refresh_all_admin_ui() -> None:
        cat_ctrl.refresh_catalog_ui()
        sig_ctrl.refresh_signals_ui()

    def _clear_all_admin_filters() -> None:
        cat_ctrl.clear_filters()
        sig_ctrl.clear_filters()

    return AdminTabsController(
        refresh_catalog_ui=_refresh_all_admin_ui,
        start_new_connector=cat_ctrl.start_new_connector,
        save_connector=cat_ctrl.save_connector,
        start_new_wire=cat_ctrl.start_new_wire,
        save_wire=cat_ctrl.save_wire,
        clear_filters=_clear_all_admin_filters,
        catalog_view=cat_ctrl.view,
        signals_view=sig_ctrl.view,
    )
