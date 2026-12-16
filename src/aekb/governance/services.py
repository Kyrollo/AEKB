"""Project isolation, immutable plan versioning, and two-domain approval state machine."""

from __future__ import annotations

import fnmatch
import uuid
from typing import Any, Optional

from aekb.adapters.sqlite_platform import SQLitePlatformStore
from aekb.domain.models import (
    ApprovalRecord,
    ApprovalStatus,
    EngineeringChangeRecord,
    HonestStatus,
    PermissionDomain,
    PlanRecord,
    ProjectRecord,
    utc_now_iso,
)


class ProjectAccessDeniedError(PermissionError):
    """Raised when a project_id is unknown or cross-project access is attempted."""


class ApprovalRequiredError(PermissionError):
    """Raised when a target_workspace_mutation is attempted without a matching approved plan."""


ALLOWED_APPROVAL_TRANSITIONS: dict[ApprovalStatus, set[ApprovalStatus]] = {
    ApprovalStatus.DRAFT: {ApprovalStatus.ANALYSIS_COMPLETE, ApprovalStatus.READY_FOR_APPROVAL, ApprovalStatus.CANCELLED},
    ApprovalStatus.ANALYSIS_COMPLETE: {ApprovalStatus.READY_FOR_APPROVAL, ApprovalStatus.CANCELLED},
    ApprovalStatus.READY_FOR_APPROVAL: {
        ApprovalStatus.APPROVED,
        ApprovalStatus.REJECTED,
        ApprovalStatus.CHANGES_REQUESTED,
        ApprovalStatus.CANCELLED,
    },
    ApprovalStatus.APPROVED: {ApprovalStatus.EXECUTING, ApprovalStatus.BLOCKED, ApprovalStatus.CANCELLED},
    ApprovalStatus.EXECUTING: {ApprovalStatus.VERIFICATION_PENDING, ApprovalStatus.BLOCKED},
    ApprovalStatus.VERIFICATION_PENDING: {
        ApprovalStatus.COMPLETED,
        ApprovalStatus.BLOCKED,
        ApprovalStatus.CHANGES_REQUESTED,
    },
    ApprovalStatus.CHANGES_REQUESTED: {ApprovalStatus.READY_FOR_APPROVAL, ApprovalStatus.CANCELLED},
    ApprovalStatus.BLOCKED: {ApprovalStatus.READY_FOR_APPROVAL, ApprovalStatus.CANCELLED},
}


def _path_matches_scope(rel_path: str, scope_patterns: list[str]) -> bool:
    norm = rel_path.replace("\\", "/").lstrip("./")
    for pat in scope_patterns:
        p = pat.replace("\\", "/").lstrip("./")
        if p == "*" or p == "**" or norm == p or fnmatch.fnmatch(norm, p) or norm.startswith(p.rstrip("/") + "/"):
            return True
    return False


class ProjectGovernanceService:
    """Enforces project isolation, two-domain authorization, and immutable plan approval gates."""

    def __init__(self, store: SQLitePlatformStore) -> None:
        self.store = store

    def register_project(
        self,
        project_id: str,
        project_name: str,
        scope_summary: str,
        repo_path: str,
        classification: str = "private_project",
    ) -> ProjectRecord:
        rec = ProjectRecord(
            project_id=project_id,
            project_name=project_name,
            scope_summary=scope_summary,
            repository_uri_or_local_reference=repo_path,
            classification=classification,
        )
        saved = self.store.create_project(rec)
        self.store.record_audit(project_id, "system", "register_project", "project", project_id, "allowed")
        return saved

    def get_project_context(self, project_id: str, caller_project_id: Optional[str] = None) -> dict[str, Any]:
        if caller_project_id is not None and caller_project_id != project_id:
            self.store.record_audit(
                caller_project_id,
                "agent",
                "cross_project_read_attempt",
                "project",
                project_id,
                "denied",
            )
            raise ProjectAccessDeniedError("Access denied: cross-project context isolation enforced.")
        proj = self.store.get_project(project_id)
        if not proj:
            raise ProjectAccessDeniedError(f"Access denied or unknown project_id.")
        latest_plan = self.store.get_latest_plan_for_project(project_id)
        latest_approval = self.store.get_latest_approval(project_id, latest_plan.plan_id if latest_plan else None)
        return {
            "project": proj.model_dump(),
            "requirements": [r.model_dump() for r in self.store.list_requirements(project_id)],
            "latest_plan": latest_plan.model_dump() if latest_plan else None,
            "latest_approval": latest_approval.model_dump() if latest_approval else None,
            "adrs": [a.model_dump() for a in self.store.list_adrs(project_id)],
            "recent_test_runs": [t.model_dump() for t in self.store.list_test_runs(project_id)[:10]],
        }

    def create_plan(
        self,
        project_id: str,
        plan_id: str,
        content: str,
        scope: list[str],
        expected_files: list[str],
        exclusions: Optional[list[str]] = None,
        risks: Optional[list[str]] = None,
        test_strategy: Optional[dict[str, Any]] = None,
    ) -> PlanRecord:
        if not self.store.get_project(project_id):
            raise ProjectAccessDeniedError("Unknown project_id.")
        existing = self.store.get_plan(project_id, plan_id)
        next_ver = (existing.version + 1) if existing else 1
        plan = PlanRecord(
            plan_id=plan_id,
            project_id=project_id,
            version=next_ver,
            content=content,
            scope=scope,
            expected_files=expected_files,
            exclusions=exclusions or [],
            risks=risks or [],
            test_strategy=test_strategy or {},
            status=ApprovalStatus.DRAFT,
        )
        saved = self.store.save_plan(plan)
        self.store.record_audit(
            project_id,
            "agent",
            "create_project_plan",
            "plan",
            f"{plan.plan_id}@v{plan.version}",
            "allowed",
            {"permission_domain": PermissionDomain.PLATFORM_METADATA_WRITE.value, "plan_hash": plan.content_hash},
        )
        return saved

    def submit_for_approval(
        self,
        project_id: str,
        plan_id: str,
        version: Optional[int] = None,
        allowed_actions: Optional[list[str]] = None,
    ) -> ApprovalRecord:
        plan = self.store.get_plan(project_id, plan_id, version)
        if not plan:
            raise ProjectAccessDeniedError("Plan not found for project_id.")
        if plan.status not in (ApprovalStatus.DRAFT, ApprovalStatus.ANALYSIS_COMPLETE, ApprovalStatus.CHANGES_REQUESTED):
            raise ValueError(f"Cannot submit plan in status {plan.status.value}")

        plan.status = ApprovalStatus.READY_FOR_APPROVAL
        self.store.save_plan(plan)
        approval = ApprovalRecord(
            approval_id=f"APR-{uuid.uuid4().hex[:10].upper()}",
            project_id=project_id,
            plan_id=plan.plan_id,
            plan_version=plan.version,
            plan_hash=plan.content_hash,
            approved_scope=list(plan.expected_files or plan.scope),
            excluded_scope=list(plan.exclusions),
            allowed_actions=allowed_actions or ["write_in_scope_files", "run_local_tests", "record_execution_result"],
            restricted_actions=["modify_global_config", "force_push", "drop_database", "deploy_prod"],
            status=ApprovalStatus.READY_FOR_APPROVAL,
        )
        saved = self.store.save_approval(approval)
        self.store.record_audit(
            project_id,
            "agent",
            "submit_plan_for_approval",
            "approval",
            saved.approval_id,
            "ready_for_approval",
            {"plan_hash": plan.content_hash, "plan_version": plan.version},
        )
        return saved

    def record_approval_decision(
        self,
        project_id: str,
        approval_id: str,
        decision: ApprovalStatus,
        approver_reference: str,
    ) -> ApprovalRecord:
        if not approver_reference.strip():
            raise ValueError("approver_reference is required.")
        apr = self.store.get_approval_by_id(project_id, approval_id)
        if not apr:
            raise ProjectAccessDeniedError("Approval record not found for project_id.")
        if decision not in ALLOWED_APPROVAL_TRANSITIONS.get(apr.status, set()):
            raise ValueError(f"Invalid approval transition: {apr.status.value} -> {decision.value}")
        apr.status = decision
        apr.approver_reference = approver_reference
        apr.decided_at = utc_now_iso()
        self.store.save_approval(apr)

        plan = self.store.get_plan(project_id, apr.plan_id, apr.plan_version)
        if plan:
            plan.status = decision
            self.store.save_plan(plan)

        self.store.record_audit(
            project_id,
            approver_reference,
            "record_approval_decision",
            "approval",
            approval_id,
            decision.value,
            {"plan_hash": apr.plan_hash},
        )
        return apr

    def authorize_workspace_mutation(
        self,
        project_id: str,
        touched_files: Optional[list[str]] = None,
        action: str = "write_in_scope_files",
        expected_plan_hash: Optional[str] = None,
    ) -> ApprovalRecord:
        """Enforce target_workspace_mutation gate at runtime."""
        apr = self.store.get_latest_approval(project_id)
        if not apr or apr.status not in (ApprovalStatus.APPROVED, ApprovalStatus.EXECUTING):
            self.store.record_audit(
                project_id,
                "agent",
                "target_workspace_mutation",
                "approval_gate",
                apr.approval_id if apr else "none",
                "denied",
                {"reason": "no_active_approved_plan", "touched_files": touched_files or []},
            )
            raise ApprovalRequiredError(
                "Target workspace mutation denied: no active approved plan for this project."
            )

        if expected_plan_hash and apr.plan_hash != expected_plan_hash:
            self.store.record_audit(project_id, "agent", "target_workspace_mutation", "approval_gate", apr.approval_id, "denied", {"reason": "plan_hash_mismatch"})
            raise ApprovalRequiredError("Approval denied: plan_hash mismatch (plan was modified after approval).")

        if action in apr.restricted_actions or (apr.allowed_actions and action not in apr.allowed_actions):
            self.store.record_audit(project_id, "agent", "target_workspace_mutation", "approval_gate", apr.approval_id, "denied", {"reason": f"action_not_allowed:{action}"})
            raise ApprovalRequiredError(f"Action '{action}' is not authorized by approval {apr.approval_id}.")

        for fpath in touched_files or []:
            if _path_matches_scope(fpath, apr.excluded_scope):
                self.store.record_audit(project_id, "agent", "scope_drift_blocked", "file", fpath, "denied")
                raise ApprovalRequiredError(f"File '{fpath}' is explicitly excluded in approval {apr.approval_id}.")
            if apr.approved_scope and not _path_matches_scope(fpath, apr.approved_scope):
                self.store.record_audit(project_id, "agent", "scope_drift_blocked", "file", fpath, "denied")
                raise ApprovalRequiredError(
                    f"Scope drift: '{fpath}' is outside approved_scope {apr.approved_scope}. Call request_scope_change."
                )

        if apr.status == ApprovalStatus.APPROVED:
            apr.status = ApprovalStatus.EXECUTING
            self.store.save_approval(apr)
        return apr

    def analyze_change_scope(
        self, project_id: str, plan_id: str, touched_files: list[str]
    ) -> dict[str, Any]:
        plan = self.store.get_plan(project_id, plan_id)
        if not plan:
            raise ProjectAccessDeniedError("Plan not found for project_id.")
        allowed = plan.expected_files or plan.scope
        in_scope: list[str] = []
        drift: list[str] = []
        for f in touched_files:
            if _path_matches_scope(f, plan.exclusions) or (allowed and not _path_matches_scope(f, allowed)):
                drift.append(f)
            else:
                in_scope.append(f)
        return {
            "project_id": project_id,
            "plan_id": plan_id,
            "plan_version": plan.version,
            "in_scope": in_scope,
            "drift_files": drift,
            "requires_reapproval": len(drift) > 0,
        }

    def request_scope_change(
        self,
        project_id: str,
        plan_id: str,
        reason: str,
        new_files: list[str],
    ) -> PlanRecord:
        current = self.store.get_plan(project_id, plan_id)
        if not current:
            raise ProjectAccessDeniedError("Plan not found for project_id.")
        prev_apr = self.store.get_latest_approval(project_id, plan_id)
        if prev_apr and prev_apr.status in (ApprovalStatus.APPROVED, ApprovalStatus.EXECUTING):
            prev_apr.status = ApprovalStatus.BLOCKED
            self.store.save_approval(prev_apr)

        merged_files = sorted(set(current.expected_files) | set(new_files))
        new_plan = self.create_plan(
            project_id=project_id,
            plan_id=plan_id,
            content=f"{current.content}\n\n[Scope Change v{current.version + 1}]: {reason}",
            scope=sorted(set(current.scope) | set(new_files)),
            expected_files=merged_files,
            exclusions=current.exclusions,
            risks=current.risks,
            test_strategy=current.test_strategy,
        )
        self.store.record_audit(
            project_id,
            "agent",
            "request_scope_change",
            "plan",
            f"{plan_id}@v{new_plan.version}",
            "blocked_pending_reapproval",
            {"reason": reason, "new_files": new_files},
        )
        return new_plan

    def record_execution_result(
        self,
        project_id: str,
        change_id: str,
        approval_id: str,
        plan_id: str,
        files_changed: list[str],
        status: HonestStatus,
        baseline_commit: str = "",
        test_run_ids: Optional[list[str]] = None,
    ) -> EngineeringChangeRecord:
        apr = self.authorize_workspace_mutation(project_id, touched_files=files_changed)
        if apr.approval_id != approval_id:
            raise ApprovalRequiredError("approval_id does not match active approved plan.")
        rec = EngineeringChangeRecord(
            change_id=change_id,
            project_id=project_id,
            request_reference=plan_id,
            plan_id=plan_id,
            approval_id=approval_id,
            baseline_commit=baseline_commit,
            files_changed=files_changed,
            test_run_ids=test_run_ids or [],
            status=status.value,
        )
        return self.store.save_change(rec)
