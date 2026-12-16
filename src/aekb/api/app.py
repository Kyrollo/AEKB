"""Versioned FastAPI HTTP API (/v1) backed by the shared AEKBPlatformService."""

from __future__ import annotations

import hashlib
import json
import threading
import time
import uuid
from collections import deque
from contextlib import asynccontextmanager
from typing import Any, Optional

from fastapi import Depends, FastAPI, Header, HTTPException, Request, Response
from fastapi.middleware.gzip import GZipMiddleware
from fastapi.responses import JSONResponse
from pydantic import BaseModel, Field

from aekb import __version__ as AEKB_VERSION
from aekb.config import AEKBSettings
from aekb.domain.contracts import AEKBErrorContract
from aekb.governance.services import ApprovalRequiredError, ProjectAccessDeniedError
from aekb.services.platform import AEKBPlatformService


class SearchRequest(BaseModel):
    query: str
    top_k: int = 8
    mode: str = "hybrid"
    domain: Optional[str] = None
    source_type: Optional[str] = None
    include_non_primary: bool = False
    use_graph: bool = True


class ProjectCreateRequest(BaseModel):
    project_id: str
    project_name: str
    scope_summary: str
    repo_path: str


class AnalyzeReqRequest(BaseModel):
    request_text: str
    repo_context: Optional[dict[str, Any]] = None


class DesignArchRequest(BaseModel):
    requirement_ids: list[str] = Field(default_factory=list)
    constraints: Optional[dict[str, Any]] = None


class CompareOptionsRequest(BaseModel):
    question: str
    options: Optional[list[str]] = None
    constraints: Optional[dict[str, Any]] = None


class ADRCreateRequest(BaseModel):
    title: str
    context: str
    options: list[dict[str, Any]]
    decision: str
    rationale: str
    tradeoffs: list[str]
    risks: list[dict[str, str]]
    knowledge_sources: list[dict[str, str]]
    assumptions: Optional[list[str]] = None
    verification_plan: str = ""
    status: str = "proposed"
    approval_id: Optional[str] = None


class PlanCreateRequest(BaseModel):
    plan_id: str
    content: str
    scope: list[str]
    expected_files: list[str]
    exclusions: Optional[list[str]] = None
    risks: Optional[list[str]] = None
    test_strategy: Optional[dict[str, Any]] = None


class ApprovalDecisionRequest(BaseModel):
    decision: str
    approver_reference: str


class ExecutionResultRequest(BaseModel):
    change_id: str
    approval_id: str
    plan_id: str
    files_changed: list[str]
    status: str
    baseline_commit: str = ""
    test_run_ids: Optional[list[str]] = None


class ImpactRequest(BaseModel):
    repo_path: str
    changed_files: Optional[list[str]] = None
    diff_text: Optional[str] = None


class EvidenceSearchRequest(BaseModel):
    query: str
    top_k: int = 6
    mode: str = "hybrid"
    domain: Optional[str] = None
    source_type: Optional[str] = None
    author: Optional[str] = None
    edition: Optional[str] = None


class EvidenceExamplesRequest(BaseModel):
    topic: str
    language: Optional[str] = None
    domain: Optional[str] = None
    top_k: int = 5


class EvidenceRelatedRequest(BaseModel):
    target: str
    top_k: int = 5


class EvidenceCheckRequest(BaseModel):
    claim: str
    passage_ids: Optional[list[str]] = None
    top_k: int = 5


def create_app(
    service: Optional[AEKBPlatformService] = None,
    *,
    rate_limit_rpm: Optional[int] = None,
) -> FastAPI:
    svc = service or AEKBPlatformService(AEKBSettings())

    @asynccontextmanager
    async def lifespan(_app: FastAPI):
        yield
        for attr in ("store", "registry"):
            obj = getattr(svc, attr, None)
            close_fn = getattr(obj, "close", None)
            if callable(close_fn):
                try:
                    close_fn()
                except Exception:
                    pass

    app = FastAPI(title="AEKB Engineering Intelligence API", version="1.0.0", lifespan=lifespan)
    rpm_limit = svc.settings.api_rate_limit_rpm if rate_limit_rpm is None else int(rate_limit_rpm)
    rate_lock = threading.Lock()
    rate_windows: dict[str, deque[float]] = {}

    def verify_auth(authorization: Optional[str] = Header(default=None)) -> None:
        tok = svc.settings.api_token
        if tok:
            if not authorization or authorization != f"Bearer {tok}":
                raise HTTPException(status_code=401, detail="Invalid or missing bearer token.")

    @app.middleware("http")
    async def correlation_and_runtime_middleware(request: Request, call_next: Any) -> Any:
        cid = request.headers.get("X-Correlation-ID") or f"CORR-{uuid.uuid4().hex[:10]}"
        request.state.correlation_id = cid

        # Sliding-window rate limiting on /v1/* endpoints
        if rpm_limit > 0 and request.url.path.startswith("/v1/"):
            client_id = request.client.host if request.client else "local"
            now = time.monotonic()
            with rate_lock:
                win = rate_windows.setdefault(client_id, deque())
                cutoff = now - 60.0
                while win and win[0] < cutoff:
                    win.popleft()
                if len(win) >= rpm_limit:
                    err = AEKBErrorContract(
                        error_code="RATE_LIMITED",
                        message=f"Rate limit exceeded ({rpm_limit} requests/minute)",
                        recoverable=True,
                        category="rate_limit",
                        remediation_hint="Retry after 60 seconds.",
                    )
                    return JSONResponse(
                        status_code=429,
                        headers={"Retry-After": "60", "X-Correlation-ID": cid},
                        content=err.model_dump(),
                    )
                win.append(now)

        resp = await call_next(request)
        resp.headers["X-Correlation-ID"] = cid
        resp.headers["X-AEKB-Contract-Version"] = "1.0.0"

        if resp.status_code == 200 and (
            request.url.path.startswith("/v1/evidence/") or request.url.path == "/v1/capabilities"
        ):
            body = b"".join([chunk async for chunk in resp.body_iterator])
            etag = f'"{hashlib.sha256(body).hexdigest()[:16]}"'
            hdrs = {k: v for k, v in resp.headers.items() if k.lower() != "content-length"}
            hdrs["Cache-Control"] = "private, max-age=60"
            hdrs["ETag"] = etag
            hdrs["X-AEKB-Index-Version"] = svc.index_config.active_version
            hdrs["X-AEKB-Degraded"] = str(svc.index_config.degraded).lower()
            try:
                parsed = json.loads(body.decode("utf-8"))
                items = parsed.get("items") or []
                if items and isinstance(items, list):
                    ret_mode = (items[0].get("retrieval") or {}).get("retrieval_method")
                    if ret_mode:
                        hdrs["X-AEKB-Retrieval-Mode"] = str(ret_mode)
            except Exception:
                pass
            return Response(
                content=body,
                status_code=resp.status_code,
                headers=hdrs,
                media_type=resp.media_type,
            )
        return resp

    app.add_middleware(GZipMiddleware, minimum_size=512)

    @app.exception_handler(ProjectAccessDeniedError)
    async def _proj_denied(request: Request, exc: ProjectAccessDeniedError) -> JSONResponse:
        return JSONResponse(
            status_code=403,
            content={"code": "PROJECT_ACCESS_DENIED", "message": str(exc), "retryable": False, "correlation_id": getattr(request.state, "correlation_id", "")},
        )

    @app.exception_handler(ApprovalRequiredError)
    async def _approval_req(request: Request, exc: ApprovalRequiredError) -> JSONResponse:
        return JSONResponse(
            status_code=403,
            content={"code": "APPROVAL_REQUIRED", "message": str(exc), "retryable": False, "correlation_id": getattr(request.state, "correlation_id", "")},
        )

    @app.exception_handler(KeyError)
    async def _not_found(request: Request, exc: KeyError) -> JSONResponse:
        return JSONResponse(
            status_code=404,
            content={"code": "NOT_FOUND", "message": str(exc), "retryable": False, "correlation_id": getattr(request.state, "correlation_id", "")},
        )

    @app.exception_handler(ValueError)
    async def _bad_val(request: Request, exc: ValueError) -> JSONResponse:
        return JSONResponse(
            status_code=400,
            content={"code": "INVALID_INPUT", "message": str(exc), "retryable": False, "correlation_id": getattr(request.state, "correlation_id", "")},
        )

    @app.get("/health")
    def health() -> dict[str, str]:
        return {"status": "ok", "service": "aekb"}

    @app.get("/ready")
    def ready() -> dict[str, Any]:
        rh = svc.get_runtime_health()
        return {
            "status": "ready" if rh.status.value != "unavailable" else "not_ready",
            "search_db_exists": svc.index_config.search_db_path.exists(),
            "registry_db_exists": svc.settings.source_registry_db.exists(),
            "platform_db_exists": svc.index_config.runtime_db_path.exists(),
            "active_index": rh.active_index,
            "index_id": rh.index_id,
            "degraded": rh.degraded,
        }

    # Knowledge
    @app.post("/v1/knowledge/search", dependencies=[Depends(verify_auth)])
    def api_search(req: SearchRequest) -> dict[str, Any]:
        return svc.search_engineering_knowledge(**req.model_dump())

    @app.get("/v1/knowledge/sources", dependencies=[Depends(verify_auth)])
    def api_sources(query: Optional[str] = None, category: Optional[str] = None, limit: int = 20, offset: int = 0) -> dict[str, Any]:
        return svc.search_books_and_sources(query=query, category=category, limit=limit, offset=offset)

    @app.get("/v1/knowledge/sources/{source_id}", dependencies=[Depends(verify_auth)])
    def api_source_detail(source_id: str) -> dict[str, Any]:
        return svc.get_source_details(source_id)

    @app.get("/v1/knowledge/concepts/{knowledge_id_or_name}", dependencies=[Depends(verify_auth)])
    def api_concept(knowledge_id_or_name: str) -> dict[str, Any]:
        return svc.get_concept_details(knowledge_id_or_name)

    @app.get("/v1/knowledge/graph/{knowledge_id}", dependencies=[Depends(verify_auth)])
    def api_graph(knowledge_id: str, depth: int = 1) -> dict[str, Any]:
        return svc.get_related_concepts(knowledge_id, depth=depth)

    # W4 Evidence & Health Parity Endpoints
    @app.post("/v1/evidence/search", dependencies=[Depends(verify_auth)])
    def api_evidence_search(req: EvidenceSearchRequest) -> dict[str, Any]:
        return svc.aekb_search_evidence(**req.model_dump())

    @app.get("/v1/evidence/sources/{source_id}", dependencies=[Depends(verify_auth)])
    def api_evidence_source(source_id: str) -> dict[str, Any]:
        return svc.aekb_get_source(source_id)

    @app.get("/v1/evidence/passages/{passage_id}", dependencies=[Depends(verify_auth)])
    def api_evidence_passage(passage_id: str, context_window: int = 1) -> dict[str, Any]:
        return svc.aekb_get_passage(passage_id, context_window=context_window)

    @app.post("/v1/evidence/examples", dependencies=[Depends(verify_auth)])
    def api_evidence_examples(req: EvidenceExamplesRequest) -> dict[str, Any]:
        return svc.aekb_find_examples(**req.model_dump())

    @app.post("/v1/evidence/related", dependencies=[Depends(verify_auth)])
    def api_evidence_related(req: EvidenceRelatedRequest) -> dict[str, Any]:
        return svc.aekb_get_related_evidence(**req.model_dump())

    @app.post("/v1/evidence/check", dependencies=[Depends(verify_auth)])
    def api_evidence_check(req: EvidenceCheckRequest) -> dict[str, Any]:
        return svc.aekb_check_evidence(**req.model_dump())

    @app.get("/v1/health/runtime")
    def api_runtime_health() -> dict[str, Any]:
        return svc.aekb_health()

    @app.get("/v1/capabilities")
    def api_capabilities() -> dict[str, Any]:
        rh = svc.get_runtime_health()
        modes = ["bm25"]
        if rh.dense_available:
            modes = ["hybrid", "bm25", "semantic"]
        return {
            "contract_version": "1.0.0",
            "service_version": AEKB_VERSION,
            "active_index": rh.active_index,
            "index_id": rh.index_id,
            "degraded": rh.degraded,
            "supported_modes": modes,
            "fts_available": rh.fts_available,
            "dense_available": rh.dense_available,
            "auth_required": bool(svc.settings.api_token),
            "rate_limit_rpm": rpm_limit,
            "cache_headers_enabled": True,
        }

    # Projects, Reasoning & Governance
    @app.post("/v1/projects", dependencies=[Depends(verify_auth)])
    def api_register_project(req: ProjectCreateRequest) -> dict[str, Any]:
        return svc.register_project(**req.model_dump())

    @app.get("/v1/projects/{project_id}/context", dependencies=[Depends(verify_auth)])
    def api_project_context(project_id: str, x_caller_project_id: Optional[str] = Header(default=None)) -> dict[str, Any]:
        return svc.get_project_engineering_context(project_id, caller_project_id=x_caller_project_id)

    @app.post("/v1/projects/{project_id}/requirements/analyze", dependencies=[Depends(verify_auth)])
    def api_analyze_reqs(project_id: str, req: AnalyzeReqRequest) -> dict[str, Any]:
        return svc.analyze_requirements(project_id, req.request_text, req.repo_context)

    @app.post("/v1/projects/{project_id}/architecture/design", dependencies=[Depends(verify_auth)])
    def api_design_arch(project_id: str, req: DesignArchRequest) -> dict[str, Any]:
        return svc.design_system_architecture(project_id, req.requirement_ids, req.constraints)

    @app.post("/v1/projects/{project_id}/architecture/compare", dependencies=[Depends(verify_auth)])
    def api_compare(project_id: str, req: CompareOptionsRequest) -> dict[str, Any]:
        return svc.compare_architecture_options(project_id, req.question, req.options, req.constraints)

    @app.post("/v1/projects/{project_id}/adrs", dependencies=[Depends(verify_auth)])
    def api_create_adr(project_id: str, req: ADRCreateRequest) -> dict[str, Any]:
        return svc.create_architecture_decision_record(project_id, **req.model_dump())

    @app.post("/v1/projects/{project_id}/plans", dependencies=[Depends(verify_auth)])
    def api_create_plan(project_id: str, req: PlanCreateRequest) -> dict[str, Any]:
        return svc.create_project_plan(project_id, **req.model_dump())

    @app.post("/v1/projects/{project_id}/plans/{plan_id}/submit", dependencies=[Depends(verify_auth)])
    def api_submit_plan(project_id: str, plan_id: str, version: Optional[int] = None) -> dict[str, Any]:
        return svc.submit_plan_for_approval(project_id, plan_id, version)

    @app.post("/v1/projects/{project_id}/approvals/{approval_id}/decide", dependencies=[Depends(verify_auth)])
    def api_decide_approval(project_id: str, approval_id: str, req: ApprovalDecisionRequest) -> dict[str, Any]:
        return svc.record_approval_decision(project_id, approval_id, req.decision, req.approver_reference)

    @app.get("/v1/projects/{project_id}/approvals/latest", dependencies=[Depends(verify_auth)])
    def api_approval_status(project_id: str, plan_id: Optional[str] = None) -> dict[str, Any]:
        return svc.get_approval_status(project_id, plan_id)

    @app.post("/v1/projects/{project_id}/execution/record", dependencies=[Depends(verify_auth)])
    def api_record_exec(project_id: str, req: ExecutionResultRequest) -> dict[str, Any]:
        return svc.record_execution_result(project_id, **req.model_dump())

    @app.post("/v1/projects/{project_id}/impact", dependencies=[Depends(verify_auth)])
    def api_impact(project_id: str, req: ImpactRequest) -> dict[str, Any]:
        return svc.identify_affected_components(project_id, req.repo_path, req.changed_files, req.diff_text)

    return app
