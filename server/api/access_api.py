"""Request identity and session tickets."""

from __future__ import annotations

import re
import secrets
from dataclasses import dataclass
from typing import Annotated
from urllib.parse import unquote

from fastapi import APIRouter, Depends, Header, HTTPException, Request, Response
from fastapi.security import HTTPAuthorizationCredentials, HTTPBearer

from research_core.common.hash_utils import scope_digest as digest
from server.config import settings
from server.repositories import job_repository as jobs
from server.repositories.redis_repository import redis_sessions
from server.schemas import requests as models
from server.services.project_factory import open_project, open_stores

router = APIRouter(prefix="/api")


security = HTTPBearer(auto_error=False)
SESSION_TTL = 4 * 3600


def _cookie_name(request: Request) -> str:
    # Multiple local stacks may share a browser on different ports.
    return f"paperpilot-session-{request.url.port or 'default'}"


def _workbench_request(request: Request) -> bool:
    # Only the workbench's same-origin fetch requests may use browser credentials.
    if request.headers.get("x-paperpilot-client") != "workbench":
        return False
    origin = request.headers.get("origin")
    if (origin is not None and origin != str(request.base_url).rstrip("/")) or (
        request.headers.get("sec-fetch-site", "same-origin") != "same-origin"
    ):
        raise HTTPException(403, "请使用工作台原地址登录。")
    return True


def _credential(
    request: Request,
    bearer: Annotated[HTTPAuthorizationCredentials | None, Depends(security)],
) -> str:
    if bearer:
        return bearer.credentials
    if "authorization" not in request.headers and _workbench_request(request):
        value = request.cookies.get(_cookie_name(request), "")
        if re.fullmatch(r"session-[0-9a-f]{64}", value):
            return value
    raise HTTPException(401, "请重新运行 app.py 登录工作台。", headers={"WWW-Authenticate": "Bearer"})


Credential = Annotated[str, Depends(_credential)]


@dataclass(frozen=True)
class Principal:
    user: str
    project: str

    @property
    def scope(self):
        return digest(self.user, self.project)

    def open(self, **kwargs):
        return open_project(self.user, self.project, **kwargs)

    def stores(self, *, register=False):
        return open_stores(self.user, self.project, register=register)

    def task(self, task_id):
        return jobs.state_for(self.scope, task_id)


def principal(
    request: Request,
    credential: Credential,
    x_project: Annotated[str, Header(max_length=1024)] = "default",
):
    x_project = unquote(x_project)
    if not re.fullmatch(r"[\w][\w.-]{0,95}", x_project):
        raise HTTPException(422, "项目标识无效。")
    if credential.isascii():
        for user, expected in request.app.state.tokens.items():
            if secrets.compare_digest(expected, credential):
                return Principal(user, x_project)
        if re.fullmatch(r"session-[0-9a-f]{64}", credential):
            user = redis_sessions().get("paper:browser:" + digest(credential))
            if user in request.app.state.tokens:
                return Principal(user, x_project)
    raise HTTPException(401, "需要有效的工作台令牌。", headers={"WWW-Authenticate": "Bearer"})


Who = Annotated[Principal, Depends(principal)]


@router.post("/access")
def issue_ticket(who: Who, credential: Credential):
    if credential.startswith("session-"):
        raise HTTPException(403, "请使用本机启动器。")
    ticket = secrets.token_hex(32)
    redis_sessions().set("paper:login:" + digest(ticket), who.user, ex=60)
    return {"ticket": ticket}


@router.post("/connect")
def exchange(body: models.Ticket, request: Request, response: Response):
    browser = _workbench_request(request)
    user = redis_sessions().getdel("paper:login:" + digest(body.ticket))
    if user not in request.app.state.tokens:
        raise HTTPException(401, "一次性登录链接已使用或过期。")
    token = "session-" + secrets.token_hex(32)
    redis_sessions().set("paper:browser:" + digest(token), user, ex=SESSION_TTL)
    if browser:
        response.set_cookie(
            _cookie_name(request), token, max_age=SESSION_TTL, path="/api",
            httponly=True, samesite="strict", secure=request.url.scheme == "https",
        )
        return {"connected": True}
    return {"token": token}


@router.delete("/access")
def logout(who: Who, credential: Credential, request: Request, response: Response):
    redis_sessions().delete("paper:browser:" + digest(credential))
    if request.cookies.get(_cookie_name(request)) == credential:
        response.delete_cookie(_cookie_name(request), path="/api", httponly=True, samesite="strict")
    return {"cleared": True}


@router.get("/me")
def profile(who: Who):
    return {
        "user": who.user,
        "project": who.project,
        "allow_live": settings().live and who.user != "verification",
    }
