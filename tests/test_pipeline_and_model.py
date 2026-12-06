"""Automated unit & schema validation suite for San Diego GIS Power BI Star Schema repo."""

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


class TestETLHelpers(unittest.TestCase):
    def test_sanitize_csv_formula_injection(self) -> None:
        self.assertEqual(etl.sanitize_csv_cell("=CMD|' /C calc'!A0"), "'=CMD|' /C calc'!A0")
        self.assertEqual(etl.sanitize_csv_cell("+1+1"), "'+1+1")
        self.assertEqual(etl.sanitize_csv_cell("@SUM(A1)"), "'@SUM(A1)")
        self.assertEqual(etl.sanitize_csv_cell("Normal Street Light"), "Normal Street Light")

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
        # Referred ticket with date_closed must NOT count as municipal closure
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

        # Same-day legitimate closure (date_closed has no timestamp) must be preserved
        same_day = dict(ref_row, service_request_id="1002", status="Closed")
        rec2, reason2 = etl.parse_source_row(same_day, seen)
        self.assertIsNone(reason2)
        assert rec2 is not None
        self.assertEqual(rec2["IsClosed"], 1)
        self.assertEqual(rec2["DateClosedKey"], 20260510)

        # True negative calendar date anomaly must drop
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
        for path in (REPO_ROOT / "powerbi").rglob("*"):
            if path.is_file():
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

    def test_expressions_tmdl_canonical_and_no_error_masking(self) -> None:
        expr_file = self.model_dir / "expressions.tmdl"
        self.assertTrue(expr_file.exists(), "expressions.tmdl missing")
        self.assertIn("expression DataFolderPath", expr_file.read_text(encoding="utf-8"))
        model_text = (self.model_dir / "model.tmdl").read_text(encoding="utf-8")
        self.assertNotIn("expression DataFolderPath", model_text)
        self.assertNotIn("returnErrorValuesAsNull", model_text)

    def test_pbir_v1_matches_report_json_with_real_visuals(self) -> None:
        pbir = json.loads((self.report_dir / "definition.pbir").read_text(encoding="utf-8"))
        self.assertEqual(pbir["version"], "1.0")
        report = json.loads((self.report_dir / "report.json").read_text(encoding="utf-8"))
        self.assertEqual(len(report["sections"]), 3)
        for sec in report["sections"]:
            self.assertGreater(len(sec["visualContainers"]), 0, f"Empty page {sec['displayName']}")

    def test_data_csv_referential_and_kpi_integrity(self) -> None:
        summary = json.loads((REPO_ROOT / "data" / "dataset_summary.json").read_text(encoding="utf-8"))
        self.assertGreater(summary["fact_rows"], 100_000)
        self.assertEqual(
            summary["fact_rows"],
            summary["closed_requests"] + summary["referred_requests"] + summary["open_backlog"],
        )
        with (REPO_ROOT / "data" / "fact_service_requests.csv").open("r", encoding="utf-8", newline="") as fh:
            reader = csv.DictReader(fh)
            for idx, row in enumerate(reader):
                if row["Status"].lower() == "referred":
                    self.assertEqual(row["IsClosed"], "0")
                    self.assertEqual(row["IsReferred"], "1")
                if idx >= 5000:
                    break


if __name__ == "__main__":
    unittest.main()
