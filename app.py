"""NiceGUI Harness Studio entry point and per-session StudioController."""

from __future__ import annotations

import argparse
from dataclasses import dataclass
import logging
import os
from pathlib import Path
import sqlite3
import sys
from typing import Any

from nicegui import app as nicegui_app, ui

from studio.catalog import (
    DEFAULT_DB_PATH as _CATALOG_DEFAULT_DB_PATH,
    REPORTS_DIR,
    ensure_catalog_tables,
    load_catalog_maps,
)
from studio.harness import HarnessRepository
from studio.report_service import (
    clear_report_cache,
    purge_report_files,
    register_api_and_report_routes,
)
from studio.state import RoleCapabilities, SessionState
from studio.views.tabs import build_top_tabs
from studio.views.admin_tabs import AdminTabsController, build_admin_tabs
from studio.views.builder_tab import BuilderTabController, build_builder_tab
from studio.views.harnesses_tab import HarnessesTab

DEFAULT_DB_PATH = Path(os.environ.get("HARNESS_DB_PATH", str(_CATALOG_DEFAULT_DB_PATH))).expanduser()
APP_ROLE_ENV = "HARNESS_STUDIO_ROLE"
logger = logging.getLogger("harness_studio")
_APP_ROLE_CLI: str | None = None
_CLI_PORT: int | None = None
_CLI_HOST: str | None = None
_CLI_RELOAD: bool = False
VALID_APP_ROLES = ("viewer", "editor", "admin")


def get_app_role() -> str:
    """Return active launch role: 'viewer', 'editor', or 'admin' (default)."""
    if _APP_ROLE_CLI in VALID_APP_ROLES:
        return str(_APP_ROLE_CLI)
    argv = sys.argv[1:]
    for idx, tok in enumerate(argv):
        if tok == "--role" and idx + 1 < len(argv):
            cand = str(argv[idx + 1]).strip().lower()
            if cand in VALID_APP_ROLES:
                return cand
        elif tok.startswith("--role="):
            cand = tok.split("=", 1)[1].strip().lower()
            if cand in VALID_APP_ROLES:
                return cand
    env_role = str(os.environ.get(APP_ROLE_ENV, "") or "").strip().lower()
    if env_role in VALID_APP_ROLES:
        return env_role
    return "admin"


def parse_cli_args(argv: list[str] | None = None) -> tuple[str, list[str]]:
    """Parse --role {viewer,editor,admin}, --port, --host, and --reload while forwarding remaining args."""
    global _APP_ROLE_CLI, _CLI_PORT, _CLI_HOST, _CLI_RELOAD
    parser = argparse.ArgumentParser(add_help=False)
    parser.add_argument(
        "--role",
        choices=list(VALID_APP_ROLES),
        default=None,
        help="Launch role: 'viewer' (Tab 1 readonly), 'editor' (Tabs 1 & 2, image attach, no delete), or 'admin' (full access + delete).",
    )
    parser.add_argument(
        "--port",
        type=int,
        default=None,
        help="HTTP port for this app instance (e.g. 8081 viewer, 8082 editor, 8083 admin).",
    )
    parser.add_argument(
        "--host",
        type=str,
        default=None,
        help="Bind host address for this app instance (e.g. 127.0.0.1 or 0.0.0.0).",
    )
    parser.add_argument(
        "--reload",
        action="store_true",
        default=False,
        help="Enable NiceGUI auto-reload for local development (disabled by default for production).",
    )
    known, remaining = parser.parse_known_args(argv)
    _CLI_PORT = known.port
    _CLI_HOST = known.host
    _CLI_RELOAD = bool(known.reload)
    role_val = str(known.role or "").strip().lower()
    if role_val in VALID_APP_ROLES:
        os.environ[APP_ROLE_ENV] = role_val
        _APP_ROLE_CLI = role_val
        return role_val, remaining
    return get_app_role(), remaining


def build_run_kwargs() -> dict[str, Any]:
    """Build production-safe NiceGUI ui.run() keyword arguments (headless, no auto-reload unless opted in)."""
    kwargs: dict[str, Any] = {
        "title": f"Harness Studio ({get_app_role().title()})",
        "show": False,
        "reload": bool(_CLI_RELOAD),
    }
    if _CLI_PORT is not None:
        kwargs["port"] = int(_CLI_PORT)
    if _CLI_HOST:
        kwargs["host"] = str(_CLI_HOST)
    return kwargs


def _current_db_path() -> Path:
    return DEFAULT_DB_PATH


# Register REST search & on-demand report routes once at startup (never per page visit).
REPORTS_DIR.mkdir(parents=True, exist_ok=True)
register_api_and_report_routes(nicegui_app, _current_db_path, reports_dir=REPORTS_DIR)


@dataclass
class StudioController:
    """Per-session controller returned by main_page() (eliminates global function monkey-patching)."""

    state: SessionState
    repo: HarnessRepository
    harnesses_tab: HarnessesTab
    builder_tab: BuilderTabController | None
    admin_tabs: AdminTabsController | None
    refresh_all: Any
    reset_ui_state: Any
    reset_all_data: Any

    def delete_harness_by_id(self, harness_id: int | None = None) -> bool:
        return self.harnesses_tab.delete_harness_by_id(harness_id)


def _load_catalog_option_labels(db_path: Path) -> tuple[dict[int, str], dict[int, str]]:
    conns_map, wires_map = load_catalog_maps(db_path)
    c_opts: dict[int, str] = {}
    for cid, c in conns_map.items():
        pn_label = c.part_number or f"CONN-{cid}"
        alt_suffix = f" [alt: {', '.join(c.alt_part_numbers)}]" if c.alt_part_numbers else ""
        c_opts[int(cid)] = f"{pn_label}{alt_suffix} — {c.name} ({c.pin_count}p)"

    w_opts: dict[int, str] = {}
    for wid, w in wires_map.items():
        pn_label = w.part_number or f"WIRE-{wid}"
        alt_suffix = f" [alt: {', '.join(w.alt_part_numbers)}]" if w.alt_part_numbers else ""
        w_opts[int(wid)] = f"{pn_label}{alt_suffix} — {w.name} [{w.gauge}]"
    return c_opts, w_opts


@ui.page("/")
def main_page() -> StudioController:
    db_path = DEFAULT_DB_PATH
    ensure_catalog_tables(db_path)
    repo = HarnessRepository(db_path)

    caps = RoleCapabilities.for_role(get_app_role())
    existing_harnesses = repo.list_harnesses()
    state = SessionState(
        db_path=db_path,
        caps=caps,
        harness_id=existing_harnesses[0].id if existing_harnesses else None,
    )

    def _reload_catalog_options() -> tuple[dict[int, str], dict[int, str]]:
        c_opts, w_opts = _load_catalog_option_labels(db_path)
        state.conn_options = c_opts
        state.wire_options = w_opts
        return c_opts, w_opts

    _reload_catalog_options()

    validation_pill: Any = None
    status_badge: Any = None
    if not caps.is_viewer:
        with ui.header().classes("bg-slate-900 text-white px-4 py-2 items-center justify-between gap-3 flex-wrap"):
            with ui.row().classes("items-center gap-2"):
                ui.icon("settings_input_hdmi", size="sm").classes("text-emerald-400")
                ui.label("Harness Studio").classes("text-base font-bold tracking-tight")
                ui.badge(caps.role.value.upper(), color="amber" if caps.is_editor else "sky").props("outline").classes("font-mono text-[11px]")
                validation_pill = ui.badge("0 issues", color="positive").classes("font-mono text-xs")
            status_badge = ui.label(state.status_msg).classes("text-xs font-mono text-slate-300")

    def _set_status(msg: str) -> None:
        state.status_msg = msg
        if status_badge is not None:
            status_badge.text = msg

    def _set_validation_pill(text: str, color: str) -> None:
        if validation_pill is not None:
            validation_pill.text = text
            validation_pill.props(f"color={color}")

    harnesses_tab: HarnessesTab
    builder_ctrl: BuilderTabController | None = None
    admin_ctrl: AdminTabsController | None = None

    def _refresh_all(reload_form_fields: bool = False) -> None:
        if builder_ctrl is not None:
            builder_ctrl.refresh_all(reload_form_fields=reload_form_fields)
        else:
            harnesses_tab.refresh()

    with ui.column().classes("w-full max-w-screen-2xl mx-auto p-3 gap-3"):
        top_tabs, app_tabs = build_top_tabs(ui.column().classes("w-full"), role=caps.role.value)

        if caps.is_viewer:
            harnesses_tab = HarnessesTab(
                state=state,
                repo=repo,
                set_status=_set_status,
                on_after_mutation=_refresh_all,
            )
            harnesses_tab.refresh()
            return StudioController(
                state=state,
                repo=repo,
                harnesses_tab=harnesses_tab,
                builder_tab=None,
                admin_tabs=None,
                refresh_all=_refresh_all,
                reset_ui_state=harnesses_tab.clear_filters,
                reset_all_data=lambda: False,
            )

        def _on_select_harness(hid: int, open_builder: bool) -> None:
            if state.harness_id != hid or open_builder:
                if builder_ctrl is not None:
                    builder_ctrl.load_harness_as_draft(int(hid))
                else:
                    state.draft_harness = None
                    state.harness_id = int(hid)
                    _refresh_all(reload_form_fields=True)
                if open_builder:
                    top_tabs.value = app_tabs.builder

        with ui.tab_panels(top_tabs, value=app_tabs.harnesses).classes("w-full bg-transparent p-0"):
            with ui.tab_panel(app_tabs.harnesses).classes("p-0 gap-3"):
                harnesses_tab = HarnessesTab(
                    state=state,
                    repo=repo,
                    set_status=_set_status,
                    on_after_mutation=_refresh_all,
                    on_open_new_harness=lambda: builder_ctrl.open_new_harness_dialog(open_builder=True) if builder_ctrl else None,
                    on_open_from_template=lambda: builder_ctrl.open_new_from_template_dialog(open_builder=True) if builder_ctrl else None,
                    on_open_in_builder=lambda: builder_ctrl.open_active_in_builder() if builder_ctrl else None,
                    on_select_harness=_on_select_harness,
                )

            if caps.can_edit_harnesses:
                builder_ctrl = build_builder_tab(
                    state=state,
                    repo=repo,
                    top_tabs=top_tabs,
                    tab_builder=app_tabs.builder,
                    set_status=_set_status,
                    set_validation_pill=_set_validation_pill,
                    on_harnesses_changed=harnesses_tab.refresh,
                    on_attach_image=harnesses_tab.open_image_attach_modal,
                    get_selected_harness_id=harnesses_tab.selected_or_active_harness_id,
                )

            if caps.can_admin_catalog:
                admin_ctrl = build_admin_tabs(
                    state=state,
                    top_tabs=top_tabs,
                    tab_connectors=app_tabs.connectors,
                    tab_wires=app_tabs.wires,
                    tab_groups=app_tabs.groups,
                    tab_signals=app_tabs.signals,
                    set_status=_set_status,
                    reload_catalog_options=_reload_catalog_options,
                    on_catalog_mutated=lambda: _refresh_all(reload_form_fields=False),
                    on_signal_groups_changed=lambda: builder_ctrl.refresh_signal_group_options() if builder_ctrl else None,
                )

    def _clear_browser_state(e=None) -> None:
        try:
            if hasattr(nicegui_app, "storage") and hasattr(nicegui_app.storage, "user"):
                nicegui_app.storage.user.clear()
        except (AttributeError, RuntimeError, TypeError):
            pass
        harnesses_tab.clear_filters()
        if admin_ctrl is not None:
            admin_ctrl.clear_filters()
        live_harnesses = repo.list_harnesses()
        state.harness_id = live_harnesses[0].id if live_harnesses else None
        state.conn_id = None
        state.wire_id = None
        state.editing_signal_id = None
        state.draft_harness = None
        clear_report_cache()
        if admin_ctrl is not None:
            admin_ctrl.clear_signal_editor()
            admin_ctrl.populate_connector_editor(None)
            admin_ctrl.populate_wire_editor(None)
            admin_ctrl.refresh_catalog_ui()
        else:
            _reload_catalog_options()
        _refresh_all(reload_form_fields=True)
        top_tabs.value = app_tabs.harnesses
        try:
            ui.run_javascript(
                "try { window.localStorage.clear(); window.sessionStorage.clear(); } catch (err) {}"
            )
        except (AttributeError, RuntimeError, TypeError):
            pass
        _set_status("Browser state cleared")
        ui.notify("Browser state cleared", type="positive")

    def _reset_all_data(e=None) -> bool:
        if not caps.can_admin_catalog:
            ui.notify("Only admins can wipe workspace data.", type="negative")
            return False
        ensure_catalog_tables(db_path)
        with sqlite3.connect(str(db_path)) as conn:
            conn.execute("PRAGMA foreign_keys = OFF")
            for tbl in (
                "harness_images",
                "harness_connections",
                "harness_cables",
                "harness_pin_labels",
                "harness_endpoints",
                "harnesses",
                "signal_definitions",
                "signal_groups",
                "connectors",
                "wires",
            ):
                try:
                    conn.execute(f"DELETE FROM {tbl}")
                except sqlite3.OperationalError:
                    pass
            try:
                conn.execute("DELETE FROM sqlite_sequence")
            except sqlite3.OperationalError:
                pass
            conn.commit()
        purge_report_files(REPORTS_DIR)
        logger.warning("workspace.reset_all_data db=%s", db_path)
        _clear_browser_state()
        _set_status("All data wiped (empty workspace)")
        ui.notify("All harnesses, components, and cached reports wiped", type="positive")
        return True

    if admin_ctrl is not None:
        admin_ctrl.refresh_catalog_ui()
    _refresh_all(reload_form_fields=True)

    return StudioController(
        state=state,
        repo=repo,
        harnesses_tab=harnesses_tab,
        builder_tab=builder_ctrl,
        admin_tabs=admin_ctrl,
        refresh_all=_refresh_all,
        reset_ui_state=_clear_browser_state,
        reset_all_data=_reset_all_data,
    )


if __name__ in {"__main__", "__mp_main__"}:
    logging.basicConfig(
        level=logging.INFO,
        format="%(asctime)s [%(levelname)s] %(name)s: %(message)s",
    )
    _role_val, _forwarded_args = parse_cli_args(sys.argv[1:])
    _APP_ROLE_CLI = _role_val
    sys.argv = [sys.argv[0], *_forwarded_args]
    _run_kwargs = build_run_kwargs()
    logger.info(
        "startup role=%s db=%s host=%s port=%s reload=%s",
        get_app_role(),
        DEFAULT_DB_PATH,
        _run_kwargs.get("host", "default"),
        _run_kwargs.get("port", "default"),
        _run_kwargs["reload"],
    )
    ui.run(**_run_kwargs)
