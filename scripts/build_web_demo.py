"""Build the public GitHub Pages interactive web companion (docs/index.html).

Reads the exact full-population Star Schema CSVs produced by build_star_schema.py:
- Zero hardcoded metrics or date bounds (all KPIs, YoY, Rolling 30D, diagnosis, and years computed live).
- Keeps all community plans (zero silent truncation on District/Category slices).
- Zero-JS-first static SSR + pure-CSS radio tabs with progressive JS enhancement (live slicers + Leaflet).
- Hardened against XSS (escaped <script type="application/json"> payload + escHtml() on all DOM/popup text),
  pinned Leaflet 1.9.4 SHA-256 SRI, restrictive CSP, Esri attribution compliance, and offline tile fallback.
- Executive-first mobile UI adhering to the donatelli.tech design system v1.10 (light-first + Operate mode) and WCAG 2.2 AA contrast.
"""

from __future__ import annotations

import argparse
import csv
import html
import json
import math
import random
from collections import Counter, defaultdict
from datetime import date, timedelta
from pathlib import Path
from typing import Any

REPO_ROOT = Path(__file__).resolve().parent.parent
DEFAULT_DATA_DIR = REPO_ROOT / "data"
DEFAULT_OUT_HTML = REPO_ROOT / "docs" / "index.html"
REPO_URL = "https://github.com/Njdonatelli/sd-gis-utility-powerbi-dashboard"

LEAFLET_CSS_URL = "https://unpkg.com/leaflet@1.9.4/dist/leaflet.css"
LEAFLET_CSS_SRI = "sha256-p4NxAoJBhIIN+hmNHrzRCf9tD/miZyoHS5obTRR9BMY="
LEAFLET_JS_URL = "https://unpkg.com/leaflet@1.9.4/dist/leaflet.js"
LEAFLET_JS_SRI = "sha256-20nQCchB9co0qIjJZRGuk2/Z9VM+kNiyxNV1lvTlZBo="

CATEGORIES = [
    "Electrical & Street Lighting",
    "Stormwater & Drainage",
    "Roadway & ROW Infrastructure",
    "Traffic Signals & Controls",
]

CAT_VAR_MAP = {
    "Electrical & Street Lighting": "--dt-data-1",
    "Stormwater & Drainage": "--dt-data-2",
    "Roadway & ROW Infrastructure": "--dt-data-3",
    "Traffic Signals & Controls": "--dt-data-4",
}

MAP_SAMPLE_TARGET = 1200
MAP_CATEGORY_FLOOR = 120


def load_csv(data_dir: Path, name: str) -> list[dict[str, str]]:
    with (data_dir / name).open("r", encoding="utf-8", newline="") as fh:
        return list(csv.DictReader(fh))


def exact_median_from_hist(hist: dict[int, int]) -> float:
    total = sum(hist.values())
    if total == 0:
        return 0.0
    m1 = (total - 1) // 2
    m2 = total // 2
    cum = 0
    v1 = v2 = None
    for day in sorted(hist.keys()):
        cum += hist[day]
        if v1 is None and cum > m1:
            v1 = day
        if v2 is None and cum > m2:
            v2 = day
            break
    return ((v1 or 0) + (v2 or 0)) / 2.0


def fmt_int(n: float | int) -> str:
    return f"{round(n):,}"


def fmt_pct(n: float) -> str:
    return f"{n:.1f}%"


def fmt_short_month(ym: str) -> str:
    """Format '2025-01' -> \"Jan '25\" for legible mobile axis labels."""
    months = ("Jan", "Feb", "Mar", "Apr", "May", "Jun", "Jul", "Aug", "Sep", "Oct", "Nov", "Dec")
    yr, mo = ym.split("-")
    return f"{months[int(mo) - 1]} '{yr[2:]}"


def fmt_compact_k(val: int) -> str:
    if val == 0:
        return "0"
    if val >= 1000:
        k = val / 1000.0
        return f"{int(k)}k" if k.is_integer() else f"{k:.1f}k"
    return str(val)


def sla_badge_html(pct: float) -> str:
    cls = "b-bad" if pct < 75.0 else ("b-warn" if pct < 80.0 else "b-ok")
    return f'<span class="badge {cls}">{fmt_pct(pct)}</span>'


def safe_script_json(obj: Any) -> str:
    """Escape characters that can terminate or corrupt <script type="application/json">."""
    raw = json.dumps(obj, separators=(",", ":"), ensure_ascii=True)
    return (
        raw.replace("<", "\\u003c")
        .replace(">", "\\u003e")
        .replace("&", "\\u0026")
        .replace("\u2028", "\\u2028")
        .replace("\u2029", "\\u2029")
    )


def aggregate_cells(cells: list[dict[str, Any]]) -> dict[str, float]:
    tot = cls = ref = opn = sla = 0
    scd = sod = 0.0
    hist: dict[int, int] = defaultdict(int)
    for c in cells:
        tot += c["tot"]
        cls += c["cls"]
        ref += c["ref"]
        opn += c["opn"]
        sla += c["sla"]
        scd += c["scd"]
        sod += c["sod"]
        for day, cnt in c["h"]:
            hist[day] += cnt
    return {
        "tot": tot,
        "cls": cls,
        "ref": ref,
        "opn": opn,
        "sla": sla,
        "closurePct": (cls / tot * 100.0) if tot else 0.0,
        "slaPct": (sla / cls * 100.0) if cls else 0.0,
        "medDays": exact_median_from_hist(hist),
        "meanDays": (scd / cls) if cls else 0.0,
        "openAge": (sod / opn) if opn else 0.0,
    }


def build_payload(data_dir: Path = DEFAULT_DATA_DIR) -> dict[str, Any]:
    """Compute all dashboard aggregates, dynamic YoY/Rolling-30D slices, and proportional map points."""
    fact = load_csv(data_dir, "fact_service_requests.csv")
    svc_map = {r["ServiceTypeKey"]: r for r in load_csv(data_dir, "dim_service_type.csv")}
    dist_rows = load_csv(data_dir, "dim_district.csv")
    date_rows = load_csv(data_dir, "dim_date.csv")
    summary = json.loads((data_dir / "dataset_summary.json").read_text(encoding="utf-8"))

    max_date = date.fromisoformat(summary["max_date"])
    min_date = date.fromisoformat(summary["min_date"])
    latest_year = max_date.year
    prior_year = latest_year - 1

    # Handle Feb 29 leap-day gracefully when constructing matched prior-year cutoff
    try:
        py_cutoff = date(prior_year, max_date.month, max_date.day)
    except ValueError:
        py_cutoff = date(prior_year, max_date.month, 28)
    r30_cutoff = max_date - timedelta(days=29)

    complete_months = sorted({r["YearMonth"] for r in date_rows if int(r.get("IsCompleteMonth", 0)) == 1})
    complete_month_set = set(complete_months)

    cells: dict[tuple[int, int, str], dict[str, Any]] = {}
    monthly_req: Counter[tuple[int, str, str]] = Counter()
    monthly_cls: Counter[tuple[int, str, str]] = Counter()
    comm_stats: dict[tuple[int, int, str, str], list[int]] = defaultdict(lambda: [0, 0, 0])
    # Dynamic YTD / matched PY / Rolling 30D per (district, category)
    slice_time: dict[tuple[int, str], list[int]] = defaultdict(lambda: [0, 0, 0])  # [ytd, py_matched, r30]
    by_cat_pts: dict[str, list[list[Any]]] = defaultdict(list)
    years_seen: set[int] = set()

    for r in fact:
        d = int(r["DistrictKey"])
        cat = svc_map[r["ServiceTypeKey"]]["AssetCategory"]
        dk = r["DateRequestedKey"]
        req_date = date(int(dk[:4]), int(dk[4:6]), int(dk[6:8]))
        yr = req_date.year
        years_seen.add(yr)
        ym = f"{dk[:4]}-{dk[4:6]}"

        is_c = int(r["IsClosed"])
        is_r = int(r["IsReferred"])
        is_o = 1 if (is_c == 0 and is_r == 0) else 0
        is_sla = int(r["IsWithinSLA30"])
        age = float(r["CaseAgeDays"])
        age_int = int(round(age))

        key = (yr, d, cat)
        if key not in cells:
            cells[key] = {
                "yr": yr, "d": d, "cat": cat,
                "tot": 0, "cls": 0, "ref": 0, "opn": 0, "sla": 0,
                "sum_cls_d": 0.0, "sum_opn_d": 0.0, "hist": Counter(),
            }
        c = cells[key]
        c["tot"] += 1
        c["cls"] += is_c
        c["ref"] += is_r
        c["opn"] += is_o
        c["sla"] += is_sla
        if is_c:
            c["sum_cls_d"] += age
            c["hist"][age_int] += 1
        elif is_o:
            c["sum_opn_d"] += age

        # Slice-aware time intelligence (zero hardcoded constants)
        st = slice_time[(d, cat)]
        if yr == latest_year and req_date <= max_date:
            st[0] += 1
        elif yr == prior_year and req_date <= py_cutoff:
            st[1] += 1
        if r30_cutoff <= req_date <= max_date:
            st[2] += 1

        if ym in complete_month_set:
            monthly_req[(d, cat, ym)] += 1
        ck = r["DateClosedKey"]
        if is_c and ck:
            cym = f"{ck[:4]}-{ck[4:6]}"
            if cym in complete_month_set:
                monthly_cls[(d, cat, cym)] += 1

        cp = r["CommunityPlan"]
        if cp and cp != "Unspecified":
            cs = comm_stats[(yr, d, cat, cp)]
            cs[0] += 1
            if is_o:
                cs[1] += 1
                cs[2] += int(round(age))

        by_cat_pts[cat].append(
            [round(float(r["Latitude"]), 4), round(float(r["Longitude"]), 4), d, cat, is_o, yr]
        )

    # Proportional stratified map sampling (honest spatial density with documented floor)
    rng = random.Random(300)
    total_geo = sum(len(v) for v in by_cat_pts.values())
    sampled_pts: list[list[Any]] = []
    sample_counts: dict[str, int] = {}
    for cat in CATEGORIES:
        pts = by_cat_pts.get(cat, [])
        if not pts:
            sample_counts[cat] = 0
            continue
        share_k = round(MAP_SAMPLE_TARGET * (len(pts) / total_geo))
        k = min(len(pts), max(MAP_CATEGORY_FLOOR, share_k))
        sample_counts[cat] = k
        sampled_pts.extend(rng.sample(pts, k))

    cell_list = [
        {
            "yr": c["yr"], "d": c["d"], "cat": c["cat"],
            "tot": c["tot"], "cls": c["cls"], "ref": c["ref"],
            "opn": c["opn"], "sla": c["sla"],
            "scd": round(c["sum_cls_d"], 1),
            "sod": round(c["sum_opn_d"], 1),
            "h": sorted(c["hist"].items()),
        }
        for c in cells.values()
    ]

    # Union of request and closure buckets so 0-inflow months never drop closures
    all_m_keys = sorted(set(monthly_req.keys()) | set(monthly_cls.keys()))
    m_rows = [
        [d, cat, ym, monthly_req.get((d, cat, ym), 0), monthly_cls.get((d, cat, ym), 0)]
        for (d, cat, ym) in all_m_keys
    ]

    # Retain ALL distinct community plans (zero silent truncation)
    cp_rows = [
        [yr, d, cat, cp, vals[0], vals[1], vals[2]]
        for (yr, d, cat, cp), vals in sorted(comm_stats.items())
    ]

    time_slices = [
        [d, cat, vals[0], vals[1], vals[2]]
        for (d, cat), vals in sorted(slice_time.items())
    ]

    districts = [
        {
            "d": int(r["DistrictKey"]),
            "label": r["DistrictLabel"],
            "area": r["DistrictArea"].split(" - ", 1)[-1],
            "zone": r["RegionZone"],
        }
        for r in dist_rows
    ]

    years_sorted = sorted(years_seen, reverse=True)
    # Derive diagnosis metrics directly from live aggregates (zero hardcoded copy)
    full_agg = aggregate_cells(cell_list)
    cat_aggs = []
    for cat in CATEGORIES:
        ca = aggregate_cells([c for c in cell_list if c["cat"] == cat])
        if ca["cls"] > 0:
            cat_aggs.append({"cat": cat, **ca})
    fastest = min(cat_aggs, key=lambda x: x["medDays"])
    slowest = max(cat_aggs, key=lambda x: x["medDays"])
    skew_ratio = round(full_agg["meanDays"] / full_agg["medDays"], 1) if full_agg["medDays"] else 1.0

    return {
        "meta": {
            "source": summary["source"],
            "min_date": str(min_date),
            "max_date": str(max_date),
            "latest_year": latest_year,
            "prior_year": prior_year,
            "years": years_sorted,
            "fact_rows": summary["fact_rows"],
            "sample_total": len(sampled_pts),
            "sample_counts": sample_counts,
            "diagnosis": {
                "fastest_cat": fastest["cat"],
                "fastest_med": round(fastest["medDays"], 1),
                "fastest_sla": round(fastest["slaPct"], 1),
                "slowest_cat": slowest["cat"],
                "slowest_med": round(slowest["medDays"], 1),
                "slowest_sla": round(slowest["slaPct"], 1),
                "city_med": round(full_agg["medDays"], 1),
                "city_mean": round(full_agg["meanDays"], 1),
                "skew_ratio": skew_ratio,
            },
        },
        "districts": districts,
        "categories": CATEGORIES,
        "months": complete_months,
        "cells": cell_list,
        "monthly": m_rows,
        "communities": cp_rows,
        "timeSlices": time_slices,
        "points": sampled_pts,
    }


def build_fallback_map_svg(points: list[list[Any]]) -> str:
    """Build lightweight 4-path CSS-tokenized WGS84 scatter map (replaces 1,680 <circle> nodes)."""
    cos_lat = math.cos(32.8 * math.pi / 180.0)
    lat_min, lat_max, lng_min, lng_max = 32.53, 33.12, -117.30, -116.90
    h = 340
    w = round(h * ((lng_max - lng_min) * cos_lat) / (lat_max - lat_min))

    by_cat: dict[str, list[str]] = defaultdict(list)
    for lat, lng, _, cat, _, _ in points:
        x = 20.0 + ((lng - lng_min) / (lng_max - lng_min)) * (w - 40.0)
        y = (h - 28.0) - ((lat - lat_min) / (lat_max - lat_min)) * (h - 56.0)
        by_cat[cat].append(f"M{x:.1f} {y:.1f}h0")

    paths = "".join(
        f'<path d="{" ".join(by_cat[cat])}" fill="none" stroke="var({CAT_VAR_MAP[cat]})" '
        'stroke-width="4.2" stroke-linecap="round" stroke-opacity="0.78"/>'
        for cat in CATEGORIES
        if by_cat.get(cat)
    )
    return (
        f'<svg viewBox="0 0 {w} {h}" class="fallback-svg" role="img" '
        'aria-label="San Diego WGS84 municipal infrastructure incident scatter map">'
        f'<line x1="20" y1="{h // 2}" x2="{w - 20}" y2="{h // 2}" stroke="var(--dt-border)" stroke-dasharray="3 3"/>'
        f'<line x1="{w // 2}" y1="26" x2="{w // 2}" y2="{h - 26}" stroke="var(--dt-border)" stroke-dasharray="3 3"/>'
        f"{paths}"
        '<text x="14" y="18" font-size="10" font-family="var(--mono)" fill="var(--dt-text-muted)">33.1&deg;N North County</text>'
        f'<text x="14" y="{h - 10}" font-size="10" font-family="var(--mono)" fill="var(--dt-text-muted)">32.5&deg;N San Ysidro</text>'
        "</svg>"
    )


def build_trend_svg(months: list[str], req_m: dict[str, int], cls_m: dict[str, int]) -> str:
    """Build mobile-first 360x210 SVG trend line so axis text renders at ~10px on 390px screens."""
    if not months:
        return '<p class="subnote">No complete-month series in active slice.</p>'
    max_val = max(10, *(max(req_m.get(m, 0), cls_m.get(m, 0)) for m in months))
    step_unit = 1000 if max_val >= 4000 else (500 if max_val >= 1000 else 100)
    nice_max = int(math.ceil(max_val / step_unit) * step_unit)

    tw, th, pl, pr, pt, pb = 360, 210, 38, 14, 14, 30
    pw, ph = tw - pl - pr, th - pt - pb

    grid_parts = []
    for t in (0.0, 0.25, 0.5, 0.75, 1.0):
        gy = pt + ph - t * ph
        val = round(t * nice_max)
        dash = "" if t == 0.0 else ' stroke-dasharray="3 3"'
        grid_parts.append(
            f'<line x1="{pl}" y1="{gy:.1f}" x2="{tw - pr}" y2="{gy:.1f}" stroke="var(--dt-border)"{dash}/>'
            f'<text x="{pl - 6}" y="{gy + 4:.1f}" text-anchor="end" font-size="10.5" '
            f'font-family="var(--mono)" fill="var(--dt-text-muted)">{fmt_compact_k(val)}</text>'
        )

    r_pts, c_pts, x_labs = [], [], []
    tick_indices = {0, len(months) - 1}
    if len(months) >= 5:
        for frac in (0.25, 0.5, 0.75):
            tick_indices.add(round(frac * (len(months) - 1)))
    elif len(months) >= 3:
        tick_indices.add(len(months) // 2)

    for i, m in enumerate(months):
        px = pl + (i / max(len(months) - 1, 1)) * pw
        yr = pt + ph - (req_m.get(m, 0) / nice_max) * ph
        yc = pt + ph - (cls_m.get(m, 0) / nice_max) * ph
        r_pts.append(f"{px:.1f},{yr:.1f}")
        c_pts.append(f"{px:.1f},{yc:.1f}")
        if i in tick_indices:
            anchor = "start" if i == 0 else ("end" if i == len(months) - 1 else "middle")
            x_labs.append(
                f'<text x="{px:.1f}" y="{th - 8}" text-anchor="{anchor}" font-size="10.5" '
                f'font-family="var(--mono)" fill="var(--dt-text-muted)">{html.escape(fmt_short_month(m))}</text>'
            )

    return (
        f'<svg viewBox="0 0 {tw} {th}" class="trend-svg" role="img" '
        'aria-label="Monthly incoming requests vs closures by close date">'
        f'{"".join(grid_parts)}'
        f'<polyline fill="none" stroke="var(--dt-data-1)" stroke-width="2.4" points="{" ".join(r_pts)}"/>'
        f'<polyline fill="none" stroke="var(--dt-data-4)" stroke-width="2.4" stroke-dasharray="6 3" points="{" ".join(c_pts)}"/>'
        f'{"".join(x_labs)}</svg>'
    )


def build_static_ssr(payload: dict[str, Any]) -> dict[str, str]:
    """Pre-render full-dataset static HTML so zero-JS browsers still see every figure and chart."""
    cells = payload["cells"]
    agg = aggregate_cells(cells)
    meta = payload["meta"]
    diag = meta["diagnosis"]

    exec_callout = (
        f'<strong>Key Finding:</strong> {html.escape(diag["fastest_cat"])} resolves in '
        f'<strong>{diag["fastest_med"]:.1f}d</strong> median ({diag["fastest_sla"]:.1f}% within 30d), '
        f'while <strong>{html.escape(diag["slowest_cat"])} sits at {diag["slowest_med"]:.1f}d median</strong> '
        f'({diag["slowest_sla"]:.1f}% within 30d), driving a {diag["skew_ratio"]:.1f}&times; citywide gap '
        f'between median ({diag["city_med"]:.1f}d) and mean ({diag["city_mean"]:.1f}d).'
    )

    kpis = [
        ("Total Requests", fmt_int(agg["tot"]), f"{fmt_int(agg['ref'])} external referrals"),
        ("Municipal Closures", fmt_int(agg["cls"]), f"True closure: {fmt_pct(agg['closurePct'])}"),
        ("Open Backlog", fmt_int(agg["opn"]), f"Avg open age: {agg['openAge']:.1f}d"),
        ("30-Day SLA Rate", fmt_pct(agg["slaPct"]), "Closed within &lt;=30d"),
        ("Median Resolution", f"{agg['medDays']:.1f}d", f"Mean: {agg['meanDays']:.1f}d"),
    ]
    kpi_html = "".join(
        f'<div class="card metric"><div class="k">{k}</div><div class="v">{v}</div><div class="s">{s}</div></div>'
        for k, v, s in kpis
    )

    by_cat = []
    for cat in payload["categories"]:
        a = aggregate_cells([c for c in cells if c["cat"] == cat])
        by_cat.append({"cat": cat, **a})
    by_cat_vol = sorted(by_cat, key=lambda r: r["tot"], reverse=True)

    cat_bars_html = "".join(
        (
            '<div class="bar-row">'
            f'<div class="bar-head"><span>{html.escape(r["cat"])}</span>'
            f'<span class="mono">{fmt_int(r["tot"])} ({fmt_pct(r["tot"] / agg["tot"] * 100.0)})</span></div>'
            f'<div class="bar-track"><div class="bar-fill" style="width:{r["tot"] / agg["tot"] * 100.0:.1f}%;'
            f'background:var({CAT_VAR_MAP[r["cat"]]})"></div></div></div>'
        )
        for r in by_cat_vol
    )

    dist_rows_html = []
    for x in payload["districts"]:
        a = aggregate_cells([c for c in cells if c["d"] == x["d"]])
        dist_rows_html.append(
            f'<tr><td><strong>D{x["d"]}</strong><span class="subcell">{html.escape(x["area"])}</span></td>'
            f'<td class="num">{fmt_int(a["tot"])}</td>'
            f'<td class="num">{fmt_pct(a["closurePct"])}</td>'
            f'<td class="num">{a["medDays"]:.1f}d</td>'
            f'<td class="num">{sla_badge_html(a["slaPct"])}</td></tr>'
        )

    cp_agg: dict[str, list[int]] = defaultdict(lambda: [0, 0, 0])
    for _, _, _, cp, tot, opn, sod in payload["communities"]:
        cp_agg[cp][0] += tot
        cp_agg[cp][1] += opn
        cp_agg[cp][2] += sod
    top_cp = sorted(cp_agg.items(), key=lambda kv: kv[1][1], reverse=True)[:10]
    comm_rows_html = [
        (
            f'<tr><td class="wrap-cell">{html.escape(cp.title())}</td>'
            f'<td class="num">{fmt_int(v[0])}</td>'
            f'<td class="num"><strong>{fmt_int(v[1])}</strong></td>'
            f'<td class="num">{f"{v[2] / v[1]:.1f}d" if v[1] else "&mdash;"}</td></tr>'
        )
        for cp, v in top_cp
    ]

    by_cat_med = sorted(by_cat, key=lambda r: r["medDays"], reverse=True)
    sla_rows_html = "".join(
        f'<tr><td class="wrap-cell"><strong>{html.escape(r["cat"])}</strong>'
        f'<span class="subcell">{fmt_int(r["ref"])} referred</span></td>'
        f'<td class="num">{fmt_int(r["cls"])}</td>'
        f'<td class="num"><strong>{r["medDays"]:.1f}d</strong><span class="subcell">&mu; {r["meanDays"]:.1f}d</span></td>'
        f'<td class="num">{sla_badge_html(r["slaPct"])}</td></tr>'
        for r in by_cat_med
    )

    req_m: dict[str, int] = {m: 0 for m in payload["months"]}
    cls_m: dict[str, int] = {m: 0 for m in payload["months"]}
    for _, _, ym, rc, cc in payload["monthly"]:
        req_m[ym] = req_m.get(ym, 0) + rc
        cls_m[ym] = cls_m.get(ym, 0) + cc

    ytd_sum = sum(x[2] for x in payload["timeSlices"])
    py_sum = sum(x[3] for x in payload["timeSlices"])
    r30_sum = sum(x[4] for x in payload["timeSlices"])
    yoy_str = f"{((ytd_sum - py_sum) / py_sum * 100.0):+.1f}%" if py_sum else "N/A"
    yoy_strip = (
        f'<span>{meta["latest_year"]} YTD: <strong>{ytd_sum:,}</strong></span>'
        f'<span>{meta["prior_year"]} MATCHED PY: <strong>{py_sum:,}</strong></span>'
        f'<span>YoY: <strong>{yoy_str}</strong></span>'
        f'<span>ROLLING 30D: <strong>{r30_sum:,}</strong></span>'
    )

    district_opts = '<option value="all">All 9 Council Districts</option>' + "".join(
        f'<option value="{x["d"]}">District {x["d"]} &mdash; {html.escape(x["area"])}</option>'
        for x in payload["districts"]
    )
    category_opts = '<option value="all">All 4 Asset Categories</option>' + "".join(
        f'<option value="{html.escape(c)}">{html.escape(c)}</option>'
        for c in payload["categories"]
    )
    year_span = f'{min(meta["years"])}&ndash;{max(meta["years"])}' if len(meta["years"]) > 1 else str(meta["years"][0])
    year_opts = f'<option value="all">{year_span} (All)</option>' + "".join(
        f'<option value="{yr}">{yr}{" YTD" if yr == meta["latest_year"] else ""}</option>'
        for yr in meta["years"]
    )
    map_legend = "".join(
        f'<span class="leg-item"><span class="swatch" style="background:var({CAT_VAR_MAP[c]})"></span>{html.escape(c)}</span>'
        for c in payload["categories"]
    )

    return {
        "exec_callout": exec_callout,
        "kpi_html": kpi_html,
        "cat_bars_html": cat_bars_html,
        "dist_rows_html": "".join(dist_rows_html),
        "comm_rows_html": "".join(comm_rows_html),
        "sla_rows_html": sla_rows_html,
        "fallback_map_svg": build_fallback_map_svg(payload["points"]),
        "trend_svg": build_trend_svg(payload["months"], req_m, cls_m),
        "yoy_strip": yoy_strip,
        "district_opts": district_opts,
        "category_opts": category_opts,
        "year_opts": year_opts,
        "year_span": year_span,
        "map_legend": map_legend,
    }


def render_css() -> str:
    return """
    :root{
      --dt-bg:#FAF9F7;--dt-bg-sunk:#F2F0EC;--dt-rail-bg:#F2F0EC;--dt-surface:#FFFFFF;
      --dt-surface-hover:#F2F0EC;--dt-surface-active:#E4E1DB;--dt-surface-selected:#E9F1FB;
      --dt-disabled-bg:#F2F0EC;--dt-disabled-text:#7D7871;--dt-disabled-border:#E4E1DB;
      --dt-text:#1A1917;--dt-text-muted:#5C5852;--dt-text-faint:#7D7871;--dt-text-on-signal:#0E0D0C;
      --dt-border:#E4E1DB;--dt-border-strong:#7D7871;
      --dt-signal:#E85D10;--dt-signal-hover:#F97A38;--dt-signal-active:#FF9F6B;--dt-signal-tint:#FFF4EC;--dt-signal-text:#9A3B08;--dt-focus:#E85D10;
      --dt-success:#1F7A4D;--dt-success-tint:#E8F5EE;--dt-warning:#8A6100;--dt-warning-tint:#FFF6DD;
      --dt-danger:#B42318;--dt-danger-tint:#FDECEA;--dt-info:#1E5FA8;--dt-info-tint:#E9F1FB;
      --dt-elev-1-bg:#FFFFFF;--dt-elev-1-line:#E4E1DB;--dt-elev-1-shadow:0 1px 2px rgba(14,13,12,.06),0 1px 1px rgba(14,13,12,.04);
      --dt-elev-2-bg:#FFFFFF;--dt-elev-2-line:#CFCBC2;--dt-elev-2-shadow:0 2px 4px rgba(14,13,12,.06),0 4px 12px rgba(14,13,12,.07);
      --dt-data-1:#E85D10;--dt-data-2:#1F7A4D;--dt-data-3:#0E8F99;--dt-data-4:#1E5FA8;
      --sans:"Archivo","Helvetica Neue",Arial,sans-serif;
      --mono:"IBM Plex Mono",ui-monospace,"SF Mono",Menlo,monospace;
      --dt-space-half:2px;--dt-radius-xs:2px;--dt-radius-sm:4px;--dt-radius-md:6px;
      --dt-control-sm:32px;--dt-control-md:36px;--dt-control-lg:44px;
      --dt-z-sticky:100;--dt-z-dropdown:200;--dt-z-popover:300;--dt-z-modal:400;
      --dt-ease:cubic-bezier(.2,0,0,1);
      color-scheme:light;
      accent-color:var(--dt-signal);
      caret-color:var(--dt-signal);
      scrollbar-color:#CFCBC2 transparent;
    }
    :root[data-theme="dark"]{
      --dt-bg:#141312;--dt-bg-sunk:#10100F;--dt-rail-bg:#10100F;--dt-surface:#1E1D1B;
      --dt-surface-hover:#2B2926;--dt-surface-active:#37342F;--dt-surface-selected:#0E1A28;
      --dt-disabled-bg:#1A1917;--dt-disabled-text:#7D7871;--dt-disabled-border:#2B2926;
      --dt-text:#FAF9F7;--dt-text-muted:#A8A399;--dt-text-faint:#7D7871;--dt-text-on-signal:#0E0D0C;
      --dt-border:#2B2926;--dt-border-strong:#7D7871;
      --dt-signal:#F97A38;--dt-signal-hover:#FF9F6B;--dt-signal-active:#FFC5A1;--dt-signal-tint:#2A150A;--dt-signal-text:#FF9F6B;--dt-focus:#F97A38;
      --dt-success:#4FBF85;--dt-success-tint:#0E2419;--dt-warning:#E8B93A;--dt-warning-tint:#2A2008;
      --dt-danger:#F2726A;--dt-danger-tint:#2B100D;--dt-info:#6BA9EE;--dt-info-tint:#0E1A28;
      --dt-elev-1-bg:#1E1D1B;--dt-elev-1-line:#423F3A;--dt-elev-1-shadow:0 1px 2px rgba(0,0,0,.5);
      --dt-elev-2-bg:#2B2926;--dt-elev-2-line:#423F3A;--dt-elev-2-shadow:0 2px 4px rgba(0,0,0,.5),0 4px 12px rgba(0,0,0,.45);
      --dt-data-1:#FF8A45;--dt-data-2:#4FBF85;--dt-data-3:#3FC5CF;--dt-data-4:#6BA9EE;
      color-scheme:dark;
      scrollbar-color:#423F3A transparent;
    }
    *{box-sizing:border-box}
    ::selection{background:var(--dt-signal-tint);color:var(--dt-text)}
    html,body{margin:0;max-width:100%;overflow-x:hidden;background:var(--dt-bg);color:var(--dt-text);font:400 15px/1.5 var(--sans);-webkit-font-smoothing:antialiased}
    @media (prefers-reduced-motion:reduce){*,*::before,*::after{transition-duration:0ms!important;animation-duration:0ms!important}}
    a{color:var(--dt-signal-text);text-underline-offset:3px}
    a:hover{color:var(--dt-signal)}
    h1,h2,h3,p,code{overflow-wrap:anywhere}
    code,.mono{font-family:var(--mono);font-variant-numeric:tabular-nums}
    :focus-visible{outline:2px solid var(--dt-focus);outline-offset:2px;border-radius:var(--dt-radius-xs)}
    h1,h2,h3{margin:0;letter-spacing:-.018em;color:var(--dt-text)}
    h1{font:700 24px/1.2 var(--sans)}
    h2{font:600 18px/1.3 var(--sans)}

    .wrap{max-width:1080px;margin:0 auto;padding:16px 14px 48px 14px}
    header{padding-bottom:12px;border-bottom:1px solid var(--dt-border);margin-bottom:14px}
    .header-top{display:flex;align-items:flex-start;justify-content:space-between;gap:12px}
    .theme-toggle{
      flex:none;display:inline-flex;align-items:center;gap:6px;
      min-height:var(--dt-control-md);padding:0 12px;
      border:1px solid var(--dt-border-strong);border-radius:var(--dt-radius-sm);
      background:var(--dt-surface);color:var(--dt-text);
      font:500 12px/1.25 var(--mono);cursor:pointer;white-space:nowrap;
      transition:background 120ms var(--dt-ease),border-color 120ms var(--dt-ease);
    }
    .theme-toggle:hover{background:var(--dt-surface-hover)}
    .theme-toggle:active{background:var(--dt-surface-active)}
    .no-js .theme-toggle{display:none}
    .subtitle{margin:6px 0 0 0;color:var(--dt-text-muted);font:400 13.5px/1.45 var(--sans)}
    .header-meta{display:flex;flex-wrap:wrap;align-items:center;gap:8px 14px;margin-top:8px;font:500 12px/1.45 var(--mono);color:var(--dt-text-muted)}

    /* Collapsible Power BI model provenance drawer */
    details.drawer{margin-top:10px;border:1px solid var(--dt-border);border-radius:var(--dt-radius-sm);background:var(--dt-rail-bg)}
    details.drawer summary{
      list-style:none;cursor:pointer;padding:10px 12px;min-height:var(--dt-control-lg);
      display:flex;align-items:center;justify-content:space-between;gap:8px;
      font:500 13px/1.4 var(--sans);color:var(--dt-text);user-select:none;
      transition:background 120ms var(--dt-ease);
    }
    details.drawer summary:hover{background:var(--dt-surface-hover)}
    details.drawer summary::-webkit-details-marker{display:none}
    details.drawer summary .chev{font:500 11px/1 var(--mono);color:var(--dt-text-muted)}
    details.drawer[open] summary .chev{transform:rotate(180deg)}
    .drawer-body{padding:0 12px 12px 12px;font:400 13px/1.55 var(--sans);color:var(--dt-text-muted);border-top:1px solid var(--dt-border);padding-top:10px}
    .drawer-body p{margin:0 0 8px 0}
    .drawer-body p:last-child{margin-bottom:0}

    /* Progressive enhancement: hide JS-only slicers & Leaflet in no-JS previews */
    .no-js .filter-drawer{display:none}
    .no-js #leafletMap{display:none}
    .no-js #fallbackMap{display:block}
    .nojs-note{
      display:none;margin:10px 0 12px 0;padding:10px 12px;border-radius:var(--dt-radius-sm);
      border:1px solid var(--dt-border-strong);background:var(--dt-bg-sunk);
      font:400 13px/1.45 var(--sans);color:var(--dt-text-muted);
    }
    .no-js .nojs-note{display:block}
    #fallbackMap{display:none}

    .filter-drawer{margin:0 0 14px 0}
    .filter-summary-meta{font:500 12px/1.4 var(--mono);color:var(--dt-text-muted)}
    .filters-grid{display:grid;grid-template-columns:repeat(3,minmax(0,1fr));gap:10px}
    @media (max-width:640px){.filters-grid{grid-template-columns:1fr}}
    .f-group label{display:block;font:500 11px/1.4 var(--mono);letter-spacing:.07em;text-transform:uppercase;color:var(--dt-text-muted);margin-bottom:4px}
    .f-group select{
      width:100%;min-height:44px;padding:9px 10px;
      font-family:var(--sans);font-size:14px;font-weight:400;line-height:1.4;
      background:var(--dt-surface);color:var(--dt-text);
      border:1px solid var(--dt-border-strong);border-radius:var(--dt-radius-sm);
    }
    .filter-actions{display:flex;justify-content:flex-end;margin-top:10px}
    .btn-reset{
      min-height:var(--dt-control-md);padding:6px 14px;border-radius:var(--dt-radius-sm);
      border:1px solid var(--dt-border-strong);background:var(--dt-surface);color:var(--dt-text);
      font:500 13px/1.4 var(--sans);cursor:pointer;
      transition:background 120ms var(--dt-ease),border-color 120ms var(--dt-ease);
    }
    .btn-reset:hover{background:var(--dt-surface-hover)}
    .btn-reset:active{background:var(--dt-surface-active)}
    .btn-reset[hidden]{display:none}

    /* Single-row 3-column pure-CSS radio tabs */
    .tab-radio{position:absolute;opacity:0;pointer-events:none;width:1px;height:1px;margin:0}
    .tabs{display:grid;grid-template-columns:repeat(3,minmax(0,1fr));gap:6px;border-bottom:1px solid var(--dt-border);margin-bottom:16px;padding-bottom:10px}
    .tab-btn{
      display:flex;align-items:center;justify-content:center;text-align:center;
      min-height:var(--dt-control-lg);padding:8px 6px;border-radius:var(--dt-radius-sm);
      border:1px solid var(--dt-border-strong);background:var(--dt-surface);color:var(--dt-text);
      font:500 13.5px/1.35 var(--sans);cursor:pointer;user-select:none;white-space:nowrap;
      transition:background 120ms var(--dt-ease),border-color 120ms var(--dt-ease);
    }
    .tab-btn:hover{background:var(--dt-surface-hover)}
    #tab1:checked ~ .tabs label[for="tab1"],
    #tab2:checked ~ .tabs label[for="tab2"],
    #tab3:checked ~ .tabs label[for="tab3"]{
      background:var(--dt-signal);color:var(--dt-text-on-signal);border-color:var(--dt-signal);font-weight:600;
    }
    #tab1:checked ~ .tabs label[for="tab1"]:hover,
    #tab2:checked ~ .tabs label[for="tab2"]:hover,
    #tab3:checked ~ .tabs label[for="tab3"]:hover{
      background:var(--dt-signal-hover);border-color:var(--dt-signal-hover);
    }
    #tab1:focus-visible ~ .tabs label[for="tab1"],
    #tab2:focus-visible ~ .tabs label[for="tab2"],
    #tab3:focus-visible ~ .tabs label[for="tab3"]{
      outline:2px solid var(--dt-focus);outline-offset:2px;
    }
    .panel{display:none}
    #tab1:checked ~ #p1,
    #tab2:checked ~ #p2,
    #tab3:checked ~ #p3{display:block}

    .callout{border:1px solid var(--dt-border-strong);background:var(--dt-info-tint);padding:12px 14px;border-radius:var(--dt-radius-sm);font:400 13.5px/1.5 var(--sans);margin-bottom:14px}
    .kpi-grid{display:grid;grid-template-columns:repeat(5,minmax(0,1fr));gap:10px;margin-bottom:18px}
    @media (max-width:860px){.kpi-grid{grid-template-columns:repeat(2,minmax(0,1fr))}.kpi-grid .metric:last-child{grid-column:1 / -1}}
    .card{background:var(--dt-elev-1-bg);border:1px solid var(--dt-elev-1-line);border-radius:var(--dt-radius-md);box-shadow:var(--dt-elev-1-shadow);padding:14px 16px}
    .metric .k{font:500 11px/1.35 var(--mono);letter-spacing:.07em;text-transform:uppercase;color:var(--dt-text-muted)}
    .metric .v{font:700 26px/1.2 var(--sans);letter-spacing:-.02em;font-variant-numeric:tabular-nums;margin-top:4px}
    .metric .s{font:400 12px/1.45 var(--mono);color:var(--dt-text-muted);margin-top:4px}

    .section{margin-bottom:22px}
    .subnote{font:400 13px/1.5 var(--sans);color:var(--dt-text-muted);margin:6px 0 12px 0}
    .badge{display:inline-block;font:500 11px/1.35 var(--mono);letter-spacing:.04em;text-transform:uppercase;padding:3px 7px;border-radius:var(--dt-radius-xs)}
    .b-ok{background:var(--dt-success-tint);color:var(--dt-success)}
    .b-warn{background:var(--dt-warning-tint);color:var(--dt-warning)}
    .b-bad{background:var(--dt-danger-tint);color:var(--dt-danger)}

    .tablewrap{overflow-x:auto;border:1px solid var(--dt-border);border-radius:var(--dt-radius-md);background:var(--dt-surface);padding:4px 6px}
    table{border-collapse:collapse;width:100%;font:400 13px/1.45 var(--sans)}
    th{font:500 11px/1.35 var(--mono);letter-spacing:.06em;text-transform:uppercase;color:var(--dt-text-muted);text-align:left;padding:9px 8px;border-bottom:1px solid var(--dt-border);white-space:nowrap}
    td{padding:9px 8px;border-bottom:1px solid var(--dt-border);vertical-align:top}
    tbody tr:hover{background:var(--dt-surface-hover)}
    tr:last-child td{border-bottom:none}
    th.num,td.num{text-align:right;font-family:var(--mono);font-variant-numeric:tabular-nums;white-space:nowrap}
    .subcell{display:block;font:400 12px/1.35 var(--sans);color:var(--dt-text-muted);margin-top:2px}
    .wrap-cell{white-space:normal}
    @media (max-width:640px){
      .wrap{padding:14px 12px 44px 12px}
      h1{font-size:23px}
      h2{font-size:17.5px}
      .metric .v{font-size:23px}
      .tablewrap{padding:4px}
      table{font-size:12px}
      th{padding:8px 5px;font-size:11px}
      td{padding:8px 5px}
      .badge{padding:2px 5px;font-size:11px}
    }

    .bar-row{margin-bottom:12px}
    .bar-row:last-child{margin-bottom:0}
    .bar-head{display:flex;justify-content:space-between;gap:8px;font:400 13px/1.45 var(--sans);margin-bottom:5px}
    .bar-track{height:11px;background:var(--dt-bg-sunk);border:1px solid var(--dt-border);border-radius:2px;overflow:hidden}
    .bar-fill{height:100%;border-radius:1px}
    .legend{display:flex;flex-wrap:wrap;gap:8px 14px;font:400 12px/1.4 var(--sans);margin-bottom:10px}
    .leg-item{display:inline-flex;align-items:center;gap:6px}
    .swatch{width:10px;height:10px;border-radius:2px;display:inline-block;flex:0 0 auto}

    #leafletMap{height:380px;width:100%;border:1px solid var(--dt-border);border-radius:var(--dt-radius-md);background:var(--dt-bg-sunk)}
    .leaflet-container{font-family:var(--sans);background:var(--dt-bg-sunk)}
    .leaflet-bar a,.leaflet-bar a:hover{background:var(--dt-surface);color:var(--dt-text);border-bottom-color:var(--dt-border)}
    .leaflet-control-attribution{background:var(--dt-surface)!important;color:var(--dt-text-muted)!important;font-size:10px!important}
    .leaflet-control-attribution a{color:var(--dt-signal-text)!important}
    .map-frame{padding:8px;border:1px solid var(--dt-border);border-radius:var(--dt-radius-md);background:var(--dt-bg-sunk)}
    .fallback-svg{max-width:100%;height:340px;display:block;margin:0 auto}
    .svg-box{width:100%;padding:8px 4px 2px 4px}
    .trend-svg{width:100%;max-height:240px;display:block}
    .yoy-strip{display:flex;flex-wrap:wrap;gap:8px 16px;margin-top:10px;padding-top:10px;border-top:1px solid var(--dt-border);font:500 12px/1.45 var(--mono);color:var(--dt-text-muted)}
    .tile-err-note{margin-top:8px;font:400 12px/1.45 var(--mono);color:var(--dt-text-muted)}

    footer{margin-top:28px;padding-top:14px;border-top:1px solid var(--dt-border);font:400 12px/1.55 var(--mono);color:var(--dt-text-muted)}

    @media print{
      :root,:root:not([data-theme="light"]){
        --dt-bg:#FFFFFF;--dt-bg-sunk:#F4F3F0;--dt-surface:#FFFFFF;
        --dt-text:#1A1917;--dt-text-muted:#5C5852;--dt-border:#D6D2C9;
        --dt-elev-1-bg:#FFFFFF;--dt-elev-1-line:#D6D2C9;--dt-elev-1-shadow:none;
        --dt-signal-tint:#FFF4EC;--dt-data-1:#E85D10;--dt-data-2:#1F7A4D;--dt-data-3:#0E8F99;--dt-data-4:#1E5FA8;
        color-scheme:light;
      }
      body{background:#FFFFFF;color:#1A1917;font-size:12px}
      .filter-drawer,.tabs,.nojs-note,details.drawer,.theme-toggle{display:none!important}
      .panel{display:block!important;page-break-after:always}
      .panel:last-of-type{page-break-after:auto}
      .section,.card{box-shadow:none;break-inside:avoid}
      #leafletMap{display:none!important}
      #fallbackMap{display:block!important}
    }
"""


def render_js() -> str:
    return """
document.documentElement.classList.remove("no-js");
const DATA = JSON.parse(document.getElementById("dashboard-data").textContent);

const CAT_VAR_MAP = {
  "Electrical & Street Lighting": "--dt-data-1",
  "Stormwater & Drainage": "--dt-data-2",
  "Roadway & ROW Infrastructure": "--dt-data-3",
  "Traffic Signals & Controls": "--dt-data-4"
};

let mapObj = null;
let baseTileLayer = null;
let refTileLayer = null;
let markerLayer = null;
let lastPoints = [];
let lastDistrictFilter = "all";
let tileErrorCount = 0;
let mapFallbackForced = false;

function escHtml(v) {
  return String(v)
    .replace(/&/g, "&amp;")
    .replace(/</g, "&lt;")
    .replace(/>/g, "&gt;")
    .replace(/"/g, "&quot;")
    .replace(/'/g, "&#39;");
}

function fmtInt(n) { return Math.round(n).toLocaleString("en-US"); }
function fmtPct(n) { return n.toFixed(1) + "%"; }

function fmtShortMonth(ym) {
  const m = ["Jan","Feb","Mar","Apr","May","Jun","Jul","Aug","Sep","Oct","Nov","Dec"];
  const parts = ym.split("-");
  return m[parseInt(parts[1], 10) - 1] + " '" + parts[0].slice(2);
}

function fmtCompactK(val) {
  if (val === 0) return "0";
  if (val >= 1000) {
    const k = val / 1000;
    return Number.isInteger(k) ? k + "k" : k.toFixed(1) + "k";
  }
  return String(val);
}

function getCatColorHex(cat) {
  const styles = getComputedStyle(document.documentElement);
  const v = styles.getPropertyValue(CAT_VAR_MAP[cat] || "--dt-data-1").trim();
  return v || "#E85D10";
}

function isDarkActive() {
  return document.documentElement.getAttribute("data-theme") === "dark";
}

function exactMedian(histMap) {
  const keys = Object.keys(histMap).map(Number).sort((a, b) => a - b);
  let total = 0;
  for (const k of keys) total += histMap[k];
  if (total === 0) return 0;
  const m1 = Math.floor((total - 1) / 2);
  const m2 = Math.floor(total / 2);
  let cum = 0, v1 = null, v2 = null;
  for (const k of keys) {
    cum += histMap[k];
    if (v1 === null && cum > m1) v1 = k;
    if (v2 === null && cum > m2) { v2 = k; break; }
  }
  return (v1 + v2) / 2;
}

function slaBadge(pct) {
  const cls = pct < 75 ? "b-bad" : (pct < 80 ? "b-warn" : "b-ok");
  return `<span class="badge ${cls}">${fmtPct(pct)}</span>`;
}

function getFilters() {
  return {
    d: document.getElementById("fDistrict").value,
    cat: document.getElementById("fCategory").value,
    yr: document.getElementById("fYear").value
  };
}

function filterCells(f) {
  return DATA.cells.filter(c =>
    (f.d === "all" || String(c.d) === f.d) &&
    (f.cat === "all" || c.cat === f.cat) &&
    (f.yr === "all" || String(c.yr) === f.yr)
  );
}

function aggregate(cells) {
  let tot = 0, cls = 0, ref = 0, opn = 0, sla = 0, scd = 0, sod = 0;
  const hist = {};
  for (const c of cells) {
    tot += c.tot; cls += c.cls; ref += c.ref; opn += c.opn;
    sla += c.sla; scd += c.scd; sod += c.sod;
    for (const [day, cnt] of c.h) hist[day] = (hist[day] || 0) + cnt;
  }
  return {
    tot, cls, ref, opn, sla,
    closurePct: tot ? (cls / tot * 100) : 0,
    slaPct: cls ? (sla / cls * 100) : 0,
    medDays: exactMedian(hist),
    meanDays: cls ? (scd / cls) : 0,
    openAge: opn ? (sod / opn) : 0
  };
}

function updateFilterSummary(f) {
  const parts = [];
  const distObj = DATA.districts.find(x => String(x.d) === f.d);
  if (distObj) parts.push(`D${distObj.d}`);
  if (f.cat !== "all") parts.push(f.cat.split(" & ")[0]);
  if (f.yr !== "all") parts.push(f.yr);

  const isFiltered = parts.length > 0;
  document.getElementById("filterSummaryMeta").textContent = isFiltered ? parts.join(" · ") : "All Data";
  document.getElementById("btnResetFilters").hidden = !isFiltered;
  document.getElementById("scopeBadge").textContent = distObj
    ? `SCOPE: District ${distObj.d} (${distObj.area})`
    : "SCOPE: All 9 Council Districts";
}

function renderAll() {
  const f = getFilters();
  const cells = filterCells(f);
  const agg = aggregate(cells);
  updateFilterSummary(f);

  const callout = document.getElementById("execCallout");
  const diag = DATA.meta.diagnosis;
  if (f.d === "all" && f.cat === "all" && f.yr === "all") {
    callout.innerHTML =
      `<strong>Key Finding:</strong> ${escHtml(diag.fastest_cat)} resolves in <strong>${diag.fastest_med.toFixed(1)}d</strong> median (${diag.fastest_sla.toFixed(1)}% within 30d), ` +
      `while <strong>${escHtml(diag.slowest_cat)} sits at ${diag.slowest_med.toFixed(1)}d median</strong> (${diag.slowest_sla.toFixed(1)}% within 30d), ` +
      `driving a ${diag.skew_ratio.toFixed(1)}&times; citywide gap between median (${diag.city_med.toFixed(1)}d) and mean (${diag.city_mean.toFixed(1)}d).`;
  } else {
    callout.innerHTML =
      `<strong>Active Slice:</strong> ${fmtInt(agg.tot)} requests &middot; ${fmtInt(agg.cls)} municipal closures (${fmtPct(agg.closurePct)}) &middot; ` +
      `${fmtInt(agg.ref)} external referrals &middot; ${fmtInt(agg.opn)} open backlog (${agg.openAge.toFixed(1)}d avg age).`;
  }

  const kpis = [
    ["Total Requests", fmtInt(agg.tot), `${fmtInt(agg.ref)} external referrals`],
    ["Municipal Closures", fmtInt(agg.cls), `True closure: ${fmtPct(agg.closurePct)}`],
    ["Open Backlog", fmtInt(agg.opn), `Avg open age: ${agg.openAge.toFixed(1)}d`],
    ["30-Day SLA Rate", fmtPct(agg.slaPct), "Closed within &lt;=30d"],
    ["Median Resolution", `${agg.medDays.toFixed(1)}d`, `Mean: ${agg.meanDays.toFixed(1)}d`]
  ];
  document.getElementById("kpiGrid").innerHTML = kpis.map(([k, v, s]) =>
    `<div class="card metric"><div class="k">${k}</div><div class="v">${v}</div><div class="s">${s}</div></div>`
  ).join("");

  const byCat = DATA.categories.map(cat => ({ cat, ...aggregate(cells.filter(c => c.cat === cat)) }))
    .sort((a, b) => b.tot - a.tot);
  document.getElementById("catBars").innerHTML = byCat.map(r => {
    const pct = agg.tot ? (r.tot / agg.tot * 100) : 0;
    return `<div class="bar-row">
      <div class="bar-head"><span>${escHtml(r.cat)}</span><span class="mono">${fmtInt(r.tot)} (${fmtPct(pct)})</span></div>
      <div class="bar-track"><div class="bar-fill" style="width:${pct.toFixed(1)}%;background:var(${CAT_VAR_MAP[r.cat]})"></div></div>
    </div>`;
  }).join("");

  const distRows = DATA.districts.filter(x => f.d === "all" || String(x.d) === f.d).map(x => {
    const a = aggregate(cells.filter(c => c.d === x.d));
    return `<tr>
      <td><strong>D${x.d}</strong><span class="subcell">${escHtml(x.area)}</span></td>
      <td class="num">${fmtInt(a.tot)}</td>
      <td class="num">${fmtPct(a.closurePct)}</td>
      <td class="num">${a.medDays.toFixed(1)}d</td>
      <td class="num">${slaBadge(a.slaPct)}</td>
    </tr>`;
  }).join("");
  document.getElementById("distTable").innerHTML =
    distRows || '<tr><td colspan="5">No council district records in active slice.</td></tr>';

  const cpAgg = {};
  for (const [yr, d, cat, cp, tot, opn, sod] of DATA.communities) {
    if ((f.d !== "all" && String(d) !== f.d) || (f.cat !== "all" && cat !== f.cat) || (f.yr !== "all" && String(yr) !== f.yr)) continue;
    if (!cpAgg[cp]) cpAgg[cp] = [0, 0, 0];
    cpAgg[cp][0] += tot; cpAgg[cp][1] += opn; cpAgg[cp][2] += sod;
  }
  const topCp = Object.entries(cpAgg).sort((a, b) => b[1][1] - a[1][1]).slice(0, 10);
  document.getElementById("commTable").innerHTML = topCp.map(([cp, v]) => {
    const avgO = v[1] ? (v[2] / v[1]).toFixed(1) + "d" : "&mdash;";
    const titled = cp.toLowerCase().replace(/\\b\\w/g, ch => ch.toUpperCase());
    return `<tr><td class="wrap-cell">${escHtml(titled)}</td><td class="num">${fmtInt(v[0])}</td><td class="num"><strong>${fmtInt(v[1])}</strong></td><td class="num">${avgO}</td></tr>`;
  }).join("") || '<tr><td colspan="4">No community records in active slice.</td></tr>';

  const slaRows = byCat.filter(r => r.tot > 0).sort((a, b) => b.medDays - a.medDays).map(r => `<tr>
    <td class="wrap-cell"><strong>${escHtml(r.cat)}</strong><span class="subcell">${fmtInt(r.ref)} referred</span></td>
    <td class="num">${fmtInt(r.cls)}</td>
    <td class="num"><strong>${r.medDays.toFixed(1)}d</strong><span class="subcell">&mu; ${r.meanDays.toFixed(1)}d</span></td>
    <td class="num">${slaBadge(r.slaPct)}</td>
  </tr>`).join("");
  document.getElementById("slaTable").innerHTML =
    slaRows || '<tr><td colspan="4">No closed records in active slice.</td></tr>';

  renderTrend(f);
  updateMapState(f);
}

function renderTrend(f) {
  const reqM = {}, clsM = {};
  for (const m of DATA.months) { reqM[m] = 0; clsM[m] = 0; }
  for (const [d, cat, ym, rc, cc] of DATA.monthly) {
    if ((f.d !== "all" && String(d) !== f.d) || (f.cat !== "all" && cat !== f.cat)) continue;
    if (f.yr !== "all" && !ym.startsWith(f.yr + "-")) continue;
    reqM[ym] = (reqM[ym] || 0) + rc;
    clsM[ym] = (clsM[ym] || 0) + cc;
  }
  const months = DATA.months.filter(m => f.yr === "all" || m.startsWith(f.yr + "-"));
  if (!months.length) {
    document.getElementById("trendChart").innerHTML = '<p class="subnote">No complete months in active slice.</p>';
  } else {
    const maxVal = Math.max(10, ...months.map(m => Math.max(reqM[m] || 0, clsM[m] || 0)));
    const stepUnit = maxVal >= 4000 ? 1000 : (maxVal >= 1000 ? 500 : 100);
    const niceMax = Math.ceil(maxVal / stepUnit) * stepUnit;
    const w = 360, h = 210, pl = 38, pr = 14, pt = 14, pb = 30;
    const pw = w - pl - pr, ph = h - pt - pb;

    const grid = [0, 0.25, 0.5, 0.75, 1].map(t => {
      const y = pt + ph - t * ph;
      const val = Math.round(t * niceMax);
      return `<line x1="${pl}" y1="${y.toFixed(1)}" x2="${w - pr}" y2="${y.toFixed(1)}" stroke="var(--dt-border)" stroke-dasharray="${t === 0 ? "" : "3 3"}"/>` +
             `<text x="${pl - 6}" y="${(y + 4).toFixed(1)}" text-anchor="end" font-size="10.5" font-family="var(--mono)" fill="var(--dt-text-muted)">${fmtCompactK(val)}</text>`;
    }).join("");

    const ticks = new Set([0, months.length - 1]);
    if (months.length >= 5) [0.25, 0.5, 0.75].forEach(fr => ticks.add(Math.round(fr * (months.length - 1))));
    else if (months.length >= 3) ticks.add(Math.floor(months.length / 2));

    const rPts = [], cPts = [], xLabs = [];
    months.forEach((m, i) => {
      const x = pl + (i / Math.max(months.length - 1, 1)) * pw;
      const yr = pt + ph - ((reqM[m] || 0) / niceMax) * ph;
      const yc = pt + ph - ((clsM[m] || 0) / niceMax) * ph;
      rPts.push(`${x.toFixed(1)},${yr.toFixed(1)}`);
      cPts.push(`${x.toFixed(1)},${yc.toFixed(1)}`);
      if (ticks.has(i)) {
        const anchor = i === 0 ? "start" : (i === months.length - 1 ? "end" : "middle");
        xLabs.push(`<text x="${x.toFixed(1)}" y="${h - 8}" text-anchor="${anchor}" font-size="10.5" font-family="var(--mono)" fill="var(--dt-text-muted)">${escHtml(fmtShortMonth(m))}</text>`);
      }
    });

    document.getElementById("trendChart").innerHTML =
      `<svg viewBox="0 0 ${w} ${h}" class="trend-svg" role="img" aria-label="Monthly incoming requests vs closures by close date">` +
      `${grid}` +
      `<polyline fill="none" stroke="var(--dt-data-1)" stroke-width="2.4" points="${rPts.join(" ")}"/>` +
      `<polyline fill="none" stroke="var(--dt-data-4)" stroke-width="2.4" stroke-dasharray="6 3" points="${cPts.join(" ")}"/>` +
      `${xLabs.join("")}</svg>`;
  }

  // Dynamic slice-aware YoY & Rolling 30D strip (never frozen on citywide numbers)
  let ytd = 0, py = 0, r30 = 0;
  for (const [d, cat, yv, pv, rv] of DATA.timeSlices) {
    if ((f.d !== "all" && String(d) !== f.d) || (f.cat !== "all" && cat !== f.cat)) continue;
    ytd += yv; py += pv; r30 += rv;
  }
  const yoyEl = document.getElementById("yoyStrip");
  if (f.yr !== "all" && String(DATA.meta.latest_year) !== f.yr) {
    yoyEl.innerHTML = `<span>HISTORICAL YEAR VIEW (${escHtml(f.yr)}) &middot; Switch Request Year to All or ${DATA.meta.latest_year} for YoY / Rolling 30D</span>`;
  } else {
    const yoyPct = py ? (((ytd - py) / py) * 100).toFixed(1) : null;
    const yoyText = yoyPct === null ? "N/A" : ((Number(yoyPct) >= 0 ? "+" : "") + yoyPct + "%");
    yoyEl.innerHTML =
      `<span>${DATA.meta.latest_year} YTD: <strong>${fmtInt(ytd)}</strong></span>` +
      `<span>${DATA.meta.prior_year} MATCHED PY: <strong>${fmtInt(py)}</strong></span>` +
      `<span>YoY: <strong>${yoyText}</strong></span>` +
      `<span>ROLLING 30D: <strong>${fmtInt(r30)}</strong></span>`;
  }
}

function buildFallbackSvgClient(pts) {
  const cosLat = Math.cos(32.8 * Math.PI / 180);
  const latMin = 32.53, latMax = 33.12, lngMin = -117.30, lngMax = -116.90;
  const h = 340, w = Math.round(h * ((lngMax - lngMin) * cosLat) / (latMax - latMin));
  const byCat = {};
  for (const [lat, lng, , cat] of pts) {
    const x = 20 + ((lng - lngMin) / (lngMax - lngMin)) * (w - 40);
    const y = (h - 28) - ((lat - latMin) / (latMax - latMin)) * (h - 56);
    if (!byCat[cat]) byCat[cat] = [];
    byCat[cat].push(`M${x.toFixed(1)} ${y.toFixed(1)}h0`);
  }
  const paths = DATA.categories.filter(c => byCat[c] && byCat[c].length).map(c =>
    `<path d="${byCat[c].join(" ")}" fill="none" stroke="var(${CAT_VAR_MAP[c]})" stroke-width="4.2" stroke-linecap="round" stroke-opacity="0.78"/>`
  ).join("");
  return `<svg viewBox="0 0 ${w} ${h}" class="fallback-svg" role="img" aria-label="San Diego WGS84 municipal infrastructure incident scatter map">` +
    `<line x1="20" y1="${Math.round(h / 2)}" x2="${w - 20}" y2="${Math.round(h / 2)}" stroke="var(--dt-border)" stroke-dasharray="3 3"/>` +
    `<line x1="${Math.round(w / 2)}" y1="26" x2="${Math.round(w / 2)}" y2="${h - 26}" stroke="var(--dt-border)" stroke-dasharray="3 3"/>` +
    `${paths}` +
    `<text x="14" y="18" font-size="10" font-family="var(--mono)" fill="var(--dt-text-muted)">33.1&deg;N North County</text>` +
    `<text x="14" y="${h - 10}" font-size="10" font-family="var(--mono)" fill="var(--dt-text-muted)">32.5&deg;N San Ysidro</text></svg>`;
}

function attachEsriLayers() {
  if (!mapObj) return;
  if (baseTileLayer) mapObj.removeLayer(baseTileLayer);
  if (refTileLayer) mapObj.removeLayer(refTileLayer);
  tileErrorCount = 0;

  const dark = isDarkActive();
  const baseSvc = dark ? "Canvas/World_Dark_Gray_Base" : "Canvas/World_Light_Gray_Base";
  const refSvc = dark ? "Canvas/World_Dark_Gray_Reference" : "Canvas/World_Light_Gray_Reference";
  const attr = "Tiles &copy; Esri &mdash; Esri, HERE, Garmin, &copy; OpenStreetMap contributors, and the GIS User Community";

  baseTileLayer = L.tileLayer(
    `https://server.arcgisonline.com/ArcGIS/rest/services/${baseSvc}/MapServer/tile/{z}/{y}/{x}`,
    { attribution: attr, maxZoom: 16 }
  );
  baseTileLayer.on("tileerror", () => {
    tileErrorCount += 1;
    if (tileErrorCount >= 4 && !mapFallbackForced) {
      mapFallbackForced = true;
      showFallbackMap("Map tiles unreachable offline; switched to embedded WGS84 scatter plot.");
    }
  });
  baseTileLayer.addTo(mapObj);

  refTileLayer = L.tileLayer(
    `https://server.arcgisonline.com/ArcGIS/rest/services/${refSvc}/MapServer/tile/{z}/{y}/{x}`,
    { pane: "labels", maxZoom: 16, opacity: 0.92 }
  ).addTo(mapObj);
}

function showFallbackMap(reason) {
  document.getElementById("leafletMap").style.display = "none";
  const fb = document.getElementById("fallbackMap");
  fb.style.display = "block";
  fb.innerHTML = `<div class="map-frame">${buildFallbackSvgClient(lastPoints)}</div>` +
    (reason ? `<p class="tile-err-note">${escHtml(reason)}</p>` : "");
}

function renderLeafletMarkers() {
  if (!mapObj || !markerLayer) return;
  markerLayer.clearLayers();
  const bounds = [];
  for (const [lat, lng, d, cat, isOpen] of lastPoints) {
    L.circleMarker([lat, lng], {
      radius: 2.6,
      stroke: false,
      fillOpacity: 0.62,
      fillColor: getCatColorHex(cat)
    }).bindPopup(
      `<strong>${escHtml(cat)}</strong><br>District ${escHtml(d)} &middot; ${isOpen ? "Open Backlog" : "Closed / Referred"}`
    ).addTo(markerLayer);
    bounds.push([lat, lng]);
  }
  if (bounds.length > 5 && lastDistrictFilter !== "all") {
    mapObj.fitBounds(bounds, { padding: [22, 22] });
  } else {
    mapObj.setView([32.81, -117.12], 9.5);
  }
}

function ensureLeafletInitialized() {
  if (mapFallbackForced) {
    showFallbackMap("Map tiles unreachable offline; displaying embedded WGS84 scatter plot.");
    return;
  }
  if (typeof L === "undefined") {
    showFallbackMap("");
    return;
  }
  if (!mapObj) {
    mapObj = L.map("leafletMap", { preferCanvas: true, zoomSnap: 0.5 }).setView([32.81, -117.12], 9.5);
    mapObj.createPane("labels");
    mapObj.getPane("labels").style.zIndex = 650;
    mapObj.getPane("labels").style.pointerEvents = "none";
    attachEsriLayers();
    markerLayer = L.layerGroup().addTo(mapObj);
  }
  renderLeafletMarkers();
  setTimeout(() => {
    if (mapObj) {
      mapObj.invalidateSize();
      if (lastDistrictFilter !== "all" && lastPoints.length > 5) {
        mapObj.fitBounds(lastPoints.map(p => [p[0], p[1]]), { padding: [22, 22] });
      }
    }
  }, 100);
}

function updateMapState(f) {
  lastDistrictFilter = f.d;
  lastPoints = DATA.points.filter(p =>
    (f.d === "all" || String(p[2]) === f.d) &&
    (f.cat === "all" || p[3] === f.cat) &&
    (f.yr === "all" || String(p[5]) === f.yr)
  );
  if (document.getElementById("tab2").checked) {
    ensureLeafletInitialized();
  }
}

// Keep ARIA tab selection synced + lazy-init Leaflet on Tab 2 open
const tabRadios = ["tab1", "tab2", "tab3"];
function syncTabAria() {
  tabRadios.forEach(id => {
    const checked = document.getElementById(id).checked;
    const lbl = document.querySelector(`label[for="${id}"]`);
    if (lbl) lbl.setAttribute("aria-selected", checked ? "true" : "false");
  });
  if (document.getElementById("tab2").checked) ensureLeafletInitialized();
}
tabRadios.forEach(id => document.getElementById(id).addEventListener("change", syncTabAria));

["fDistrict", "fCategory", "fYear"].forEach(id =>
  document.getElementById(id).addEventListener("change", renderAll)
);

document.getElementById("btnResetFilters").addEventListener("click", () => {
  document.getElementById("fDistrict").value = "all";
  document.getElementById("fCategory").value = "all";
  document.getElementById("fYear").value = "all";
  renderAll();
});

// Expand filter drawer automatically on desktop viewports (>=640px)
const filterDrawer = document.getElementById("filterDrawer");
if (window.matchMedia && window.matchMedia("(min-width: 640px)").matches) {
  filterDrawer.open = true;
}

// Light-first default with explicit Dark theme toggle (strict 'dark' | 'light' allowlist)
(function initThemeToggle() {
  const root = document.documentElement;
  const KEY = "dt-theme";
  const btn = document.getElementById("themeToggle");
  function applyTheme(mode) {
    const dark = mode === "dark";
    if (dark) root.setAttribute("data-theme", "dark");
    else root.removeAttribute("data-theme");
    if (btn) {
      btn.setAttribute("aria-pressed", dark ? "true" : "false");
      btn.textContent = dark ? "Light theme" : "Dark theme";
    }
    if (mapObj && !mapFallbackForced) {
      attachEsriLayers();
      renderLeafletMarkers();
    }
  }
  let stored = null;
  try {
    const v = localStorage.getItem(KEY);
    if (v === "dark" || v === "light") stored = v;
  } catch (e) {}
  applyTheme(stored || "light");
  if (btn) {
    btn.addEventListener("click", () => {
      const next = isDarkActive() ? "light" : "dark";
      applyTheme(next);
      try { localStorage.setItem(KEY, next); } catch (e) {}
    });
  }
})();

syncTabAria();
renderAll();
"""


def render_html(payload: dict[str, Any]) -> str:
    ssr = build_static_ssr(payload)
    meta = payload["meta"]
    safe_json = safe_script_json(payload)
    csp = (
        "default-src 'self'; "
        "script-src 'self' 'unsafe-inline' https://unpkg.com; "
        "style-src 'self' 'unsafe-inline' https://fonts.googleapis.com https://unpkg.com; "
        "font-src https://fonts.gstatic.com; "
        "img-src 'self' data: https://server.arcgisonline.com https://unpkg.com;"
    )
    return f"""<!DOCTYPE html>
<html lang="en" class="no-js">
<head>
  <meta charset="utf-8">
  <meta name="viewport" content="width=device-width, initial-scale=1">
  <meta name="theme-color" content="#FAF9F7">
  <meta http-equiv="Content-Security-Policy" content="{csp}">
  <meta name="referrer" content="no-referrer">
  <title>San Diego Municipal GIS &amp; Utility Operations</title>
  <link rel="preconnect" href="https://fonts.googleapis.com">
  <link rel="preconnect" href="https://fonts.gstatic.com" crossorigin>
  <link rel="stylesheet" href="https://fonts.googleapis.com/css2?family=Archivo:wdth,wght@100..125,400..700&family=IBM+Plex+Mono:wght@400;500&display=swap">
  <link rel="stylesheet" href="{LEAFLET_CSS_URL}" integrity="{LEAFLET_CSS_SRI}" crossorigin="anonymous">
  <style>{render_css()}</style>
</head>
<body>
<div class="wrap">
  <header>
    <div class="header-top">
      <h1>San Diego Municipal GIS &amp; Utility Operations</h1>
      <button type="button" class="theme-toggle" id="themeToggle" aria-pressed="false">Dark theme</button>
    </div>
    <p class="subtitle">{fmt_int(meta["fact_rows"])} real City of San Diego 311 utility &amp; infrastructure requests ({ssr["year_span"]}) &middot; Updated {html.escape(meta["max_date"])}</p>
    <div class="header-meta">
      <span id="scopeBadge">SCOPE: All 9 Council Districts</span>
      <span>DATA: {html.escape(meta["min_date"])} to {html.escape(meta["max_date"])}</span>
    </div>

    <details class="drawer">
      <summary>
        <span>Power BI Model &amp; PBIP Source (1:1 VertiPaq Parity)</span>
        <span class="chev" aria-hidden="true">&#9662;</span>
      </summary>
      <div class="drawer-body">
        <p><strong>Static Web Preview of <code>SanDiego_GIS_Operations.pbip</code>:</strong> Built from the same full-population Star Schema CSVs (<code>FactServiceRequests</code>, <code>DimDate</code>, <code>DimDistrict</code>, <code>DimServiceType</code>) and 19 VertiPaq DAX measures, including Dynamic RLS by Council District and role-playing <code>DateClosedKey</code> via <code>USERELATIONSHIP</code>.</p>
        <p><strong>Source &amp; Automated Refresh:</strong> Refreshed weekly via GitHub Actions from <a href="https://data.sandiego.gov/" rel="noopener noreferrer">datasd.org</a>. Inspect TMDL, DAX, unit tests, and native Power BI Desktop + Mobile layouts on <a href="{REPO_URL}" rel="noopener noreferrer">GitHub</a>.</p>
      </div>
    </details>
  </header>

  <div class="nojs-note">
    Static full-dataset preview (JavaScript disabled). All 3 tabs, charts, map, and tables work below; open in a standard browser for live District/Category filters and map zoom.
  </div>

  <details class="drawer filter-drawer" id="filterDrawer">
    <summary>
      <span>Filter Dashboard (District, Category, Year)</span>
      <span class="filter-summary-meta" id="filterSummaryMeta">All Data</span>
    </summary>
    <div class="drawer-body">
      <div class="filters-grid">
        <div class="f-group">
          <label for="fDistrict">Council District</label>
          <select id="fDistrict">{ssr["district_opts"]}</select>
        </div>
        <div class="f-group">
          <label for="fCategory">Asset Category</label>
          <select id="fCategory">{ssr["category_opts"]}</select>
        </div>
        <div class="f-group">
          <label for="fYear">Request Year</label>
          <select id="fYear">{ssr["year_opts"]}</select>
        </div>
      </div>
      <div class="filter-actions">
        <button type="button" class="btn-reset" id="btnResetFilters" hidden>Reset Filters</button>
      </div>
    </div>
  </details>

  <!-- Pure CSS zero-JS tabs -->
  <input type="radio" class="tab-radio" name="report-tab" id="tab1" checked>
  <input type="radio" class="tab-radio" name="report-tab" id="tab2">
  <input type="radio" class="tab-radio" name="report-tab" id="tab3">

  <nav class="tabs" role="tablist" aria-label="Report pages">
    <label class="tab-btn" for="tab1" role="tab" aria-selected="true" aria-controls="p1">Executive</label>
    <label class="tab-btn" for="tab2" role="tab" aria-selected="false" aria-controls="p2">GIS Map</label>
    <label class="tab-btn" for="tab3" role="tab" aria-selected="false" aria-controls="p3">SLA &amp; Time</label>
  </nav>

  <!-- PAGE 1: EXECUTIVE OPERATIONS -->
  <section id="p1" class="panel" role="tabpanel">
    <div class="callout" id="execCallout">{ssr["exec_callout"]}</div>

    <div class="kpi-grid" id="kpiGrid">{ssr["kpi_html"]}</div>

    <div class="section card">
      <h2>Requests by Asset Category</h2>
      <p class="subnote">Bars scale honestly to 100% of the active slice. External <code>Referred</code> tickets are separated from municipal closures.</p>
      <div id="catBars">{ssr["cat_bars_html"]}</div>
    </div>

    <div class="section">
      <h2>Council District Performance</h2>
      <p class="subnote">30-day target is an internal operational benchmark. Badges flag SLA below 75% (red) or 75&ndash;79.9% (amber).</p>
      <div class="tablewrap">
        <table>
          <thead>
            <tr>
              <th>District</th>
              <th class="num">Req</th>
              <th class="num">Cls %</th>
              <th class="num">Med</th>
              <th class="num">SLA</th>
            </tr>
          </thead>
          <tbody id="distTable">{ssr["dist_rows_html"]}</tbody>
        </table>
      </div>
    </div>
  </section>

  <!-- PAGE 2: GIS SPATIAL HOTSPOTS -->
  <section id="p2" class="panel" role="tabpanel">
    <div class="section card">
      <h2>Incident Hotspots</h2>
      <p class="subnote">Proportional stratified sample ({fmt_int(meta["sample_total"])} real WGS84 coordinates, min {MAP_CATEGORY_FLOOR}/category) preserving true municipal category share. Tap any marker for details.</p>
      <div class="legend" id="mapLegend">{ssr["map_legend"]}</div>
      <div id="leafletMap"></div>
      <div id="fallbackMap"><div class="map-frame">{ssr["fallback_map_svg"]}</div></div>
    </div>

    <div class="section">
      <h2>Top 10 Open Backlog Communities</h2>
      <p class="subnote">Ranked across all San Diego community plans by active unresolved ticket count and average open age.</p>
      <div class="tablewrap">
        <table>
          <thead>
            <tr>
              <th>Community Plan</th>
              <th class="num">Total</th>
              <th class="num">Open</th>
              <th class="num">Avg Age</th>
            </tr>
          </thead>
          <tbody id="commTable">{ssr["comm_rows_html"]}</tbody>
        </table>
      </div>
    </div>
  </section>

  <!-- PAGE 3: SLA & TIME INTELLIGENCE -->
  <section id="p3" class="panel" role="tabpanel">
    <div class="section card">
      <h2>Monthly Inflow vs. Closures</h2>
      <p class="subnote">Incoming requests by request month vs. municipal closures by completion month across complete calendar months only (matches Power BI <code>DimDate[IsCompleteMonth] = 1</code>).</p>
      <div class="legend">
        <span class="leg-item"><span class="swatch" style="background:var(--dt-data-1)"></span>Incoming Requests</span>
        <span class="leg-item"><span class="swatch" style="background:var(--dt-data-4)"></span>Municipal Closures (dashed)</span>
      </div>
      <div class="svg-box" id="trendChart">{ssr["trend_svg"]}</div>
      <div class="yoy-strip" id="yoyStrip">{ssr["yoy_strip"]}</div>
    </div>

    <div class="section">
      <h2>SLA by Asset Category</h2>
      <p class="subnote">Excludes external <code>Referred</code> tickets so median, mean (&mu;), and 30-day SLA reflect municipal crew performance.</p>
      <div class="tablewrap">
        <table>
          <thead>
            <tr>
              <th>Category</th>
              <th class="num">Closed</th>
              <th class="num">Med / &mu;</th>
              <th class="num">SLA</th>
            </tr>
          </thead>
          <tbody id="slaTable">{ssr["sla_rows_html"]}</tbody>
        </table>
      </div>
    </div>
  </section>

  <footer>
    Companion web preview for <a href="{REPO_URL}" rel="noopener noreferrer"><code>SanDiego_GIS_Operations.pbip</code></a> &middot; Source: {html.escape(meta["source"])} &middot; Full-population Star Schema ({fmt_int(meta["fact_rows"])} rows)
  </footer>
</div>

<script id="dashboard-data" type="application/json">{safe_json}</script>
<script src="{LEAFLET_JS_URL}" integrity="{LEAFLET_JS_SRI}" crossorigin="anonymous"></script>
<script>{render_js()}</script>
</body>
</html>
"""


def main(argv: list[str] | None = None) -> None:
    parser = argparse.ArgumentParser(description="Build docs/index.html interactive web preview from Star Schema CSVs.")
    parser.add_argument("--data-dir", type=Path, default=DEFAULT_DATA_DIR, help="Directory containing Star Schema CSVs.")
    parser.add_argument("--out-html", type=Path, default=DEFAULT_OUT_HTML, help="Output HTML file path.")
    args = parser.parse_args(argv)

    args.out_html.parent.mkdir(parents=True, exist_ok=True)
    payload = build_payload(args.data_dir)
    html_content = render_html(payload)
    args.out_html.write_text(html_content, encoding="utf-8")
    print(f"Wrote {args.out_html} ({args.out_html.stat().st_size / 1024:.1f} KB)")


if __name__ == "__main__":
    main()
