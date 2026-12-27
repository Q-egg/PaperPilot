"""FastAPI assembly, middleware, health checks and application lifecycle."""
from __future__ import annotations

import asyncio
import logging
from contextlib import asynccontextmanager
from pathlib import Path
from threading import Event, Thread

from fastapi import FastAPI, Request
from fastapi.exceptions import RequestValidationError
from fastapi.responses import FileResponse, JSONResponse
from fastapi.staticfiles import StaticFiles
from pymysql import MySQLError
from redis import RedisError

from research_core.runtime.reliability import GatewayError, call
from research_core.workflow.retention import SWEEP_INTERVAL, sweep_projects

from . import demo
from .api import access_api, assistant_api, knowledge_api, memory_api, monitor_api, task_api
from .config import settings, tokens
from .repositories import job_repository as jobs
from .repositories import mysql_repository as db
from .repositories import vector_repository as vectors
from .repositories.library_repository import VectorUnavailable, backfill_samples, repair_due
from .repositories.redis_repository import redis_sessions

log = logging.getLogger(__name__)
STATIC = Path(__file__).resolve().parents[1] / "frontend" / "service"


def _repeat(stop, interval, fn):
    while not stop.is_set():
        try:
            fn()
        except Exception as exc:
            log.warning("%s deferred (%s)", fn.__name__, type(exc).__name__)
        stop.wait(interval)


@asynccontextmanager
async def lifespan(app):
    from .workers.task_worker import relay
    app.state.tokens = tokens()
    settings().root.mkdir(parents=True, exist_ok=True)
    await asyncio.to_thread(db.migrate)
    await asyncio.to_thread(backfill_samples)
    await asyncio.to_thread(demo.seed)
    stop = Event()
    threads = [Thread(target=_repeat, args=(stop, interval, operation), daemon=True)
                for interval, operation in ((.35, relay), (4., repair_due),
                                             (SWEEP_INTERVAL, lambda: sweep_projects(settings().root)))]
    for thread in threads:
        thread.start()
    try:
        yield
    finally:
        stop.set()
        for thread in threads:
            await asyncio.to_thread(thread.join, 3)


app = FastAPI(title="PaperPilot", version="2.0", lifespan=lifespan,
              docs_url="/docs", redoc_url=None)


def failure(code, message):
    return JSONResponse({"detail": message}, status_code=code)


@app.exception_handler(RequestValidationError)
async def invalid(request, exc):
    # Never include body values or credentials in a validation response.
    fields = [".".join(map(str, e["loc"])) for e in exc.errors()[:6]]
    return failure(422, "参数格式无效 · " + "、".join(fields))


@app.exception_handler(ValueError)
async def invalid_data(request, exc):
    return failure(422, str(exc)[:250])


@app.exception_handler(jobs.Conflict)
async def conflict(request, exc):
    return failure(409, str(exc))


@app.exception_handler(KeyError)
@app.exception_handler(jobs.NotFound)
@app.exception_handler(FileNotFoundError)
async def missing(request, exc):
    return failure(404, "该项目中未找到对应资源。")


@app.exception_handler(MySQLError)
@app.exception_handler(RedisError)
@app.exception_handler(VectorUnavailable)
async def dependency_error(request, exc):
    log.warning("Dependency unavailable (%s)", type(exc).__name__)
    return failure(503, "依赖暂不可用，请稍后再试。")


@app.exception_handler(GatewayError)
async def gateway_error(request, exc):
    return failure({"forbidden": 403, "invalid_request": 422, "throttled": 429,
                    "uncertain_write": 409}.get(exc.code, 503), str(exc))


@app.middleware("http")
async def limit_requests(request: Request, call_next):
    maximum = 26 * 1024 * 1024 if request.url.path.endswith("/upload") else 2 * 1024 * 1024
    length = request.headers.get("content-length")
    if length and (not length.isdigit() or int(length) > maximum):
        return failure(413, "请求超过大小限制。")
    response = await call_next(request)
    response.headers["X-Content-Type-Options"] = "nosniff"
    response.headers["Referrer-Policy"] = "no-referrer"
    response.headers["X-Frame-Options"] = "DENY"
    if request.url.path == "/":
        response.headers["Content-Security-Policy"] = (
            "default-src 'self'; style-src 'self' 'unsafe-inline'; img-src 'self' data: blob:; "
            "object-src 'none'; base-uri 'none'; frame-ancestors 'none'")
    if request.url.path.startswith("/api/"):
        response.headers["Cache-Control"] = "no-store"
    return response


@app.get("/", include_in_schema=False)
def home():
    return FileResponse(STATIC / "index.html", headers={"Cache-Control": "no-store"})


@app.get("/health/live")
def live():
    return {"status": "ok"}


@app.get("/health/ready")
def ready():
    mysql = db.one("SELECT DATABASE() AS db")["db"] == "paper"
    redis = bool(redis_sessions().ping())
    try:
        chroma = bool(call("database", "chroma", "health", lambda: vectors.client().heartbeat(), timeout=3))
    except Exception:
        chroma = False
    status = mysql and redis and chroma
    return JSONResponse({"status": "ok" if status else "degraded", "mysql": mysql,
                         "redis": redis, "chroma": chroma}, status_code=200 if status else 503)


for module in (access_api, assistant_api, memory_api, knowledge_api, task_api, monitor_api):
    app.include_router(module.router)
app.mount("/static", StaticFiles(directory=STATIC), name="static")
