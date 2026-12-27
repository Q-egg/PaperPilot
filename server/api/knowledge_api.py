"""Upload, index, retrieve and remove project documents and assets."""

from __future__ import annotations

from pathlib import Path
from tempfile import NamedTemporaryFile

from fastapi import APIRouter, File, Form, HTTPException, UploadFile

from server.repositories import job_repository as jobs
from server.schemas import requests as models

from .access_api import Who

router = APIRouter(prefix="/api")


def _read(file, maximum):
    data = file.file.read(maximum + 1)
    if not data or len(data) > maximum:
        raise HTTPException(413, "文件为空或超过大小限制。")
    return data


@router.post("/knowledge/upload", status_code=201)
def upload(
    who: Who,
    file: UploadFile = File(),
    doc_id: str = Form(min_length=1, max_length=160),
    title: str | None = Form(None, max_length=512),
    doi: str | None = Form(None, max_length=180),
    year: int | None = Form(None, ge=1000, le=2999),
    author: str | None = Form(None, max_length=300),
):
    data = _read(file, 25 * 1024 * 1024)
    if not data.startswith(b"%PDF-"):
        raise HTTPException(422, "仅支持带文字层的 PDF。")
    library = who.stores(register=True).library
    with NamedTemporaryFile(suffix=".pdf") as stream:
        stream.write(data)
        stream.flush()
        try:
            return library.index_pdf(
                stream.name, doc_id=doc_id, title=title, doi=doi, year=year, authors=author
            )
        except (RuntimeError, ValueError) as exc:
            raise HTTPException(422, "PDF 解析失败，请检查文字层、加密状态或元数据。") from exc


@router.get("/knowledge")
def catalog(who: Who):
    return {"documents": who.stores().library.catalog()}


@router.delete("/knowledge")
def forget_document(doc_id: str, who: Who):
    if not who.stores(register=True).library.remove(doc_id):
        raise jobs.NotFound(doc_id)
    return {"deleted": doc_id}


@router.post("/knowledge/rebuild", status_code=202)
def rebuild(who: Who):
    return {"pending": who.stores(register=True).library.rebuild()}


@router.post("/knowledge/search")
def search(body: models.Search, who: Who):
    return who.stores().library.retrieve(body.query, body.limit, body.mode)


@router.post("/figures/upload", status_code=201)
def figure(who: Who, file: UploadFile = File(), caption: str = Form("", max_length=1000)):
    try:
        asset = who.open().figure(file.filename or "", _read(file, 25 * 1024 * 1024), caption)
    except (ValueError, OSError) as exc:
        raise HTTPException(422, "配图格式或尺寸不合法。") from exc
    return {"asset": Path(asset["path"]).name, "caption": asset["caption"]}
