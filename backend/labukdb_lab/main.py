"""labukDB Lab: local API and web page. Listens on 127.0.0.1 only."""
import mimetypes
import threading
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

from . import lab, watch
from . import engine as lake
from .config import UI, WATCH
from .store import init

# Windows can have wrong types in its registry, and browsers refuse scripts served as text.
for kind, ext in (("text/javascript", ".js"), ("text/javascript", ".mjs"), ("application/wasm", ".wasm"), ("text/css", ".css")):
    mimetypes.add_type(kind, ext)

jobs = {}
worker = ThreadPoolExecutor(1)
stopped = threading.Event()


def watching():
    """Every 20 seconds: is there a new build of labukDB to test? The test runs as a job, one at a time with the rest."""
    tried = set()
    while not stopped.wait(20):
        try:
            what = watch.due()
            key = (what, watch.installed(), lab.build())
            if what and key not in tried and not busy_with("auto"):
                tried.add(key)  # a run that fails is not tried again for the same build
                enqueue("auto", lambda report: {"report": watch.run_once(report)["at"]})
        except Exception as e:  # the watcher must not stop the Lab
            print(f"watch: {e}")


@asynccontextmanager
async def lifespan(_):
    init()
    if WATCH:
        threading.Thread(target=watching, name="watch", daemon=True).start()
    yield
    stopped.set()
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
    save: bool = False  # keep the findings as tests in tests/sql/found.slt


class AcceptIn(BaseModel):
    bench: Literal["10k", "100k", "1m"] | None = "100k"  # None: keep the baseline's benchmark times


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
    def work(report):
        found = lab.fuzz(body.count, body.seed, report)
        return {"fuzz": found | ({"saved": lab.save_found(found)} if body.save else {})}
    return busy_with("fuzz") or enqueue("fuzz", work)


@app.post("/api/lab/accept")
def lab_accept(body: AcceptIn):
    """Make this build the baseline. The same as `python -m labukdb_lab.test --bench 100k --update-baseline`."""
    return busy_with("lab") or enqueue("lab", lambda report: {"accept": lab.accept(body.bench, report)})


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
