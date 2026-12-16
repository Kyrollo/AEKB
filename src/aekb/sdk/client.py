"""Typed Python SDK (local service mode and HTTP /v1 mode) sharing AEKB core semantics."""

from __future__ import annotations

from typing import Any, Optional
import httpx

from aekb.config import AEKBSettings
from aekb.governance.services import ApprovalRequiredError, ProjectAccessDeniedError
from aekb.services.platform import AEKBPlatformService


class AEKBSDKError(RuntimeError):
    def __init__(self, code: str, message: str, status_code: int = 500) -> None:
        super().__init__(f"[{code}] {message}")
        self.code = code
        self.message = message
        self.status_code = status_code


class AEKBClient:
    """Typed Python SDK supporting local in-process core calls or versioned HTTP /v1 calls."""

    def __init__(
        self,
        base_url: Optional[str] = None,
        api_token: str = "",
        timeout: float = 15.0,
        service: Optional[AEKBPlatformService] = None,
    ) -> None:
        self.base_url = base_url.rstrip("/") if base_url else None
        self.timeout = timeout
        self._service = service or (AEKBPlatformService(AEKBSettings()) if self.base_url is None else None)
        headers = {"Authorization": f"Bearer {api_token}"} if api_token else {}
        self._http = httpx.Client(base_url=self.base_url, timeout=timeout, headers=headers) if self.base_url else None

    def close(self) -> None:
        if self._http is not None:
            self._http.close()

    def _handle_resp(self, resp: httpx.Response) -> dict[str, Any]:
        if resp.status_code < 400:
            return resp.json()
        data = resp.json() if resp.headers.get("content-type", "").startswith("application/json") else {"code": "HTTP_ERROR", "message": resp.text}
        code = data.get("code", "HTTP_ERROR")
        msg = data.get("message", resp.text)
        if code == "PROJECT_ACCESS_DENIED":
            raise ProjectAccessDeniedError(msg)
        if code == "APPROVAL_REQUIRED":
            raise ApprovalRequiredError(msg)
        raise AEKBSDKError(code, msg, resp.status_code)

    def search_engineering_knowledge(self, query: str, top_k: int = 8, mode: str = "hybrid", domain: Optional[str] = None) -> dict[str, Any]:
        if self._service is not None:
            return self._service.search_engineering_knowledge(query, top_k=top_k, mode=mode, domain=domain)
        assert self._http is not None
        return self._handle_resp(self._http.post("/v1/knowledge/search", json={"query": query, "top_k": top_k, "mode": mode, "domain": domain}))

    def register_project(self, project_id: str, project_name: str, scope_summary: str, repo_path: str) -> dict[str, Any]:
        if self._service is not None:
            return self._service.register_project(project_id, project_name, scope_summary, repo_path)
        assert self._http is not None
        return self._handle_resp(self._http.post("/v1/projects", json={"project_id": project_id, "project_name": project_name, "scope_summary": scope_summary, "repo_path": repo_path}))

    def get_project_engineering_context(self, project_id: str, caller_project_id: Optional[str] = None) -> dict[str, Any]:
        if self._service is not None:
            return self._service.get_project_engineering_context(project_id, caller_project_id=caller_project_id)
        assert self._http is not None
        headers = {"X-Caller-Project-ID": caller_project_id} if caller_project_id else {}
        return self._handle_resp(self._http.get(f"/v1/projects/{project_id}/context", headers=headers))

    def analyze_requirements(self, project_id: str, request_text: str) -> dict[str, Any]:
        if self._service is not None:
            return self._service.analyze_requirements(project_id, request_text)
        assert self._http is not None
        return self._handle_resp(self._http.post(f"/v1/projects/{project_id}/requirements/analyze", json={"request_text": request_text}))

    def design_system_architecture(self, project_id: str, requirement_ids: list[str]) -> dict[str, Any]:
        if self._service is not None:
            return self._service.design_system_architecture(project_id, requirement_ids)
        assert self._http is not None
        return self._handle_resp(self._http.post(f"/v1/projects/{project_id}/architecture/design", json={"requirement_ids": requirement_ids}))

    def create_project_plan(self, project_id: str, plan_id: str, content: str, scope: list[str], expected_files: list[str]) -> dict[str, Any]:
        if self._service is not None:
            return self._service.create_project_plan(project_id, plan_id, content, scope, expected_files)
        assert self._http is not None
        return self._handle_resp(self._http.post(f"/v1/projects/{project_id}/plans", json={"plan_id": plan_id, "content": content, "scope": scope, "expected_files": expected_files}))

    def submit_plan_for_approval(self, project_id: str, plan_id: str, version: Optional[int] = None) -> dict[str, Any]:
        if self._service is not None:
            return self._service.submit_plan_for_approval(project_id, plan_id, version)
        assert self._http is not None
        return self._handle_resp(self._http.post(f"/v1/projects/{project_id}/plans/{plan_id}/submit", params={"version": version} if version else None))

    def record_approval_decision(self, project_id: str, approval_id: str, decision: str, approver_reference: str) -> dict[str, Any]:
        if self._service is not None:
            return self._service.record_approval_decision(project_id, approval_id, decision, approver_reference)
        assert self._http is not None
        return self._handle_resp(self._http.post(f"/v1/projects/{project_id}/approvals/{approval_id}/decide", json={"decision": decision, "approver_reference": approver_reference}))

    def record_execution_result(self, project_id: str, change_id: str, approval_id: str, plan_id: str, files_changed: list[str], status: str) -> dict[str, Any]:
        if self._service is not None:
            return self._service.record_execution_result(project_id, change_id, approval_id, plan_id, files_changed, status)
        assert self._http is not None
        return self._handle_resp(self._http.post(f"/v1/projects/{project_id}/execution/record", json={"change_id": change_id, "approval_id": approval_id, "plan_id": plan_id, "files_changed": files_changed, "status": status}))

    # ---- W4 Concise Public Evidence & Runtime Health Surface ----
    def aekb_search_evidence(
        self,
        query: str,
        top_k: int = 6,
        mode: str = "hybrid",
        domain: Optional[str] = None,
        source_type: Optional[str] = None,
        author: Optional[str] = None,
        edition: Optional[str] = None,
    ) -> dict[str, Any]:
        if self._service is not None:
            return self._service.aekb_search_evidence(
                query=query,
                top_k=top_k,
                mode=mode,
                domain=domain,
                source_type=source_type,
                author=author,
                edition=edition,
            )
        assert self._http is not None
        return self._handle_resp(
            self._http.post(
                "/v1/evidence/search",
                json={
                    "query": query,
                    "top_k": top_k,
                    "mode": mode,
                    "domain": domain,
                    "source_type": source_type,
                    "author": author,
                    "edition": edition,
                },
            )
        )

    def aekb_get_source(self, source_id: str) -> dict[str, Any]:
        if self._service is not None:
            return self._service.aekb_get_source(source_id)
        assert self._http is not None
        return self._handle_resp(self._http.get(f"/v1/evidence/sources/{source_id}"))

    def aekb_get_passage(self, passage_id: str, context_window: int = 1) -> dict[str, Any]:
        if self._service is not None:
            return self._service.aekb_get_passage(passage_id, context_window=context_window)
        assert self._http is not None
        return self._handle_resp(
            self._http.get(f"/v1/evidence/passages/{passage_id}", params={"context_window": context_window})
        )

    def aekb_find_examples(
        self,
        topic: str,
        language: Optional[str] = None,
        domain: Optional[str] = None,
        top_k: int = 5,
    ) -> dict[str, Any]:
        if self._service is not None:
            return self._service.aekb_find_examples(topic=topic, language=language, domain=domain, top_k=top_k)
        assert self._http is not None
        return self._handle_resp(
            self._http.post(
                "/v1/evidence/examples",
                json={"topic": topic, "language": language, "domain": domain, "top_k": top_k},
            )
        )

    def aekb_get_related_evidence(self, target: str, top_k: int = 5) -> dict[str, Any]:
        if self._service is not None:
            return self._service.aekb_get_related_evidence(target=target, top_k=top_k)
        assert self._http is not None
        return self._handle_resp(self._http.post("/v1/evidence/related", json={"target": target, "top_k": top_k}))

    def aekb_check_evidence(
        self,
        claim: str,
        passage_ids: Optional[list[str]] = None,
        top_k: int = 5,
    ) -> dict[str, Any]:
        if self._service is not None:
            return self._service.aekb_check_evidence(claim=claim, passage_ids=passage_ids, top_k=top_k)
        assert self._http is not None
        return self._handle_resp(
            self._http.post("/v1/evidence/check", json={"claim": claim, "passage_ids": passage_ids, "top_k": top_k})
        )

    def aekb_health(self) -> dict[str, Any]:
        if self._service is not None:
            return self._service.aekb_health()
        assert self._http is not None
        return self._handle_resp(self._http.get("/v1/health/runtime"))
