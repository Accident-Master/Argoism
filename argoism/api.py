from contextlib import asynccontextmanager
from pathlib import Path
from typing import Annotated, Literal

from fastapi import FastAPI, Header, Request
from fastapi.exceptions import RequestValidationError
from fastapi.responses import JSONResponse
from fastapi.staticfiles import StaticFiles
from pydantic import Field

from argoism.auth import initialize, local_token, token_digest
from argoism.contracts import StrictModel
from argoism.core import Ledger, Problem, uid


class Init(StrictModel):
    space_name: str = Field(min_length=1, max_length=120)
    data_root: str = "data"
    workspace_root: str = "workspaces"
    profile: Literal["P-Public", "P-Secure"] = "P-Public"


Key = Annotated[str, Header(alias="Idempotency-Key", min_length=1, max_length=160)]
Authorization = Annotated[str | None, Header()]


def create_app(instance, *, before_publish_commit=None, node_pair=None, node_bind="127.0.0.1", node_port=8778):
    ledger = Ledger(instance)

    @asynccontextmanager
    async def lifespan(app):
        token = local_token(ledger.root)
        ledger.migrate()
        app.state.bootstrap_digest = token_digest(token)
        from argoism.runs import worker
        from argoism.node_channel import gateway
        with worker(ledger), gateway(ledger, node_pair, node_bind, node_port):
            from argoism.study_service import start_worker
            stop = start_worker(ledger) if not ledger.team else None
            from argoism.harness import start
            close = start(ledger) if not ledger.team else None
            from argoism.research_flow import start as research_start
            finish = research_start(ledger) if not ledger.team else None
            from argoism.r3_coordinator import start as r3_start
            finish_r3 = r3_start(ledger) if not ledger.team else None
            from argoism.r4_coordinator import start as r4_start
            finish_r4 = r4_start(ledger) if not ledger.team else None
            from argoism.r5_pilot import start as r5_start
            finish_r5 = r5_start(ledger) if not ledger.team else None
            from argoism.r61 import start as start61
            close61=start61(ledger) if not ledger.team else None
            from . import material62
            workspace=(app.state.owner64,app.state.workspace64) if hasattr(app.state,"owner64") else None
            end_paper=material62.start(ledger,workspace) if getattr(app.state,'native',None) else None
            try:
                yield
            finally:
                if end_paper:end_paper()
                if close61:close61()
                if finish_r5:
                    finish_r5()
                if finish_r4:
                    finish_r4()
                if finish_r3:
                    finish_r3()
                if finish:
                    finish()
                if close:
                    close()
                if stop:
                    stop()

    app = FastAPI(title="Argoism", lifespan=lifespan)
    @app.middleware("http")
    async def desktop_scope(request, next_handler):
        native=getattr(app.state,"native",None)
        origin=request.headers.get("origin")
        host=request.headers.get("host")
        if native:
            expected="127.0.0.1:"+str(native["port"])
            if host!=expected or (origin and origin!="http://"+expected) or request.headers.get("sec-fetch-site")=="cross-site":
                return JSONResponse({"message":"本机来源不匹配"},403)
        elif origin and origin!="http://"+host:
            return JSONResponse({"message":"来源不匹配"},403)
        res=await next_handler(request)
        if request.url.path.startswith("/api/"):
            res.headers["Cache-Control"]="no-store"
        if native:
            res.headers["Content-Security-Policy"]="frame-ancestors 'none'; frame-src 'none'; connect-src 'self'; object-src 'none'; base-uri 'none'"
        return res

    app.state.ledger = ledger
    app.state.before_publish_commit = before_publish_commit
    if not ledger.team:
        from argoism.live_contracts import LocalLiveBroker
        app.state.live = LocalLiveBroker(ledger.root)

    @app.exception_handler(Problem)
    def problem_response(request, error):
        location = getattr(error, "location", None)
        return JSONResponse(status_code=error.status,
                            content={"error_code": error.code, "message": str(error),
                                     "retryable": error.retryable, "next_action": error.next_action,
                                     "request_id": uid(), **({"location": location} if location else {})})

    if ledger.team:
        from argoism.postgres import connection_errors

        def temporarily_unavailable(request, error):
            return problem_response(request,Problem(503,"NODE_UNAVAILABLE","Team database unavailable",retryable=True))

        for error in connection_errors():
            app.add_exception_handler(error,temporarily_unavailable)

    @app.exception_handler(RequestValidationError)
    def validation_response(request, error):
        return problem_response(request, Problem(422, "INVALID_REQUEST", "Request validation failed"))

    @app.get("/api/v1/health")
    def health():
        if ledger.team:
            if ledger.offline.is_set():
                raise Problem(503,"NODE_UNAVAILABLE","Reconnecting to team database",retryable=True)
            with ledger.connection() as sql:
                sql.execute("SELECT 1 FROM alembic_version").fetchone()
        return {"status": "ready", "mode": "team" if ledger.team else "personal", "profile": "P-Public",
                "enabled_features": ["P0b-B1-CDA", "P0b-B2-DTA", "P0b-B2-STATA","P0b-B5-A0","J1","J3"], "disabled_features": ["J2", "P0c"],
                "disabled_profiles": ["P-Secure"], "disabled_access_tiers": ["A1", "A2", "A3"]}

    @app.post("/api/v1/spaces/init")
    def init(body: Init, key: Key, authorization: Authorization = None):
        if body.profile != "P-Public":
            raise Problem(403, "FEATURE_DISABLED_IN_PHASE", "P-Secure is disabled")
        if ledger.team:
            if not authorization or not authorization.startswith("Bearer ") or token_digest(authorization[7:])!=app.state.bootstrap_digest:
                raise Problem(401,"ACCESS_DENIED","Team initialization requires the local Owner")
        return initialize(ledger, app.state.bootstrap_digest, key, body.model_dump(), authorization)

    from argoism.dataset_routes import router as datasets_router
    app.include_router(datasets_router)
    from argoism.change_routes import router as changes_router
    app.include_router(changes_router)
    from argoism.access_routes import router as access_router
    app.include_router(access_router)
    from argoism.run_routes import router as run_router
    app.include_router(run_router)
    from argoism.cda_routes import router as cda_router
    app.include_router(cda_router)
    from argoism.stata_routes import router as stata_router
    app.include_router(stata_router)
    from argoism.format_routes import router as format_router
    app.include_router(format_router)
    from argoism.research_routes import router as research_router
    app.include_router(research_router)
    from argoism.mixed_routes import router as mixed_router
    app.include_router(mixed_router)
    from argoism.team import router as team_router
    from . import team63  # register scoped team intents
    app.include_router(team_router)
    from argoism.handoff import router as handoff_router
    app.include_router(handoff_router)
    if not ledger.team:
        from argoism.study_routes import router as studies
        app.include_router(studies)
        from argoism.harness_routes import router as harness
        app.include_router(harness)
        from argoism.research_v3 import router as v3
        app.include_router(v3)
        from argoism.r3_routes import router as r3
        app.include_router(r3)
        from argoism.r4_routes import router as r4
        app.include_router(r4)
        from argoism.r5_routes import router as r5
        from fastapi import Depends
        from .material62 import disclosure_guard
        app.include_router(r5,dependencies=[Depends(disclosure_guard)])
        from argoism.live_routes import router as live
        app.include_router(live)
        from .account62 import router as account_router
        app.include_router(account_router)
        from .material62 import router as paper
        app.include_router(paper)
        from argoism.r6 import router as research
        app.include_router(research)
    assets = Path(__file__).resolve().parents[1] / "frontend" / "dist"
    if (assets / "index.html").is_file():
        app.mount("/ui", StaticFiles(directory=assets, html=True), name="ui")
    return app
