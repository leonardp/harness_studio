"""Pure-Python SVG diagram rendering, in-memory report/draft caching, and FastAPI routes."""

from __future__ import annotations

from collections import OrderedDict
import hashlib
import io
from pathlib import Path
import re
import secrets
import sqlite3
import threading
from typing import Any, Callable
import zipfile

from studio.catalog import catalog_connection, load_catalog_maps
from studio.diagram import (
    DiagramRendererSpec,
    render_harness_diagram_svg,
    resolve_diagram_renderer,
)
from studio.harness import (
    ALLOWED_IMAGE_MIMES,
    HarnessBundle,
    HarnessRepository,
    artifact_bundle_filename_for_harness,
    harness_slug,
    is_viewer_visible_harness,
    sanitize_image_mime,
    validate_harness_bundle,
)
from studio.reports import (
    render_bom_csv,
    render_continuity_html_form,
    render_manufacturing_overview_html,
)
from studio.search import search_compatible_harnesses_payload

MAX_REPORT_CACHE_ENTRIES = 64
MAX_DRAFT_PREVIEW_ENTRIES = 32
_CACHE_LOCK = threading.Lock()
_REPORT_HTML_CACHE: OrderedDict[tuple[Any, ...], tuple[str, str, str]] = OrderedDict()
_DRAFT_PREVIEW_CACHE: OrderedDict[str, str] = OrderedDict()
_REGISTERED_APPS: set[int] = set()
_REPORT_FILENAME_RE = re.compile(r"^(continuity|mfg_overview)_(\d+)_.+\.html$")
_DRAFT_PREVIEW_RE = re.compile(r"^draft_([A-Za-z0-9_-]+)\.html$")
_ARTIFACT_ZIP_RE = re.compile(r"^artifacts_(\d+)_[A-Za-z0-9._-]+\.zip$")
_PRIMARY_IMAGE_RE = re.compile(r"^photo_(\d+)\.img$")


def _blob_digest(blob: bytes | bytearray | memoryview | None) -> bytes:
    return hashlib.sha256(bytes(blob)).digest() if blob else b""


def clear_report_cache() -> None:
    """Invalidate in-memory rendered HTML reports and draft previews."""
    with _CACHE_LOCK:
        _REPORT_HTML_CACHE.clear()
        _DRAFT_PREVIEW_CACHE.clear()


def _bundle_cache_sig(
    bundle: HarnessBundle,
    conns_by_id: dict[int, Any],
    wires_by_id: dict[int, Any],
    *,
    resolved_renderer: DiagramRendererSpec | None = None,
) -> tuple[Any, ...]:
    h = bundle.harness
    eff_renderer = (
        resolved_renderer
        if resolved_renderer is not None
        else resolve_diagram_renderer(h.diagram_renderer)
    )
    return (
        h.id,
        h.dwg_no,
        h.rev,
        h.status.value,
        h.legacy_pn,
        h.external_link,
        h.title,
        h.notes,
        h.cat_l1,
        h.cat_l2,
        h.length_m,
        h.tol_m,
        bool(h.hide_unconnected_pins),
        eff_renderer.key,
        eff_renderer.version,
        tuple(
            (img.image_path, img.image_mime, img.caption, _blob_digest(img.image_blob))
            for img in bundle.images
            if img.image_blob
        ),
        tuple((ep.designator, ep.connector_id, ep.role.value, ep.sort_order) for ep in bundle.endpoints),
        tuple((c.cable_key, c.wire_id, c.length_m, c.sort_order) for c in bundle.cables),
        tuple(
            (cn.seq, cn.signal_name, cn.from_endpoint, cn.from_pin, cn.cable_key, cn.cable_core, cn.to_endpoint, cn.to_pin, cn.resistor_ohm, cn.resistor_tol_pct, cn.resistor_power_w, cn.resistor_pn)
            for cn in bundle.connections
        ),
        tuple(
            (
                k,
                v.part_number,
                tuple(v.alt_part_numbers),
                v.name,
                v.conn_type,
                v.subtype,
                v.pin_count,
                tuple(v.pins),
                v.rated_current_a,
                v.has_case,
                v.image_path,
                v.image_mime,
                _blob_digest(v.image_blob),
            )
            for k, v in sorted(conns_by_id.items())
        ),
        tuple(
            (
                k,
                v.part_number,
                tuple(v.alt_part_numbers),
                v.name,
                v.gauge,
                v.wire_type,
                tuple(v.colors),
                v.rated_current_a,
                v.has_shield,
                v.image_path,
                v.image_mime,
                _blob_digest(v.image_blob),
            )
            for k, v in sorted(wires_by_id.items())
        ),
    )


def _validate_and_render_svg(
    bundle: HarnessBundle,
    conns_by_id: dict[int, Any],
    wires_by_id: dict[int, Any],
    *,
    renderer: DiagramRendererSpec | None = None,
) -> tuple[list[Any], str]:
    """Validate bundle and render its diagram using the drawing's resolved renderer."""
    issues = validate_harness_bundle(bundle, conns_by_id, wires_by_id)
    svg_str = render_harness_diagram_svg(bundle, conns_by_id, wires_by_id, renderer=renderer)
    return issues, svg_str


def _render_cached_bundle_artifacts(
    bundle: HarnessBundle,
    conns_by_id: dict[int, Any],
    wires_by_id: dict[int, Any],
) -> tuple[str, str, str]:
    """Return cached (svg_str, atr_html, mfg_html) for a bundle using a thread-safe bounded LRU cache."""
    resolved_renderer = resolve_diagram_renderer(bundle.harness.diagram_renderer)
    sig = _bundle_cache_sig(bundle, conns_by_id, wires_by_id, resolved_renderer=resolved_renderer)
    with _CACHE_LOCK:
        cached = _REPORT_HTML_CACHE.get(sig)
        if cached is not None:
            _REPORT_HTML_CACHE.move_to_end(sig)
            return cached

    issues, svg_str = _validate_and_render_svg(
        bundle, conns_by_id, wires_by_id, renderer=resolved_renderer
    )
    atr_html = render_continuity_html_form(
        bundle, conns_by_id, wires_by_id, issues=issues, diagram_svg=svg_str
    )
    mfg_html = render_manufacturing_overview_html(
        bundle, conns_by_id, wires_by_id, issues=issues, diagram_svg=svg_str
    )
    result = (svg_str, atr_html, mfg_html)
    with _CACHE_LOCK:
        _REPORT_HTML_CACHE[sig] = result
        _REPORT_HTML_CACHE.move_to_end(sig)
        while len(_REPORT_HTML_CACHE) > MAX_REPORT_CACHE_ENTRIES:
            _REPORT_HTML_CACHE.popitem(last=False)
    return result


def render_harness_reports_html(
    bundle: HarnessBundle,
    conns_by_id: dict[int, Any],
    wires_by_id: dict[int, Any],
) -> tuple[str, str]:
    """Render (atr_html, mfg_html) with bounded in-memory signature caching."""
    _svg_str, atr_html, mfg_html = _render_cached_bundle_artifacts(bundle, conns_by_id, wires_by_id)
    return atr_html, mfg_html


def store_draft_preview(
    bundle: HarnessBundle,
    conns_by_id: dict[int, Any],
    wires_by_id: dict[int, Any],
    *,
    kind: str,
    banner_text: str,
) -> tuple[str, str]:
    """Render an unsaved draft report into the bounded in-memory preview store and return (url, html)."""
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
    token = f"{kind}_{secrets.token_urlsafe(9)}"
    fname = f"draft_{token}.html"
    with _CACHE_LOCK:
        _DRAFT_PREVIEW_CACHE[fname] = html_doc
        _DRAFT_PREVIEW_CACHE.move_to_end(fname)
        while len(_DRAFT_PREVIEW_CACHE) > MAX_DRAFT_PREVIEW_ENTRIES:
            _DRAFT_PREVIEW_CACHE.popitem(last=False)
    return f"/reports/{fname}", html_doc


def render_report_by_filename(
    db_path: Path,
    filename: str,
    *,
    released_only: bool = False,
) -> str | None:
    """Resolve and render a /reports/<filename> HTML report or in-memory draft preview on demand."""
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
        if released_only and not is_viewer_visible_harness(bundle.harness):
            return None
        conns_by_id, wires_by_id = load_catalog_maps(db_path)
        atr_html, mfg_html = render_harness_reports_html(bundle, conns_by_id, wires_by_id)
        return atr_html if kind == "continuity" else mfg_html

    if released_only:
        return None
    if _DRAFT_PREVIEW_RE.match(safe_name):
        with _CACHE_LOCK:
            return _DRAFT_PREVIEW_CACHE.get(safe_name)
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
        if svg_str and "<svg" in svg_str.lower():
            zf.writestr(f"{prefix}_diagram.svg", svg_str.encode("utf-8"))
        zf.writestr(f"{prefix}_manufacturing_overview.html", mfg_html.encode("utf-8"))
        zf.writestr(f"{prefix}_atr.html", atr_html.encode("utf-8"))
        zf.writestr(f"{prefix}_bom.csv", bom_csv.encode("utf-8"))
        attached_imgs = [img for img in bundle.images if img.image_blob]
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
    *,
    released_only: bool = False,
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
    if released_only and not is_viewer_visible_harness(bundle.harness):
        return None
    conns_by_id, wires_by_id = load_catalog_maps(db_path)
    _zname, zbytes = build_harness_artifact_zip_bytes(bundle, conns_by_id, wires_by_id)
    return zbytes


def render_primary_image_by_filename(
    db_path: Path,
    filename: str,
    *,
    released_only: bool = False,
) -> tuple[bytes, str] | None:
    """Resolve and return (image_bytes, mime_type) for /reports/photo_<id>.img."""
    safe_name = Path(filename).name
    if safe_name != filename:
        return None
    m = _PRIMARY_IMAGE_RE.match(safe_name)
    if not m:
        return None
    repo = HarnessRepository(db_path)
    loaded = repo.load_primary_image(int(m.group(1)))
    if loaded is None:
        return None
    harness, img = loaded
    if released_only and not is_viewer_visible_harness(harness):
        return None
    mime = sanitize_image_mime(img.image_blob, str(img.image_mime or ""), strict=False) or "application/octet-stream"
    return img.image_blob, mime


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
    role_provider: Callable[[], str] | None = None,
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

    def _is_viewer_role() -> bool:
        return role_provider is not None and str(role_provider() or "").strip().lower() == "viewer"

    @nicegui_app.post("/api/harnesses/search")
    def _api_search_harnesses(payload: dict[str, Any] = Body(...)) -> dict[str, Any]:
        repo = HarnessRepository(db_path_provider())
        try:
            return search_compatible_harnesses_payload(repo, payload, released_only=_is_viewer_role())
        except ValueError as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc

    @nicegui_app.get("/reports/{filename}")
    def _serve_report_on_demand(filename: str) -> Any:
        viewer_only = _is_viewer_role()
        safe_name = Path(filename).name
        if safe_name == filename and filename.endswith(".zip"):
            zip_bytes = render_artifact_zip_by_filename(
                db_path_provider(), filename, released_only=viewer_only
            )
            if zip_bytes is None:
                raise HTTPException(status_code=404, detail="Artifact bundle not found.")
            return Response(
                content=zip_bytes,
                media_type="application/zip",
                headers={"Content-Disposition": f'attachment; filename="{safe_name}"'},
            )
        if safe_name == filename and filename.endswith(".img"):
            img_res = render_primary_image_by_filename(
                db_path_provider(), filename, released_only=viewer_only
            )
            if img_res is None:
                raise HTTPException(status_code=404, detail="Image not found.")
            img_bytes, img_mime = img_res
            safe_mime = img_mime if img_mime in ALLOWED_IMAGE_MIMES else "application/octet-stream"
            img_headers = {
                "Cache-Control": "no-store",
                "X-Content-Type-Options": "nosniff",
                "Content-Security-Policy": "sandbox",
            }
            return Response(
                content=img_bytes,
                media_type=safe_mime,
                headers=img_headers,
            )
        html_doc = render_report_by_filename(
            db_path_provider(), filename, released_only=viewer_only
        )
        if html_doc is None:
            raise HTTPException(status_code=404, detail="Report not found.")
        return HTMLResponse(content=html_doc, headers={"Cache-Control": "no-store"})

    _REGISTERED_APPS.add(app_key)
    return True
