import logging
import os
import time
from datetime import timedelta
from hashlib import sha256

from sqlalchemy import delete, func, select
from sqlalchemy.exc import SQLAlchemyError

from .db import Session
from .importer import parse_file, records_digest, store_tables, verify_tables
from .models import Attempt, Event, ImportUpload, Run
from .sources import CATALOG_GAPS, CSV_FORMAT, MANIFEST, FileLoadError, StepError, inspect_files

LOG = logging.getLogger("worker")
DEADLINE = int(os.getenv("RUN_DEADLINE_SECONDS", "90"))


class Expired(Exception):
    pass


def now(db):
    return db.scalar(select(func.clock_timestamp()))


def emit(db, run, kind, message, step=None, **details):
    db.add(Event(run_id=run.id, kind=kind, message=message, details=details,
                 step=step.step if step else None, attempt=step.attempt if step else None))


def finish(record, status, timestamp, error=None):
    record.status = status
    record.finished_at = timestamp
    record.duration_ms = (
        max(0, int((timestamp - record.started_at).total_seconds() * 1000))
        if record.started_at else None
    )
    record.error = error


def attempts(db, run):
    return db.scalars(select(Attempt).where(Attempt.run_id == run.id).order_by(Attempt.position, Attempt.attempt))


def finish_run(db, run, timestamp, error=None, interrupted=False):
    if run.uses_uploads:
        db.execute(delete(ImportUpload).where(ImportUpload.run_id == run.id))
    for step in attempts(db, run):
        if error and step.status == "running":
            finish(step, "failed", timestamp, error)
            emit(db, run, "step_failed", error, step)
        elif step.status == "pending":
            reason = "Запуск прерван" if error else "Шаг из прежней версии процесса"
            finish(step, "skipped", timestamp, reason)
            emit(db, run, "step_skipped", reason, step)
    if error:
        finish(run, "failed", timestamp, error)
        emit(db, run, "run_failed", error, interrupted=interrupted)
    else:
        finish(run, "succeeded", timestamp)
        emit(db, run, "run_succeeded", "Импорт завершён")


def claim():
    with Session.begin() as db:
        expired = db.scalars(
            select(Run).where(Run.full_validation.is_(False), Run.status == "running",
                              Run.deadline_at <= func.now())
            .order_by(Run.deadline_at).limit(20).with_for_update(skip_locked=True)
        ).all()
        for run in expired:
            finish_run(db, run, now(db), "Импорт прерван: истёк предельный срок выполнения", interrupted=True)
        run = db.scalar(
            select(Run).where(Run.full_validation.is_(False), Run.status == "pending")
            .order_by(Run.created_at, Run.id).limit(1).with_for_update(skip_locked=True)
        )
        if run is None:
            return None
        timestamp = now(db)
        step = next(step for step in attempts(db, run) if step.step == "load" and step.status == "pending")
        run.status = step.status = "running"
        run.started_at = step.started_at = timestamp
        run.deadline_at = timestamp + timedelta(seconds=DEADLINE)
        emit(db, run, "run_started", "Worker принял запуск")
        emit(db, run, "step_started", "Импорт начат", step)
        return run.id, run.process_id, (run.id, step.position, step.attempt), run.uses_uploads


def active(db, run_id):
    run = db.get(Run, run_id, with_for_update=True)
    if run.status != "running" or run.deadline_at <= now(db):
        raise Expired
    return run


def source_report(source):
    return {
        "path": source.path, "filename": source.filename, "input_path": None,
        "directions": source.directions, "logical_sources": source.logical_sources, "mapping": source.mapping,
        "sheet": source.sheet, "range": source.data_range, "column_count": source.width,
        "reading": ({"attributes_sheet": source.attributes_sheet} if source.sheet else CSV_FORMAT),
        "source_rows": None, "stored_rows": 0, "error": None, "coordinate": None,
    }


def inspect_uploads(run_id, process):
    with Session() as db:
        uploaded = dict(db.execute(select(ImportUpload.filename, ImportUpload.content)
                                  .where(ImportUpload.run_id == run_id)).tuples().all())
    inputs, failures = {}, {}
    for source in MANIFEST[process]:
        if source.filename in uploaded:
            inputs[source] = (source.filename, uploaded[source.filename])
        else:
            failures[source] = FileLoadError(source, f"Файл отсутствует: {source.filename}")
    return inputs, failures, []


def collect_tables(run_id, process, report, uses_uploads):
    inputs, failures, report["skipped_files"] = (
        inspect_uploads(run_id, process) if uses_uploads else inspect_files(process)
    )
    tables, details = [], {}
    for source, item in zip(MANIFEST[process], report["files"], strict=True):
        error = failures.get(source)
        if error is None:
            path, data = inputs[source]
            item["input_path"] = path
            try:
                table = parse_file(source, data)
                item["source_rows"] = len(table.rows)
                details[source.path] = {
                    **{key: item[key] for key in ("filename", "input_path", "logical_sources", "directions",
                                                   "mapping", "range", "reading")},
                    "file_sha256": sha256(data).hexdigest(),
                    "records_sha256": records_digest(table.rows),
                    "attributes": table.attributes,
                }
                tables.append(table)
            except FileLoadError as exc:
                error = exc
        if error:
            item.update(error=str(error), coordinate=error.coordinate)
    return tables, details


def execute(run_id, process, step_key, uses_uploads):
    report = {"files": [source_report(source) for source in MANIFEST[process]], "skipped_files": [],
              "catalog_gaps": CATALOG_GAPS if process != "prudential" else []}
    try:
        tables, details = collect_tables(run_id, process, report, uses_uploads)
        if len(tables) != len(report["files"]):
            raise StepError("Не удалось прочитать комплект. Проверьте диагностику по файлам.")
        with Session.begin() as db:
            run = active(db, run_id)
            counts = store_tables(db, run_id, tables, details)
            checks = verify_tables(db, run_id, tables)
            for item, check in zip(report["files"], checks["files"], strict=True):
                item["stored_rows"] = check["stored_rows"]
            timestamp = now(db)
            if run.deadline_at <= timestamp:
                raise Expired
            step = db.get(Attempt, step_key)
            step.result = {**counts, "import_report": report}
            finish(step, "succeeded", timestamp)
            emit(db, run, "step_succeeded", "Данные записаны и сверены с PostgreSQL", step, **counts)
            finish_run(db, run, timestamp)
    except Expired:
        return
    except Exception as exc:
        error = str(exc) if isinstance(exc, StepError) else "Не удалось записать данные в PostgreSQL"
        if not isinstance(exc, StepError):
            LOG.error("run_id=%s exception_type=%s", run_id, type(exc).__name__)
        for item in report["files"]:
            item["stored_rows"] = 0
            if isinstance(exc, FileLoadError) and exc.entry and item["path"] == exc.entry.path:
                item.update(error=str(exc), coordinate=exc.coordinate)
        try:
            with Session.begin() as db:
                run = active(db, run_id)
                step = db.get(Attempt, step_key)
                step.result = {"file_count": 0, "row_count": 0, "import_report": report}
                finish_run(db, run, now(db), error)
        except Expired:
            return


def main():
    logging.basicConfig(level=logging.INFO, format="%(levelname)s %(message)s")
    LOG.info("Worker готов импортировать данные")
    while True:
        try:
            job = claim()
            if job:
                execute(*job)
            else:
                time.sleep(0.35)
        except SQLAlchemyError:
            LOG.warning("Операция с PostgreSQL не выполнена, повтор через 2 секунды")
            time.sleep(2)


if __name__ == "__main__":
    main()
