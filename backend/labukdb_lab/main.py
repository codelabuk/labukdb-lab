"""labukDB Lab: local API and web page. Listens on 127.0.0.1 only."""
import mimetypes
import re
import sqlite3
import time
import uuid
from concurrent.futures import ThreadPoolExecutor
from contextlib import asynccontextmanager
from typing import Literal

from fastapi import FastAPI, HTTPException
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel, Field
from starlette.middleware.trustedhost import TrustedHostMiddleware

from . import lab
from . import engine as lake
from .config import UI
from .store import init

# Windows can have wrong types in its registry, and browsers refuse scripts served as text.
for kind, ext in (("text/javascript", ".js"), ("text/javascript", ".mjs"), ("application/wasm", ".wasm"), ("text/css", ".css")):
    mimetypes.add_type(kind, ext)

jobs = {}
worker = ThreadPoolExecutor(1)


@asynccontextmanager
async def lifespan(_):
    init()
    yield
    worker.shutdown(wait=False, cancel_futures=True)
    lake.stop()


app = FastAPI(title="labukDB Lab", lifespan=lifespan)
# Refuses requests that reach this server through another site's DNS name.
app.add_middleware(TrustedHostMiddleware, allowed_hosts=["127.0.0.1", "localhost"])


class SizeIn(BaseModel):
    size: Literal["10k", "100k", "1m"]


class FuzzIn(BaseModel):
    count: int = Field(200, ge=10, le=2000)
    seed: int | None = None


class QueryIn(BaseModel):
    sql: str
    compare: bool = False


def busy_with(vid):
    return next((j for j in jobs.values() if j["video"] == vid and j["state"] in ("queued", "running")), None)


def enqueue(key, task, failed=lambda text: None):
    """Run slow work one at a time. `key` says what it is about, so the same thing is not started twice."""
    job = {"id": uuid.uuid4().hex[:12], "video": key, "state": "queued", "step": "Waiting for the previous task", "started": time.time()}
    jobs[job["id"]] = job

    def work():
        job.update(state="running", step="Starting")
        try:
            job.update(**task(lambda s: job.update(step=s)))
            job.update(state="done", step="Ready")
        except Exception as e:  # shown to the person, who can retry
            text = re.sub(r"\x1b\[[0-9;]*m", "", str(e)).removeprefix("ERROR: ")[:400]
            failed(text)
            job.update(state="failed", step=text)
    worker.submit(work)
    return job


@app.get("/api/jobs/{job_id}")
def job_state(job_id: str):
    return found(jobs.get(job_id), "Job")


def found(item, what):
    if not item:
        raise HTTPException(404, f"{what} not found")
    return item


@app.get("/api/lab")
def lab_page():
    return lab.look()


@app.post("/api/lab/check")
def lab_check():
    try:
        return {k: v for k, v in lab.check().items() if k != "results"}  # the rows of every answer stay on the server
    except lake.Trouble as e:
        raise HTTPException(503, f"labukDB is not available: {e}")


@app.post("/api/lab/bench")
def lab_bench(body: SizeIn):
    return busy_with("lab") or enqueue("lab", lambda report: lab.bench(body.size, report))


@app.post("/api/lab/fuzz")
def lab_fuzz(body: FuzzIn):
    return busy_with("fuzz") or enqueue("fuzz", lambda report: {"fuzz": lab.fuzz(body.count, body.seed, report)})


@app.post("/api/lab/query")
def try_query(body: QueryIn):
    if not 8 <= len(body.sql) <= 4000:
        raise HTTPException(422, "Write a SELECT query of up to 4,000 characters.")
    try:
        return lab.query(body.sql, body.compare)
    except lake.Trouble as e:
        raise HTTPException(503, f"labukDB is not available: {e}")
    except ValueError as e:
        raise HTTPException(422, str(e))


@app.post("/api/lab/trace")
def trace_query(body: QueryIn):
    if not 8 <= len(body.sql) <= 4000:
        raise HTTPException(422, "Write a SELECT query of up to 4,000 characters.")
    try:
        return lab.trace(body.sql)
    except lake.Trouble as e:
        raise HTTPException(503, f"labukDB is not available: {e}")
    except ValueError as e:
        raise HTTPException(422, str(e))


@app.delete("/api/lab/issues/{key}")
def clear_issue(key: str):
    lab.clear_issue(key)
    return {"ok": True}


@app.exception_handler(sqlite3.OperationalError)
async def db_busy(_, e):
    from fastapi.responses import JSONResponse
    return JSONResponse({"detail": f"Database error: {e}"}, 500)


if UI.exists():
    app.mount("/", StaticFiles(directory=UI, html=True), name="ui")
