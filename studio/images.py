"""Safe image MIME sniffing, allowlist validation, data-URI encoding, and header dimension probing."""

from __future__ import annotations

import base64
import re
import struct
import xml.etree.ElementTree as ET

ALLOWED_IMAGE_MIMES: frozenset[str] = frozenset(
    {
        "image/png",
        "image/jpeg",
        "image/gif",
        "image/webp",
        "image/svg+xml",
    }
)

_MIME_ALIASES: dict[str, str] = {
    "image/jpg": "image/jpeg",
    "image/pjpeg": "image/jpeg",
    "png": "image/png",
    "jpg": "image/jpeg",
    "jpeg": "image/jpeg",
    "gif": "image/gif",
    "webp": "image/webp",
    "svg": "image/svg+xml",
    "svg+xml": "image/svg+xml",
}


def detect_image_mime(image_bytes: bytes | bytearray | memoryview | None) -> str:
    """Inspect magic bytes and return a canonical allowlisted image MIME type, or '' if unrecognized."""
    if not image_bytes:
        return ""
    raw = bytes(image_bytes)
    if not raw:
        return ""
    if raw.startswith(b"\x89PNG\r\n\x1a\n"):
        return "image/png"
    if raw.startswith(b"\xff\xd8\xff"):
        return "image/jpeg"
    if raw[:6] in (b"GIF87a", b"GIF89a"):
        return "image/gif"
    if len(raw) >= 12 and raw.startswith(b"RIFF") and raw[8:12] == b"WEBP":
        return "image/webp"
    head = raw[:2048].lstrip().lower()
    if head.startswith((b"<svg", b"<?xml")) and b"<svg" in head:
        return "image/svg+xml"
    return ""


def sanitize_image_mime(
    image_bytes: bytes | bytearray | memoryview | None,
    mime_type: str = "",
    *,
    strict: bool = False,
) -> str:
    """Return a safe allowlisted image MIME type derived from magic bytes (never trusting unsafe client MIMEs).

    When `strict=True`, bytes MUST match a recognized raster/SVG signature or '' is returned.
    When `strict=False`, falls back to an allowlisted `mime_type` if provided, else '' for unrecognized bytes.
    """
    detected = detect_image_mime(image_bytes)
    if detected:
        return detected
    if strict:
        return ""
    raw_mime = str(mime_type or "").split(";", 1)[0].strip().lower()
    normalized = _MIME_ALIASES.get(raw_mime, raw_mime)
    return normalized if normalized in ALLOWED_IMAGE_MIMES else ""


def validate_uploaded_image(
    image_bytes: bytes | bytearray | memoryview | None,
    mime_type: str = "",
) -> tuple[str | None, str | None]:
    """Validate uploaded image bytes and return (canonical_mime, None) or (None, error_message)."""
    if not image_bytes:
        return None, "Uploaded image is empty."
    detected = sanitize_image_mime(image_bytes, mime_type, strict=True)
    if not detected:
        return None, "Unsupported image format. Please upload a PNG, JPEG, GIF, WEBP, or SVG image."
    return detected, None


def build_image_data_uri(
    image_bytes: bytes | bytearray | memoryview | None,
    mime_type: str = "",
) -> str:
    """Encode raw image bytes as a safe data:image/...;base64,... URI for DB/HTML/SVG embedding."""
    if not image_bytes:
        return ""
    raw = bytes(image_bytes)
    if not raw:
        return ""
    mtype = sanitize_image_mime(raw, mime_type, strict=False)
    if not mtype:
        return ""
    return f"data:{mtype};base64,{base64.b64encode(raw).decode('ascii')}"


_SAFE_IMAGE_DATA_URI_RE = re.compile(
    r"^data:image/(?:png|jpeg|jpg|gif|webp|svg\+xml);base64,[A-Za-z0-9+/=\s]+$",
    re.IGNORECASE,
)


def resolve_image_src(
    image_path: str = "",
    image_blob: bytes | bytearray | memoryview | None = None,
    mime_type: str = "",
) -> str:
    """Resolve stored image BLOB/data-URI or safe path/URL into a usable image src string."""
    if image_blob:
        uri = build_image_data_uri(image_blob, mime_type=mime_type)
        if uri:
            return uri
    p = str(image_path or "").strip()
    if not p:
        return ""
    low = re.sub(r"[\x00-\x20]+", "", p).lower()
    if low.startswith("data:"):
        return p if _SAFE_IMAGE_DATA_URI_RE.match(p) else ""
    if low.startswith(("javascript:", "vbscript:", "file:")):
        return ""
    return p


def _parse_svg_length(raw: str | None) -> float | None:
    if not raw:
        return None
    m = re.match(r"^\s*(\d+(?:\.\d+)?)", str(raw))
    if not m:
        return None
    val = float(m.group(1))
    return val if val > 0 else None


def probe_image_dimensions(
    image_bytes: bytes | bytearray | memoryview | None = None,
    image_path: str = "",
) -> tuple[float, float] | None:
    """Inspect PNG, JPEG, GIF, WEBP, or SVG headers to return intrinsic (width, height) pixels."""
    raw = bytes(image_bytes) if image_bytes else b""
    if not raw and image_path:
        p_str = str(image_path).strip()
        if p_str.startswith("data:image/") and ";base64," in p_str:
            try:
                raw = base64.b64decode(p_str.split(";base64,", 1)[1], validate=False)
            except (ValueError, TypeError):
                raw = b""
    if not raw:
        return None

    # PNG: IHDR width/height at bytes 16..24
    if len(raw) >= 24 and raw.startswith(b"\x89PNG\r\n\x1a\n"):
        w, h = struct.unpack(">II", raw[16:24])
        return (float(w), float(h)) if (w > 0 and h > 0) else None

    # GIF: logical screen width/height at bytes 6..10
    if len(raw) >= 10 and raw[:6] in (b"GIF87a", b"GIF89a"):
        w, h = struct.unpack("<HH", raw[6:10])
        return (float(w), float(h)) if (w > 0 and h > 0) else None

    # WEBP: RIFF....WEBP (VP8 / VP8L / VP8X)
    if len(raw) >= 30 and raw[:4] == b"RIFF" and raw[8:12] == b"WEBP":
        chunk = raw[12:16]
        if chunk == b"VP8 " and raw[23:26] == b"\x9d\x01\x2a":
            w_raw, h_raw = struct.unpack("<HH", raw[26:30])
            w, h = w_raw & 0x3FFF, h_raw & 0x3FFF
            return (float(w), float(h)) if (w > 0 and h > 0) else None
        if chunk == b"VP8L" and len(raw) >= 25:
            bits = struct.unpack("<I", raw[21:25])[0]
            w = (bits & 0x3FFF) + 1
            h = ((bits >> 14) & 0x3FFF) + 1
            return (float(w), float(h)) if (w > 0 and h > 0) else None
        if chunk == b"VP8X" and len(raw) >= 30:
            w = int.from_bytes(raw[24:27], "little") + 1
            h = int.from_bytes(raw[27:30], "little") + 1
            return (float(w), float(h)) if (w > 0 and h > 0) else None

    # JPEG: walk markers until SOF
    if len(raw) >= 4 and raw.startswith(b"\xff\xd8"):
        idx = 2
        n = len(raw)
        sof_markers = {
            0xC0, 0xC1, 0xC2, 0xC3, 0xC5, 0xC6, 0xC7,
            0xC9, 0xCA, 0xCB, 0xCD, 0xCE, 0xCF,
        }
        while idx + 4 <= n:
            while idx < n and raw[idx] == 0xFF:
                idx += 1
            if idx >= n:
                break
            marker = raw[idx]
            idx += 1
            if marker in (0xD8, 0xD9, 0x01) or (0xD0 <= marker <= 0xD7):
                continue
            if idx + 2 > n:
                break
            seg_len = struct.unpack(">H", raw[idx : idx + 2])[0]
            if seg_len < 2 or idx + seg_len > n:
                break
            if marker in sof_markers and seg_len >= 7:
                h, w = struct.unpack(">HH", raw[idx + 3 : idx + 7])
                return (float(w), float(h)) if (w > 0 and h > 0) else None
            idx += seg_len

    # SVG: viewBox or numeric width/height attributes
    head = raw[:2048].lower()
    if b"<svg" in head:
        try:
            root = ET.fromstring(raw)
            vb = (root.attrib.get("viewBox") or root.attrib.get("viewbox") or "").strip()
            if vb:
                parts = re.split(r"[\s,]+", vb)
                if len(parts) == 4:
                    vw, vh = float(parts[2]), float(parts[3])
                    if vw > 0 and vh > 0:
                        return (vw, vh)
            sw = _parse_svg_length(root.attrib.get("width"))
            sh = _parse_svg_length(root.attrib.get("height"))
            if sw and sh:
                return (sw, sh)
        except (ET.ParseError, ValueError):
            pass

    return None
