"""Authenticated FastAPI surface for the same project and graph as the local client."""
from __future__ import annotations

import asyncio
from base64 import b64encode
from contextlib import asynccontextmanager
from dataclasses import dataclass
import logging
from pathlib import Path
import re
import secrets
from tempfile import NamedTemporaryFile
from threading import Event, Thread
from time import monotonic
from typing import Annotated, Literal
from urllib.parse import unquote

from fastapi import APIRouter, Depends, FastAPI, File, Form, Header, HTTPException, Request, Response, UploadFile
from fastapi.exceptions import RequestValidationError
from fastapi.responses import FileResponse, JSONResponse, StreamingResponse
from fastapi.staticfiles import StaticFiles
from fastapi.security import HTTPAuthorizationCredentials, HTTPBearer
from pymysql import MySQLError
from redis import RedisError

from orchestra._quality import digest
from orchestra.reliability import GatewayError, dashboard, resolve_write
from . import db, demo, jobs, models, tasks, vectors
from .config import settings, tokens
from .library import repair_due, VectorUnavailable
from .memory import redis_sessions
from .projects import open_project

log = logging.getLogger(__name__)
STATIC = Path(__file__).resolve().parents[1] / "frontend" / "service"
security = HTTPBearer(auto_error=False)


def _repeat(stop, interval, fn):
    while not stop.is_set():
        try:
            fn()
        except Exception as exc:
            log.warning("%s deferred (%s)", fn.__name__, type(exc).__name__)
        stop.wait(interval)


@asynccontextmanager
async def lifespan(app):
    from .worker import relay
    app.state.tokens = tokens()
    settings().root.mkdir(parents=True, exist_ok=True)
    await asyncio.to_thread(db.migrate)
    await asyncio.to_thread(demo.seed)
    stop = Event()
    threads = [Thread(target=_repeat, args=(stop, interval, operation), daemon=True)
               for interval, operation in ((.35, relay), (4., repair_due))]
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
api = APIRouter(prefix="/api")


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


@dataclass(frozen=True)
class Principal:
    user: str
    project: str

    @property
    def scope(self):
        return digest(self.user, self.project)

    def open(self, **kwargs):
        return open_project(self.user, self.project, **kwargs)

    def task(self, task_id):
        return jobs.state_for(self.scope, task_id)


def principal(request: Request, credential: Annotated[HTTPAuthorizationCredentials | None, Depends(security)],
              x_project: Annotated[str, Header(max_length=1024)] = "default"):
    x_project = unquote(x_project)
    if not re.fullmatch(r"[\w][\w.-]{0,95}", x_project):
        raise HTTPException(422, "项目标识无效。")
    if credential and credential.credentials.isascii():
        for user, expected in request.app.state.tokens.items():
            if secrets.compare_digest(expected, credential.credentials):
                return Principal(user, x_project)
        if re.fullmatch(r"session-[0-9a-f]{64}", credential.credentials):
            user = redis_sessions().get("paper:browser:" + digest(credential.credentials))
            if user in request.app.state.tokens:
                return Principal(user, x_project)
    raise HTTPException(401, "需要有效的工作台令牌。", headers={"WWW-Authenticate": "Bearer"})


Who = Annotated[Principal, Depends(principal)]


@api.post("/access")
def issue_ticket(who: Who, credential: Annotated[HTTPAuthorizationCredentials, Depends(security)]):
    if credential.credentials.startswith("session-"):
        raise HTTPException(403, "请使用本机启动器。")
    ticket = secrets.token_hex(32)
    redis_sessions().set("paper:login:" + digest(ticket), who.user, ex=60)
    return {"ticket": ticket}


@api.post("/connect")
def exchange(body: models.Ticket):
    user = redis_sessions().getdel("paper:login:" + digest(body.ticket))
    if not user:
        raise HTTPException(401, "一次性登录链接已使用或过期。")
    token = "session-" + secrets.token_hex(32)
    redis_sessions().set("paper:browser:" + digest(token), user, ex=4*3600)
    return {"token": token}


@api.delete("/access")
def logout(who: Who, credential: Annotated[HTTPAuthorizationCredentials, Depends(security)]):
    redis_sessions().delete("paper:browser:" + digest(credential.credentials))
    return {"cleared": True}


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
        from orchestra.reliability import call
        chroma = bool(call("database", "chroma", "health", lambda: vectors.client().heartbeat(), timeout=3))
    except Exception:
        chroma = False
    status = mysql and redis and chroma
    return JSONResponse({"status": "ok" if status else "degraded", "mysql": mysql,
                         "redis": redis, "chroma": chroma}, status_code=200 if status else 503)


@api.get("/me")
def profile(who: Who):
    return {"user": who.user, "project": who.project, "allow_live": settings().live and who.user != "verification"}


@api.post("/chat")
def chat(body: models.Chat, who: Who):
    if body.use_model and who.user == "verification":
        raise GatewayError("forbidden")
    if body.use_model:
        tasks.require_provider(body.confirm_cost)
    p = who.open(register=True, options={"max_cost": body.max_cost})
    return p.assistant(body.thread).preview(body.text, use_model=body.use_model)


@api.post("/chat/dispatch")
async def dispatch(body: models.ApplyRequest, who: Who):
    project = who.open(register=True)
    assistant = project.assistant(body.thread)
    proposal = await asyncio.to_thread(assistant.latest, body.version)
    if who.user == "verification" and proposal["intent"] in {"plot", "paper"}:
        raise GatewayError("forbidden")
    if proposal["intent"] == "paper":
        task = models.Task(thread=body.thread, version=body.version, task_id=body.task_id,
                           experimental_log=body.experimental_log, language=body.language,
                           confirm_cost=body.confirm_cost, approvals=["plan"])
        result, created = await asyncio.to_thread(tasks.submit, who.user, who.project, task,
                                                  proposal["request_id"])
        return JSONResponse(result, status_code=202 if created else 200)
    if proposal["intent"] == "section":
        project.stores.action = "edit"
        await asyncio.to_thread(assistant.stage_section, body.version, body.task_id, body.plan_version)
        return jobs.current(await asyncio.to_thread(who.task, body.task_id))
    if proposal["intent"] == "plot":
        tasks.require_provider(body.confirm_cost)
    if proposal["intent"] == "verify" and body.task_id:
        row = await asyncio.to_thread(who.task, body.task_id)
        project = who.open(provider=row["provider"])
        assistant = project.assistant(body.thread)
    result = await asyncio.to_thread(lambda: asyncio.run(assistant.execute(
        body.version, task=body.task_id, log=body.experimental_log, language=body.language)))
    for figure in result.get("figures", []):
        path = Path(figure.pop("path")).resolve()
        if not path.is_relative_to(project.root / "charts") or path.suffix != ".png":
            raise jobs.NotFound("chart")
        figure["png"] = b64encode(path.read_bytes()).decode("ascii")
    return result


@api.get("/sessions/{thread}")
def history(thread: models.Identifier, who: Who):
    version, turns = who.open().stores.sessions.read(thread)
    return {"version": version, "turns": turns}


@api.delete("/sessions/{thread}")
def forget(thread: models.Identifier, who: Who):
    who.open().assistant(thread).clear()
    return {"cleared": True}


@api.get("/memory")
def memories(who: Who, query: str | None = None, inactive: bool = False):
    memory = who.open().memory
    return {"memories": memory.search(query) if query else memory.list(include_inactive=inactive)}


@api.post("/memory", status_code=201)
def remember(body: models.NewMemory, who: Who):
    try:
        return who.open(register=True).memory.remember(**body.model_dump())
    except ValueError as exc:
        raise jobs.Conflict(str(exc)) from None


@api.patch("/memory/{key}")
def correct(key: models.Identifier, body: models.UpdateMemory, who: Who):
    try:
        return who.open(register=True).memory.correct(
            key, body.text, body.source, expected_version=body.version, source_version=body.source_version)
    except ValueError as exc:
        raise jobs.Conflict(str(exc)) from None


@api.delete("/memory/{key}")
def remove_memory(key: models.Identifier, version: models.Version, who: Who):
    if not who.open(register=True).memory.delete(key, expected_version=version):
        raise jobs.Conflict("不存在该记忆或版本不匹配。")
    return {"deleted": key}


def _read(file, maximum):
    data = file.file.read(maximum+1)
    if not data or len(data) > maximum:
        raise HTTPException(413, "文件为空或超过大小限制。")
    return data


@api.post("/knowledge/upload", status_code=201)
def upload(who: Who, file: UploadFile = File(), doc_id: str = Form(min_length=1, max_length=160),
           title: str | None = Form(None, max_length=512), doi: str | None = Form(None, max_length=180),
           year: int | None = Form(None, ge=1000, le=2999), author: str | None = Form(None, max_length=300)):
    data = _read(file, 25*1024*1024)
    if not data.startswith(b"%PDF-"):
        raise HTTPException(422, "仅支持带文字层的 PDF。")
    library = who.open(register=True).library
    with NamedTemporaryFile(suffix=".pdf") as stream:
        stream.write(data)
        stream.flush()
        try:
            return library.index_pdf(stream.name, doc_id=doc_id, title=title, doi=doi, year=year, authors=author)
        except (RuntimeError, ValueError) as exc:
            raise HTTPException(422, "PDF 解析失败，请检查文字层、加密状态或元数据。") from exc


@api.get("/knowledge")
def catalog(who: Who):
    return {"documents": who.open().library.catalog()}


@api.delete("/knowledge")
def forget_document(doc_id: str, who: Who):
    if not who.open(register=True).library.remove(doc_id):
        raise jobs.NotFound(doc_id)
    return {"deleted": doc_id}


@api.post("/knowledge/rebuild", status_code=202)
def rebuild(who: Who):
    return {"pending": who.open(register=True).library.rebuild()}


@api.post("/knowledge/search")
def search(body: models.Search, who: Who):
    return who.open().library.retrieve(body.query, body.limit, body.mode)


@api.post("/figures/upload", status_code=201)
def figure(who: Who, file: UploadFile = File(), caption: str = Form("", max_length=1000)):
    try:
        asset = who.open().figure(file.filename or "", _read(file, 25*1024*1024), caption)
    except (ValueError, OSError) as exc:
        raise HTTPException(422, "配图格式或尺寸不合法。") from exc
    return {"asset": Path(asset["path"]).name, "caption": asset["caption"]}


@api.get("/tasks")
def list_tasks(who: Who):
    return {"tasks": who.open().tasks()}


@api.post("/tasks")
def submit(body: models.Task, who: Who, response: Response,
           idempotency_key: Annotated[str | None, Header()] = None):
    result, created = tasks.submit(who.user, who.project, body, idempotency_key)
    response.status_code = 202 if created else 200
    return result


@api.get("/tasks/{task_id}")
def task(task_id: models.Identifier, who: Who):
    return jobs.current(who.task(task_id))


@api.get("/tasks/{task_id}/result")
def result(task_id: models.Identifier, who: Who):
    return tasks.result(who.task(task_id))


@api.get("/tasks/{task_id}/trace")
def trace(task_id: models.Identifier, who: Who):
    who.task(task_id)
    return who.open().trace(task_id)


@api.get("/dashboard")
def monitor(who: Who):
    p = who.open()
    return dashboard(p.root, who.user, who.project)


@api.get("/tasks/{task_id}/files/{name}")
def artifact(task_id: models.Identifier, name: Literal["draft", "tex", "bib", "log", "archive", "pdf"], who: Who):
    path = tasks.download(who.open(), who.task(task_id), name)
    return FileResponse(path, filename=task_id + "-" + name + path.suffix, media_type={
        "pdf": "application/pdf", "archive": "application/zip"}.get(name, "application/octet-stream"))


@api.post("/tasks/{task_id}/edit")
def edit(task_id: models.Identifier, body: models.Edit, who: Who):
    row = who.task(task_id)
    p = who.open(provider=row["provider"])
    return tasks.modify(p, task_id, "edit", body)


@api.post("/tasks/{task_id}/resolve")
def receipt(task_id: models.Identifier, body: models.Receipt, who: Who):
    if who.task(task_id)["status"] in jobs.ACTIVE:
        raise jobs.Conflict("请等待任务停止后核对。")
    resolve_write(settings().root, task_id, who.user, who.project, body.receipt, not_executed=True)
    return {"resolved": True}


@api.post("/tasks/{task_id}/{action}")
def control(task_id: models.Identifier, action: Literal["pause", "resume", "approve", "reject", "cancel"],
            body: models.Control, who: Who):
    row = who.task(task_id)
    p = who.open(provider=row["provider"])
    return tasks.modify(p, task_id, action, body)


def event_batch(scope, task_id, after):
    with db.transaction() as cur:
        cur.execute("SELECT status,job_id FROM paper_tasks WHERE scope=%s AND task_id=%s", (scope, task_id))
        task = cur.fetchone()
        if not task:
            raise jobs.NotFound(task_id)
        cur.execute("""SELECT id,kind,payload FROM paper_events WHERE job_id=%s AND id>%s
                    ORDER BY id LIMIT 100""", (task["job_id"], after))
        return list(cur.fetchall()), task["status"] not in jobs.ACTIVE


@api.get("/tasks/{task_id}/stream")
async def stream(task_id: models.Identifier, who: Who, request: Request,
                 last_event_id: Annotated[int, Header(ge=0, le=2**63-1)] = 0):
    batch = await asyncio.to_thread(event_batch, who.scope, task_id, last_event_id)

    async def send():
        rows, finished = batch
        last = last_event_id
        beat = monotonic()
        while not await request.is_disconnected():
            for row in rows:
                last = row["id"]
                yield f"id: {last}\nevent: {row['kind']}\ndata: {row['payload']}\n\n"
            if len(rows) < 100:
                if finished:
                    return
                if monotonic() - beat > 12:
                    yield ": keepalive\n\n"
                    beat = monotonic()
                await asyncio.sleep(.25)
            rows, finished = await asyncio.to_thread(event_batch, who.scope, task_id, last)

    return StreamingResponse(send(), media_type="text/event-stream",
                             headers={"Cache-Control": "no-cache", "X-Accel-Buffering": "no"})


app.include_router(api)
app.mount("/static", StaticFiles(directory=STATIC), name="static")
