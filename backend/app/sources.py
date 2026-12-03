import hashlib
import os
import re
from dataclasses import dataclass
from datetime import datetime
from pathlib import Path


class StepError(Exception):
    """A message safe to store and show in the UI."""


class FileLoadError(StepError):
    def __init__(self, entry, message, coordinate=None):
        super().__init__(message)
        self.entry = entry
        self.coordinate = coordinate


@dataclass(frozen=True)
class Source:
    path: str
    columns: tuple[str, ...]
    dates: tuple[str, ...]
    sheet: str | None = None
    width: int | None = None
    logical_sources: tuple[str, ...] = ()
    directions: tuple[str, ...] = ()
    mapping: str = "confirmed"
    data_range: str | None = None
    attributes_sheet: str | None = None
    identical_copies_allowed: bool = False

    @property
    def filename(self):
        return Path(self.path).name

    @property
    def dataset(self):
        if self.sheet == "dsv":
            return "0409634"
        stem = Path(self.path).stem
        return re.sub(r"(?:_0918)?_\d{12}$", "", stem)

def source(folder, name, columns, dates, width, logical, directions, **options):
    return Source(f"{folder}/{name}", tuple(columns.split()), tuple(dates.split()),
                  width=width, logical_sources=logical, directions=directions, **options)


LIMITS = ("Лимиты",)
RISK = ("РР",)
shared = source("03_shared", "calypso_vtb_securities_positions_202610271244.csv",
                "position_id product_code_isin", "value_date oper_date", 65,
                ("calypso_vtb_securities_positions",), LIMITS + RISK)
MANIFEST = {
    "limits": [
        *(source("01_limits", f"calypso_trade_20261027{suffix}.csv",
                  "id bookid productcurrency", "value_date", 60, ("stg.calypso_trade", "calypso_trade"),
                  LIMITS, mapping="layer_unconfirmed") for suffix in ("1224", "1349")),
        source("01_limits", "calypso_riskmeasure_0918_202610271108.csv",
               "riskmeasureelementid rmmktdata rmunderlying", "oper_date", 13,
               ("calypso_riskmeasure", "stg.calypso_riskmeasure.rmmktdata",
                "stg.calypso_riskmeasure.rmunderlying"), LIMITS),
        source("01_limits", "calypso_riskmeasureelement_0918_202610271120.csv", "id name", "oper_date", 5,
               ("calypso_riskmeasureelement",), LIMITS),
        source("01_limits", "calypso_rmdataitems_0918_202610271214.csv", "tradeid elementid", "valuedate oper_date", 8,
               ("calypso_rmdataitems",), LIMITS),
        source("01_limits", "calypso_repo_trades_202610271218.csv", "trade_id product_type", "value_date oper_date", 32,
               ("calypso_repo_trades",), LIMITS),
        shared,
    ],
    "prudential": [
        source("02_prudential_risk", "f0409634_атрибутный состав.xlsx",
               "adb_id cur_code cb_rate balance_position_cur capital", "pos_date", 26, ("v_0409634_v1",), RISK,
               sheet="dsv", data_range="A1:Z55", attributes_sheet="Лист1", mapping="preliminary"),
        source("02_prudential_risk", "calypso_marketdataexportreport_vtb_allcurvesquotes2_202610271235.csv",
               "itemtype isin date", "value_date date oper_date", 19,
               ("calypso_marketdataexportreport_vtb_allcurvesquotes",), RISK,
               mapping="selected_copy", identical_copies_allowed=True),
        *(source("02_prudential_risk", f"calypso_mrm_qrm_pao_check_livetrades_20261027{suffix}.csv",
                  "trade_id product_id", "value_date oper_date", 23,
                  ("prod_repl_clps.mrm_qrm_pao_check_livetrades",), RISK,
                  mapping="matched_by_name_and_fields") for suffix in ("1058", "1404")),
        source("02_prudential_risk", "calypso_pao_mortage_amortization_202610271034.csv",
               "calypso_id", "value_date position_date amortization_date oper_date", 10,
               ("prod_repl_clps.pao_mortgage_amortization",), RISK, mapping="matched_by_name_and_fields"),
        source("02_prudential_risk", "cbonds_emissions_202610271414.csv", "isin_code", "operdate", 274,
               ("cbonds_emissions",), RISK),
        source("02_prudential_risk", "cbonds_stocks_202610271422.csv", "id isin", "operdate", 57,
               ("cbonds_stocks",), RISK),
        shared,
    ],
}
CASE3_PROCESS = "case3"
MANIFEST[CASE3_PROCESS] = list(dict.fromkeys(MANIFEST["limits"] + MANIFEST["prudential"]))
IMPORT_TARGETS = {
    "limits": "Лимиты",
    "prudential": "Пруденциальный рыночный риск",
    CASE3_PROCESS: "Полный комплект",
}
CATALOG_GAPS = [
    {"name": "calypso_marketdataexportreport_vtb_cmdtycurvesund", "direction": "Лимиты",
     "reason": "В комплекте нет отдельной выгрузки для источника из каталога"},
    {"name": "stg.calypso_riskmeasure.productcurrency", "direction": "Лимиты",
     "reason": "Столбец присутствует в выгрузках сделок, в выгрузке мер риска он отсутствует"},
]
CSV_FORMAT = {"encoding": "utf-8-sig", "delimiter": "$", "quotechar": '"'}
MAX_FILE_BYTES = 16 * 1024 * 1024


def inspect_files(process):
    sources = MANIFEST[process]
    root = Path(os.getenv("DATA_DIR", "/data"))
    by_name = {entry.filename: [] for entry in sources}
    skipped = []
    for path in sorted(root.rglob("*"), key=lambda item: item.as_posix()):
        if not path.is_file():
            continue
        relative = path.relative_to(root).as_posix()
        if path.name in by_name:
            by_name[path.name].append(path)
        else:
            if path.name == "Книга1.xlsx":
                reason = "Каталог соответствий, используется как справочник"
            elif re.fullmatch(r"calypso_marketdataexportreport_vtb_allcurvesquotes2_\d{12}\.csv", path.name):
                reason = "Для котировок в манифесте выбрана выгрузка 202610271235"
            else:
                reason = "Файл вне манифеста запуска"
            skipped.append({"path": relative, "reason": reason})

    files, errors = {}, {}
    for entry in sources:
        candidates = by_name[entry.filename]
        try:
            if not candidates:
                raise FileLoadError(entry, f"Файл отсутствует: {entry.filename}")
            if len(candidates) > 1:
                relative_paths = ", ".join(path.relative_to(root).as_posix() for path in candidates)
                if not entry.identical_copies_allowed:
                    raise FileLoadError(entry, f"Неоднозначный файл {entry.filename}: {relative_paths}")
            data = read_bytes(candidates[0], entry)
            for copy in candidates[1:]:
                if read_bytes(copy, entry) != data:
                    raise FileLoadError(entry, f"Неоднозначный файл {entry.filename}: {relative_paths}")
                skipped.append({"path": copy.relative_to(root).as_posix(), "reason": "Побайтово совпадающая копия"})
            files[entry] = (candidates[0].relative_to(root).as_posix(), data)
        except FileLoadError as exc:
            errors[entry] = exc
    return files, errors, skipped


def read_bytes(path, entry):
    try:
        with path.open("rb") as file:
            data = file.read(MAX_FILE_BYTES + 1)
    except OSError:
        raise FileLoadError(entry, f"Файл недоступен: {entry.filename}") from None
    if len(data) > MAX_FILE_BYTES:
        raise FileLoadError(entry, f"Размер превышает {MAX_FILE_BYTES} байт: {entry.filename}")
    return data


def load_files(process):
    inputs, errors, _ = inspect_files(process)
    if errors:
        raise next(iter(errors.values()))
    files = {entry: data for entry, (_, data) in inputs.items()}
    manifest = [
        {"file": path, "bytes": len(data), "sha256": hashlib.sha256(data).hexdigest()}
        for path, data in inputs.values()
    ]
    return files, {"files": manifest}


def normalize_date(value):
    text = str(value).strip()
    if len(text) == 8 and text.isascii() and text.isdecimal():
        return datetime.strptime(text, "%Y%m%d").date().isoformat()
    return datetime.fromisoformat(text).date().isoformat()
