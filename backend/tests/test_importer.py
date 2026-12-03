import io
import unittest
from datetime import datetime
from types import SimpleNamespace
from unittest.mock import Mock
from uuid import uuid4

from openpyxl import Workbook

from app.importer import parse_file, verify_tables
from app.sources import FileLoadError, Source, StepError


class ImportTest(unittest.TestCase):
    def test_csv_keeps_original_values_and_record_numbers(self):
        table = parse_file(Source("test.csv", (), ()), b'id$quantity$note\n001$-3.00$"value\ncontinued"\n002$$')
        self.assertEqual(table.columns, ["id", "quantity", "note"])
        self.assertEqual(table.rows, [(2, ["001", "-3.00", "value\ncontinued"]), (3, ["002", "", ""])])

    def test_incomplete_csv_cannot_be_imported(self):
        with self.assertRaisesRegex(FileLoadError, "запись 1"):
            parse_file(Source("test.csv", (), ()), b"id$quantity\n001")

    def test_xlsx_keeps_numbers_and_converts_actual_excel_dates(self):
        workbook = Workbook()
        workbook.active.title = "dsv"
        workbook.active.append(("date", "quantity", "note"))
        workbook.active.append((datetime(2026, 4, 1, 10, 30), -5, None))
        stream = io.BytesIO()
        workbook.save(stream)
        table = parse_file(Source("test.xlsx", (), (), "dsv"), stream.getvalue())
        self.assertEqual(table.rows, [(2, ["2026-04-01T10:30:00", -5, None])])

    def test_read_back_rejects_changed_values_even_when_counts_match(self):
        source = Source("test.csv", (), ())
        table = parse_file(source, b"id$quantity\n001$-3.00")
        db = Mock()
        db.scalars.return_value = [SimpleNamespace(path=source.path, sheet=None, columns=table.columns, row_count=1)]
        db.execute.return_value = [SimpleNamespace(row_number=2, cells=["001", "-3.00"])]
        self.assertEqual(verify_tables(db, uuid4(), [table]), {
            "files": [{"path": source.path, "source_rows": 1, "stored_rows": 1}],
        })
        db.execute.return_value = [SimpleNamespace(row_number=2, cells=["001", "3.00"])]
        with self.assertRaisesRegex(StepError, "test.csv, строка 2"):
            verify_tables(db, uuid4(), [table])

    def test_read_back_rejects_replaced_coordinate_even_when_counts_match(self):
        source = Source("test.csv", (), ())
        table = parse_file(source, b"id$quantity\n001$-3.00")
        db = Mock()
        db.scalars.return_value = [SimpleNamespace(path=source.path, sheet=None, columns=table.columns, row_count=1)]
        db.execute.return_value = [SimpleNamespace(row_number=3, cells=["001", "-3.00"])]
        with self.assertRaisesRegex(FileLoadError, "координата 2 заменена на 3") as captured:
            verify_tables(db, uuid4(), [table])
        self.assertEqual(captured.exception.coordinate, 2)
