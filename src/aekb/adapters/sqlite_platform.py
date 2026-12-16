"""SQLite adapter for AEKB platform state: projects, plans, approvals, ADRs, changes, tests, evals, KG, and audit."""

from __future__ import annotations

import json
import sqlite3
import uuid
from pathlib import Path
from typing import Any, Optional

from aekb.domain.models import (
    ADRRecord,
    ApprovalRecord,
    ApprovalStatus,
    EngineeringChangeRecord,
    EvaluationRecord,
    KnowledgeObject,
    KnowledgeRelationship,
    PlanRecord,
    ProjectRecord,
    RelationshipType,
    RequirementRecord,
    TestRunRecord,
    utc_now_iso,
)

PLATFORM_SCHEMA_VERSION = 1

PLATFORM_SCHEMA_SQL = """
CREATE TABLE IF NOT EXISTS schema_migrations (
    version INTEGER PRIMARY KEY,
    applied_at TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS projects (
    project_id TEXT PRIMARY KEY,
    project_name TEXT NOT NULL,
    scope_summary TEXT NOT NULL,
    repository_uri_or_local_reference TEXT NOT NULL,
    classification TEXT NOT NULL,
    created_at TEXT NOT NULL,
    updated_at TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS requirements (
    requirement_id TEXT PRIMARY KEY,
    project_id TEXT NOT NULL,
    requirement_type TEXT NOT NULL,
    statement TEXT NOT NULL,
    priority TEXT NOT NULL,
    source TEXT NOT NULL,
    status TEXT NOT NULL,
    acceptance_criteria_json TEXT NOT NULL,
    assumptions_json TEXT NOT NULL,
    FOREIGN KEY (project_id) REFERENCES projects(project_id)
);

CREATE TABLE IF NOT EXISTS plans (
    plan_id TEXT NOT NULL,
    project_id TEXT NOT NULL,
    version INTEGER NOT NULL,
    content TEXT NOT NULL,
    content_hash TEXT NOT NULL,
    scope_json TEXT NOT NULL,
    expected_files_json TEXT NOT NULL,
    exclusions_json TEXT NOT NULL,
    risks_json TEXT NOT NULL,
    test_strategy_json TEXT NOT NULL,
    status TEXT NOT NULL,
    created_at TEXT NOT NULL,
    PRIMARY KEY (plan_id, version),
    FOREIGN KEY (project_id) REFERENCES projects(project_id)
);

CREATE TABLE IF NOT EXISTS approvals (
    approval_id TEXT PRIMARY KEY,
    project_id TEXT NOT NULL,
    plan_id TEXT NOT NULL,
    plan_version INTEGER NOT NULL,
    plan_hash TEXT NOT NULL,
    approved_scope_json TEXT NOT NULL,
    excluded_scope_json TEXT NOT NULL,
    allowed_actions_json TEXT NOT NULL,
    restricted_actions_json TEXT NOT NULL,
    status TEXT NOT NULL,
    approver_reference TEXT NOT NULL,
    created_at TEXT NOT NULL,
    decided_at TEXT,
    FOREIGN KEY (project_id) REFERENCES projects(project_id)
);

CREATE TABLE IF NOT EXISTS adrs (
    adr_id TEXT PRIMARY KEY,
    project_id TEXT NOT NULL,
    title TEXT NOT NULL,
    context TEXT NOT NULL,
    payload_json TEXT NOT NULL,
    status TEXT NOT NULL,
    created_at TEXT NOT NULL,
    FOREIGN KEY (project_id) REFERENCES projects(project_id)
);

CREATE TABLE IF NOT EXISTS engineering_changes (
    change_id TEXT PRIMARY KEY,
    project_id TEXT NOT NULL,
    plan_id TEXT NOT NULL,
    approval_id TEXT NOT NULL,
    payload_json TEXT NOT NULL,
    status TEXT NOT NULL,
    created_at TEXT NOT NULL,
    FOREIGN KEY (project_id) REFERENCES projects(project_id)
);

CREATE TABLE IF NOT EXISTS test_runs (
    test_run_id TEXT PRIMARY KEY,
    project_id TEXT NOT NULL,
    change_id TEXT NOT NULL,
    test_level TEXT NOT NULL,
    command TEXT NOT NULL,
    exit_code INTEGER NOT NULL,
    status TEXT NOT NULL,
    payload_json TEXT NOT NULL,
    started_at TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS evaluations (
    evaluation_id TEXT PRIMARY KEY,
    project_id TEXT NOT NULL,
    change_id TEXT NOT NULL,
    evaluation_type TEXT NOT NULL,
    status TEXT NOT NULL,
    payload_json TEXT NOT NULL,
    created_at TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS audit_events (
    audit_id TEXT PRIMARY KEY,
    project_id TEXT NOT NULL,
    actor TEXT NOT NULL,
    action TEXT NOT NULL,
    resource_type TEXT NOT NULL,
    resource_id TEXT NOT NULL,
    outcome TEXT NOT NULL,
    details_json TEXT NOT NULL,
    created_at TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS knowledge_objects (
    knowledge_id TEXT PRIMARY KEY,
    knowledge_type TEXT NOT NULL,
    name TEXT NOT NULL,
    domain TEXT NOT NULL,
    subdomain TEXT NOT NULL,
    quality_class TEXT NOT NULL,
    confidence REAL NOT NULL,
    payload_json TEXT NOT NULL,
    updated_at TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS knowledge_relationships (
    relationship_id TEXT PRIMARY KEY,
    from_knowledge_id TEXT NOT NULL,
    relationship_type TEXT NOT NULL,
    to_knowledge_id TEXT NOT NULL,
    confidence REAL NOT NULL,
    relationship_status TEXT NOT NULL,
    provenance_ids_json TEXT NOT NULL,
    rationale TEXT NOT NULL DEFAULT ''
);

CREATE TABLE IF NOT EXISTS pipeline_checkpoints (
    job_id TEXT NOT NULL,
    stage_name TEXT NOT NULL,
    item_key TEXT NOT NULL,
    status TEXT NOT NULL,
    details_json TEXT NOT NULL,
    updated_at TEXT NOT NULL,
    PRIMARY KEY (job_id, stage_name, item_key)
);

CREATE TABLE IF NOT EXISTS index_versions (
    index_version_id TEXT PRIMARY KEY,
    corpus_version TEXT NOT NULL,
    passage_count INTEGER NOT NULL,
    metrics_json TEXT NOT NULL,
    is_active INTEGER NOT NULL DEFAULT 0,
    snapshot_dir TEXT NOT NULL DEFAULT '',
    created_at TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS hook_dedup (
    dedup_key TEXT PRIMARY KEY,
    decision TEXT NOT NULL,
    reason TEXT NOT NULL,
    created_at TEXT NOT NULL
);

CREATE INDEX IF NOT EXISTS idx_req_project ON requirements(project_id);
CREATE INDEX IF NOT EXISTS idx_plan_project ON plans(project_id, plan_id);
CREATE INDEX IF NOT EXISTS idx_approval_project ON approvals(project_id, plan_id);
CREATE INDEX IF NOT EXISTS idx_adr_project ON adrs(project_id);
CREATE INDEX IF NOT EXISTS idx_test_project ON test_runs(project_id);
CREATE INDEX IF NOT EXISTS idx_audit_project ON audit_events(project_id);
CREATE INDEX IF NOT EXISTS idx_kg_rel_from ON knowledge_relationships(from_knowledge_id);
CREATE INDEX IF NOT EXISTS idx_kg_rel_to ON knowledge_relationships(to_knowledge_id);
"""


class SQLitePlatformStore:
    """Thread-safe SQLite store enforcing project-scoped queries for AEKB platform state."""

    def __init__(self, db_path: Path) -> None:
        self.db_path = Path(db_path)
        self.db_path.parent.mkdir(parents=True, exist_ok=True)
        self._init_db()

    def _connect(self) -> sqlite3.Connection:
        conn = sqlite3.connect(str(self.db_path), timeout=30.0)
        conn.row_factory = sqlite3.Row
        conn.execute("PRAGMA foreign_keys = ON;")
        conn.execute("PRAGMA journal_mode = WAL;")
        return conn

    def _init_db(self) -> None:
        conn = self._connect()
        try:
            with conn:
                conn.executescript(PLATFORM_SCHEMA_SQL)
                conn.execute(
                    "INSERT OR IGNORE INTO schema_migrations(version, applied_at) VALUES (?, ?)",
                    (PLATFORM_SCHEMA_VERSION, utc_now_iso()),
                )
        finally:
            conn.close()

    def create_project(self, project: ProjectRecord) -> ProjectRecord:
        with self._connect() as conn:
            conn.execute(
                """
                INSERT INTO projects(project_id, project_name, scope_summary,
                    repository_uri_or_local_reference, classification, created_at, updated_at)
                VALUES (?, ?, ?, ?, ?, ?, ?)
                ON CONFLICT(project_id) DO UPDATE SET
                    project_name = excluded.project_name,
                    scope_summary = excluded.scope_summary,
                    repository_uri_or_local_reference = excluded.repository_uri_or_local_reference,
                    classification = excluded.classification,
                    updated_at = excluded.updated_at
                """,
                (
                    project.project_id,
                    project.project_name,
                    project.scope_summary,
                    project.repository_uri_or_local_reference,
                    project.classification,
                    project.created_at,
                    utc_now_iso(),
                ),
            )
        return project

    def get_project(self, project_id: str) -> Optional[ProjectRecord]:
        with self._connect() as conn:
            row = conn.execute(
                "SELECT * FROM projects WHERE project_id = ?", (project_id,)
            ).fetchone()
        return ProjectRecord(**dict(row)) if row else None

    def find_project_by_path(self, repo_path: str) -> Optional[ProjectRecord]:
        norm = str(Path(repo_path).resolve()).lower()
        with self._connect() as conn:
            rows = conn.execute("SELECT * FROM projects").fetchall()
        for r in rows:
            ref = r["repository_uri_or_local_reference"]
            try:
                if str(Path(ref).resolve()).lower() == norm:
                    return ProjectRecord(**dict(r))
            except Exception:
                if ref.lower() == norm:
                    return ProjectRecord(**dict(r))
        return None

    def list_projects(self) -> list[ProjectRecord]:
        with self._connect() as conn:
            rows = conn.execute("SELECT * FROM projects ORDER BY updated_at DESC").fetchall()
        return [ProjectRecord(**dict(r)) for r in rows]

    def save_requirement(self, req: RequirementRecord) -> RequirementRecord:
        with self._connect() as conn:
            conn.execute(
                """
                INSERT INTO requirements(requirement_id, project_id, requirement_type, statement,
                    priority, source, status, acceptance_criteria_json, assumptions_json)
                VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)
                ON CONFLICT(requirement_id) DO UPDATE SET
                    requirement_type = excluded.requirement_type,
                    statement = excluded.statement,
                    priority = excluded.priority,
                    status = excluded.status,
                    acceptance_criteria_json = excluded.acceptance_criteria_json,
                    assumptions_json = excluded.assumptions_json
                """,
                (
                    req.requirement_id,
                    req.project_id,
                    req.requirement_type,
                    req.statement,
                    req.priority,
                    req.source,
                    req.status,
                    json.dumps(req.acceptance_criteria),
                    json.dumps(req.assumptions),
                ),
            )
        return req

    def list_requirements(self, project_id: str) -> list[RequirementRecord]:
        with self._connect() as conn:
            rows = conn.execute(
                "SELECT * FROM requirements WHERE project_id = ?", (project_id,)
            ).fetchall()
        return [
            RequirementRecord(
                requirement_id=r["requirement_id"],
                project_id=r["project_id"],
                requirement_type=r["requirement_type"],
                statement=r["statement"],
                priority=r["priority"],
                source=r["source"],
                status=r["status"],
                acceptance_criteria=json.loads(r["acceptance_criteria_json"]),
                assumptions=json.loads(r["assumptions_json"]),
            )
            for r in rows
        ]

    def save_plan(self, plan: PlanRecord) -> PlanRecord:
        with self._connect() as conn:
            conn.execute(
                """
                INSERT INTO plans(plan_id, project_id, version, content, content_hash,
                    scope_json, expected_files_json, exclusions_json, risks_json,
                    test_strategy_json, status, created_at)
                VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                ON CONFLICT(plan_id, version) DO UPDATE SET
                    content = excluded.content,
                    content_hash = excluded.content_hash,
                    scope_json = excluded.scope_json,
                    expected_files_json = excluded.expected_files_json,
                    exclusions_json = excluded.exclusions_json,
                    risks_json = excluded.risks_json,
                    test_strategy_json = excluded.test_strategy_json,
                    status = excluded.status
                """,
                (
                    plan.plan_id,
                    plan.project_id,
                    plan.version,
                    plan.content,
                    plan.content_hash,
                    json.dumps(plan.scope),
                    json.dumps(plan.expected_files),
                    json.dumps(plan.exclusions),
                    json.dumps(plan.risks),
                    json.dumps(plan.test_strategy),
                    plan.status.value,
                    plan.created_at,
                ),
            )
        return plan

    def get_plan(
        self, project_id: str, plan_id: str, version: Optional[int] = None
    ) -> Optional[PlanRecord]:
        with self._connect() as conn:
            if version is not None:
                row = conn.execute(
                    "SELECT * FROM plans WHERE project_id = ? AND plan_id = ? AND version = ?",
                    (project_id, plan_id, version),
                ).fetchone()
            else:
                row = conn.execute(
                    "SELECT * FROM plans WHERE project_id = ? AND plan_id = ? ORDER BY version DESC LIMIT 1",
                    (project_id, plan_id),
                ).fetchone()
        if not row:
            return None
        return PlanRecord(
            plan_id=row["plan_id"],
            project_id=row["project_id"],
            version=row["version"],
            content=row["content"],
            content_hash=row["content_hash"],
            scope=json.loads(row["scope_json"]),
            expected_files=json.loads(row["expected_files_json"]),
            exclusions=json.loads(row["exclusions_json"]),
            risks=json.loads(row["risks_json"]),
            test_strategy=json.loads(row["test_strategy_json"]),
            status=ApprovalStatus(row["status"]),
            created_at=row["created_at"],
        )

    def get_latest_plan_for_project(self, project_id: str) -> Optional[PlanRecord]:
        with self._connect() as conn:
            row = conn.execute(
                "SELECT * FROM plans WHERE project_id = ? ORDER BY created_at DESC, version DESC LIMIT 1",
                (project_id,),
            ).fetchone()
        if not row:
            return None
        return self.get_plan(project_id, row["plan_id"], row["version"])

    def save_approval(self, approval: ApprovalRecord) -> ApprovalRecord:
        with self._connect() as conn:
            conn.execute(
                """
                INSERT INTO approvals(approval_id, project_id, plan_id, plan_version, plan_hash,
                    approved_scope_json, excluded_scope_json, allowed_actions_json,
                    restricted_actions_json, status, approver_reference, created_at, decided_at)
                VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                ON CONFLICT(approval_id) DO UPDATE SET
                    status = excluded.status,
                    approver_reference = excluded.approver_reference,
                    decided_at = excluded.decided_at
                """,
                (
                    approval.approval_id,
                    approval.project_id,
                    approval.plan_id,
                    approval.plan_version,
                    approval.plan_hash,
                    json.dumps(approval.approved_scope),
                    json.dumps(approval.excluded_scope),
                    json.dumps(approval.allowed_actions),
                    json.dumps(approval.restricted_actions),
                    approval.status.value,
                    approval.approver_reference,
                    approval.created_at,
                    approval.decided_at,
                ),
            )
        return approval

    def get_approval_by_id(self, project_id: str, approval_id: str) -> Optional[ApprovalRecord]:
        with self._connect() as conn:
            row = conn.execute(
                "SELECT * FROM approvals WHERE project_id = ? AND approval_id = ?",
                (project_id, approval_id),
            ).fetchone()
        return self._row_to_approval(row) if row else None

    def get_latest_approval(
        self, project_id: str, plan_id: Optional[str] = None
    ) -> Optional[ApprovalRecord]:
        with self._connect() as conn:
            if plan_id:
                row = conn.execute(
                    """
                    SELECT * FROM approvals
                    WHERE project_id = ? AND plan_id = ?
                    ORDER BY plan_version DESC, created_at DESC LIMIT 1
                    """,
                    (project_id, plan_id),
                ).fetchone()
            else:
                row = conn.execute(
                    """
                    SELECT * FROM approvals
                    WHERE project_id = ?
                    ORDER BY created_at DESC LIMIT 1
                    """,
                    (project_id,),
                ).fetchone()
        return self._row_to_approval(row) if row else None

    def _row_to_approval(self, row: sqlite3.Row) -> ApprovalRecord:
        return ApprovalRecord(
            approval_id=row["approval_id"],
            project_id=row["project_id"],
            plan_id=row["plan_id"],
            plan_version=row["plan_version"],
            plan_hash=row["plan_hash"],
            approved_scope=json.loads(row["approved_scope_json"]),
            excluded_scope=json.loads(row["excluded_scope_json"]),
            allowed_actions=json.loads(row["allowed_actions_json"]),
            restricted_actions=json.loads(row["restricted_actions_json"]),
            status=ApprovalStatus(row["status"]),
            approver_reference=row["approver_reference"],
            created_at=row["created_at"],
            decided_at=row["decided_at"],
        )

    def save_adr(self, adr: ADRRecord) -> ADRRecord:
        with self._connect() as conn:
            conn.execute(
                """
                INSERT INTO adrs(adr_id, project_id, title, context, payload_json, status, created_at)
                VALUES (?, ?, ?, ?, ?, ?, ?)
                ON CONFLICT(adr_id) DO UPDATE SET
                    title = excluded.title,
                    context = excluded.context,
                    payload_json = excluded.payload_json,
                    status = excluded.status
                """,
                (
                    adr.adr_id,
                    adr.project_id,
                    adr.title,
                    adr.context,
                    adr.model_dump_json(),
                    adr.status.value,
                    adr.created_at,
                ),
            )
        return adr

    def list_adrs(self, project_id: str) -> list[ADRRecord]:
        with self._connect() as conn:
            rows = conn.execute(
                "SELECT payload_json FROM adrs WHERE project_id = ? ORDER BY created_at DESC",
                (project_id,),
            ).fetchall()
        return [ADRRecord.model_validate_json(r["payload_json"]) for r in rows]

    def save_change(self, change: EngineeringChangeRecord) -> EngineeringChangeRecord:
        with self._connect() as conn:
            conn.execute(
                """
                INSERT INTO engineering_changes(change_id, project_id, plan_id, approval_id,
                    payload_json, status, created_at)
                VALUES (?, ?, ?, ?, ?, ?, ?)
                ON CONFLICT(change_id) DO UPDATE SET
                    payload_json = excluded.payload_json,
                    status = excluded.status
                """,
                (
                    change.change_id,
                    change.project_id,
                    change.plan_id,
                    change.approval_id,
                    change.model_dump_json(),
                    change.status,
                    change.created_at,
                ),
            )
        return change

    def list_changes(self, project_id: str) -> list[EngineeringChangeRecord]:
        with self._connect() as conn:
            rows = conn.execute(
                "SELECT payload_json FROM engineering_changes WHERE project_id = ? ORDER BY created_at DESC",
                (project_id,),
            ).fetchall()
        return [EngineeringChangeRecord.model_validate_json(r["payload_json"]) for r in rows]

    def save_test_run(self, run: TestRunRecord) -> TestRunRecord:
        with self._connect() as conn:
            conn.execute(
                """
                INSERT INTO test_runs(test_run_id, project_id, change_id, test_level,
                    command, exit_code, status, payload_json, started_at)
                VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)
                ON CONFLICT(test_run_id) DO UPDATE SET
                    exit_code = excluded.exit_code,
                    status = excluded.status,
                    payload_json = excluded.payload_json
                """,
                (
                    run.test_run_id,
                    run.project_id,
                    run.change_id,
                    run.test_level,
                    run.command,
                    run.exit_code,
                    run.status.value,
                    run.model_dump_json(),
                    run.started_at,
                ),
            )
        return run

    def list_test_runs(self, project_id: str) -> list[TestRunRecord]:
        with self._connect() as conn:
            rows = conn.execute(
                "SELECT payload_json FROM test_runs WHERE project_id = ? ORDER BY started_at DESC",
                (project_id,),
            ).fetchall()
        return [TestRunRecord.model_validate_json(r["payload_json"]) for r in rows]

    def save_evaluation(self, ev: EvaluationRecord) -> EvaluationRecord:
        with self._connect() as conn:
            conn.execute(
                """
                INSERT INTO evaluations(evaluation_id, project_id, change_id, evaluation_type,
                    status, payload_json, created_at)
                VALUES (?, ?, ?, ?, ?, ?, ?)
                ON CONFLICT(evaluation_id) DO UPDATE SET
                    status = excluded.status,
                    payload_json = excluded.payload_json
                """,
                (
                    ev.evaluation_id,
                    ev.project_id,
                    ev.change_id,
                    ev.evaluation_type,
                    ev.status.value,
                    ev.model_dump_json(),
                    ev.created_at,
                ),
            )
        return ev

    def list_evaluations(self, project_id: str) -> list[EvaluationRecord]:
        with self._connect() as conn:
            rows = conn.execute(
                "SELECT payload_json FROM evaluations WHERE project_id = ? ORDER BY created_at DESC",
                (project_id,),
            ).fetchall()
        return [EvaluationRecord.model_validate_json(r["payload_json"]) for r in rows]

    def record_audit(
        self,
        project_id: str,
        actor: str,
        action: str,
        resource_type: str,
        resource_id: str,
        outcome: str,
        details: Optional[dict[str, Any]] = None,
    ) -> str:
        audit_id = f"AUD-{uuid.uuid4().hex[:12]}"
        with self._connect() as conn:
            conn.execute(
                """
                INSERT INTO audit_events(audit_id, project_id, actor, action, resource_type,
                    resource_id, outcome, details_json, created_at)
                VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    audit_id,
                    project_id,
                    actor,
                    action,
                    resource_type,
                    resource_id,
                    outcome,
                    json.dumps(details or {}, default=str),
                    utc_now_iso(),
                ),
            )
        return audit_id

    def list_audit_events(self, project_id: str, limit: int = 50) -> list[dict[str, Any]]:
        with self._connect() as conn:
            rows = conn.execute(
                "SELECT * FROM audit_events WHERE project_id = ? ORDER BY created_at DESC LIMIT ?",
                (project_id, limit),
            ).fetchall()
        return [{**dict(r), "details": json.loads(r["details_json"])} for r in rows]

    def get_or_record_hook_dedup(self, dedup_key: str, decision: Optional[str] = None, reason: str = "") -> Optional[dict[str, str]]:
        with self._connect() as conn:
            row = conn.execute("SELECT decision, reason FROM hook_dedup WHERE dedup_key = ?", (dedup_key,)).fetchone()
            if row:
                return {"decision": row["decision"], "reason": row["reason"]}
            if decision is not None:
                conn.execute(
                    "INSERT OR IGNORE INTO hook_dedup(dedup_key, decision, reason, created_at) VALUES (?, ?, ?, ?)",
                    (dedup_key, decision, reason, utc_now_iso()),
                )
        return None

    def upsert_knowledge_object(self, obj: KnowledgeObject) -> None:
        with self._connect() as conn:
            conn.execute(
                """
                INSERT INTO knowledge_objects(knowledge_id, knowledge_type, name, domain,
                    subdomain, quality_class, confidence, payload_json, updated_at)
                VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)
                ON CONFLICT(knowledge_id) DO UPDATE SET
                    knowledge_type = excluded.knowledge_type,
                    name = excluded.name,
                    domain = excluded.domain,
                    subdomain = excluded.subdomain,
                    quality_class = excluded.quality_class,
                    confidence = excluded.confidence,
                    payload_json = excluded.payload_json,
                    updated_at = excluded.updated_at
                """,
                (
                    obj.knowledge_id,
                    obj.knowledge_type,
                    obj.name,
                    obj.domain,
                    obj.subdomain,
                    obj.quality_class.value,
                    obj.confidence,
                    obj.model_dump_json(),
                    utc_now_iso(),
                ),
            )

    def get_knowledge_object(self, knowledge_id: str) -> Optional[KnowledgeObject]:
        with self._connect() as conn:
            row = conn.execute(
                "SELECT payload_json FROM knowledge_objects WHERE knowledge_id = ?",
                (knowledge_id,),
            ).fetchone()
        return KnowledgeObject.model_validate_json(row["payload_json"]) if row else None

    def list_knowledge_objects(self, domain: Optional[str] = None, knowledge_type: Optional[str] = None) -> list[KnowledgeObject]:
        q = "SELECT payload_json FROM knowledge_objects WHERE 1=1"
        params: list[Any] = []
        if domain:
            q += " AND lower(domain) LIKE ?"
            params.append(f"%{domain.lower()}%")
        if knowledge_type:
            q += " AND knowledge_type = ?"
            params.append(knowledge_type)
        with self._connect() as conn:
            rows = conn.execute(q, params).fetchall()
        return [KnowledgeObject.model_validate_json(r["payload_json"]) for r in rows]

    def upsert_relationship(self, rel: KnowledgeRelationship) -> None:
        with self._connect() as conn:
            conn.execute(
                """
                INSERT INTO knowledge_relationships(relationship_id, from_knowledge_id,
                    relationship_type, to_knowledge_id, confidence, relationship_status,
                    provenance_ids_json, rationale)
                VALUES (?, ?, ?, ?, ?, ?, ?, ?)
                ON CONFLICT(relationship_id) DO UPDATE SET
                    from_knowledge_id = excluded.from_knowledge_id,
                    relationship_type = excluded.relationship_type,
                    to_knowledge_id = excluded.to_knowledge_id,
                    confidence = excluded.confidence,
                    relationship_status = excluded.relationship_status,
                    provenance_ids_json = excluded.provenance_ids_json,
                    rationale = excluded.rationale
                """,
                (
                    rel.relationship_id,
                    rel.from_knowledge_id,
                    rel.relationship_type.value,
                    rel.to_knowledge_id,
                    rel.confidence,
                    rel.relationship_status,
                    json.dumps(rel.provenance_ids),
                    rel.rationale,
                ),
            )

    def get_relationships_for(self, knowledge_id: str) -> list[KnowledgeRelationship]:
        with self._connect() as conn:
            rows = conn.execute(
                "SELECT * FROM knowledge_relationships WHERE from_knowledge_id = ? OR to_knowledge_id = ?",
                (knowledge_id, knowledge_id),
            ).fetchall()
        return [
            KnowledgeRelationship(
                relationship_id=r["relationship_id"],
                from_knowledge_id=r["from_knowledge_id"],
                relationship_type=RelationshipType(r["relationship_type"]),
                to_knowledge_id=r["to_knowledge_id"],
                provenance_ids=json.loads(r["provenance_ids_json"]),
                confidence=r["confidence"],
                relationship_status=r["relationship_status"],
                rationale=r["rationale"],
            )
            for r in rows
        ]

    def set_checkpoint(
        self, job_id: str, stage_name: str, item_key: str, status: str, details: Optional[dict[str, Any]] = None
    ) -> None:
        with self._connect() as conn:
            conn.execute(
                """
                INSERT INTO pipeline_checkpoints(job_id, stage_name, item_key, status, details_json, updated_at)
                VALUES (?, ?, ?, ?, ?, ?)
                ON CONFLICT(job_id, stage_name, item_key) DO UPDATE SET
                    status = excluded.status,
                    details_json = excluded.details_json,
                    updated_at = excluded.updated_at
                """,
                (job_id, stage_name, item_key, status, json.dumps(details or {}), utc_now_iso()),
            )

    def get_checkpoint(self, job_id: str, stage_name: str, item_key: str) -> Optional[dict[str, Any]]:
        with self._connect() as conn:
            row = conn.execute(
                "SELECT * FROM pipeline_checkpoints WHERE job_id = ? AND stage_name = ? AND item_key = ?",
                (job_id, stage_name, item_key),
            ).fetchone()
        if not row:
            return None
        return {**dict(row), "details": json.loads(row["details_json"])}

    def record_index_version(
        self,
        index_version_id: str,
        corpus_version: str,
        passage_count: int,
        metrics: dict[str, Any],
        is_active: bool = False,
        snapshot_dir: str = "",
    ) -> None:
        with self._connect() as conn:
            if is_active:
                conn.execute("UPDATE index_versions SET is_active = 0")
            conn.execute(
                """
                INSERT INTO index_versions(index_version_id, corpus_version, passage_count,
                    metrics_json, is_active, snapshot_dir, created_at)
                VALUES (?, ?, ?, ?, ?, ?, ?)
                ON CONFLICT(index_version_id) DO UPDATE SET
                    metrics_json = excluded.metrics_json,
                    is_active = excluded.is_active,
                    snapshot_dir = excluded.snapshot_dir
                """,
                (
                    index_version_id,
                    corpus_version,
                    passage_count,
                    json.dumps(metrics),
                    1 if is_active else 0,
                    snapshot_dir,
                    utc_now_iso(),
                ),
            )

    def get_active_index_version(self) -> Optional[dict[str, Any]]:
        with self._connect() as conn:
            row = conn.execute(
                "SELECT * FROM index_versions WHERE is_active = 1 ORDER BY created_at DESC LIMIT 1"
            ).fetchone()
        if not row:
            return None
        return {**dict(row), "metrics": json.loads(row["metrics_json"])}

    def list_index_versions(self) -> list[dict[str, Any]]:
        with self._connect() as conn:
            rows = conn.execute("SELECT * FROM index_versions ORDER BY created_at DESC").fetchall()
        return [{**dict(r), "metrics": json.loads(r["metrics_json"])} for r in rows]
