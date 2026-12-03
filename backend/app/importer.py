import csv
import io
import json
from dataclasses import dataclass
from datetime import date, time, timedelta
from decimal import Decimal
from hashlib import sha256
from math import isfinite
from xml.etree.ElementTree import ParseError
from zipfile import BadZipFile

from openpyxl import load_workbook
from openpyxl.utils.cell import range_boundaries
from openpyxl.utils.exceptions import InvalidFileException
from sqlalchemy import insert, select

from .models import ImportedFile, ImportedRow
from .sources import CSV_FORMAT, FileLoadError, Source


@dataclass
class Table:
    source: Source
    columns: list[str]
    rows: list[tuple[int, list]]
    attributes: dict | None = None


def cell_value(value):
    if isinstance(value, (date, time)):
        return value.isoformat()
    if isinstance(value, timedelta):
        return str(value)
    if (isinstance(value, str) and "\x00" in value) or (isinstance(value, float) and not isfinite(value)):
        raise ValueError
    return value


def read_table(source, rows, header_row=1):
    header = next(rows, ())
    if not header or not any(value is not None and value != "" for value in header):
        raise FileLoadError(source, f"В файле отсутствует заголовок: {source.filename}", header_row)
    if source.width is not None and len(header) != source.width:
        raise FileLoadError(source, f"Заголовок {source.filename}: ожидалось {source.width} полей, получено {len(header)}",
                            header_row)
    columns = [str(cell_value(value)) if value is not None else "" for value in header]
    if source.data_range and not set(source.columns).issubset(columns):
        raise FileLoadError(source, f"Заголовок листа {source.sheet} не соответствует форме: {source.filename}", header_row)
    records = []
    for row_number, row in enumerate(rows, header_row + 1):
        if not row or (source.sheet and all(value is None for value in row)):
            continue
        location = f"строка Excel {row_number}" if source.sheet else f"запись {row_number - 1}"
        if len(row) != len(columns):
            raise FileLoadError(source, f"{source.filename}, {location}: ожидалось {len(columns)} полей, получено {len(row)}",
                                row_number)
        try:
            records.append((row_number, [cell_value(value) for value in row]))
        except ValueError:
            raise FileLoadError(source, f"{source.filename}, {location}: неподдерживаемое значение", row_number) from None
    return Table(source, columns, records)


def csv_records(source, stream):
    reader = csv.reader(stream, delimiter=CSV_FORMAT["delimiter"], quotechar=CSV_FORMAT["quotechar"], strict=True)
    coordinate = 1
    try:
        for row in reader:
            yield row
            coordinate += 1
    except csv.Error as exc:
        raise FileLoadError(source, f"{source.filename}, запись CSV {coordinate} (с заголовком), "
                            f"физическая строка {reader.line_num}: {exc}", coordinate) from None


def parse_file(source, data):
    try:
        if source.sheet is None:
            try:
                decoded = data.decode(CSV_FORMAT["encoding"])
            except UnicodeDecodeError as exc:
                offset = exc.start + (3 if data.startswith(b"\xef\xbb\xbf") else 0)
                raise FileLoadError(source, f"{source.filename}: неверный UTF-8 по смещению байта {offset}") from None
            with io.StringIO(decoded, newline="") as stream:
                return read_table(source, csv_records(source, stream))
        workbook = load_workbook(io.BytesIO(data), read_only=True, data_only=True)
        try:
            if source.sheet not in workbook:
                raise FileLoadError(source, f"Лист «{source.sheet}» отсутствует: {source.path}")
            sheet = workbook[source.sheet]
            first_row = 1
            if source.data_range:
                first_col, first_row, last_col, last_row = range_boundaries(source.data_range)
                rows = sheet.iter_rows(
                    min_row=first_row, max_row=last_row, min_col=first_col, max_col=last_col, values_only=True,
                )
            else:
                rows = sheet.values
            table = read_table(source, iter(rows), header_row=first_row)
            if source.attributes_sheet:
                if source.attributes_sheet not in workbook:
                    raise FileLoadError(source, f"{source.filename}: отсутствует лист метаданных {source.attributes_sheet}")
                attributes = workbook[source.attributes_sheet].iter_rows(max_col=2, values_only=True)
                table.attributes = {name: cell_value(description) for name, description in attributes if name in table.columns}
            return table
        finally:
            workbook.close()
    except (UnicodeError, csv.Error, InvalidFileException, BadZipFile, ParseError, KeyError, ValueError, OSError):
        raise FileLoadError(source, f"Не удалось прочитать таблицу: {source.filename}") from None


def store_tables(db, run_id, tables, details=None):
    row_count = 0
    for table in tables:
        path = table.source.path
        db.execute(insert(ImportedFile).values(
            run_id=run_id, path=path, sheet=table.source.sheet, columns=table.columns, row_count=len(table.rows),
            source_details=(details or {}).get(path, {}),
        ))
        for start in range(0, len(table.rows), 500):
            db.execute(insert(ImportedRow), [
                {"run_id": run_id, "path": path, "row_number": number, "cells": cells}
                for number, cells in table.rows[start:start + 500]
            ])
        row_count += len(table.rows)
    return {"file_count": len(tables), "row_count": row_count}


def records_digest(rows):
    digest = sha256()
    for coordinate, cells in rows:
        # PostgreSQL JSONB uses one numeric type and can return integral floats as integers.
        values = [int(Decimal(str(cell))) if isinstance(cell, float) and cell.is_integer() else cell for cell in cells]
        record = (coordinate, values)
        digest.update(json.dumps(record, ensure_ascii=False, allow_nan=False, separators=(",", ":")).encode("utf-8"))
        digest.update(b"\n")
    return digest.hexdigest()


def verify_tables(db, run_id, tables):
    """Compare the parsed source with a read-back from the write transaction."""
    imported = {
        file.path: file for file in db.scalars(select(ImportedFile).where(ImportedFile.run_id == run_id))
    }
    if imported.keys() != {table.source.path for table in tables}:
        raise FileLoadError(None, "Сверка импорта не пройдена: состав файлов в PostgreSQL отличается")

    report = []
    for table in tables:
        path = table.source.path
        file = imported[path]
        rows = [
            (row.row_number, row.cells)
            for row in db.execute(
                select(ImportedRow.row_number, ImportedRow.cells)
                .where(ImportedRow.run_id == run_id, ImportedRow.path == path)
                .order_by(ImportedRow.row_number)
            )
        ]
        if (file.sheet != table.source.sheet or file.columns != table.columns
                or file.row_count != len(rows) or len(rows) != len(table.rows)):
            raise FileLoadError(table.source, f"Сверка импорта не пройдена: заголовок или число строк отличается. Файл {path}")
        if records_digest(table.rows) == records_digest(rows):
            report.append({"path": path, "source_rows": len(table.rows), "stored_rows": len(rows)})
            continue
        for expected, stored in zip(table.rows, rows, strict=True):
            number, _ = expected
            if number != stored[0]:
                raise FileLoadError(table.source, f"Сверка импорта не пройдена: координата {number} заменена на "
                                    f"{stored[0]}. Файл {path}", number)
            if records_digest([expected]) != records_digest([stored]):
                raise FileLoadError(table.source, f"Сверка импорта не пройдена: значения отличаются. "
                                    f"Файл {path}, строка {number}", number)
    return {"files": report}
