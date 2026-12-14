from fastapi import APIRouter, Request

from argoism.cda import confirm, report, suggestions
from argoism.cda_contracts import Adoption, ComparisonAccess, ConfirmAlignment, SnapshotPair, SnapshotSelection, SubmitAnalysis
from argoism.cda_workflow import adopt, launch, start_access
from argoism.dataset_routes import Authorization, Key

router = APIRouter(prefix="/api/v1/cda")


@router.post("/access")
def access(request: Request, body: SnapshotSelection, key: Key, authorization: Authorization = None):
    return start_access(request.app.state.ledger, authorization, key, body)


@router.post("/suggest")
def suggest(request: Request, body: SnapshotPair, key: Key, authorization: Authorization = None):
    return suggestions(request.app.state.ledger, authorization, body)


@router.post("/alignments")
def align(request: Request, body: ConfirmAlignment, key: Key, authorization: Authorization = None):
    return confirm(request.app.state.ledger, authorization, key, body)


@router.get("/alignments/{identifier}/report")
def differences(request: Request, identifier: str, session_id: str, authority_grant_id: str, external_grant_id: str,
                authorization: Authorization = None):
    scope = ComparisonAccess(session_id=session_id, authority_grant_id=authority_grant_id, external_grant_id=external_grant_id)
    return report(request.app.state.ledger, authorization, identifier, scope)


@router.post("/alignments/{identifier}/changes")
def candidate(request: Request, identifier: str, body: Adoption, key: Key, authorization: Authorization = None):
    return adopt(request.app.state.ledger, authorization, key, identifier, body)


@router.post("/alignments/{identifier}/runs")
def run(request: Request, identifier: str, body: SubmitAnalysis, key: Key, authorization: Authorization = None):
    return launch(request.app.state.ledger, authorization, key, identifier, body)
