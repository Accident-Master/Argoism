from fastapi import APIRouter, Request

from argoism.dataset_routes import Authorization, Key
from argoism.research_structure import Structure, declare


router = APIRouter(prefix="/api/v1/research")


@router.post("/structures/{snapshot_id}")
def declare_structure(request: Request, snapshot_id: str, body: Structure, key: Key, authorization: Authorization = None):
    return declare(request.app.state.ledger, authorization, key, snapshot_id, body)


@router.post("/snapshots/{snapshot_id}/reconstruct")
def reconstruct(request: Request, snapshot_id: str, key: Key, authorization: Authorization = None):
    from argoism.research_changes import reconstruct
    return reconstruct(request.app.state.ledger,authorization,snapshot_id)


@router.get("/snapshots/{snapshot_id}/fields/{field}/lineage")
def field_lineage(request: Request, snapshot_id: str, field: str, authorization: Authorization = None):
    from argoism.research_lineage import lineage
    return lineage(request.app.state.ledger,authorization,snapshot_id,field)


@router.get("/snapshots/{snapshot_id}/impact")
def compare_impact(request: Request, snapshot_id: str, after: str, authorization: Authorization = None):
    from argoism.research_lineage import impact
    return impact(request.app.state.ledger,authorization,snapshot_id,after)


@router.get("/candidates")
def candidates(request: Request, authorization: Authorization = None):
    from argoism.research_changes import list_candidates
    return list_candidates(request.app.state.ledger,authorization)
