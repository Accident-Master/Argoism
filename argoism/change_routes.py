from fastapi import APIRouter, Request

from argoism.change_contracts import Change, Confirm, Restore, RestoreChange
from argoism.changes import confirm_change, create_change, preview_change, review_candidate
from argoism.dataset_routes import Authorization, Key
from argoism import research_changes
from argoism.research_contracts import PublishScript, ScriptChange

router = APIRouter(prefix="/api/v1")


@router.get("/changes")
def candidates(request: Request, authorization: Authorization = None):
    return review_candidate(request.app.state.ledger, authorization)


@router.get("/changes/{change_id}")
def review(request: Request, change_id: str, authorization: Authorization = None):
    if research_changes.is_script(request.app.state.ledger,change_id):
        return research_changes.show(request.app.state.ledger,authorization,change_id)
    return review_candidate(request.app.state.ledger, authorization, change_id)


@router.post("/changes")
def create(request: Request, body: Change | ScriptChange, key: Key, authorization: Authorization = None):
    if isinstance(body,ScriptChange):
        return research_changes.create(request.app.state.ledger,authorization,key,body)
    return create_change(request.app.state.ledger, authorization, key, body)


@router.post("/changes/{change_id}/preview")
def preview(request: Request, change_id: str, key: Key, authorization: Authorization = None):
    if research_changes.is_script(request.app.state.ledger,change_id):
        return research_changes.preview(request.app.state.ledger,authorization,key,change_id)
    return preview_change(request.app.state.ledger, authorization, change_id, key)


@router.post("/changes/{change_id}/confirm")
def confirm(request: Request, change_id: str, body: Confirm | PublishScript, key: Key, authorization: Authorization = None):
    if research_changes.is_script(request.app.state.ledger,change_id):
        script_body = body if isinstance(body,PublishScript) else PublishScript.model_validate(body.model_dump())
        return research_changes.confirm(request.app.state.ledger,authorization,key,change_id,script_body,
                                        request.app.state.before_publish_commit)
    if isinstance(body,PublishScript):
        from argoism.core import Problem
        raise Problem(422,"INVALID_REQUEST","Supply the base snapshot for this change")
    return confirm_change(request.app.state.ledger, authorization, change_id, key, body,
                          request.app.state.before_publish_commit)


@router.post("/datasets/{dataset_id}/restore-candidate")
def restore(request: Request, dataset_id: str, body: Restore, key: Key, authorization: Authorization = None):
    change = RestoreChange(kind="restore_candidate", dataset_id=dataset_id, base_snapshot_id=body.current_base,
                           target_snapshot_id=body.target_snapshot_id, reason=body.reason)
    return create_change(request.app.state.ledger, authorization, key, change)
