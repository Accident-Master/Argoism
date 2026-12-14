from typing import Annotated

from fastapi import APIRouter, Header, Query, Request
from pydantic import Field

from argoism.auth import identity, owner
from argoism.contracts import StrictModel
from argoism.dataset_routes import Key
from argoism.stata import configure, detect
from argoism.stata_analysis import StataAnalysis, launch, preview
from argoism.stata_dta import dictionary


router = APIRouter(prefix="/api/v1")
Authorization = Annotated[str | None, Header()]


class StataConfiguration(StrictModel):
    executable: str | None = Field(default=None, min_length=1, max_length=4096)


def local_settings(ledger, authorization):
    with ledger.connection() as sql:
        owner(identity(sql, authorization))


@router.get("/stata/environment")
def stata_environment(request: Request, authorization: Authorization = None):
    ledger = request.app.state.ledger
    local_settings(ledger, authorization)
    return detect(ledger)


@router.post("/stata/configuration")
def stata_configuration(request: Request, body: StataConfiguration, authorization: Authorization = None):
    ledger = request.app.state.ledger
    local_settings(ledger, authorization)
    configure(ledger, body.executable)
    return detect(ledger)


@router.post("/snapshots/{snapshot_id}/stata-dictionary")
def build_dictionary(request: Request, snapshot_id: str, authorization: Authorization = None):
    return dictionary(request.app.state.ledger, authorization, snapshot_id, build=True)


@router.get("/snapshots/{snapshot_id}/stata-dictionary")
def read_dictionary(request: Request, snapshot_id: str,
                    query: Annotated[str, Query(max_length=200)] = "", authorization: Authorization = None):
    return dictionary(request.app.state.ledger, authorization, snapshot_id, query=query)


@router.post("/stata/preview")
def stata_preview(request: Request, body: StataAnalysis, authorization: Authorization = None):
    return preview(request.app.state.ledger, authorization, body)


@router.post("/stata/runs")
def stata_run(request: Request, body: StataAnalysis, key: Key, authorization: Authorization = None):
    return launch(request.app.state.ledger, authorization, key, body)
