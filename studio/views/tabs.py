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
    signals: Any


def build_top_tabs(
    container: Any,
    *,
    role: str = "admin",
) -> tuple[Any, AppTabs]:
    """Create top tabs for admin/editor (all 5 tabs) or viewer (tab 1 only)."""
    norm_role = str(role or "admin").strip().lower()
    if norm_role == "viewer":
        return None, AppTabs(
            harnesses="harnesses_viewer",
            builder=None,
            connectors=None,
            wires=None,
            signals=None,
        )

    with container:
        with ui.tabs().classes("w-full bg-white rounded border") as top_tabs:
            tab_list = ui.tab("1. Harnesses", icon="table_rows")
            tab_builder = ui.tab("2. Harness Builder", icon="account_tree")
            tab_connectors = ui.tab("3. Connectors", icon="settings_input_component")
            tab_wires = ui.tab("4. Wires", icon="cable")
            tab_signals = ui.tab("5. Signals", icon="label")
    return top_tabs, AppTabs(
        harnesses=tab_list,
        builder=tab_builder,
        connectors=tab_connectors,
        wires=tab_wires,
        signals=tab_signals,
    )
