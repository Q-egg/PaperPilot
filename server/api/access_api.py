"""Request identity and session tickets."""

from __future__ import annotations

import re
import secrets
from dataclasses import dataclass
from typing import Annotated
from urllib.parse import unquote

from fastapi import APIRouter, Depends, Header, HTTPException, Request
from fastapi.security import HTTPAuthorizationCredentials, HTTPBearer

from research_core.common.hash_utils import scope_digest as digest
from server.config import settings
from server.repositories import job_repository as jobs
from server.repositories.redis_repository import redis_sessions
from server.schemas import requests as models
from server.services.project_factory import open_project

router = APIRouter(prefix="/api")


security = HTTPBearer(auto_error=False)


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


def principal(
    request: Request,
    credential: Annotated[HTTPAuthorizationCredentials | None, Depends(security)],
    x_project: Annotated[str, Header(max_length=1024)] = "default",
):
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


@router.post("/access")
def issue_ticket(who: Who, credential: Annotated[HTTPAuthorizationCredentials, Depends(security)]):
    if credential.credentials.startswith("session-"):
        raise HTTPException(403, "请使用本机启动器。")
    ticket = secrets.token_hex(32)
    redis_sessions().set("paper:login:" + digest(ticket), who.user, ex=60)
    return {"ticket": ticket}


@router.post("/connect")
def exchange(body: models.Ticket):
    user = redis_sessions().getdel("paper:login:" + digest(body.ticket))
    if not user:
        raise HTTPException(401, "一次性登录链接已使用或过期。")
    token = "session-" + secrets.token_hex(32)
    redis_sessions().set("paper:browser:" + digest(token), user, ex=4 * 3600)
    return {"token": token}


@router.delete("/access")
def logout(who: Who, credential: Annotated[HTTPAuthorizationCredentials, Depends(security)]):
    redis_sessions().delete("paper:browser:" + digest(credential.credentials))
    return {"cleared": True}


@router.get("/me")
def profile(who: Who):
    return {
        "user": who.user,
        "project": who.project,
        "allow_live": settings().live and who.user != "verification",
    }
