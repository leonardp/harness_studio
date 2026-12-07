"""Query /api/harnesses/search with CLI pairs/loops and emit an HTML table with preview photos and report links."""

from __future__ import annotations

import argparse
import html
from pathlib import Path
import sys
from urllib.parse import urlsplit
import requests

from studio.harness import format_drawing_rev_label
from studio.search import parse_quick_pin_spec

SEARCH_ENDPOINT_PATH = "/api/harnesses/search"
DEFAULT_URL = "http://127.0.0.1:8080"


def _normalize_cli_tokens(raw_tokens: list[str]) -> list[str]:
    normalized: list[str] = []
    for token in raw_tokens:
        tok = str(token or "").strip()
        if not tok:
            continue
        if ":" in tok or ".." in tok:
            normalized.append(tok)
        elif "-" in tok:
            a, b = [p.strip() for p in tok.split("-", 1)]
            if not a or not b:
                raise ValueError(f"Invalid pair {token!r}; expected format like 1:1 or 2-4")
            normalized.append(f"{a}:{b}")
        elif "," in tok:
            a, b = [p.strip() for p in tok.split(",", 1)]
            if not a or not b:
                raise ValueError(f"Invalid pair {token!r}; expected format like 1:1 or 3,5")
            normalized.append(f"{a}:{b}")
        else:
            raise ValueError(f"Invalid pair {token!r}; expected format like 1:1 or 2:4")
    return normalized


def parse_cli_tokens(raw_tokens: list[str]) -> tuple[list[list[str]], list[list[str]]]:
    """Parse CLI tokens into (pairs, loops), supporting inline L:4:6 loop tokens alongside pin pairs."""
    normalized = _normalize_cli_tokens(raw_tokens)
    if not normalized:
        return [], []
    pairs, loops = parse_quick_pin_spec(" ".join(normalized))
    return [[a, b] for a, b in pairs], [[a, b] for a, b in loops]


def parse_cli_pairs(raw_pairs: list[str]) -> list[list[str]]:
    """Parse CLI pair tokens supporting 1:1, 2-4, 3,5, 1:2,4 (1-to-N), 1:2..4, and straight 1..9."""
    pairs, loops = parse_cli_tokens(raw_pairs)
    if loops:
        raise ValueError(
            "Loop tokens (e.g. L:4:6) are not valid pin pairs; pass them via --loop or parse_cli_tokens()."
        )
    return pairs


def normalize_base_url(raw: str) -> str:
    """Normalize host:port or http(s)://host:port into a clean base URL."""
    text = str(raw or "").strip()
    if not text:
        raise ValueError("URL cannot be empty.")
    if "://" not in text:
        text = f"http://{text}"
    parts = urlsplit(text)
    if parts.scheme not in ("http", "https") or not parts.netloc:
        raise ValueError(f"Invalid URL {raw!r}; expected host:port or http(s)://host:port")
    path = parts.path.rstrip("/")
    if path.endswith(SEARCH_ENDPOINT_PATH):
        path = path[: -len(SEARCH_ENDPOINT_PATH)].rstrip("/")
    return f"{parts.scheme}://{parts.netloc}{path}"


def _resolve_report_url(base_url: str, rel_or_abs: str) -> str:
    if rel_or_abs.startswith(("http://", "https://")):
        return rel_or_abs
    return f"{base_url.rstrip('/')}{rel_or_abs if rel_or_abs.startswith('/') else '/' + rel_or_abs}"


def _format_link_cell(base_url: str, raw_url: str, label: str, *, download: bool = False) -> str:
    clean = str(raw_url or "").strip()
    if not clean:
        return "<td style='text-align:center;color:#94a3b8;'>—</td>"
    href = html.escape(_resolve_report_url(base_url, clean))
    if download:
        return f"<td><a href='{href}' download>{html.escape(label)}</a></td>"
    return f"<td><a href='{href}' target='_blank' rel='noopener noreferrer'>{html.escape(label)}</a></td>"


def build_overview_html(
    base_url: str,
    pairs: list[list[str]],
    exact: bool,
    data: dict,
    *,
    loops: list[list[str]] | None = None,
    released_only: bool | None = None,
) -> str:
    matches = data.get("matches") or []
    mode_lbl = "Exact" if exact else "Subset"
    eff_released_only = bool(data.get("released_only", True)) if released_only is None else bool(released_only)
    scope_lbl = "Released only" if eff_released_only else "All (incl. drafts/templates)"
    loops_list = loops or []
    if not matches:
        body = "<p>No matching harnesses.</p>"
    else:
        rows = []
        for m in matches:
            dwg = str(m.get("dwg_no", ""))
            title = str(m.get("title", ""))
            rev = str(m.get("rev", ""))

            atr_raw = str(m.get("html_url") or "").strip()
            mfg_raw = str(m.get("mfg_url") or "").strip()
            zip_raw = str(m.get("artifacts_url") or "").strip()
            img_raw = str(m.get("primary_image_url") or m.get("thumb_url") or "").strip()

            dwg_rev = format_drawing_rev_label(dwg, rev)
            if img_raw:
                img_href = html.escape(_resolve_report_url(base_url, img_raw))
                pic_cell = (
                    f"<td style='text-align:center;'>"
                    f"<a href='{img_href}' target='_blank' rel='noopener noreferrer'>"
                    f"<img src='{img_href}' alt='{html.escape(dwg_rev)}' "
                    f"style='max-width:140px;max-height:90px;object-fit:contain;display:block;margin:0 auto;border-radius:4px;border:1px solid #cbd5e1;' />"
                    f"</a></td>"
                )
            else:
                pic_cell = "<td style='text-align:center;color:#94a3b8;'>—</td>"

            rows.append(
                "<tr>"
                f"<td>{html.escape(dwg_rev)}</td>"
                f"<td>{html.escape(title)}</td>"
                f"{pic_cell}"
                f"{_format_link_cell(base_url, mfg_raw, 'Manufacturing Overview')}"
                f"{_format_link_cell(base_url, atr_raw, 'ATR Report')}"
                f"{_format_link_cell(base_url, zip_raw, 'Download .zip', download=True)}"
                "</tr>"
            )
        body = (
            "<table border='1' cellpadding='6' cellspacing='0' style='border-collapse:collapse;width:100%;'>"
            "<thead><tr>"
            "<th>Drawing / Rev</th><th>Title</th><th>Picture</th><th>Manufacturing Overview</th><th>ATR</th><th>Artifacts</th>"
            "</tr></thead>"
            f"<tbody>{''.join(rows)}</tbody>"
            "</table>"
        )
    loop_str = f", loops={html.escape(str(loops_list))}" if loops_list else ""
    return (
        "<!doctype html><html><body style='font-family:sans-serif;'>"
        f"<h3>Matched Harnesses ({len(matches)}) — mode={mode_lbl}, scope={html.escape(scope_lbl)}, pairs={html.escape(str(pairs))}{loop_str}</h3>"
        f"{body}</body></html>"
    )


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description="Search harnesses by pin pairs and connector loops and write an HTML links table.")
    ap.add_argument("pairs", nargs="*", help="Inter-connector pin pairs like 1:1 2:4 (or inline loops like L:4:6)")
    ap.add_argument("-l", "--loop", action="append", default=[], help="Connector loop jumper like 4:6 (repeatable)")
    ap.add_argument("-u", "--url", default=DEFAULT_URL, help=f"Server URL or host:port (default: {DEFAULT_URL})")
    ap.add_argument("--exact", action="store_true", help="Require exact set of pin pairs and loops instead of subset")
    ap.add_argument(
        "--all",
        "--include-unreleased",
        dest="include_all",
        action="store_true",
        help="Include draft/review/rejected drawings and templates (default: released non-template drawings only)",
    )
    ap.add_argument("-o", "--output", default="matched_mfg_overviews.html", help="Output HTML file")
    args = ap.parse_args(argv)

    try:
        pairs, inline_loops = parse_cli_tokens(args.pairs)
        flag_loops_as_pairs, flag_loops_explicit = parse_cli_tokens(args.loop)
        loops: list[list[str]] = []
        for lp in (*inline_loops, *flag_loops_as_pairs, *flag_loops_explicit):
            canon = sorted(lp)
            if len(canon) == 2 and canon[0] != canon[1] and canon not in loops:
                loops.append(canon)
        base_url = normalize_base_url(args.url)
    except ValueError as exc:
        ap.error(str(exc))

    if not pairs and not loops:
        ap.error("Provide at least one pin pair (e.g. 1:1) or --loop (e.g. --loop 4:6).")

    released_only = not bool(args.include_all)
    try:
        resp = requests.post(
            f"{base_url}{SEARCH_ENDPOINT_PATH}",
            json={"pairs": pairs, "loops": loops, "exact": args.exact, "released_only": released_only},
            timeout=10,
        )
        resp.raise_for_status()
        payload = resp.json()
    except (requests.RequestException, ValueError) as exc:
        print(f"Error querying {base_url}{SEARCH_ENDPOINT_PATH}: {exc}", file=sys.stderr)
        return 1

    eff_released = bool(payload.get("released_only", released_only)) if isinstance(payload, dict) else released_only
    Path(args.output).write_text(
        build_overview_html(base_url, pairs, args.exact, payload, loops=loops, released_only=eff_released),
        encoding="utf-8",
    )
    print(f"Wrote {args.output} ({len(payload.get('matches') or [])} match(es))")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
