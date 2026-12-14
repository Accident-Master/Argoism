from fastapi import APIRouter, Request, Response
from argoism.access import (create_delegate, create_grant, create_session, list_delegations, list_sessions,
                            prepare_input, read_view, rebind, revoke, workspace_status)
from argoism.access_contracts import Delegate, Grant, Prepare, Rebind, Session
from argoism.auth import identity
from argoism.dataset_routes import Authorization, Key

router = APIRouter(prefix="/api/v1")

@router.get("/identity")
def whoami(request: Request, authorization: Authorization = None):
    with request.app.state.ledger.connection() as sql:
        actor = identity(sql, authorization)
        return {"kind": actor.kind, "session_id": actor.session_id, "principal_id": actor.id}

@router.post("/sessions")
def session(request: Request, body: Session, key: Key, authorization: Authorization = None):
    return create_session(request.app.state.ledger, authorization, key, body)

@router.get("/sessions")
def sessions(request: Request, authorization: Authorization = None):
    return list_sessions(request.app.state.ledger, authorization)

@router.post("/sessions/{session_id}/bindings")
def bind(request: Request, session_id: str, body: Rebind, key: Key, authorization: Authorization = None):
    return rebind(request.app.state.ledger, authorization, key, session_id, body)

@router.post("/sessions/{session_id}/delegations")
def delegation(request: Request, session_id: str, body: Delegate, key: Key, authorization: Authorization = None):
    return create_delegate(request.app.state.ledger, authorization, key, session_id, body)

@router.get("/sessions/{session_id}/delegations")
def delegations(request: Request, session_id: str, authorization: Authorization = None):
    return list_delegations(request.app.state.ledger, authorization, session_id)

@router.post("/delegations/{identifier}/revoke")
def revoke_delegation(request: Request, identifier: str, key: Key, authorization: Authorization = None):
    return revoke(request.app.state.ledger, authorization, key, "delegation", identifier)

@router.post("/grants")
def grant(request: Request, body: Grant, key: Key, authorization: Authorization = None):
    return create_grant(request.app.state.ledger, authorization, key, body)

@router.post("/grants/{identifier}/revoke")
def revoke_grant(request: Request, identifier: str, key: Key, authorization: Authorization = None):
    return revoke(request.app.state.ledger, authorization, key, "grant", identifier)

@router.post("/inputs/prepare")
def prepare(request: Request, body: Prepare, key: Key, authorization: Authorization = None):
    return prepare_input(request.app.state.ledger, authorization, key, body)

@router.get("/inputs/{reference}/download")
def download(request: Request, reference: str, authorization: Authorization = None):
    payload, media = read_view(request.app.state.ledger, authorization, reference)
    return Response(payload, media_type=media)

@router.get("/workspaces/{identifier}/status")
def status(request: Request, identifier: str, authorization: Authorization = None):
    return workspace_status(request.app.state.ledger, authorization, identifier)

@router.post("/workspaces/{identifier}/reconcile")
def reconcile(request: Request, identifier: str, key: Key, authorization: Authorization = None):
    return workspace_status(request.app.state.ledger, authorization, identifier, key)
