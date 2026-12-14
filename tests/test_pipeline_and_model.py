"""Automated unit, full-population FK, PBIP schema, and web-demo security test suite."""

from __future__ import annotations

import csv
import json
import re
import sys
import unittest
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(REPO_ROOT / "scripts"))

import build_star_schema as etl  # noqa: E402
import build_web_demo as web  # noqa: E402


class TestETLHelpers(unittest.TestCase):
    def test_sanitize_csv_formula_injection(self) -> None:
        self.assertEqual(etl.sanitize_csv_cell("=CMD|' /C calc'!A0"), "'=CMD|' /C calc'!A0")
        self.assertEqual(etl.sanitize_csv_cell("+1+1"), "'+1+1")
        self.assertEqual(etl.sanitize_csv_cell("-2+3"), "'-2+3")
        self.assertEqual(etl.sanitize_csv_cell("@SUM(A1)"), "'@SUM(A1)")
        self.assertEqual(etl.sanitize_csv_cell("Normal Street Light"), "Normal Street Light")
        # Leading whitespace/tabs/CR stripped safely before formula check
        self.assertEqual(etl.sanitize_csv_cell("\t=1+1"), "'=1+1")
        self.assertEqual(etl.sanitize_csv_cell("\r+5"), "'+5")

    def test_clean_community_plan(self) -> None:
        self.assertEqual(etl.clean_community_plan("MID-CITY:CITY HEIGHTS"), "MID-CITY: CITY HEIGHTS")
        self.assertEqual(etl.clean_community_plan(""), "Unspecified")

    def test_classify_domain_priority(self) -> None:
        self.assertEqual(etl.classify_domain("ROW Maintenance", "Storm Water Code Enforcement"), "Stormwater & Drainage")
        self.assertEqual(etl.classify_domain("Street Light Out"), "Electrical & Street Lighting")
        self.assertEqual(etl.classify_domain("Traffic Signal Timing"), "Traffic Signals & Controls")
        self.assertEqual(etl.classify_domain("Pothole"), "Roadway & ROW Infrastructure")

    def test_referred_not_counted_as_closed_and_same_day_preserved(self) -> None:
        seen: set[str] = set()
        ref_row = {
            "service_request_id": "1001",
            "service_name": "Street Light Out",
            "case_record_type": "TSW",
            "date_requested": "2026-05-10 14:20:00.000",
            "date_closed": "2026-05-10",
            "status": "Referred",
            "lat": "32.72",
            "lng": "-117.16",
            "council_district": "3",
        }
        rec, reason = etl.parse_source_row(ref_row, seen)
        self.assertIsNone(reason)
        assert rec is not None
        self.assertEqual(rec["IsReferred"], 1)
        self.assertEqual(rec["IsClosed"], 0)
        self.assertEqual(rec["DateClosedKey"], "")

        same_day = dict(ref_row, service_request_id="1002", status="Closed")
        rec2, reason2 = etl.parse_source_row(same_day, seen)
        self.assertIsNone(reason2)
        assert rec2 is not None
        self.assertEqual(rec2["IsClosed"], 1)
        self.assertEqual(rec2["DateClosedKey"], 20260510)

        neg_row = dict(ref_row, service_request_id="1003", status="Closed", date_closed="2026-05-09")
        rec3, reason3 = etl.parse_source_row(neg_row, seen)
        self.assertIsNone(rec3)
        self.assertEqual(reason3, "negative_duration_anomaly")


class TestPowerBIModelIntegrity(unittest.TestCase):
    def setUp(self) -> None:
        self.model_dir = REPO_ROOT / "powerbi" / "SanDiego_GIS_Operations.SemanticModel" / "definition"
        self.report_dir = REPO_ROOT / "powerbi" / "SanDiego_GIS_Operations.Report"

    def test_no_leaked_local_user_paths(self) -> None:
        user_path_re = re.compile(r"[A-Za-z]:[\\/]Users[\\/][^\\/\"'\s]+", re.IGNORECASE)
        for root_name in ("powerbi", "scripts", "docs"):
            base = REPO_ROOT / root_name
            if not base.exists():
                continue
            for path in base.rglob("*"):
                if path.is_file() and "__pycache__" not in path.parts and path.suffix != ".pyc":
                    text = path.read_text(encoding="utf-8", errors="replace")
                    self.assertIsNone(user_path_re.search(text), f"Local user path leaked in {path}")

    def test_single_iskey_per_tmdl_table_and_quotestyle_csv(self) -> None:
        tables_dir = self.model_dir / "tables"
        for tmdl in tables_dir.glob("*.tmdl"):
            text = tmdl.read_text(encoding="utf-8")
            iskey_hits = re.findall(r"^\s+isKey\s*$", text, re.M)
            self.assertLessEqual(len(iskey_hits), 1, f"{tmdl.name} has multiple isKey columns")
            self.assertIn("QuoteStyle=QuoteStyle.Csv", text, f"{tmdl.name} missing QuoteStyle.Csv")
            self.assertNotIn("QuoteStyle=QuoteStyle.None", text, f"{tmdl.name} still uses QuoteStyle.None")
        dim_date_tmdl = (tables_dir / "DimDate.tmdl").read_text(encoding="utf-8")
        self.assertIn("column IsCompleteMonth", dim_date_tmdl)

    def test_expressions_tmdl_canonical_and_no_error_masking(self) -> None:
        expr_file = self.model_dir / "expressions.tmdl"
        self.assertTrue(expr_file.exists(), "expressions.tmdl missing")
        self.assertIn("expression DataFolderPath", expr_file.read_text(encoding="utf-8"))
        model_text = (self.model_dir / "model.tmdl").read_text(encoding="utf-8")
        self.assertNotIn("expression DataFolderPath", model_text)
        self.assertNotIn("returnErrorValuesAsNull", model_text)

    def test_pbir_v1_layouts_parity_and_non_overlapping(self) -> None:
        pbir = json.loads((self.report_dir / "definition.pbir").read_text(encoding="utf-8"))
        self.assertEqual(pbir["version"], "1.0")
        report = json.loads((self.report_dir / "report.json").read_text(encoding="utf-8"))
        self.assertEqual(len(report["sections"]), 3)
        self.assertEqual(report.get("layoutOptimization"), 1)

        found_visuals: dict[str, dict] = {}
        for sec in report["sections"]:
            self.assertGreater(len(sec["visualContainers"]), 0, f"Empty page {sec['displayName']}")
            for layout_id, max_w, max_h in ((0, 1280, 720), (1, 324, None)):
                rects: list[tuple[str, float, float, float, float]] = []
                for vc in sec["visualContainers"]:
                    cfg = json.loads(vc["config"])
                    found_visuals[cfg["name"]] = {"cfg": cfg, "filters": json.loads(vc.get("filters", "[]"))}
                    by_id = {lay["id"]: lay["position"] for lay in cfg.get("layouts", [])}
                    self.assertIn(layout_id, by_id, f"{cfg['name']} missing layout id={layout_id}")
                    pos = by_id[layout_id]
                    self.assertIn("z", pos, f"{cfg['name']} layout id={layout_id} missing z")
                    self.assertIn("tabOrder", pos, f"{cfg['name']} layout id={layout_id} missing tabOrder")
                    self.assertGreaterEqual(pos["x"], 0)
                    self.assertGreaterEqual(pos["y"], 0)
                    self.assertGreater(pos["width"], 0)
                    self.assertGreater(pos["height"], 0)
                    self.assertLessEqual(pos["x"] + pos["width"], max_w)
                    if max_h is not None:
                        self.assertLessEqual(pos["y"] + pos["height"], max_h)
                    if layout_id == 1 and cfg["singleVisual"]["visualType"] == "card":
                        self.assertGreaterEqual(pos["height"], 110)
                    rects.append((cfg["name"], pos["x"], pos["y"], pos["x"] + pos["width"], pos["y"] + pos["height"]))
                for i, (n1, x1, y1, r1, b1) in enumerate(rects):
                    for n2, x2, y2, r2, b2 in rects[i + 1 :]:
                        overlaps = x1 < r2 and x2 < r1 and y1 < b2 and y2 < b1
                        self.assertFalse(overlaps, f"Layout id={layout_id} overlap on {sec['displayName']}: {n1} vs {n2}")

        # Parity checks: tblCommunity Top-10 Open Backlog sort + lineInflowClosure CompleteMonthsOnly filter
        self.assertTrue(found_visuals["tblCommunity"]["cfg"]["singleVisual"]["prototypeQuery"].get("OrderBy"))
        self.assertTrue(any(f.get("type") == "TopN" for f in found_visuals["tblCommunity"]["filters"]))
        self.assertTrue(
            any(f.get("name") == "CompleteMonthsOnly" for f in found_visuals["lineInflowClosure"]["filters"])
        )

    def test_full_population_referential_and_kpi_integrity(self) -> None:
        data_dir = REPO_ROOT / "data"
        summary = json.loads((data_dir / "dataset_summary.json").read_text(encoding="utf-8"))
        self.assertGreater(summary["fact_rows"], 100_000)
        self.assertEqual(
            summary["fact_rows"],
            summary["closed_requests"] + summary["referred_requests"] + summary["open_backlog"],
        )

        with (data_dir / "dim_district.csv").open("r", encoding="utf-8", newline="") as fh:
            valid_districts = {r["DistrictKey"] for r in csv.DictReader(fh)}
        with (data_dir / "dim_service_type.csv").open("r", encoding="utf-8", newline="") as fh:
            valid_services = {r["ServiceTypeKey"] for r in csv.DictReader(fh)}
        with (data_dir / "dim_date.csv").open("r", encoding="utf-8", newline="") as fh:
            date_rows = list(csv.DictReader(fh))
            valid_dates = {r["DateKey"] for r in date_rows}
            self.assertIn("IsCompleteMonth", date_rows[0])

        row_count = closed_n = referred_n = open_n = 0
        with (data_dir / "fact_service_requests.csv").open("r", encoding="utf-8", newline="") as fh:
            for row in csv.DictReader(fh):
                row_count += 1
                self.assertIn(row["DistrictKey"], valid_districts)
                self.assertIn(row["ServiceTypeKey"], valid_services)
                self.assertIn(row["DateRequestedKey"], valid_dates)
                if row["DateClosedKey"]:
                    self.assertIn(row["DateClosedKey"], valid_dates)

                is_c = int(row["IsClosed"])
                is_r = int(row["IsReferred"])
                is_sla = int(row["IsWithinSLA30"])
                age = float(row["CaseAgeDays"])
                self.assertGreaterEqual(age, 0.0)
                self.assertLessEqual(is_c + is_r, 1, "Row cannot be both Closed and Referred")
                if row["Status"].lower() == "referred":
                    self.assertEqual(is_c, 0)
                    self.assertEqual(is_r, 1)
                if is_sla == 1:
                    self.assertEqual(is_c, 1)
                    self.assertLessEqual(age, etl.SLA_BENCHMARK_DAYS)
                closed_n += is_c
                referred_n += is_r
                open_n += 1 if (is_c == 0 and is_r == 0) else 0

        self.assertEqual(row_count, summary["fact_rows"])
        self.assertEqual(closed_n, summary["closed_requests"])
        self.assertEqual(referred_n, summary["referred_requests"])
        self.assertEqual(open_n, summary["open_backlog"])


class TestWebDemoSecurityAndParity(unittest.TestCase):
    def test_safe_script_json_escapes_script_breakout(self) -> None:
        malicious = {"cp": "</script><script>alert(1)</script><!--&-->\u2028\u2029"}
        out = web.safe_script_json(malicious)
        self.assertNotIn("</script>", out)
        self.assertNotIn("<", out)
        self.assertNotIn(">", out)
        self.assertNotIn("&", out)
        self.assertEqual(json.loads(out), malicious)

    def test_web_demo_retains_all_communities_and_security_headers(self) -> None:
        payload = web.build_payload(REPO_ROOT / "data")
        summary = json.loads((REPO_ROOT / "data" / "dataset_summary.json").read_text(encoding="utf-8"))

        # Verify zero community truncation vs fact CSV
        with (REPO_ROOT / "data" / "fact_service_requests.csv").open("r", encoding="utf-8", newline="") as fh:
            fact_cps = {r["CommunityPlan"] for r in csv.DictReader(fh) if r["CommunityPlan"] and r["CommunityPlan"] != "Unspecified"}
        payload_cps = {row[3] for row in payload["communities"]}
        self.assertEqual(payload_cps, fact_cps, "Web demo dropped CommunityPlan values")

        # Verify dynamic aggregates match dataset_summary.json exactly
        agg = web.aggregate_cells(payload["cells"])
        self.assertEqual(agg["tot"], summary["fact_rows"])
        self.assertEqual(agg["cls"], summary["closed_requests"])
        self.assertEqual(agg["ref"], summary["referred_requests"])
        self.assertEqual(agg["opn"], summary["open_backlog"])
        self.assertAlmostEqual(round(agg["slaPct"], 1), summary["sla30_rate_pct"], places=1)
        self.assertAlmostEqual(round(agg["medDays"], 1), summary["median_close_days"], places=1)

        # Verify built docs/index.html carries CSP, SRI, and no raw script breakout
        html_path = REPO_ROOT / "docs" / "index.html"
        self.assertTrue(html_path.exists(), "docs/index.html not generated")
        doc = html_path.read_text(encoding="utf-8")
        self.assertIn("Content-Security-Policy", doc)
        self.assertIn(web.LEAFLET_CSS_SRI, doc)
        self.assertIn(web.LEAFLET_JS_SRI, doc)
        self.assertIn('type="application/json"', doc)
        self.assertIn("function escHtml(", doc)


if __name__ == "__main__":
    unittest.main()
