"""NiceGUI Harness Studio entry point and per-session StudioController."""

from __future__ import annotations

import argparse
from dataclasses import dataclass
import logging
import os
from pathlib import Path
import sys
from typing import Any

from nicegui import app as nicegui_app, ui

from studio.catalog import (
    DEFAULT_DB_PATH as _CATALOG_DEFAULT_DB_PATH,
    ensure_catalog_tables,
    load_catalog_maps,
)
from studio.harness import HarnessRepository, is_viewer_visible_harness
from studio.report_service import register_api_and_report_routes
from studio.state import RoleCapabilities, SessionState
from studio.views.tabs import build_top_tabs
from studio.views.admin_tabs import AdminTabsController, build_admin_tabs
from studio.views.builder_tab import BuilderTabController, build_builder_tab
from studio.views.harnesses_tab import HarnessesTab

_IMPORT_DEFAULT_DB_PATH = Path(os.environ.get("HARNESS_DB_PATH", str(_CATALOG_DEFAULT_DB_PATH))).expanduser()
DEFAULT_DB_PATH = _IMPORT_DEFAULT_DB_PATH
APP_ROLE_ENV = "HARNESS_STUDIO_ROLE"
logger = logging.getLogger("harness_studio")
VALID_APP_ROLES = ("viewer", "editor", "admin")


@dataclass
class AppConfig:
    """Process-level launch configuration populated from CLI args and environment."""

    role: str | None = None
    port: int | None = None
    host: str | None = None
    reload: bool = False


_APP_CONFIG = AppConfig()


def get_app_config() -> AppConfig:
    """Return the active process launch configuration."""
    return _APP_CONFIG


def reset_app_config() -> None:
    """Reset process launch configuration to defaults (primarily for tests)."""
    _APP_CONFIG.role = None
    _APP_CONFIG.port = None
    _APP_CONFIG.host = None
    _APP_CONFIG.reload = False


def _build_cli_parser(*, add_help: bool = False) -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="harness-studio",
        description="Launch Harness Engineering Studio (NiceGUI + SQLite).",
        add_help=add_help,
    )
    parser.add_argument(
        "--role",
        choices=list(VALID_APP_ROLES),
        default=None,
        help="Launch role: 'viewer' (Tab 1 readonly), 'editor' (all 5 tabs, add-only: no updates or deletes), or 'admin' (full add/update/delete).",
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
    return parser


def _parse_role_from_argv(argv: list[str]) -> str | None:
    """Extract a valid --role flag from argv using the shared argparse definition."""
    try:
        known, _remaining = _build_cli_parser().parse_known_args(argv)
    except SystemExit:
        return None
    cand = str(known.role or "").strip().lower()
    return cand if cand in VALID_APP_ROLES else None


def get_app_role() -> str:
    """Return active launch role: 'viewer', 'editor', or 'admin' (default)."""
    if _APP_CONFIG.role in VALID_APP_ROLES:
        return str(_APP_CONFIG.role)
    argv_role = _parse_role_from_argv(sys.argv[1:])
    if argv_role in VALID_APP_ROLES:
        return argv_role
    env_role = str(os.environ.get(APP_ROLE_ENV, "") or "").strip().lower()
    if env_role in VALID_APP_ROLES:
        return env_role
    return "admin"


def parse_cli_args(argv: list[str] | None = None) -> tuple[str, list[str]]:
    """Parse --role {viewer,editor,admin}, --port, --host, and --reload while forwarding remaining args."""
    known, remaining = _build_cli_parser().parse_known_args(argv)
    _APP_CONFIG.port = known.port
    _APP_CONFIG.host = known.host
    _APP_CONFIG.reload = bool(known.reload)
    role_val = str(known.role or "").strip().lower()
    if role_val in VALID_APP_ROLES:
        os.environ[APP_ROLE_ENV] = role_val
        _APP_CONFIG.role = role_val
        return role_val, remaining
    _APP_CONFIG.role = None
    return get_app_role(), remaining


def build_run_kwargs() -> dict[str, Any]:
    """Build production-safe NiceGUI ui.run() keyword arguments (headless, no auto-reload unless opted in)."""
    kwargs: dict[str, Any] = {
        "title": f"Harness Studio ({get_app_role().title()})",
        "show": False,
        "reload": bool(_APP_CONFIG.reload),
    }
    if _APP_CONFIG.port is not None:
        kwargs["port"] = int(_APP_CONFIG.port)
    if _APP_CONFIG.host:
        kwargs["host"] = str(_APP_CONFIG.host)
    return kwargs


def _current_db_path() -> Path:
    if DEFAULT_DB_PATH != _IMPORT_DEFAULT_DB_PATH:
        return DEFAULT_DB_PATH
    env_db = str(os.environ.get("HARNESS_DB_PATH", "") or "").strip()
    return Path(env_db).expanduser() if env_db else DEFAULT_DB_PATH


# Register REST search & on-demand report routes once at startup (never per page visit).
register_api_and_report_routes(nicegui_app, _current_db_path, role_provider=get_app_role)


@dataclass
class StudioController:
    """Per-session controller returned by main_page() (eliminates global function monkey-patching)."""

    state: SessionState
    repo: HarnessRepository
    harnesses_tab: HarnessesTab
    builder_tab: BuilderTabController | None
    admin_tabs: AdminTabsController | None
    refresh_all: Any

    def delete_harness_by_id(self, harness_id: int | None = None) -> bool:
        return self.harnesses_tab.delete_harness_by_id(harness_id)


def _load_catalog_option_labels(db_path: Path) -> tuple[dict[int, str], dict[int, str]]:
    conns_map, wires_map = load_catalog_maps(db_path, include_blobs=False)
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
    db_path = _current_db_path()
    ensure_catalog_tables(db_path)
    repo = HarnessRepository(db_path)

    caps = RoleCapabilities.for_role(get_app_role())
    existing_harnesses = repo.list_harnesses()
    if caps.is_viewer:
        existing_harnesses = [h for h in existing_harnesses if is_viewer_visible_harness(h)]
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
            )

        def _on_select_harness(hid: int) -> None:
            # Clicking a row in Tab 1 selects it for Tab 1 actions only;
            # Tab 2's active Builder draft is only replaced when clicking 'Open in Builder'.
            state.harness_id = int(hid)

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
                    on_change_status=harnesses_tab.open_status_modal,
                    get_selected_harness_id=harnesses_tab.selected_or_active_harness_id,
                )

            if caps.can_add_catalog:
                admin_ctrl = build_admin_tabs(
                    state=state,
                    top_tabs=top_tabs,
                    tab_connectors=app_tabs.connectors,
                    tab_wires=app_tabs.wires,
                    tab_signals=app_tabs.signals,
                    set_status=_set_status,
                    reload_catalog_options=_reload_catalog_options,
                    on_catalog_mutated=lambda: _refresh_all(reload_form_fields=False),
                    on_signal_groups_changed=lambda: builder_ctrl.refresh_signal_group_options() if builder_ctrl else None,
                )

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
    )


def main(argv: list[str] | None = None, *, default_role: str | None = None) -> None:
    """CLI entrypoint launching Harness Studio with optional role preset."""
    logging.basicConfig(
        level=logging.INFO,
        format="%(asctime)s [%(levelname)s] %(name)s: %(message)s",
    )
    raw_argv = list(sys.argv[1:] if argv is None else argv)
    if any(tok in ("-h", "--help") for tok in raw_argv):
        _build_cli_parser(add_help=True).print_help()
        return
    if default_role in VALID_APP_ROLES and not any(
        tok == "--role" or tok.startswith("--role=") for tok in raw_argv
    ):
        raw_argv = ["--role", default_role, *raw_argv]
    role_val, forwarded_args = parse_cli_args(raw_argv)
    _APP_CONFIG.role = role_val
    sys.argv = [sys.argv[0], *forwarded_args]
    run_kwargs = build_run_kwargs()
    logger.info(
        "startup role=%s db=%s host=%s port=%s reload=%s",
        get_app_role(),
        _current_db_path(),
        run_kwargs.get("host", "default"),
        run_kwargs.get("port", "default"),
        run_kwargs["reload"],
    )
    ui.run(**run_kwargs)


def main_viewer(argv: list[str] | None = None) -> None:
    main(argv, default_role="viewer")


def main_editor(argv: list[str] | None = None) -> None:
    main(argv, default_role="editor")


def main_admin(argv: list[str] | None = None) -> None:
    main(argv, default_role="admin")


if __name__ in {"__main__", "__mp_main__"}:
    main()
