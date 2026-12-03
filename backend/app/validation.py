import csv
import hashlib
import io
from collections import Counter
from decimal import Decimal, InvalidOperation
from zipfile import BadZipFile

from openpyxl import load_workbook
from openpyxl.utils import get_column_letter
from openpyxl.utils.exceptions import InvalidFileException

from .sources import normalize_date

KEYS = {
    "0409634": "adb_id",
    "calypso_trade": "id",
    "calypso_repo_trades": "trade_id",
    "calypso_riskmeasureelement": "id",
    "calypso_vtb_securities_positions": "position_id",
    "calypso_mrm_qrm_pao_check_livetrades": "trade_id",
}
NUMBERS = {
    "0409634": ("cb_rate balance_position_cur deriv_position_cur reserve_position_cur "
                "capital bal_total_limit ovp_total_limit"),
    "calypso_trade": "quantity currentnotional",
    "calypso_repo_trades": "coll_quantity repo_current_fixed_rate repo_interest_rate",
    "calypso_rmdataitems": "value",
    "calypso_vtb_securities_positions": ("position_quantity vtb_underlying_price pricer_price_bid_vd "
                                         "pricer_price_ask_vd"),
    "calypso_marketdataexportreport_vtb_allcurvesquotes2": "bid ask mid",
    "calypso_mrm_qrm_pao_check_livetrades": "quantity",
    "calypso_pao_mortage_amortization": "amortization_contractual amortization_modelled",
}
DATE_PAIRS = {
    "calypso_repo_trades": ("repo_start_date", "repo_end_date"),
    "calypso_pao_mortage_amortization": ("position_date", "amortization_date"),
}
BID_ASK = {
    "calypso_marketdataexportreport_vtb_allcurvesquotes2": ("bid", "ask"),
    "calypso_vtb_securities_positions": ("pricer_price_bid_vd", "pricer_price_ask_vd"),
}
COMPARE_EXPORTS = {"calypso_trade", "calypso_mrm_qrm_pao_check_livetrades"}


class Report:
    def __init__(self):
        self.groups = {}
        self.counts = Counter()

    def add(self, entry, code, title, severity, message, *, fields=(), header=None,
            row=None, record=None, related_file=None):
        key = (entry.path, code, title, related_file)
        if key not in self.groups:
            self.groups[key] = {
                "code": code, "title": title, "severity": severity, "source": entry.dataset,
                "file": entry.path, "sheet": entry.sheet, "message": message,
                "related_file": related_file, "locations": [],
            }
        # A quoted multiline CSV record occupies one row in the imported table.
        table_row = record + 1 if not entry.sheet and record is not None else row
        cells = [f"{get_column_letter(header[field] + 1)}{table_row}" for field in fields
                 if table_row is not None and header and field in header]
        self.groups[key]["locations"].append(
            {"row": row, "record": record, "fields": list(fields), "cells": cells}
        )
        self.counts[severity] += 1

    def as_dict(self):
        findings = sorted(self.groups.values(), key=lambda group: group["severity"] != "error")
        return {"errors": self.counts["error"], "warnings": self.counts["warning"], "findings": findings}


def structural_code(entry):
    return "F02" if entry.sheet else "F01"


def text(value):
    return "" if value is None else str(value).strip()


class FileChecks:
    def __init__(self, entry, report, header):
        self.entry = entry
        self.report = report
        self.header = header
        self.dataset = entry.dataset
        self.key = KEYS.get(self.dataset)
        self.numbers = NUMBERS.get(self.dataset, "").split()
        self.date_pair = DATE_PAIRS.get(self.dataset, ())
        self.date_fields = tuple(dict.fromkeys(entry.dates + self.date_pair))
        self.dates = {field: Counter() for field in self.date_fields}
        self.seen = {}
        self.snapshots = {}
        self.has_isin = False

    def check_schema(self):
        required = set(self.entry.columns + self.date_fields + tuple(self.numbers))
        if self.key:
            required.add(self.key)
        if self.dataset == "cbonds_stocks":
            required.update(("id", "isin", "operdate"))
        if self.dataset == "calypso_marketdataexportreport_vtb_allcurvesquotes2":
            required.update(("name", "source", "quotetype", "isin"))
        missing = tuple(sorted(required - self.header.keys()))
        if missing:
            self.report.add(self.entry, structural_code(self.entry), "Отсутствуют обязательные столбцы",
                            "error", "Добавьте ожидаемые поля в заголовок выгрузки.", fields=missing, row=1)

    def check_row(self, values, row, record):
        def issue(code, title, severity, message, *fields):
            self.report.add(self.entry, code, title, severity, message,
                            fields=fields, header=self.header, row=row, record=record)

        def get(field):
            return text(values[self.header[field]]) if field in self.header else ""

        def unique(fields, severity, code):
            if any(field not in self.header for field in fields):
                return
            key = tuple(get(field) for field in fields)
            if not all(key):
                issue(code, "Пустой ключ", severity, "В записи отсутствует часть ключа.", *fields)
                return
            first = self.seen.setdefault(fields, {}).setdefault(key, row)
            if first != row:
                issue(code, "Повтор ключа", severity, "Та же комбинация уже встречалась выше в файле.", *fields)

        if self.key:
            unique((self.key,), "error", "F04")
        if self.dataset == "0409634":
            unique(("pos_date", "cur_code"), "warning", "F04")
        if self.dataset == "cbonds_stocks":
            unique(("id", "operdate"), "warning", "V11")
            unique(("isin", "operdate"), "warning", "V11")

        parsed_dates = {}
        for field in self.date_fields:
            value = get(field)
            if value:
                try:
                    parsed_dates[field] = normalize_date(value)
                    self.dates[field][parsed_dates[field]] += 1
                except ValueError:
                    issue("F03", "Некорректная дата", "error", "Дата не соответствует ожидаемому формату.", field)
        if self.date_pair and all(field in parsed_dates for field in self.date_pair):
            first, last = self.date_pair
            if parsed_dates[first] > parsed_dates[last]:
                issue("V07", "Нарушен порядок дат", "error", "Дата начала позже даты окончания.", first, last)

        numbers = {}
        for field in self.numbers:
            value = get(field)
            if not value:
                continue
            try:
                number = Decimal(value)
                if not number.is_finite():
                    raise InvalidOperation
                numbers[field] = number
            except InvalidOperation:
                issue("F03", "Некорректное число", "error", "Ожидается конечное числовое значение.", field)

        def check(field, code, title, severity, message, violation):
            if field in numbers and violation(numbers[field]):
                issue(code, title, severity, message, field)

        def ordered(pair, code, title, severity, message):
            if all(field in numbers for field in pair) and numbers[pair[0]] > numbers[pair[1]]:
                issue(code, title, severity, message, *pair)

        if self.dataset == "0409634":
            check("cb_rate", "V01", "Неположительный валютный курс", "error",
                  "Заполненный валютный курс должен быть больше нуля.", lambda n: n <= 0)
            if "cb_rate" in self.header and not get("cb_rate") and "balance_position_cur" in numbers:
                issue("V01", "Валютный курс отсутствует", "warning",
                      "Для заполненной валютной позиции требуется проверить наличие курса.", "cb_rate", "balance_position_cur")
            if "capital" in self.header and not get("capital"):
                issue("V02", "Капитал отсутствует", "warning", "Уточните применимость капитала для строки.", "capital")
            check("capital", "V02", "Неположительный капитал", "warning",
                  "Уточните значение капитала до использования в вычислениях.", lambda n: n <= 0)
            for field in ("bal_total_limit", "ovp_total_limit"):
                check(field, "V02", "Отрицательный лимит ОВП", "warning",
                      "Проверьте знак лимита открытой валютной позиции.", lambda n: n < 0)

        if self.dataset == "calypso_trade" and numbers.get("quantity") not in (None, 0):
            if not get("currentnotional") or numbers.get("currentnotional") == 0:
                issue("V05", "Отсутствующий или нулевой номинал сделки", "warning",
                      "У сделки есть количество. Уточните обязательность номинала для её типа.",
                      "currentnotional", "quantity")

        if self.dataset in BID_ASK:
            ordered(BID_ASK[self.dataset], "V06", "Цена bid выше ask", "warning",
                    "Проверьте обе цены котировки в одной записи.")
        if self.dataset.startswith("calypso_"):
            price_fields = (*BID_ASK.get(self.dataset, ()), "vtb_underlying_price",
                            "repo_current_fixed_rate", "repo_interest_rate")
            negative = tuple(field for field in price_fields if field in numbers and numbers[field] < 0)
            if negative:
                issue("V06", "Отрицательная цена или ставка", "warning",
                      "Проверьте знак с учётом типа инструмента и единиц котирования.", *negative)

        if self.dataset == "calypso_marketdataexportreport_vtb_allcurvesquotes2":
            absent = tuple(field for field in ("name", "source", "quotetype") if not get(field))
            if absent:
                issue("V12", "Неполные признаки котировки", "warning",
                      "Проверьте заполненность полей для идентификации котировки.", *absent)
        if self.dataset == "calypso_vtb_securities_positions" and not get("product_code_isin"):
            issue("V12", "Отсутствует ISIN позиции", "warning",
                  "Сопоставление по ISIN для этой строки недоступно.", "product_code_isin")

        if self.dataset in COMPARE_EXPORTS and self.key and get(self.key) and parsed_dates.get("value_date"):
            key = (get(self.key), parsed_dates["value_date"])
            fields = ((field, text(values[index])) for field, index in sorted(self.header.items())
                      if field not in ("batch_ref", "rep_part_num"))
            fingerprint = hashlib.sha256(repr(tuple(fields)).encode()).digest()
            self.snapshots.setdefault(key, (row, record, fingerprint))

    def finish(self, count):
        if self.dataset == "calypso_marketdataexportreport_vtb_allcurvesquotes2" and count and not self.has_isin:
            self.report.add(self.entry, "V12", "В выгрузке котировок отсутствует ISIN", "warning",
                            "Для сопоставления потребуется согласованный альтернативный ключ.",
                            fields=("isin",), header=self.header, row=1)


def scan(entry, rows, report):
    raw_header, _ = next(rows, ((), 1))
    header = {}
    code = structural_code(entry)
    for index, field in enumerate(raw_header):
        if not isinstance(field, str) or not field.strip() or field in header:
            own = {f"#{index + 1}": index}
            report.add(entry, code, "Некорректный заголовок", "error",
                       "Найдена пустая или повторная колонка.", fields=tuple(own), header=own, row=1)
        else:
            header[field] = index

    checks = FileChecks(entry, report, header)
    checks.check_schema()
    count = 0
    for raw_row, line in rows:
        if entry.sheet and all(value is None for value in raw_row):
            continue
        count += 1
        if len(raw_row) != len(raw_header):
            report.add(entry, code, "Неверное число полей", "error",
                       "Ширина записи отличается от заголовка.", row=line, record=count)
            continue
        if "isin" in header and text(raw_row[header["isin"]]):
            checks.has_isin = True
        checks.check_row(raw_row, line, count)
    if not count:
        report.add(entry, code, "Файл без записей", "error", "После заголовка нет записей.")
    checks.finish(count)
    return {
        "file": entry.path, "sheet": entry.sheet, "rows": count, "columns": len(raw_header),
        "dates": {field: dict(sorted(counts.items())) for field, counts in checks.dates.items()},
    }, checks


def csv_rows(data):
    with io.StringIO(data.decode("utf-8-sig"), newline="") as stream:
        reader = csv.reader(stream, delimiter="$", strict=True)
        while True:
            line = reader.line_num + 1
            try:
                row = next(reader)
            except StopIteration:
                return
            except csv.Error:
                raise TableParseError(line) from None
            yield row, line


class TableParseError(Exception):
    def __init__(self, line):
        self.line = line


def scan_file(entry, data, report):
    try:
        if not entry.sheet:
            return scan(entry, csv_rows(data), report)
        workbook = load_workbook(io.BytesIO(data), read_only=True, data_only=True)
        try:
            if entry.sheet not in workbook:
                report.add(entry, "F02", "Отсутствует лист XLSX", "error",
                           "Добавьте ожидаемый лист в отчётную книгу.")
                return None
            rows = ((row, index) for index, row in enumerate(workbook[entry.sheet].values, 1))
            return scan(entry, rows, report)
        finally:
            workbook.close()
    except (UnicodeError, TableParseError, InvalidFileException, BadZipFile, KeyError, ValueError, OSError) as exc:
        report.add(entry, structural_code(entry), "Файл не удалось разобрать", "error",
                   "Проверьте формат таблицы.", row=exc.line if isinstance(exc, TableParseError) else None)
        return None


def compare_exports(entry, checks, prior, report):
    for other in prior:
        common = checks.snapshots.keys() & other.snapshots.keys()
        for key in sorted(common, key=lambda match: checks.snapshots[match][0]):
            row, record, fingerprint = checks.snapshots[key]
            changed = fingerprint != other.snapshots[key][2]
            title = "Разные данные для одной сделки" if changed else "Повтор сделки между выгрузками"
            report.add(entry, "F05", title, "warning",
                       "Ключ и дата совпадают с другой выгрузкой. Уточните правило выбора версии.",
                       fields=(checks.key, "value_date"), header=checks.header, row=row, record=record,
                       related_file=other.entry.path)


def prepare_files(files):
    profiles = []
    report = Report()
    hashes = {}
    previous = {}
    business_dates = {}
    for entry, data in files.items():
        digest = hashlib.sha256(data).digest()
        original = hashes.setdefault((entry.dataset, digest), entry)
        if original != entry:
            report.add(entry, "F05", "Побайтовая копия выгрузки", "warning",
                       "Содержимое совпадает с другой выгрузкой этого источника.", related_file=original.path)
        result = scan_file(entry, data, report)
        if result is None:
            continue
        profile, checks = result
        profiles.append(profile)
        field = next((name for name in ("value_date", "valuedate", "pos_date", "oper_date")
                      if checks.dates.get(name)), None)
        if field:
            business_dates[entry] = (field, tuple(checks.dates[field]), checks.header)
        if checks.snapshots:
            prior = previous.setdefault(entry.dataset, [])
            compare_exports(entry, checks, prior, report)
            prior.append(checks)
    if len({dates for _, dates, _ in business_dates.values()}) > 1:
        for entry, (field, _, header) in business_dates.items():
            report.add(entry, "F06", "Разные даты срезов входных выгрузок", "warning",
                       "Согласуйте даты источников перед объединением. Строки обработаны пофайлово.",
                       fields=(field,), header=header, row=1)
    return {"files": profiles, "validation": report.as_dict()}
