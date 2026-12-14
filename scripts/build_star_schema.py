"""Build a validated PL-300 Star Schema from real City of San Diego Get It Done 311 GIS data.

Zero third-party runtime dependencies (Python 3.10+ stdlib only). Downloads public municipal
GIS utility & infrastructure service requests from https://seshat.datasd.org/get_it_done_reports/,
excludes external agency referrals ('Referred') from municipal closure KPIs, drops negative-duration
data anomalies rather than silently clamping them, sanitizes CSV formula triggers (CWE-1236),
and emits the complete Star Schema (no arbitrary downsampling) into data/.
"""

from __future__ import annotations

import argparse
import calendar
import csv
import json
import re
import statistics
import sys
import urllib.error
import urllib.request
from collections import Counter
from datetime import date, datetime, timedelta
from pathlib import Path
from typing import Any

if sys.version_info < (3, 10):
    raise RuntimeError("Python 3.10+ is required to run build_star_schema.py")

REPO_ROOT = Path(__file__).resolve().parent.parent
RAW_DIR = REPO_ROOT / ".cache_raw"
DATA_DIR = REPO_ROOT / "data"

MAX_DOWNLOAD_BYTES = 300 * 1024 * 1024  # 300 MB safety cap per CSV
SLA_BENCHMARK_DAYS = 30.0  # Internal operational benchmark (30-day target; not a statutory City SLA)
MIN_DT = datetime(2025, 1, 1, 0, 0, 0)


def build_sources(max_year: int | None = None) -> dict[str, str]:
    """Return datasd.org open + annual closed CSV URLs from MIN_DT.year through current year."""
    top_year = max(max_year or date.today().year, 2026)
    sources: dict[str, str] = {
        "open": "https://seshat.datasd.org/get_it_done_reports/get_it_done_requests_open_datasd.csv",
    }
    for yr in range(top_year, MIN_DT.year - 1, -1):
        sources[f"closed_{yr}"] = (
            f"https://seshat.datasd.org/get_it_done_reports/get_it_done_requests_closed_{yr}_datasd.csv"
        )
    return sources


SOURCES: dict[str, str] = build_sources(2026)

# San Diego municipal bounding box (WGS84)
SD_LAT_MIN, SD_LAT_MAX = 32.53, 33.12
SD_LNG_MIN, SD_LNG_MAX = -117.30, -116.90

UTILITY_INFRA_KEYWORDS = (
    "street light",
    "traffic signal",
    "storm drain",
    "storm water",
    "drainage",
    "flooding",
    "pothole",
    "sidewalk",
    "row maintenance",
    "curb",
    "street sweeping",
    "traffic sign",
    "roadway",
    "water",
)

DISTRICT_NAMES: dict[int, str] = {
    1: "District 1 - La Jolla / Carmel Valley",
    2: "District 2 - Point Loma / Pacific Beach",
    3: "District 3 - Downtown / North Park / Hillcrest",
    4: "District 4 - Encanto / Oak Park / Skyline",
    5: "District 5 - Rancho Bernardo / Scripps Ranch",
    6: "District 6 - Mira Mesa / Kearny Mesa",
    7: "District 7 - Mission Valley / Tierrasanta / San Carlos",
    8: "District 8 - Barrio Logan / San Ysidro / Otay Mesa",
    9: "District 9 - Mid-City / College Area / Kensington",
}

FORMULA_TRIGGERS = ("=", "+", "-", "@", "\t", "\r")


def sanitize_csv_cell(value: str) -> str:
    """Neutralize spreadsheet formula injection triggers (CWE-1236) and normalize whitespace."""
    cleaned = value.strip()
    if cleaned and cleaned[0] in FORMULA_TRIGGERS:
        return "'" + cleaned
    return cleaned


def clean_community_plan(raw: str) -> str:
    """Normalize raw City of San Diego community plan labels (e.g., 'Mid-City:City Heights')."""
    s = sanitize_csv_cell(raw)
    if not s:
        return "Unspecified"
    s = re.sub(r":\s*", ": ", s)
    return s


def parse_dt(raw: str) -> datetime | None:
    """Parse ISO/SQL timestamps from datasd.org CSV rows."""
    s = raw.strip()
    if not s:
        return None
    for fmt in ("%Y-%m-%d %H:%M:%S.%f", "%Y-%m-%d %H:%M:%S", "%Y-%m-%dT%H:%M:%S", "%Y-%m-%d"):
        try:
            target = s[:19] if fmt == "%Y-%m-%d %H:%M:%S" else s
            return datetime.strptime(target, fmt)
        except ValueError:
            continue
    return None


def classify_domain(service_name: str, department_code: str = "") -> str:
    """Map service_name + department into 4 municipal asset categories (priority order matters)."""
    s = f"{service_name} {department_code}".lower()
    if "street light" in s:
        return "Electrical & Street Lighting"
    if "traffic signal" in s or "traffic sign" in s:
        return "Traffic Signals & Controls"
    if "storm" in s or "drain" in s or "flood" in s or "water" in s:
        return "Stormwater & Drainage"
    return "Roadway & ROW Infrastructure"


def download_if_missing(name: str, url: str, *, force_refresh: bool = False, optional: bool = False) -> Path | None:
    """Atomically download a CSV with HTTP status, content-type, and max-byte safeguards."""
    RAW_DIR.mkdir(parents=True, exist_ok=True)
    dest = RAW_DIR / f"{name}.csv"
    marker = RAW_DIR / f"{name}.complete"
    if not force_refresh and dest.exists() and marker.exists():
        print(f"Using verified cache {dest.name} ({dest.stat().st_size / 1e6:.1f} MB)")
        return dest

    # Reuse already-complete downloads from prior run if full file exists
    if not force_refresh and dest.exists() and dest.stat().st_size > 20_000_000:
        marker.write_text("ok\n", encoding="utf-8")
        print(f"Marked existing cache {dest.name} ({dest.stat().st_size / 1e6:.1f} MB)")
        return dest

    tmp = RAW_DIR / f"{name}.csv.tmp"
    print(f"Downloading {name} from {url} ...")
    req = urllib.request.Request(url, headers={"User-Agent": "SanDiego-GIS-StarSchema-ETL/1.0"})
    written = 0
    try:
        with urllib.request.urlopen(req, timeout=180) as resp, tmp.open("wb") as out:
            if resp.status != 200:
                raise RuntimeError(f"Unexpected HTTP {resp.status} for {url}")
            ctype = (resp.headers.get("Content-Type") or "").lower()
            if ctype and not any(t in ctype for t in ("csv", "text/", "octet-stream")):
                raise RuntimeError(f"Unexpected Content-Type '{ctype}' for {url}")
            while True:
                chunk = resp.read(1024 * 1024)
                if not chunk:
                    break
                written += len(chunk)
                if written > MAX_DOWNLOAD_BYTES:
                    raise RuntimeError(f"Download exceeded {MAX_DOWNLOAD_BYTES} bytes for {url}")
                out.write(chunk)
        tmp.replace(dest)
        marker.write_text(f"{written}\n", encoding="utf-8")
    except urllib.error.HTTPError as exc:
        if tmp.exists():
            tmp.unlink()
        if optional and exc.code == 404:
            print(f"Optional future-year source not yet published (404): {url}")
            return None
        raise RuntimeError(f"Failed downloading {url}: HTTP {exc.code}") from exc
    except (urllib.error.URLError, TimeoutError, OSError, RuntimeError) as exc:
        if tmp.exists():
            tmp.unlink()
        raise RuntimeError(f"Failed downloading {url}: {exc}") from exc
    print(f"Saved {dest.name} ({dest.stat().st_size / 1e6:.1f} MB)")
    return dest


def parse_source_row(row: dict[str, str], seen_ids: set[str]) -> tuple[dict[str, Any] | None, str | None]:
    """Validate and normalize one raw datasd.org CSV row. Returns (record, drop_reason)."""
    svc = sanitize_csv_cell(row.get("service_name") or "")
    svc_low = svc.lower()
    if not any(kw in svc_low for kw in UTILITY_INFRA_KEYWORDS):
        return None, "non_target_service"

    req_id = sanitize_csv_cell(row.get("service_request_id") or "")
    if not req_id or req_id in seen_ids:
        return None, "duplicate_or_missing_id"

    req_dt = parse_dt(row.get("date_requested") or "")
    if req_dt is None or req_dt < MIN_DT:
        return None, "invalid_or_pre2025_date"

    try:
        lat = float(row.get("lat") or "")
        lng = float(row.get("lng") or "")
        dist = int(float(row.get("council_district") or ""))
    except ValueError:
        return None, "missing_geo"

    if not (SD_LAT_MIN <= lat <= SD_LAT_MAX and SD_LNG_MIN <= lng <= SD_LNG_MAX and 1 <= dist <= 9):
        return None, "out_of_bounds_geo"

    cls_dt = parse_dt(row.get("date_closed") or "")
    # City of San Diego date_closed is date-only (YYYY-MM-DD); compare on calendar dates
    # so legitimate same-day closures (0 calendar days) are preserved while negative anomalies drop.
    if cls_dt is not None and cls_dt.date() < req_dt.date():
        return None, "negative_duration_anomaly"

    status = sanitize_csv_cell(row.get("status") or "") or "Unknown"
    is_referred = 1 if status.lower() == "referred" else 0
    is_closed = 1 if (cls_dt is not None and is_referred == 0) else 0

    dept = sanitize_csv_cell(row.get("case_record_type") or "") or "Unspecified"
    seen_ids.add(req_id)

    return (
        {
            "ServiceRequestID": req_id,
            "req_dt": req_dt,
            "cls_dt": cls_dt if is_closed == 1 else None,
            "DateRequestedKey": int(req_dt.strftime("%Y%m%d")),
            "DateClosedKey": int(cls_dt.strftime("%Y%m%d")) if (is_closed == 1 and cls_dt is not None) else "",
            "RequestHour": req_dt.hour,
            "DistrictKey": dist,
            "ServiceName": svc,
            "DepartmentCode": dept,
            "Status": status,
            "CaseOrigin": sanitize_csv_cell(row.get("case_origin") or "") or "Unknown",
            "CommunityPlan": clean_community_plan(row.get("comm_plan_name") or ""),
            "ZipCode": sanitize_csv_cell((row.get("zipcode") or "")[:5]),
            "Latitude": round(lat, 5),
            "Longitude": round(lng, 5),
            "IsClosed": is_closed,
            "IsReferred": is_referred,
        },
        None,
    )


def build_dim_date(start_year: int, end_year: int, max_fact_date: date) -> list[dict[str, Any]]:
    """Build contiguous full-year DimDate table with numeric sort keys, HasFactData, and IsCompleteMonth."""
    rows: list[dict[str, Any]] = []
    cur = date(start_year, 1, 1)
    end_d = date(end_year, 12, 31)
    while cur <= end_d:
        qtr = (cur.month - 1) // 3 + 1
        month_end = date(cur.year, cur.month, calendar.monthrange(cur.year, cur.month)[1])
        rows.append(
            {
                "DateKey": int(cur.strftime("%Y%m%d")),
                "Date": cur.isoformat(),
                "Year": cur.year,
                "QuarterNumber": qtr,
                "Quarter": f"Q{qtr}",
                "YearQuarter": f"{cur.year}-Q{qtr}",
                "YearQuarterSort": cur.year * 10 + qtr,
                "MonthNumber": cur.month,
                "MonthName": cur.strftime("%B"),
                "MonthShort": cur.strftime("%b"),
                "YearMonth": cur.strftime("%Y-%m"),
                "YearMonthSort": int(cur.strftime("%Y%m")),
                "DayOfWeekNumber": cur.weekday() + 1,
                "DayName": cur.strftime("%A"),
                "IsWeekend": "Weekend" if cur.weekday() >= 5 else "Weekday",
                "HasFactData": 1 if cur <= max_fact_date else 0,
                "IsCompleteMonth": 1 if month_end <= max_fact_date else 0,
            }
        )
        cur += timedelta(days=1)
    return rows


def write_csv(path: Path, fieldnames: list[str], rows: list[dict[str, Any]]) -> None:
    """Write UTF-8 CSV with standard quoting."""
    with path.open("w", encoding="utf-8", newline="") as fh:
        writer = csv.DictWriter(fh, fieldnames=fieldnames, quoting=csv.QUOTE_MINIMAL)
        writer.writeheader()
        writer.writerows(rows)


def main(argv: list[str] | None = None) -> None:
    parser = argparse.ArgumentParser(description="Build City of San Diego 311 GIS Star Schema CSVs.")
    parser.add_argument(
        "--refresh",
        action="store_true",
        help="Force fresh downloads from seshat.datasd.org instead of using .cache_raw/.",
    )
    args = parser.parse_args(argv)

    DATA_DIR.mkdir(parents=True, exist_ok=True)
    seen_ids: set[str] = set()
    records: list[dict[str, Any]] = []
    drop_counts: Counter[str] = Counter()

    active_sources = build_sources()
    for name, url in active_sources.items():
        is_optional = name.startswith("closed_") and int(name.split("_")[1]) > 2026
        path = download_if_missing(name, url, force_refresh=args.refresh, optional=is_optional)
        if path is None:
            continue
        with path.open("r", encoding="utf-8", errors="replace", newline="") as fh:
            for row in csv.DictReader(fh):
                rec, reason = parse_source_row(row, seen_ids)
                if rec is None:
                    drop_counts[reason or "unknown"] += 1
                else:
                    records.append(rec)

    if not records:
        raise ValueError("ETL matched 0 valid San Diego GIS records; aborting before writing CSVs.")

    records.sort(key=lambda r: r["req_dt"])
    as_of_dt: datetime = max(r["req_dt"] for r in records)
    max_cls_dt: datetime = max((r["cls_dt"] for r in records if r["cls_dt"] is not None), default=as_of_dt)
    end_year = max(as_of_dt.year, max_cls_dt.year)

    # Finalize CaseAgeDays & SLA flag using calendar days (matches date_closed granularity)
    for r in records:
        ref_date: date = r["cls_dt"].date() if (r["IsClosed"] == 1 and r["cls_dt"] is not None) else as_of_dt.date()
        age_days = float(max(0, (ref_date - r["req_dt"].date()).days))
        r["CaseAgeDays"] = age_days
        r["IsWithinSLA30"] = 1 if (r["IsClosed"] == 1 and age_days <= SLA_BENCHMARK_DAYS) else 0

    # Build DimServiceType (unique on ServiceName + DepartmentCode)
    svc_pairs = sorted({(str(r["ServiceName"]), str(r["DepartmentCode"])) for r in records})
    svc_key_map: dict[tuple[str, str], int] = {}
    dim_service_rows: list[dict[str, Any]] = []
    for idx, (s_name, dept) in enumerate(svc_pairs, start=1):
        svc_key_map[(s_name, dept)] = idx
        dim_service_rows.append(
            {
                "ServiceTypeKey": idx,
                "ServiceName": s_name,
                "ServiceDepartmentLabel": f"{s_name} ({dept})",
                "AssetCategory": classify_domain(s_name, dept),
                "DepartmentCode": dept,
            }
        )

    dim_district_rows = [
        {
            "DistrictKey": d,
            "DistrictLabel": f"District {d}",
            "DistrictArea": DISTRICT_NAMES[d],
            "RegionZone": (
                "Coastal / North"
                if d in (1, 2, 5, 6)
                else ("Central Urban" if d in (3, 7, 9) else "South / Southeast")
            ),
            "ManagerEmail": f"district{d}.manager@example.com",
        }
        for d in range(1, 10)
    ]

    dim_date_rows = build_dim_date(MIN_DT.year, end_year, as_of_dt.date())

    write_csv(DATA_DIR / "dim_date.csv", list(dim_date_rows[0].keys()), dim_date_rows)
    write_csv(DATA_DIR / "dim_district.csv", list(dim_district_rows[0].keys()), dim_district_rows)
    write_csv(DATA_DIR / "dim_service_type.csv", list(dim_service_rows[0].keys()), dim_service_rows)

    fact_fields = [
        "ServiceRequestID",
        "DateRequestedKey",
        "DateClosedKey",
        "RequestHour",
        "DistrictKey",
        "ServiceTypeKey",
        "Status",
        "CaseOrigin",
        "CommunityPlan",
        "ZipCode",
        "Latitude",
        "Longitude",
        "CaseAgeDays",
        "IsClosed",
        "IsReferred",
        "IsWithinSLA30",
    ]

    fact_rows: list[dict[str, Any]] = []
    cat_counts: Counter[str] = Counter()
    cat_closed_ages: dict[str, list[float]] = {}
    closed_ages: list[float] = []
    referred_n = 0
    sla30_hits = 0

    for r in records:
        s_key = svc_key_map[(str(r["ServiceName"]), str(r["DepartmentCode"]))]
        cat = classify_domain(str(r["ServiceName"]), str(r["DepartmentCode"]))
        cat_counts[cat] += 1
        if r["IsReferred"] == 1:
            referred_n += 1
        if r["IsClosed"] == 1:
            age = float(r["CaseAgeDays"])
            closed_ages.append(age)
            cat_closed_ages.setdefault(cat, []).append(age)
            if r["IsWithinSLA30"] == 1:
                sla30_hits += 1
        fact_rows.append(
            {
                "ServiceRequestID": r["ServiceRequestID"],
                "DateRequestedKey": r["DateRequestedKey"],
                "DateClosedKey": r["DateClosedKey"],
                "RequestHour": r["RequestHour"],
                "DistrictKey": r["DistrictKey"],
                "ServiceTypeKey": s_key,
                "Status": r["Status"],
                "CaseOrigin": r["CaseOrigin"],
                "CommunityPlan": r["CommunityPlan"],
                "ZipCode": r["ZipCode"],
                "Latitude": r["Latitude"],
                "Longitude": r["Longitude"],
                "CaseAgeDays": r["CaseAgeDays"],
                "IsClosed": r["IsClosed"],
                "IsReferred": r["IsReferred"],
                "IsWithinSLA30": r["IsWithinSLA30"],
            }
        )

    write_csv(DATA_DIR / "fact_service_requests.csv", fact_fields, fact_rows)

    total_n = len(fact_rows)
    closed_n = len(closed_ages)
    open_n = total_n - closed_n - referred_n

    by_category_sla = {
        cat: {
            "total_requests": cat_counts[cat],
            "closed_requests": len(ages),
            "median_close_days": round(statistics.median(ages), 1),
            "mean_close_days": round(statistics.mean(ages), 1),
            "sla30_rate_pct": round(sum(1 for a in ages if a <= SLA_BENCHMARK_DAYS) / len(ages) * 100, 1),
        }
        for cat, ages in sorted(cat_closed_ages.items(), key=lambda kv: statistics.median(kv[1]), reverse=True)
    }

    summary = {
        "source": f"City of San Diego Open Data Portal (Get It Done 311, {MIN_DT.year}-{end_year})",
        "sampling": "Full population (zero downsampling; 100% of validated utility/infrastructure records)",
        "fact_rows": total_n,
        "dim_date_rows": len(dim_date_rows),
        "dim_district_rows": len(dim_district_rows),
        "dim_service_type_rows": len(dim_service_rows),
        "distinct_service_names": len({r["ServiceName"] for r in dim_service_rows}),
        "closed_requests": closed_n,
        "referred_requests": referred_n,
        "open_backlog": open_n,
        "closure_rate_pct": round((closed_n / total_n) * 100, 1),
        "referred_rate_pct": round((referred_n / total_n) * 100, 1),
        "sla30_rate_pct": round((sla30_hits / closed_n) * 100, 1) if closed_n else 0.0,
        "median_close_days": round(statistics.median(closed_ages), 1) if closed_ages else 0.0,
        "mean_close_days": round(statistics.mean(closed_ages), 1) if closed_ages else 0.0,
        "min_date": str(records[0]["req_dt"].date()),
        "max_date": str(as_of_dt.date()),
        "dropped_negative_duration_rows": drop_counts["negative_duration_anomaly"],
        "by_category_sla": by_category_sla,
    }
    (DATA_DIR / "dataset_summary.json").write_text(json.dumps(summary, indent=2) + "\n", encoding="utf-8")
    print(json.dumps(summary, indent=2))


if __name__ == "__main__":
    main()
