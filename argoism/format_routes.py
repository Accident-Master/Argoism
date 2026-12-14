from fastapi import APIRouter, Request, Response

from argoism.dataset_routes import Authorization, Key
from argoism.format_contracts import FormatConfirm, FormatSource


router = APIRouter(prefix="/api/v1/formats")


@router.post('/import/preview')
def import_preview(request: Request, body: FormatSource, key: Key, authorization: Authorization = None):
    from argoism.format_service import preview
    return preview(request.app.state.ledger, authorization, body)


@router.post('/import/confirm')
def import_confirm(request: Request, body: FormatConfirm, key: Key, authorization: Authorization = None):
    from argoism.format_service import confirm
    return confirm(request.app.state.ledger, authorization, key, body, before_commit=request.app.state.before_publish_commit)


@router.get('/snapshots/{snapshot_id}/original')
def original(request: Request, snapshot_id: str, authorization: Authorization = None):
    from argoism.format_service import export_snapshot
    return Response(export_snapshot(request.app.state.ledger, authorization, snapshot_id, 'original'),
                    media_type='application/octet-stream')


@router.get('/snapshots/{snapshot_id}/stata-verification')
def stata_verification(request: Request, snapshot_id: str, authorization: Authorization = None):
    from argoism.format_service import export_snapshot
    return export_snapshot(request.app.state.ledger, authorization, snapshot_id, 'verification')


@router.get('/snapshots/{snapshot_id}/rebuilt-dta')
def rebuilt_dta(request: Request, snapshot_id: str, authorization: Authorization = None):
    from argoism.format_service import export_snapshot
    return Response(export_snapshot(request.app.state.ledger, authorization, snapshot_id, 'rebuilt'),
                    media_type='application/octet-stream')
