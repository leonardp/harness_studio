"""Modular UI tab definitions and helper builders for Harness Studio."""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any

from nicegui import ui


@dataclass
class AppTabs:
    """Container for top-level application tabs."""

    harnesses: Any
    builder: Any
    connectors: Any
    wires: Any
    groups: Any
    signals: Any


def build_top_tabs(
    container: Any,
    *,
    role: str = "admin",
) -> tuple[Any, AppTabs]:
    """Create top tabs for admin (all 6 tabs), editor (tabs 1-2), or viewer (tab 1 only)."""
    norm_role = str(role or "admin").strip().lower()
    if norm_role == "viewer":
        return None, AppTabs(
            harnesses="harnesses_viewer",
            builder=None,
            connectors=None,
            wires=None,
            groups=None,
            signals=None,
        )

    with container:
        with ui.tabs().classes("w-full bg-white rounded border") as top_tabs:
            tab_list = ui.tab("1. Harnesses", icon="table_rows")
            tab_builder = ui.tab("2. Harness Builder", icon="account_tree")
            if norm_role == "admin":
                tab_connectors = ui.tab("3. Connectors", icon="settings_input_component")
                tab_wires = ui.tab("4. Wires", icon="cable")
                tab_groups = ui.tab("5. Signal Groups", icon="folder_copy")
                tab_signals = ui.tab("6. Signal SSOT", icon="label")
            else:
                tab_connectors = None
                tab_wires = None
                tab_groups = None
                tab_signals = None
    return top_tabs, AppTabs(
        harnesses=tab_list,
        builder=tab_builder,
        connectors=tab_connectors,
        wires=tab_wires,
        groups=tab_groups,
        signals=tab_signals,
    )
