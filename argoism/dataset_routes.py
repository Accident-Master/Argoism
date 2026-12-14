from typing import Annotated, Literal

from fastapi import APIRouter, Header, Query, Request
from starlette.concurrency import run_in_threadpool
from starlette.datastructures import UploadFile

from argoism.auth import identity
from argoism.contracts import ImportDataset, Tier
from argoism.core import Problem
from argoism.datasets import catalog, classification, describe, history, import_dataset, may_stage, stage

router = APIRouter(prefix="/api/v1")
Key = Annotated[str, Header(alias="Idempotency-Key", min_length=1, max_length=160)]
Authorization = Annotated[str | None, Header()]
MAX_UPLOAD = 16 * 1024 * 1024


def authorize_upload(ledger, authorization):
    with ledger.connection() as sql:
        may_stage(identity(sql, authorization))


@router.post("/uploads/stage")
async def upload(request: Request, key: Key, access_tier: Tier,
                 synthetic: Literal["true", "false"], authorization: Authorization = None):
    classification(access_tier)
    if any(
        len(request.query_params.getlist(field)) != 1 for field in ("access_tier", "synthetic")
    ):
        raise Problem(422, "INVALID_REQUEST", "Declare the upload classification once")
    ledger = request.app.state.ledger
    await run_in_threadpool(authorize_upload, ledger, authorization)
    length = request.headers.get("content-length", "")
    if not length.isascii() or not length.isdecimal() or len(length) > 9 or int(length) > MAX_UPLOAD + 4096:
        raise Problem(413, "UPLOAD_LIMIT", "Send a bounded multipart upload")
    if not request.headers.get("content-type", "").lower().startswith("multipart/form-data;"):
        raise Problem(415, "UNSUPPORTED_FORMAT", "Expected a multipart file upload")
    async with request.form(max_files=1, max_fields=0) as form:
        file = form.get("file")
        if not isinstance(file, UploadFile):
            raise Problem(422, "INVALID_REQUEST", "Provide a multipart file field")
        payload = await file.read(MAX_UPLOAD + 1)
        if len(payload) > MAX_UPLOAD:
            raise Problem(413, "UPLOAD_LIMIT", "The multipart file is too large")
        return await run_in_threadpool(stage, ledger, authorization, key, file.filename, payload, synthetic == "true")


@router.post("/datasets/import")
def import_file(request: Request, body: ImportDataset, key: Key, authorization: Authorization = None):
    return import_dataset(request.app.state.ledger, authorization, key, body)


@router.get("/datasets")
def search(request: Request, query: Annotated[str, Query(max_length=200)] = "",
           cursor: Annotated[int, Query(ge=0, le=1_000_000)] = 0, authorization: Authorization = None):
    return catalog(request.app.state.ledger, authorization, query, cursor)


@router.get("/snapshots/{snapshot_id}")
def snapshot(request: Request, snapshot_id: str, authorization: Authorization = None):
    return describe(request.app.state.ledger, authorization, snapshot_id)


@router.get("/datasets/{dataset_id}/versions")
def versions(request: Request, dataset_id: str, authorization: Authorization = None):
    return history(request.app.state.ledger, authorization, dataset_id)



@router.get("/snapshots/{snapshot_id}/table")
def table(request: Request, snapshot_id: str, authorization: Authorization = None,
          offset: Annotated[int, Query(ge=0)] = 0, limit: Annotated[int, Query(ge=1, le=512)] = 128,
          grant_id: str | None = None):
    from argoism.table_preview import table_preview
    return table_preview(request.app.state.ledger, authorization, snapshot_id, grant_id, offset, limit)
