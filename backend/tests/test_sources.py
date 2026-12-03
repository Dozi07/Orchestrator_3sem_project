import io
import unittest
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import patch

from openpyxl import Workbook

from app.sources import MANIFEST, Source, load_files, normalize_date
from app.validation import prepare_files


class ValidationTest(unittest.TestCase):
    def test_profile_counts_dates_without_retaining_rows(self):
        source = Source("sample.csv", ("id",), ("value_date",))
        result = prepare_files({source: b"id$value_date\nprivate-id-A$2026-02-03 00:00:00\nprivate-id-B$20260203"})
        self.assertEqual(result["files"][0]["rows"], 2)
        self.assertEqual(result["files"][0]["dates"], {"value_date": {"2026-02-03": 2}})
        self.assertNotIn("private-id", repr(result))

    def test_missing_column_and_wrong_width(self):
        source = Source("sample.csv", ("id",), ("value_date",))
        result = prepare_files({source: b"wrong$value_date\nshort"})
        report = result["validation"]
        self.assertEqual(report["errors"], 2)
        self.assertEqual(report["findings"][0]["locations"][0]["fields"], ["id"])
        self.assertEqual(report["findings"][1]["locations"][0]["row"], 2)

    def test_invalid_date_has_exact_address(self):
        source = Source("sample.csv", ("id",), ("value_date",))
        report = prepare_files({source: b"id$value_date\n1$20260230"})["validation"]
        self.assertEqual(report["errors"], 1)
        self.assertEqual(report["findings"][0]["locations"][0]["cells"], ["B2"])
        with self.assertRaises(ValueError):
            normalize_date("20260230")

    def test_csv_address_distinguishes_record_and_physical_line_after_quoted_newline(self):
        source = Source("calypso_repo_trades_202610271218.csv", (), ())
        data = (
            b"trade_id$repo_start_date$repo_end_date$coll_quantity$repo_current_fixed_rate$repo_interest_rate$comment\n"
            b'1$20260101$20260102$1$$$"a\nb"\n'
            b"2$20260103$20260102$1$$$c"
        )
        result = prepare_files({source: data})
        report = result["validation"]
        self.assertEqual(report["errors"], 1)
        finding = report["findings"][0]
        self.assertEqual((finding["code"], finding["source"]), ("V07", "calypso_repo_trades"))
        self.assertEqual(finding["locations"], [{
            "row": 4, "record": 2, "fields": ["repo_start_date", "repo_end_date"], "cells": ["B3", "C3"],
        }])

    def test_load_opens_only_files_listed_for_the_selected_case3_process(self):
        with TemporaryDirectory() as directory:
            root = Path(directory)
            for entry in MANIFEST["limits"]:
                path = root / entry.path
                path.parent.mkdir(parents=True, exist_ok=True)
                path.write_bytes(b"fixture")
            other = root / "01_limits" / "other_case.csv"
            other.write_bytes(b"")
            with patch.dict("os.environ", {"DATA_DIR": directory}):
                files, _ = load_files("limits")
            self.assertEqual(list(files), MANIFEST["limits"])
            self.assertEqual(other.read_bytes(), b"")

    def test_xlsx_location_and_signed_currency_position(self):
        workbook = Workbook()
        sheet = workbook.active
        sheet.title = "dsv"
        sheet.append(("adb_id", "cur_code", "pos_date", "cb_rate", "balance_position_cur",
                      "deriv_position_cur", "reserve_position_cur", "capital", "bal_total_limit", "ovp_total_limit"))
        sheet.append((1, "USD", "2026-04-01", -1, -2, -3, -4, 100, 1, 2))
        sheet.append((2, "EUR", "2026-04-01", 1, -2, -3, -4, 100, 1, 2))
        data = io.BytesIO()
        workbook.save(data)
        source = Source("f0409634_example.xlsx", ("cur_code",), ("pos_date",), "dsv")
        report = prepare_files({source: data.getvalue()})["validation"]
        self.assertEqual(report["errors"], 1)
        self.assertEqual(report["warnings"], 0)
        self.assertEqual(report["findings"][0]["sheet"], "dsv")
        self.assertEqual(report["findings"][0]["locations"][0]["cells"], ["D2"])
