"""Pure-Python SVG diagram rendering, report caching, and FastAPI report/search routes."""

from __future__ import annotations

from collections import OrderedDict
import io
import sqlite3
from pathlib import Path
import re
import zipfile
from typing import Any, Callable

from studio.catalog import REPORTS_DIR, catalog_connection, load_catalog_maps
from studio.diagram import render_harness_diagram_svg
from studio.harness import (
    HarnessBundle,
    HarnessRepository,
    artifact_bundle_filename_for_harness,
    harness_slug,
    report_filenames_for_harness,
    validate_harness_bundle,
)
from studio.reports import (
    render_bom_csv,
    render_continuity_html_form,
    render_manufacturing_overview_html,
)
from studio.search import search_compatible_harnesses_payload

MAX_REPORT_CACHE_ENTRIES = 64
_REPORT_HTML_CACHE: OrderedDict[tuple[Any, ...], tuple[str, str, str]] = OrderedDict()
_REGISTERED_APPS: set[int] = set()
_REPORT_FILENAME_RE = re.compile(r"^(continuity|mfg_overview)_(\d+)_.+\.html$")
_ARTIFACT_ZIP_RE = re.compile(r"^artifacts_(\d+)_.+\.zip$")


def clear_report_cache() -> None:
    """Invalidate the in-memory rendered HTML report cache."""
    _REPORT_HTML_CACHE.clear()


def purge_report_files(reports_dir: Path = REPORTS_DIR) -> int:
    """Delete generated ATR, manufacturing overview, and draft preview HTML files."""
    removed = 0
    for pattern in (
        "continuity_*.html",
        "mfg_overview_*.html",
        "draft_preview_*.html",
    ):
        try:
            for html_file in reports_dir.glob(pattern):
                html_file.unlink(missing_ok=True)
                removed += 1
        except OSError:
            pass
    clear_report_cache()
    return removed


def _bundle_cache_sig(
    bundle: HarnessBundle,
    conns_by_id: dict[int, Any],
    wires_by_id: dict[int, Any],
) -> tuple[Any, ...]:
    h = bundle.harness
    return (
        h.id,
        h.dwg_no,
        h.rev,
        h.title,
        h.notes,
        h.cat_l1,
        h.cat_l2,
        h.length_m,
        h.tol_m,
        tuple(
            (img.image_path, img.image_mime, img.caption, len(img.image_blob))
            for img in bundle.effective_images()
        ),
        tuple((ep.designator, ep.connector_id, ep.role.value, ep.sort_order) for ep in bundle.endpoints),
        tuple((c.cable_key, c.wire_id, c.length_m, c.shield_mode, c.wirecount, c.cable_type) for c in bundle.cables),
        tuple(
            (cn.seq, cn.signal_name, cn.from_endpoint, cn.from_pin, cn.cable_key, cn.cable_core, cn.to_endpoint, cn.to_pin, cn.is_active, cn.resistor_ohm, cn.resistor_tol_pct, cn.resistor_power_w, cn.resistor_pn)
            for cn in bundle.connections
        ),
        tuple((k, getattr(v, "image_path", ""), getattr(v, "image_mime", ""), len(getattr(v, "image_blob", b"") or b"")) for k, v in sorted(conns_by_id.items())),
        tuple((k, getattr(v, "image_path", ""), getattr(v, "image_mime", ""), len(getattr(v, "image_blob", b"") or b"")) for k, v in sorted(wires_by_id.items())),
    )


def _validate_and_render_svg(
    bundle: HarnessBundle,
    conns_by_id: dict[int, Any],
    wires_by_id: dict[int, Any],
) -> tuple[list[Any], str]:
    issues = validate_harness_bundle(bundle, conns_by_id, wires_by_id)
    svg_str = render_harness_diagram_svg(bundle, conns_by_id, wires_by_id)
    return issues, svg_str


def _render_cached_bundle_artifacts(
    bundle: HarnessBundle,
    conns_by_id: dict[int, Any],
    wires_by_id: dict[int, Any],
) -> tuple[str, str, str]:
    """Return LRU-cached (svg_str, atr_html, mfg_html) for a saved harness bundle."""
    sig = _bundle_cache_sig(bundle, conns_by_id, wires_by_id)
    cached = _REPORT_HTML_CACHE.get(sig)
    if cached is not None:
        _REPORT_HTML_CACHE.move_to_end(sig)
        return cached
    issues, svg_str = _validate_and_render_svg(bundle, conns_by_id, wires_by_id)
    atr_html = render_continuity_html_form(
        bundle, conns_by_id, wires_by_id, issues=issues, diagram_svg=svg_str
    )
    mfg_html = render_manufacturing_overview_html(
        bundle, conns_by_id, wires_by_id, issues=issues, diagram_svg=svg_str
    )
    result = (svg_str, atr_html, mfg_html)
    _REPORT_HTML_CACHE[sig] = result
    _REPORT_HTML_CACHE.move_to_end(sig)
    while len(_REPORT_HTML_CACHE) > MAX_REPORT_CACHE_ENTRIES:
        _REPORT_HTML_CACHE.popitem(last=False)
    return result


def render_harness_reports_html(
    bundle: HarnessBundle,
    conns_by_id: dict[int, Any],
    wires_by_id: dict[int, Any],
    *,
    write_files: bool = True,
    reports_dir: Path = REPORTS_DIR,
) -> tuple[str, str]:
    """Render (atr_html, mfg_html) with signature caching; optionally persist to reports_dir."""
    h = bundle.harness
    _svg_str, atr_html, mfg_html = _render_cached_bundle_artifacts(bundle, conns_by_id, wires_by_id)
    if write_files and h.id is not None:
        atr_fname, mfg_fname = report_filenames_for_harness(int(h.id), h.dwg_no, h.rev)
        reports_dir.mkdir(parents=True, exist_ok=True)
        (reports_dir / atr_fname).write_text(atr_html, encoding="utf-8")
        (reports_dir / mfg_fname).write_text(mfg_html, encoding="utf-8")
    return atr_html, mfg_html


def render_draft_report_file(
    bundle: HarnessBundle,
    conns_by_id: dict[int, Any],
    wires_by_id: dict[int, Any],
    *,
    kind: str,
    preview_fname: str,
    banner_text: str,
    reports_dir: Path = REPORTS_DIR,
) -> Path:
    """Render an unsaved draft ATR or Manufacturing Overview HTML file to reports_dir."""
    issues, svg_str = _validate_and_render_svg(bundle, conns_by_id, wires_by_id)
    renderer = render_continuity_html_form if kind == "atr" else render_manufacturing_overview_html
    html_doc = renderer(
        bundle,
        conns_by_id,
        wires_by_id,
        issues=issues,
        diagram_svg=svg_str,
        draft_banner_text=banner_text,
    )
    reports_dir.mkdir(parents=True, exist_ok=True)
    out_file = reports_dir / preview_fname
    out_file.write_text(html_doc, encoding="utf-8")
    return out_file


def render_report_by_filename(
    db_path: Path,
    filename: str,
    *,
    reports_dir: Path = REPORTS_DIR,
) -> str | None:
    """Resolve and render a /reports/<filename> HTML report on demand (no 404 on cold server)."""
    safe_name = Path(filename).name
    if safe_name != filename or not safe_name.endswith(".html"):
        return None
    m = _REPORT_FILENAME_RE.match(safe_name)
    if m:
        kind, hid_str = m.group(1), m.group(2)
        repo = HarnessRepository(db_path)
        bundle = repo.load_bundle(int(hid_str))
        if bundle is None:
            return None
        conns_by_id, wires_by_id = load_catalog_maps(db_path)
        atr_html, mfg_html = render_harness_reports_html(
            bundle,
            conns_by_id,
            wires_by_id,
            write_files=True,
            reports_dir=reports_dir,
        )
        return atr_html if kind == "continuity" else mfg_html

    disk_file = reports_dir / safe_name
    if disk_file.is_file():
        return disk_file.read_text(encoding="utf-8")
    return None


def _photo_extension(image_mime: str, image_path: str) -> str:
    mime = str(image_mime or "").strip().lower()
    mime_map = {
        "image/png": ".png",
        "image/jpeg": ".jpg",
        "image/jpg": ".jpg",
        "image/svg+xml": ".svg",
        "image/webp": ".webp",
        "image/gif": ".gif",
    }
    if mime in mime_map:
        return mime_map[mime]
    ext = Path(str(image_path or "")).suffix.lower()
    if ext in (".png", ".jpg", ".jpeg", ".svg", ".webp", ".gif"):
        return ".jpg" if ext == ".jpeg" else ext
    return ".png"


def build_harness_artifact_zip_bytes(
    bundle: HarnessBundle,
    conns_by_id: dict[int, Any],
    wires_by_id: dict[int, Any],
    *,
    draft_banner_text: str = "",
) -> tuple[str, bytes]:
    """Build an in-memory ZIP archive containing SVG diagram, Mfg Overview HTML, ATR HTML, BOM CSV, and optional photo."""
    h = bundle.harness
    if not draft_banner_text:
        svg_str, atr_html, mfg_html = _render_cached_bundle_artifacts(bundle, conns_by_id, wires_by_id)
    else:
        issues, svg_str = _validate_and_render_svg(bundle, conns_by_id, wires_by_id)
        atr_html = render_continuity_html_form(
            bundle, conns_by_id, wires_by_id, issues=issues, diagram_svg=svg_str, draft_banner_text=draft_banner_text
        )
        mfg_html = render_manufacturing_overview_html(
            bundle, conns_by_id, wires_by_id, issues=issues, diagram_svg=svg_str, draft_banner_text=draft_banner_text
        )
    bom_csv = render_bom_csv(bundle, conns_by_id, wires_by_id)

    prefix = harness_slug(h.dwg_no, h.rev).strip("_") or "harness_draft"
    zip_name = (
        artifact_bundle_filename_for_harness(int(h.id), h.dwg_no, h.rev)
        if (h.id is not None and not draft_banner_text)
        else f"artifacts_draft_{prefix}.zip"
    )

    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w", compression=zipfile.ZIP_DEFLATED) as zf:
        zf.writestr(f"{prefix}_diagram.svg", svg_str.encode("utf-8"))
        zf.writestr(f"{prefix}_manufacturing_overview.html", mfg_html.encode("utf-8"))
        zf.writestr(f"{prefix}_atr.html", atr_html.encode("utf-8"))
        zf.writestr(f"{prefix}_bom.csv", bom_csv.encode("utf-8"))
        attached_imgs = bundle.effective_images()
        if len(attached_imgs) == 1:
            img = attached_imgs[0]
            ext = _photo_extension(img.image_mime, img.image_path)
            zf.writestr(f"{prefix}_photo{ext}", img.image_blob)
        elif len(attached_imgs) > 1:
            for idx_img, img in enumerate(attached_imgs, start=1):
                ext = _photo_extension(img.image_mime, img.image_path)
                zf.writestr(f"{prefix}_photo_{idx_img:02d}{ext}", img.image_blob)
    return zip_name, buf.getvalue()


def render_artifact_zip_by_filename(
    db_path: Path,
    filename: str,
) -> bytes | None:
    """Resolve and build an on-demand /reports/artifacts_<id>_<dwg>_<rev>.zip archive in memory."""
    safe_name = Path(filename).name
    if safe_name != filename:
        return None
    m = _ARTIFACT_ZIP_RE.match(safe_name)
    if not m:
        return None
    hid = int(m.group(1))
    repo = HarnessRepository(db_path)
    bundle = repo.load_bundle(hid)
    if bundle is None:
        return None
    conns_by_id, wires_by_id = load_catalog_maps(db_path)
    _zname, zbytes = build_harness_artifact_zip_bytes(bundle, conns_by_id, wires_by_id)
    return zbytes


def check_database_health(db_path: Path) -> tuple[bool, str]:
    """Verify SQLite database readability and return (is_ok, journal_mode_or_error)."""
    try:
        with catalog_connection(db_path) as conn:
            conn.execute("SELECT 1").fetchone()
            mode_row = conn.execute("PRAGMA journal_mode;").fetchone()
            mode = str(mode_row[0]).lower() if mode_row else "unknown"
        return True, mode
    except (sqlite3.Error, OSError) as exc:
        return False, str(exc)


def register_api_and_report_routes(
    nicegui_app: Any,
    db_path_provider: Callable[[], Path],
    *,
    reports_dir: Path = REPORTS_DIR,
) -> bool:
    """Register GET /healthz, POST /api/harnesses/search, and GET /reports/{filename} once per app."""
    app_key = id(nicegui_app)
    if app_key in _REGISTERED_APPS:
        return False
    if not (hasattr(nicegui_app, "post") and hasattr(nicegui_app, "get")):
        return False
    try:
        from fastapi import Body, HTTPException
        from fastapi.responses import HTMLResponse, JSONResponse, Response
    except ImportError:
        return False

    @nicegui_app.get("/healthz")
    def _api_healthz() -> Any:
        ok, detail = check_database_health(db_path_provider())
        if not ok:
            return JSONResponse({"status": "error", "detail": detail}, status_code=503)
        return JSONResponse({"status": "ok", "journal_mode": detail})

    @nicegui_app.post("/api/harnesses/search")
    def _api_search_harnesses(payload: dict[str, Any] = Body(...)) -> dict[str, Any]:
        repo = HarnessRepository(db_path_provider())
        try:
            return search_compatible_harnesses_payload(repo, payload)
        except ValueError as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc

    @nicegui_app.get("/reports/{filename}")
    def _serve_report_on_demand(filename: str) -> Any:
        safe_name = Path(filename).name
        if safe_name == filename and filename.endswith(".zip"):
            zip_bytes = render_artifact_zip_by_filename(db_path_provider(), filename)
            if zip_bytes is None:
                raise HTTPException(status_code=404, detail="Artifact bundle not found.")
            return Response(
                content=zip_bytes,
                media_type="application/zip",
                headers={"Content-Disposition": f'attachment; filename="{safe_name}"'},
            )
        html_doc = render_report_by_filename(db_path_provider(), filename, reports_dir=reports_dir)
        if html_doc is None:
            raise HTTPException(status_code=404, detail="Report not found.")
        return HTMLResponse(content=html_doc)

    _REGISTERED_APPS.add(app_key)
    return True
