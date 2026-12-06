from __future__ import annotations

from dataclasses import dataclass, field
import html as _html
import json
import re
from typing import Any, Sequence

from studio.harness import (
    HarnessRepository,
    artifact_bundle_url_for_harness,
    collapse_pin_graph,
    is_viewer_visible_harness,
    pin_sort_key,
    primary_image_url_for_harness,
    report_urls_for_harness,
)


@dataclass(slots=True)
class PinPairSearchRequest:
    """Single-connector-perspective search over directed inter-connector pin pairs and same-connector loops."""

    pairs: list[tuple[str, str]] = field(default_factory=list)
    loops: list[tuple[str, str]] = field(default_factory=list)
    exact: bool = False
    released_only: bool = False


@dataclass(slots=True)
class CompatibleHarnessMatch:
    id: int
    dwg_no: str
    title: str
    rev: str
    status: str
    legacy_pn: str
    cat_l1: str
    cat_l2: str
    length_m: float
    pin_pairs: list[tuple[str, str]]
    loops: list[tuple[str, str]]
    html_url: str
    mfg_url: str
    artifacts_url: str = ""
    matched_connectors: list[str] = field(default_factory=list)
    image_count: int = 0
    primary_image_url: str = ""


def normalize_pin(value: Any) -> str:
    return str(value if value is not None else "").strip()


def canonical_pin_pair(pin_a: Any, pin_b: Any) -> tuple[str, str] | None:
    """Return an order-independent canonical (min, max) pin pair ignoring endpoint designators."""
    a = normalize_pin(pin_a)
    b = normalize_pin(pin_b)
    if not a or not b:
        return None
    return (a, b) if a <= b else (b, a)


_PIN_RANGE_RE = re.compile(r"^(\d+)\s*(?:\.\.|-)\s*(\d+)$")
_MAX_PIN_RANGE_SPAN = 256


def _expand_numeric_pin_range(text: str, *, strict_max: bool = False) -> list[str] | None:
    """Expand a numeric pin range like '1..4' or '4-1', or return None if text is not a range."""
    m_range = _PIN_RANGE_RE.match(text)
    if not m_range:
        return None
    a, b = int(m_range.group(1)), int(m_range.group(2))
    if abs(b - a) > _MAX_PIN_RANGE_SPAN:
        if strict_max:
            raise ValueError(f"Pin range {text!r} is too large.")
        return None
    step = 1 if b >= a else -1
    return [str(n) for n in range(a, b + step, step)]


def expand_pin_tokens(raw: Any) -> list[str]:
    """Expand a pin string/list such as '2,4,6' or '1..4' into a deduplicated list of pin strings."""
    if raw is None:
        return []
    if isinstance(raw, (list, tuple, set)):
        out: list[str] = []
        for item in raw:
            for tok in expand_pin_tokens(item):
                if tok not in out:
                    out.append(tok)
        return out
    text = str(raw).strip()
    if not text:
        return []
    out = []
    for chunk in text.replace(";", ",").split(","):
        part = chunk.strip()
        if not part:
            continue
        expanded = _expand_numeric_pin_range(part)
        if expanded is not None:
            for s in expanded:
                if s not in out:
                    out.append(s)
            continue
        if part not in out:
            out.append(part)
    return out


def _dedupe_pairs(pairs: Sequence[tuple[str, str]]) -> list[tuple[str, str]]:
    seen: set[tuple[str, str]] = set()
    out: list[tuple[str, str]] = []
    for a, b in pairs:
        na, nb = normalize_pin(a), normalize_pin(b)
        if na and nb and (na, nb) not in seen:
            seen.add((na, nb))
            out.append((na, nb))
    return out


def _load_connector_views_by_harness(
    repo: HarnessRepository,
    *,
    harness_ids: list[int] | None = None,
) -> dict[int, dict[str, tuple[set[tuple[str, str]], set[tuple[str, str]]]]]:
    """Load per-connector (directed_pairs, intra_loops) views via a single SQL query + Union-Find.

    From each connector `ep`'s perspective:
      - `directed_pairs` contains `(local_pin, remote_pin)` for every electrically connected pin on any other connector.
      - `intra_loops` contains unordered `(min_pin, max_pin)` pairs for pins looped on `ep` itself.
    """
    edges_by_hid: dict[int, list[tuple[tuple[str, str], tuple[str, str] | None]]] = {}

    conn_params: list[Any] = []
    # Continuity-only search: ignore resistive wire/loop paths
    conn_clauses: list[str] = ["(resistor_ohm IS NULL OR resistor_ohm <= 0)"]

    if harness_ids is not None:
        clean_ids = [int(h) for h in harness_ids]
        if not clean_ids:
            return {}
        placeholders = ",".join("?" for _ in clean_ids)
        conn_clauses.append(f"harness_id IN ({placeholders})")
        conn_params.extend(clean_ids)

    conn_where = f"WHERE {' AND '.join(conn_clauses)}" if conn_clauses else ""

    with repo.transaction() as conn:
        c_rows = conn.execute(
            f"SELECT harness_id, from_endpoint, from_pin, to_endpoint, to_pin FROM harness_connections {conn_where}",
            conn_params,
        ).fetchall()

    for r in c_rows:
        fe = str(r["from_endpoint"] or "").strip()
        fp = normalize_pin(r["from_pin"])
        te = str(r["to_endpoint"] or "").strip()
        tp = normalize_pin(r["to_pin"])
        if fe and fp:
            if fe == te and fp == tp:
                continue
            n2 = (te, tp) if (te and tp) else None
            edges_by_hid.setdefault(int(r["harness_id"]), []).append(((fe, fp), n2))

    out: dict[int, dict[str, tuple[set[tuple[str, str]], set[tuple[str, str]]]]] = {}
    for hid, edges in edges_by_hid.items():
        views: dict[str, tuple[set[tuple[str, str]], set[tuple[str, str]]]] = {}
        for comp in collapse_pin_graph(edges):
            for ep_n, _p_n in comp:
                views.setdefault(ep_n, (set(), set()))
            n_nodes = len(comp)
            for i in range(n_nodes):
                ep_i, p_i = comp[i]
                for j in range(i + 1, n_nodes):
                    ep_j, p_j = comp[j]
                    if not p_i or not p_j:
                        continue
                    if ep_i == ep_j:
                        if p_i != p_j:
                            lp = canonical_pin_pair(p_i, p_j)
                            if lp is not None:
                                views[ep_i][1].add(lp)
                    else:
                        views[ep_i][0].add((p_i, p_j))
                        views[ep_j][0].add((p_j, p_i))
        out[hid] = views
    return out


def parse_pin_pairs_spec(raw: Any, *, directed: bool = True) -> list[tuple[str, str]]:
    """Parse pin pairs from [[a, b], ...], {a: b}, {a: [b1, b2]}, or {a: 'b1,b2'} (supports 1-to-N).

    When `directed=True` (default, for inter-connector pairs), `(a, b)` order is preserved so
    queries reflect a single connector's perspective. When `directed=False` (for loops), pairs
    are canonicalized as `(min, max)`.
    """
    if raw is None:
        return []
    if isinstance(raw, str):
        text = raw.strip()
        if not text:
            return []
        raw = json.loads(text)

    def _emit_pair(a: str, b: str) -> tuple[str, str] | None:
        na, nb = normalize_pin(a), normalize_pin(b)
        if not na or not nb:
            return None
        return (na, nb) if directed else canonical_pin_pair(na, nb)

    expanded: list[tuple[str, str]] = []
    if isinstance(raw, dict):
        for k, v in raw.items():
            src_pins = expand_pin_tokens(k)
            dst_pins = expand_pin_tokens(v)
            for a in src_pins:
                for b in dst_pins:
                    pair = _emit_pair(a, b)
                    if pair is not None:
                        expanded.append(pair)
        return _dedupe_pairs(expanded)

    if isinstance(raw, (list, tuple)):
        for item in raw:
            if isinstance(item, (list, tuple)) and len(item) == 2:
                for a in expand_pin_tokens(item[0]):
                    for b in expand_pin_tokens(item[1]):
                        pair = _emit_pair(a, b)
                        if pair is not None:
                            expanded.append(pair)
        return _dedupe_pairs(expanded)

    raise ValueError("Pin pairs must be a list of [pin_a, pin_b] pairs or a {pin_a: pin_b|[...]} object.")


def parse_quick_pin_spec(raw_text: str | None) -> tuple[list[tuple[str, str]], list[tuple[str, str]]]:
    """Parse Quick Syntax or JSON into (pairs, loops), preserving display order and 1-to-N fan-out.

    Supported syntax examples:
      - ``1:1 2:4,5``        -> pairs (1,1), (2,4), (2,5)
      - ``1:2..4``           -> pairs (1,2), (1,3), (1,4)
      - ``1..9`` or ``1-9``  -> straight-through 1:1 .. 9:9
      - ``L:4:6`` / ``L:7-8``-> loops (4,6), (7,8)
      - JSON: ``{"1": ["2", "4"]}``, ``[["1", "2"], ["1", "4"]]``, or ``{"pairs": [...], "loops": [...]}``
    """
    text = str(raw_text or "").strip()
    if not text or text in ("{}", "[]"):
        return [], []

    if text.startswith(("{", "[")):
        decoded = json.loads(text)
        if isinstance(decoded, dict) and ("pairs" in decoded or "loops" in decoded):
            p_raw = decoded.get("pairs")
            l_raw = decoded.get("loops")
            pairs_out = parse_pin_pairs_spec(p_raw, directed=True) if isinstance(p_raw, (dict, list)) else []
            loops_out = [
                cp for cp in (parse_pin_pairs_spec(l_raw, directed=False) if isinstance(l_raw, (dict, list)) else [])
                if cp[0] != cp[1]
            ]
            return pairs_out, loops_out
        if isinstance(decoded, (dict, list)):
            return parse_pin_pairs_spec(decoded, directed=True), []
        raise ValueError("Unsupported JSON pin specification.")

    pairs: list[tuple[str, str]] = []
    loops: list[tuple[str, str]] = []
    tokens = [t.strip() for t in re.split(r"[\s;]+", text) if t.strip()]
    for tok in tokens:
        m_loop = re.match(r"^(?:L|LOOP)[:=](.+)$", tok, flags=re.IGNORECASE)
        if m_loop:
            body = m_loop.group(1).strip()
            sep = ":" if ":" in body else ("-" if "-" in body else ",")
            parts = [p.strip() for p in body.split(sep, 1)]
            if len(parts) != 2 or not parts[0] or not parts[1]:
                raise ValueError(f"Invalid loop token {tok!r}; expected e.g. L:4:6")
            for a in expand_pin_tokens(parts[0]):
                for b in expand_pin_tokens(parts[1]):
                    if a != b:
                        cp = canonical_pin_pair(a, b)
                        if cp:
                            loops.append(cp)
            continue

        if ":" in tok:
            lhs, rhs = tok.split(":", 1)
            l_pins = expand_pin_tokens(lhs)
            r_pins = expand_pin_tokens(rhs)
            if not l_pins or not r_pins:
                raise ValueError(f"Invalid pin pair {tok!r}; expected e.g. 1:1 or 1:2,4")
            for a in l_pins:
                for b in r_pins:
                    pairs.append((a, b))
            continue

        straight_pins = _expand_numeric_pin_range(tok, strict_max=True)
        if straight_pins is not None:
            for s in straight_pins:
                pairs.append((s, s))
            continue

        raise ValueError(f"Invalid token {tok!r}; use e.g. 1:1, 1:2,4, 1..9, or L:4:6")

    return _dedupe_pairs(pairs), _dedupe_pairs(loops)


def format_quick_pin_spec(
    pairs: Sequence[tuple[str, str]],
    loops: Sequence[tuple[str, str]] = (),
) -> str:
    """Format (pairs, loops) into compact Quick Syntax grouping 1-to-N targets (e.g. '1:2,4 L:7:8')."""
    grouped: dict[str, list[str]] = {}
    for a, b in pairs:
        na, nb = normalize_pin(a), normalize_pin(b)
        if not na or not nb:
            continue
        lst = grouped.setdefault(na, [])
        if nb not in lst:
            lst.append(nb)
    tokens = [f"{src}:{','.join(dsts)}" for src, dsts in grouped.items()]
    seen_l: set[tuple[str, str]] = set()
    for la, lb in loops:
        cp = canonical_pin_pair(la, lb)
        if cp and cp[0] != cp[1] and cp not in seen_l:
            seen_l.add(cp)
            tokens.append(f"L:{cp[0]}:{cp[1]}")
    return " ".join(tokens)


def _matching_connectors_for_views(
    views_by_ep: dict[str, tuple[set[tuple[str, str]], set[tuple[str, str]]]],
    expected_pairs: set[tuple[str, str]],
    expected_loops: set[tuple[str, str]],
    *,
    exact: bool,
) -> list[str]:
    """Return sorted connector designators whose single-connector view satisfies the query."""
    matched_eps: list[str] = []
    for ep in sorted(views_by_ep.keys()):
        ep_pairs, ep_loops = views_by_ep[ep]
        if exact:
            ok = ep_pairs == expected_pairs and ep_loops == expected_loops
        else:
            ok = expected_pairs.issubset(ep_pairs) and expected_loops.issubset(ep_loops)
        if ok:
            matched_eps.append(ep)
    return matched_eps


def find_compatible_harnesses_by_pairs(
    repo: HarnessRepository,
    request: PinPairSearchRequest,
) -> list[CompatibleHarnessMatch]:
    """Return harnesses where at least one connector's perspective matches all pairs and loops."""
    expected_pairs = {
        (na, nb) for a, b in (request.pairs or []) if (na := normalize_pin(a)) and (nb := normalize_pin(b))
    }
    expected_loops = {
        p for a, b in (request.loops or []) if (p := canonical_pin_pair(a, b)) is not None and p[0] != p[1]
    }
    if not expected_pairs and not expected_loops:
        return []

    harnesses = [
        h
        for h in repo.list_harnesses()
        if h.id is not None and (not request.released_only or is_viewer_visible_harness(h))
    ]
    views_by_hid = _load_connector_views_by_harness(
        repo,
        harness_ids=[int(h.id) for h in harnesses if h.id is not None],
    )

    matches: list[CompatibleHarnessMatch] = []
    for h in harnesses:
        hid = int(h.id)  # type: ignore[arg-type]
        ep_views = views_by_hid.get(hid, {})
        matched_eps = _matching_connectors_for_views(
            ep_views, expected_pairs, expected_loops, exact=bool(request.exact)
        )
        if matched_eps:
            first_pairs, first_loops = ep_views[matched_eps[0]]
            atr_url, mfg_url = report_urls_for_harness(hid, h.dwg_no, h.rev)
            img_count = int(h.image_count or 0)
            primary_img_url = (
                primary_image_url_for_harness(hid, version=h.updated_at or img_count)
                if img_count > 0
                else ""
            )
            matches.append(
                CompatibleHarnessMatch(
                    id=hid,
                    dwg_no=h.dwg_no,
                    title=h.title,
                    rev=h.rev,
                    status=h.status.value,
                    legacy_pn=h.legacy_pn,
                    cat_l1=h.cat_l1,
                    cat_l2=h.cat_l2,
                    length_m=float(h.length_m),
                    pin_pairs=sorted(first_pairs),
                    loops=sorted(first_loops),
                    html_url=atr_url,
                    mfg_url=mfg_url,
                    artifacts_url=artifact_bundle_url_for_harness(hid, h.dwg_no, h.rev),
                    matched_connectors=matched_eps,
                    image_count=img_count,
                    primary_image_url=primary_img_url,
                )
            )
    return matches


def filter_harnesses_by_pin_spec(
    repo: HarnessRepository,
    harnesses: list[Any],
    *,
    pins_raw: str | dict[str, Any] | list[Any] | None = None,
    loops_raw: str | dict[str, Any] | list[Any] | None = None,
    exact: bool = False,
) -> tuple[list[Any], str | None]:
    """Filter harnesses where at least one connector's perspective satisfies pairs and loops."""
    has_pins = (
        (isinstance(pins_raw, (dict, list, tuple)) and bool(pins_raw))
        or (isinstance(pins_raw, str) and bool(pins_raw.strip()))
    )
    has_loops = (
        (isinstance(loops_raw, (dict, list, tuple)) and bool(loops_raw))
        or (isinstance(loops_raw, str) and bool(loops_raw.strip()))
    )
    if not has_pins and not has_loops:
        return list(harnesses), None

    try:
        expected_pairs: set[tuple[str, str]] = set()
        expected_loops: set[tuple[str, str]] = set()
        if has_pins:
            if isinstance(pins_raw, str) and not pins_raw.strip().startswith(("{", "[")):
                q_pairs, q_loops = parse_quick_pin_spec(pins_raw)
                expected_pairs.update(
                    (na, nb) for a, b in q_pairs if (na := normalize_pin(a)) and (nb := normalize_pin(b))
                )
                expected_loops.update(
                    p for a, b in q_loops if (p := canonical_pin_pair(a, b)) is not None and p[0] != p[1]
                )
            else:
                expected_pairs.update(parse_pin_pairs_spec(pins_raw, directed=True))
        if has_loops:
            expected_loops.update(p for p in parse_pin_pairs_spec(loops_raw, directed=False) if p[0] != p[1])
    except Exception as exc:
        return [], f"Invalid pin/loop specification: {exc}"

    if not expected_pairs and not expected_loops:
        return [], "Provide at least one pin pair or connector loop (e.g. 1:1, 1:2,4, or L:4:6)."

    hids = [int(h.id) for h in harnesses if h.id is not None]
    views_by_hid = _load_connector_views_by_harness(
        repo,
        harness_ids=hids,
    )

    matched: list[Any] = []
    for h in harnesses:
        hid = h.id
        if hid is None:
            continue
        ep_views = views_by_hid.get(int(hid), {})
        if _matching_connectors_for_views(ep_views, expected_pairs, expected_loops, exact=bool(exact)):
            matched.append(h)
    return matched, None


def search_compatible_harnesses_payload(
    repo: HarnessRepository,
    payload: dict[str, Any],
    *,
    released_only: bool = False,
) -> dict[str, Any]:
    if not isinstance(payload, dict):
        raise ValueError("JSON object body is required.")
    exact = bool(payload.get("exact", False))
    eff_released_only = bool(released_only) or bool(payload.get("released_only", False))

    pairs: list[tuple[str, str]] = []
    if payload.get("pairs") is not None:
        pairs = parse_pin_pairs_spec(payload.get("pairs"), directed=True)

    loops: list[tuple[str, str]] = []
    if payload.get("loops") is not None:
        loops = [p for p in parse_pin_pairs_spec(payload.get("loops"), directed=False) if p[0] != p[1]]

    if not pairs and not loops:
        raise ValueError("Provide at least one pin pair in 'pairs' or connector loop in 'loops'.")

    found = find_compatible_harnesses_by_pairs(
        repo,
        PinPairSearchRequest(pairs=pairs, loops=loops, exact=exact, released_only=eff_released_only),
    )
    return {
        "pairs": [[a, b] for a, b in sorted(set(pairs))],
        "loops": [[a, b] for a, b in sorted(set(loops))],
        "exact": exact,
        "released_only": eff_released_only,
        "matches": [
            {
                "id": m.id,
                "dwg_no": m.dwg_no,
                "title": m.title,
                "rev": m.rev,
                "status": m.status,
                "legacy_pn": m.legacy_pn,
                "cat_l1": m.cat_l1,
                "cat_l2": m.cat_l2,
                "length_m": m.length_m,
                "pin_pairs": [[a, b] for a, b in m.pin_pairs],
                "loops": [[a, b] for a, b in m.loops],
                "matched_connectors": list(m.matched_connectors),
                "image_count": m.image_count,
                "primary_image_url": m.primary_image_url,
                "html_url": m.html_url,
                "mfg_url": m.mfg_url,
                "artifacts_url": m.artifacts_url,
            }
            for m in found
        ],
    }


def build_pin_pair_graph_svg(
    pin_links: Sequence[tuple[str, str]],
    *,
    loops: Sequence[tuple[str, str]] | None = None,
) -> str:
    """Render a compact designator-agnostic SVG graph supporting 1-to-N fan-out and side loop arcs."""
    pairs = _dedupe_pairs(
        [
            (na, nb)
            for a, b in (pin_links or [])
            if (na := normalize_pin(a)) and (nb := normalize_pin(b))
        ]
    )

    clean_loops = _dedupe_pairs(
        [
            (normalize_pin(a), normalize_pin(b))
            for a, b in (loops or [])
            if normalize_pin(a) and normalize_pin(b) and normalize_pin(a) != normalize_pin(b)
        ]
    )

    left_pin_set = {p[0] for p in pairs}
    for la, lb in clean_loops:
        left_pin_set.add(la)
        left_pin_set.add(lb)
    left_pins = sorted(left_pin_set, key=pin_sort_key) or ["1", "2", "3", "4"]
    right_pins = sorted({p[1] for p in pairs}, key=pin_sort_key) or ["1", "2", "3", "4"]

    row_count = max(len(left_pins), len(right_pins), 1)
    height = max(130, 46 + row_count * 28)
    loop_gutter = (24 + len(clean_loops) * 14) if clean_loops else 0
    width = 460 + loop_gutter
    left_box_x = 18 + loop_gutter
    left_x = left_box_x + 92
    right_box_x = width - 130
    right_x = right_box_x + 20

    left_pos = {p: 42 + idx * 28 for idx, p in enumerate(left_pins)}
    right_pos = {p: 42 + idx * 28 for idx, p in enumerate(right_pins)}

    parts = [
        f'<svg viewBox="0 0 {width} {height}" class="w-full max-w-xl h-auto bg-slate-50 rounded border border-slate-200">',
        f'<rect x="{left_box_x}" y="10" width="112" height="{height - 20}" rx="6" fill="#ffffff" stroke="#94a3b8" stroke-width="1.2"/>',
        f'<text x="{left_box_x + 56}" y="26" text-anchor="middle" font-family="monospace" font-size="11" font-weight="bold" fill="#0f172a">Pin A</text>',
        f'<rect x="{right_box_x}" y="10" width="112" height="{height - 20}" rx="6" fill="#ffffff" stroke="#94a3b8" stroke-width="1.2"/>',
        f'<text x="{right_box_x + 56}" y="26" text-anchor="middle" font-family="monospace" font-size="11" font-weight="bold" fill="#0f172a">Pin B</text>',
    ]

    # Track fan-out counts per source pin so 1-to-N edge labels stagger cleanly
    fanout_total: dict[str, int] = {}
    for lp, _rp in pairs:
        fanout_total[lp] = fanout_total.get(lp, 0) + 1
    fanout_seen: dict[str, int] = {}

    for lp, rp in pairs:
        y1 = left_pos.get(lp, 42)
        y2 = right_pos.get(rp, 42)
        mx = (left_x + right_x) // 2
        idx_f = fanout_seen.get(lp, 0)
        fanout_seen[lp] = idx_f + 1
        tot_f = fanout_total.get(lp, 1)
        t_pos = 0.5 if tot_f <= 1 else (0.34 + 0.32 * (idx_f / max(1, tot_f - 1)))
        lbl_x = left_x + (right_x - left_x) * t_pos
        # Cubic Bezier point at t_pos for control points (mx, y1) and (mx, y2)
        u = 1.0 - t_pos
        lbl_y = (u**3) * y1 + 3 * (u**2) * t_pos * y1 + 3 * u * (t_pos**2) * y2 + (t_pos**3) * y2
        parts.append(
            f'<path d="M {left_x} {y1} C {mx} {y1}, {mx} {y2}, {right_x} {y2}" '
            f'fill="none" stroke="#0284c7" stroke-width="2.2"/>'
        )
        parts.append(
            f'<text x="{lbl_x:.1f}" y="{lbl_y - 4:.1f}" text-anchor="middle" '
            f'font-family="monospace" font-size="10" fill="#0369a1">{_html.escape(lp)}↔{_html.escape(rp)}</text>'
        )

    for depth, (la, lb) in enumerate(clean_loops):
        ya = left_pos.get(la, 42)
        yb = left_pos.get(lb, 42)
        ox = left_box_x - (16 + depth * 12)
        parts.append(
            f'<path d="M {left_box_x} {ya} C {ox} {ya}, {ox} {yb}, {left_box_x} {yb}" '
            f'fill="none" stroke="#d97706" stroke-width="2.2"/>'
        )
        parts.append(f'<circle cx="{left_box_x}" cy="{ya}" r="3.5" fill="#d97706"/>')
        parts.append(f'<circle cx="{left_box_x}" cy="{yb}" r="3.5" fill="#d97706"/>')

    for lp, y1 in left_pos.items():
        parts.append(f'<text x="{left_box_x + 12}" y="{y1 + 4}" font-family="monospace" font-size="10" fill="#334155">pin {_html.escape(lp)}</text>')
        parts.append(f'<circle cx="{left_x}" cy="{y1}" r="5" fill="#0284c7"/>')

    for rp, y2 in right_pos.items():
        parts.append(f'<circle cx="{right_x}" cy="{y2}" r="5" fill="#0f766e"/>')
        parts.append(f'<text x="{right_box_x + 12}" y="{y2 + 4}" font-family="monospace" font-size="10" fill="#334155">pin {_html.escape(rp)}</text>')

    parts.append("</svg>")
    return "".join(parts)
