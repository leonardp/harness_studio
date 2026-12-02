"""Query /api/harnesses/search with CLI pairs/loops and emit a minimal HTML table with report links."""

from __future__ import annotations

import argparse
import html
from pathlib import Path
from urllib.parse import urlsplit
import requests

from studio.harness import artifact_bundle_url_for_harness, format_drawing_rev_label, report_urls_for_harness
from studio.search import parse_quick_pin_spec

SEARCH_ENDPOINT_PATH = "/api/harnesses/search"
DEFAULT_URL = "http://127.0.0.1:8080"


def parse_cli_pairs(raw_pairs: list[str]) -> list[list[str]]:
    """Parse CLI pair tokens supporting 1:1, 2-4, 3,5, 1:2,4 (1-to-N), 1:2..4, and straight 1..9."""
    normalized: list[str] = []
    for token in raw_pairs:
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
    if not normalized:
        return []
    pairs, _loops = parse_quick_pin_spec(" ".join(normalized))
    return [[a, b] for a, b in pairs]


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


def build_overview_html(
    base_url: str,
    pairs: list[list[str]],
    exact: bool,
    data: dict,
    *,
    loops: list[list[str]] | None = None,
) -> str:
    matches = data.get("matches") or []
    mode_lbl = "Exact" if exact else "Subset"
    loops_list = loops or []
    if not matches:
        body = "<p>No matching harnesses.</p>"
    else:
        rows = []
        for m in matches:
            hid = m.get("id", "")
            dwg = str(m.get("dwg_no", ""))
            title = str(m.get("title", ""))
            rev = str(m.get("rev", ""))
            fallback_atr, fallback_mfg = report_urls_for_harness(hid, dwg, rev)
            fallback_zip = artifact_bundle_url_for_harness(hid, dwg, rev)

            atr_raw = str(m.get("html_url") or m.get("atr_url") or fallback_atr)
            mfg_raw = str(m.get("mfg_url") or fallback_mfg)
            zip_raw = str(m.get("artifacts_url") or fallback_zip)
            atr_href = html.escape(_resolve_report_url(base_url, atr_raw))
            mfg_href = html.escape(_resolve_report_url(base_url, mfg_raw))
            zip_href = html.escape(_resolve_report_url(base_url, zip_raw))

            dwg_rev = format_drawing_rev_label(dwg, rev)
            rows.append(
                "<tr>"
                f"<td>{html.escape(dwg_rev)}</td>"
                f"<td>{html.escape(title)}</td>"
                f"<td><a href='{mfg_href}' target='_blank'>Manufacturing Overview</a></td>"
                f"<td><a href='{atr_href}' target='_blank'>ATR Report</a></td>"
                f"<td><a href='{zip_href}' download>Download .zip</a></td>"
                "</tr>"
            )
        body = (
            "<table border='1' cellpadding='6' cellspacing='0' style='border-collapse:collapse;width:100%;'>"
            "<thead><tr>"
            "<th>Drawing / Rev</th><th>Title</th><th>Manufacturing Overview</th><th>ATR</th><th>Artifacts</th>"
            "</tr></thead>"
            f"<tbody>{''.join(rows)}</tbody>"
            "</table>"
        )
    loop_str = f", loops={html.escape(str(loops_list))}" if loops_list else ""
    return (
        "<!doctype html><html><body style='font-family:sans-serif;'>"
        f"<h3>Matched Harnesses ({len(matches)}) — mode={mode_lbl}, pairs={html.escape(str(pairs))}{loop_str}</h3>"
        f"{body}</body></html>"
    )


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description="Search harnesses by pin pairs and connector loops and write an HTML links table.")
    ap.add_argument("pairs", nargs="*", help="Inter-connector pin pairs like 1:1 2:4")
    ap.add_argument("-l", "--loop", action="append", default=[], help="Connector loop jumper like 4:6 (repeatable)")
    ap.add_argument("-u", "--url", default=DEFAULT_URL, help=f"Server URL or host:port (default: {DEFAULT_URL})")
    ap.add_argument("--exact", action="store_true", help="Require exact set of pin pairs and loops instead of subset")
    ap.add_argument("-o", "--output", default="matched_mfg_overviews.html", help="Output HTML file")
    args = ap.parse_args(argv)

    pairs = parse_cli_pairs(args.pairs)
    loops = parse_cli_pairs(args.loop)
    if not pairs and not loops:
        ap.error("Provide at least one pin pair (e.g. 1:1) or --loop (e.g. --loop 4:6).")

    base_url = normalize_base_url(args.url)
    resp = requests.post(
        f"{base_url}{SEARCH_ENDPOINT_PATH}",
        json={"pairs": pairs, "loops": loops, "exact": args.exact},
        timeout=10,
    )
    resp.raise_for_status()
    payload = resp.json()
    Path(args.output).write_text(
        build_overview_html(base_url, pairs, args.exact, payload, loops=loops),
        encoding="utf-8",
    )
    print(f"Wrote {args.output} ({len(payload.get('matches') or [])} match(es))")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
