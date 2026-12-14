from fastapi import APIRouter, Request
from argoism.access_contracts import Checkpoint
from argoism.backups import backup_instance
from argoism.checkpoints import checkpoint
from argoism.dataset_routes import Authorization, Key
from argoism.run_contracts import Accept, RunConfirm, RunRequest
from argoism.runs import accept, approve_or_cancel, list_runs, run_status, submit

router = APIRouter(prefix="/api/v1")

@router.post("/workspaces/checkpoints")
def freeze(request: Request, body: Checkpoint, key: Key, authorization: Authorization = None):
    return checkpoint(request.app.state.ledger, authorization, key, body)

@router.post("/runs")
def new_run(request: Request, body: RunRequest, key: Key, authorization: Authorization = None):
    return submit(request.app.state.ledger, authorization, key, body)

@router.get("/runs")
def runs(request: Request, authorization: Authorization = None):
    return list_runs(request.app.state.ledger, authorization)

@router.post("/runs/{identifier}/confirm")
def approve(request: Request, identifier: str, body: RunConfirm, key: Key, authorization: Authorization = None):
    return approve_or_cancel(request.app.state.ledger, authorization, identifier, key, body)

@router.post("/runs/{identifier}/cancel")
def cancel(request: Request, identifier: str, key: Key, authorization: Authorization = None):
    return approve_or_cancel(request.app.state.ledger, authorization, identifier, key)

@router.get("/runs/{identifier}")
def status(request: Request, identifier: str, authorization: Authorization = None):
    return run_status(request.app.state.ledger, authorization, identifier, "status")

@router.get("/runs/{identifier}/logs")
def logs(request: Request, identifier: str, authorization: Authorization = None):
    return run_status(request.app.state.ledger, authorization, identifier, "logs")

@router.get("/runs/{identifier}/results")
def results(request: Request, identifier: str, authorization: Authorization = None):
    return run_status(request.app.state.ledger, authorization, identifier, "results")

@router.post("/runs/{identifier}/accept")
def decide(request: Request, identifier: str, body: Accept, key: Key, authorization: Authorization = None):
    return accept(request.app.state.ledger, authorization, identifier, key, body)

@router.post("/backups")
def backup(request: Request, key: Key, authorization: Authorization = None):
    return backup_instance(request.app.state.ledger, authorization, key)
