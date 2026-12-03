from collections import Counter
from typing import Annotated
from uuid import UUID, uuid4

from fastapi import Depends, FastAPI, File, Form, HTTPException, Query, Response, UploadFile
from sqlalchemy import func, insert, or_, select, text
from sqlalchemy.exc import SQLAlchemyError
from sqlalchemy.orm import Session as DbSession

from .db import Session
from .models import Attempt, Event, ImportedFile, ImportUpload, Process, Run
from .schemas import (
    Accepted, Error, EventOut, Health, History, ImportAccepted, ImportDetail, ImportReport, ImportTarget, ProcessOut, RunDetail,
    RunIn, RunOut, Status, StepOut,
)
from .sources import CASE3_PROCESS, IMPORT_TARGETS, MANIFEST, MAX_FILE_BYTES

app = FastAPI(title="Импорт выгрузок кейса № 3", version="1.1.0")
NOT_FOUND = {404: {"model": Error}}


def session():
    with Session() as db:
        yield db


DB = Annotated[DbSession, Depends(session)]


def get_run(db: DbSession, run_id: UUID):
    run = db.get(Run, run_id)
    if run is None or run.full_validation:
        raise HTTPException(404, "Запуск не найден")
    return run


@app.get("/health", response_model=Health, responses={503: {"model": Health}})
def health(db: DB, response: Response):
    try:
        db.execute(text("SELECT 1"))
    except SQLAlchemyError:
        response.status_code = 503
        return Health(status="degraded", database="unavailable")
    return Health(status="ok", database="available")


@app.get("/api/v1/processes", response_model=list[ProcessOut])
def processes(db: DB):
    return db.scalars(select(Process).where(Process.id != CASE3_PROCESS).order_by(Process.id)).all()


def enqueue(db, process_id, uploads=None):
    process = db.get(Process, process_id)
    if process is None:
        raise HTTPException(404, "Процесс не найден")
    run_id = uuid4()
    db.add(Run(id=run_id, process_id=process.id, status="pending", uses_uploads=uploads is not None))
    db.flush()
    for position, step in enumerate(process.steps, 1):
        db.add(Attempt(run_id=run_id, position=position, step=step["id"], name=step["name"], status="pending"))
    db.add(Event(run_id=run_id, kind="run_queued", message="Запуск зарегистрирован", details={}))
    for upload in uploads or ():
        content = upload.file.read(MAX_FILE_BYTES + 1)
        if not content:
            raise HTTPException(422, f"Файл пуст: {upload.filename}")
        if len(content) > MAX_FILE_BYTES:
            raise HTTPException(413, f"Файл превышает лимит {MAX_FILE_BYTES // 1024**2} МиБ: {upload.filename}")
        db.execute(insert(ImportUpload).values(run_id=run_id, filename=upload.filename, content=content))
    db.commit()
    return run_id


@app.get("/api/imports/targets", response_model=list[ImportTarget])
def import_targets():
    return [
        ImportTarget(id=target, label=label, required_files=[source.filename for source in MANIFEST[target]],
                     max_file_bytes=MAX_FILE_BYTES)
        for target, label in IMPORT_TARGETS.items()
    ]


@app.get("/api/imports", response_model=list[RunOut])
def import_history(db: DB):
    return db.scalars(select(Run).where(
        Run.full_validation.is_(False), or_(Run.process_id == CASE3_PROCESS, Run.uses_uploads),
    ).order_by(Run.created_at.desc(), Run.id.desc()).limit(20)).all()


def validate_uploads(target, files):
    if target not in IMPORT_TARGETS:
        raise HTTPException(422, "Выберите направление импорта")
    required = {source.filename for source in MANIFEST[target]}
    counts = Counter(file.filename or "" for file in files)
    issues = (
        ("Отсутствуют файлы", required - counts.keys()),
        ("Файлы вне списка", counts.keys() - required),
        ("Повторяются имена", {name for name, count in counts.items() if count > 1}),
    )
    errors = [f"{label}: {', '.join(sorted(names))}" for label, names in issues if names]
    if errors:
        raise HTTPException(422, ". ".join(errors))


@app.post("/api/imports", status_code=202, response_model=ImportAccepted)
def create_import(
    db: DB,
    response: Response,
    target: Annotated[str | None, Form()] = None,
    files: Annotated[list[UploadFile] | None, File()] = None,
):
    if target is None and files is None:
        import_id = enqueue(db, CASE3_PROCESS)
    else:
        validate_uploads(target, files or [])
        import_id = enqueue(db, target, files)
    response.headers["Location"] = f"/api/imports/{import_id}"
    return ImportAccepted(import_id=import_id)


@app.get("/api/imports/{import_id}", response_model=ImportDetail, responses=NOT_FOUND)
def import_details(import_id: UUID, db: DB):
    run = db.get(Run, import_id, with_for_update={"read": True})
    if run is None or run.full_validation or (run.process_id != CASE3_PROCESS and not run.uses_uploads):
        raise HTTPException(404, "Импорт не найден")
    result = db.scalar(select(Attempt.result).where(Attempt.run_id == import_id, Attempt.position == 1, Attempt.attempt == 1))
    report = ImportReport.model_validate(result["import_report"]) if result and "import_report" in result else None
    counts = [file.source_rows for file in report.files] if report else []
    return ImportDetail(
        import_id=import_id, process_id=run.process_id, status=run.status, created_at=run.created_at, started_at=run.started_at,
        finished_at=run.finished_at, duration_ms=run.duration_ms, error=run.error, report=report,
        source_rows=sum(count for count in counts if count is not None) if report and None not in counts else None,
        stored_rows=sum(file.stored_rows for file in report.files) if report else 0,
    )


@app.post("/api/v1/runs", status_code=202, response_model=Accepted, responses=NOT_FOUND)
def create_run(body: RunIn, db: DB, response: Response):
    run_id = enqueue(db, body.process_id)
    response.headers["Location"] = f"/api/v1/runs/{run_id}"
    return Accepted(run_id=run_id)


@app.get("/api/v1/runs", response_model=History, responses=NOT_FOUND)
def history(
    db: DB,
    process_id: Annotated[str | None, Query(min_length=1, max_length=32)] = None,
    status: Status | None = None,
    limit: Annotated[int, Query(ge=1, le=100)] = 20,
    offset: Annotated[int, Query(ge=0, le=1_000_000)] = 0,
    has_imported_files: bool = False,
):
    if process_id is not None and db.get(Process, process_id) is None:
        raise HTTPException(404, "Процесс не найден")
    filters = [Run.full_validation.is_(False)]
    if process_id is not None:
        filters.append(Run.process_id == process_id)
    if status is not None:
        filters.append(Run.status == status)
    if has_imported_files:
        filters.append(select(ImportedFile.run_id).where(ImportedFile.run_id == Run.id).exists())
    total = db.scalar(select(func.count()).select_from(Run).where(*filters))
    items = db.scalars(
        select(Run).where(*filters).order_by(Run.created_at.desc(), Run.id.desc()).limit(limit).offset(offset)
    )
    return History(items=[RunOut.model_validate(run) for run in items], total=total, limit=limit, offset=offset)


@app.get("/api/v1/runs/{run_id}", response_model=RunDetail, responses=NOT_FOUND)
def run_details(run_id: UUID, db: DB):
    # A shared row lock keeps the run and its steps at the same transition.
    run = db.get(Run, run_id, with_for_update={"read": True})
    if run is None or run.full_validation:
        raise HTTPException(404, "Запуск не найден")
    steps = db.scalars(select(Attempt).where(Attempt.run_id == run_id).order_by(Attempt.position, Attempt.attempt))
    output = [StepOut.model_validate(step) for step in steps]
    report = None
    for step in output:
        if step.result:
            result = dict(step.result)
            result.pop("validation", None)
            if "import_report" in result:
                report = ImportReport.model_validate(result.pop("import_report"))
            step.result = result or None
    files = db.scalars(select(ImportedFile).where(ImportedFile.run_id == run_id).order_by(ImportedFile.path)).all()
    return RunDetail(**RunOut.model_validate(run).model_dump(), steps=output, imported_files=files, import_report=report)


@app.get("/api/v1/runs/{run_id}/events", response_model=list[EventOut], responses=NOT_FOUND)
def events(run_id: UUID, db: DB):
    get_run(db, run_id)
    return db.scalars(select(Event).where(Event.run_id == run_id).order_by(Event.id)).all()
