import logging
import os
from typing import Annotated, Literal
from uuid import UUID

from fastapi import FastAPI, Header, HTTPException, Response
from pydantic import BaseModel, Field

PROCESS = os.environ["DEMO_PROCESS"]
LOG = logging.getLogger("uvicorn.error")
app = FastAPI(title=f"Имитация расчёта ({PROCESS})")


class FileSummary(BaseModel):
    rows: int = Field(ge=1)


class Calculation(BaseModel):
    run_id: UUID
    process_id: Literal["limits", "prudential"]
    files: list[FileSummary] = Field(min_length=1)
    simulate_failure: bool = False


class Result(BaseModel):
    run_id: UUID
    process_id: Literal["limits", "prudential"]
    mode: Literal["simulation"] = "simulation"
    processed_files: int
    processed_rows: int


@app.get("/health")
def health():
    return {"status": "ok"}


@app.post("/calculate", response_model=Result)
def calculate(body: Calculation, response: Response, x_run_id: Annotated[UUID, Header()]):
    if body.run_id != x_run_id or body.process_id != PROCESS:
        raise HTTPException(422, "Несогласованные параметры запуска")
    headers = {"X-Run-ID": str(x_run_id)}
    LOG.info("run_id=%s process=%s simulation failure=%s", x_run_id, PROCESS, body.simulate_failure)
    if body.simulate_failure:
        raise HTTPException(503, "Демонстрационный сбой", headers=headers)
    response.headers.update(headers)
    return Result(run_id=x_run_id, process_id=body.process_id,
                  processed_files=len(body.files), processed_rows=sum(f.rows for f in body.files))
