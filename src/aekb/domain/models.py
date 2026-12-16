"""Normative domain models and data contracts for AEKB."""

from __future__ import annotations

import hashlib
import json
from datetime import datetime, timezone
from enum import Enum
from typing import Any, Literal, Optional
from pydantic import BaseModel, Field


def utc_now_iso() -> str:
    return datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def compute_sha256_json(payload: Any) -> str:
    encoded = json.dumps(payload, sort_keys=True, ensure_ascii=False, default=str).encode("utf-8")
    return hashlib.sha256(encoded).hexdigest()


class HonestStatus(str, Enum):
    NOT_STARTED = "not_started"
    DISCOVERED = "discovered"
    IN_PROGRESS = "in_progress"
    DOWNLOADED_UNVERIFIED = "downloaded_unverified"
    VERIFIED_COMPLETE = "verified_complete"
    PARTIALLY_PROCESSED = "partially_processed"
    INDEXED = "indexed"
    BLOCKED = "blocked"
    FAILED = "failed"
    PASSED = "passed"
    PASSED_WITH_WARNINGS = "passed_with_warnings"
    NOT_RUN = "not_run"
    NOT_APPLICABLE = "not_applicable"
    NEEDS_APPROVAL = "needs_approval"
    NEEDS_RIGHTS_REVIEW = "needs_rights_review"
    REMOVED_OUT_OF_SCOPE = "removed_out_of_scope"
    QUARANTINED_AMBIGUOUS = "quarantined_ambiguous"


class CorpusScopeClass(str, Enum):
    SOFTWARE_PRIMARY = "software_primary"
    COMPUTING_ADJACENT = "computing_adjacent"
    OUT_OF_SCOPE = "out_of_scope"
    AMBIGUOUS_REQUIRES_REVIEW = "ambiguous_requires_review"


class PermissionDomain(str, Enum):
    READ_ONLY = "read_only"
    PLATFORM_METADATA_WRITE = "platform_metadata_write"
    GOVERNANCE_DECISION = "governance_decision"
    TARGET_WORKSPACE_MUTATION = "target_workspace_mutation"


class ApprovalStatus(str, Enum):
    DRAFT = "draft"
    ANALYSIS_COMPLETE = "analysis_complete"
    READY_FOR_APPROVAL = "ready_for_approval"
    APPROVED = "approved"
    REJECTED = "rejected"
    CHANGES_REQUESTED = "changes_requested"
    EXECUTING = "executing"
    VERIFICATION_PENDING = "verification_pending"
    BLOCKED = "blocked"
    COMPLETED = "completed"
    CANCELLED = "cancelled"


class ADRStatus(str, Enum):
    PROPOSED = "proposed"
    APPROVED = "approved"
    REJECTED = "rejected"
    DEPRECATED = "deprecated"
    SUPERSEDED = "superseded"


class ContentQualityClass(str, Enum):
    PRIMARY_SOURCE = "primary_source_statement"
    AUTHOR_EXPLANATION = "author_explanation_or_recommendation"
    EXAMPLE_IMPLEMENTATION = "example_implementation"
    RESEARCH_RESULT = "research_result"
    EDITORIAL_SUMMARY = "editorial_or_curated_summary"
    SYSTEM_EXTRACTION = "system_generated_extraction"
    PROJECT_VALIDATED = "project_validated_finding"
    UNVERIFIED_INFERENCE = "unverified_inference"


class RelationshipType(str, Enum):
    IS_A = "IS_A"
    PART_OF = "PART_OF"
    DEPENDS_ON = "DEPENDS_ON"
    RELATED_TO = "RELATED_TO"
    IMPLEMENTS = "IMPLEMENTS"
    ALTERNATIVE_TO = "ALTERNATIVE_TO"
    CONTRASTS_WITH = "CONTRASTS_WITH"
    REQUIRES = "REQUIRES"
    MITIGATES = "MITIGATES"
    INTRODUCES_RISK = "INTRODUCES_RISK"
    TESTED_BY = "TESTED_BY"
    MEASURED_BY = "MEASURED_BY"
    APPLIES_WHEN = "APPLIES_WHEN"
    NOT_RECOMMENDED_WHEN = "NOT_RECOMMENDED_WHEN"
    SUPERSEDES = "SUPERSEDES"
    CITES = "CITES"
    DERIVED_FROM = "DERIVED_FROM"
    VALIDATED_BY = "VALIDATED_BY"
    IS_EXACT_SOURCE_OF = "IS_EXACT_SOURCE_OF"
    IS_EDITION_OF = "IS_EDITION_OF"
    IS_EQUIVALENT_TO = "IS_EQUIVALENT_TO"


class DecisionConfidence(str, Enum):
    EVIDENCE_BACKED = "evidence_backed_decision"
    REQUIREMENT_INFERENCE = "requirement_driven_inference"
    ASSUMPTION_DEPENDENT = "assumption_dependent_recommendation"
    EXPERIMENTAL_HYPOTHESIS = "experimental_hypothesis"
    UNRESOLVED_USER_INPUT = "unresolved_requiring_user_input"


class ItemRightsMetadata(BaseModel):
    """Spec Section 5.3: 7-field item-level rights and access separation."""

    platform_trust: str = "unknown"
    item_host_relationship: str = "unknown"
    access_mode: str = "unknown"
    download_authorization: str = "unknown"
    processing_rights: str = "unclear"
    redistribution_rights: str = "unknown"
    jurisdiction_notes: str = ""
    license_id: str = "UNVERIFIED"
    rights_status: str = HonestStatus.NEEDS_RIGHTS_REVIEW.value
    access_evidence: str = ""


class SourceRecord(BaseModel):
    source_id: str
    source_name: str
    source_type: str
    base_uri: str
    discovery_method: str
    license_policy_notes: str = ""
    rate_limit_policy: str = "1 req/s"
    access_restrictions: str = ""
    last_checked_at: str = Field(default_factory=utc_now_iso)
    status: str = HonestStatus.DISCOVERED.value


class WorkRecord(BaseModel):
    work_id: str
    canonical_title: str
    authors_editors: str = ""
    publisher: str = ""
    publication_year: Optional[int] = None
    isbn_doi_or_identifier: str = ""
    primary_category: str
    secondary_categories: list[str] = Field(default_factory=list)
    domain_scope: CorpusScopeClass = CorpusScopeClass.SOFTWARE_PRIMARY
    work_type: str = "book"
    source_id: str
    canonical_uri: str
    rights: ItemRightsMetadata = Field(default_factory=ItemRightsMetadata)
    acquisition_status: str = HonestStatus.DISCOVERED.value
    completeness_status: str = HonestStatus.NOT_STARTED.value


class EditionRecord(BaseModel):
    edition_id: str
    work_id: str
    edition_label: str = "1st"
    version: str = "1.0"
    publication_date: str = ""
    format: str = "markdown"
    file_uri: str = ""
    file_size_bytes: int = 0
    page_count: Optional[int] = None
    chapter_count: Optional[int] = None
    sha256: str = ""
    downloaded_at: Optional[str] = None
    verification_report_id: Optional[str] = None


class KnowledgeObject(BaseModel):
    knowledge_id: str
    knowledge_type: str
    name: str
    aliases: list[str] = Field(default_factory=list)
    summary: str
    domain: str
    subdomain: str = ""
    difficulty: str = "intermediate"
    coverage_dimensions: list[str] = Field(default_factory=list)
    structured_fields: dict[str, Any] = Field(default_factory=dict)
    content_uri: str = ""
    provenance_ids: list[str] = Field(default_factory=list)
    extraction_method: str = "structured_parser"
    quality_class: ContentQualityClass = ContentQualityClass.SYSTEM_EXTRACTION
    confidence: float = 0.7
    validation_status: str = HonestStatus.INDEXED.value
    created_at: str = Field(default_factory=utc_now_iso)
    updated_at: str = Field(default_factory=utc_now_iso)


class KnowledgeRelationship(BaseModel):
    relationship_id: str
    from_knowledge_id: str
    relationship_type: RelationshipType
    to_knowledge_id: str
    provenance_ids: list[str] = Field(default_factory=list)
    confidence: float = 0.75
    relationship_status: Literal["extracted", "inferred", "project_validated", "contradicted"] = "extracted"
    rationale: str = ""


class RetrievalResult(BaseModel):
    """Spec Section 7.4 canonical retrieval result schema."""

    source_id: str
    work_id: str
    edition_id: str
    chapter_id: str
    section_id: str
    passage_id: str
    title: str
    author: str
    published_at: str = ""
    license_id: str
    domain: str
    subdomain: str = ""
    domain_scope: str = CorpusScopeClass.SOFTWARE_PRIMARY.value
    knowledge_type: str = "passage"
    quality_class: str = ContentQualityClass.PRIMARY_SOURCE.value
    content: str
    page_start: Optional[int] = None
    page_end: Optional[int] = None
    page_verified: bool = False
    section_path: str = ""
    retrieval_method: str = "hybrid"
    raw_score: float = 0.0
    fusion_score: float = 0.0
    reranker_applied: bool = False
    reranked_score: float = 0.0
    confidence: float = 0.0
    support_state: str = "partial"
    provenance_uri: str = ""
    citation: str = ""


from aekb.domain.contracts import (  # noqa: E402, F401
    CONTRACT_VERSION,
    AEKBErrorContract,
    EvidenceBundle,
    EvidenceDiagnostics,
    EvidenceItem,
    EvidenceProvenance,
    EvidenceQuality,
    EvidenceQueryInfo,
    EvidenceRetrievalMeta,
    EvidenceSupportState,
    IndexFamily,
    KnowledgeTypeTag,
    PackEmbeddingSpec,
    PackFileEntry,
    PackManifest,
    PackProfile,
    PackRightsSummary,
    PackVerificationSummary,
    RuntimeHealth,
    RuntimeStatus,
    SourceRef,
    export_json_schemas,
)


class ProjectRecord(BaseModel):
    project_id: str
    project_name: str
    scope_summary: str
    repository_uri_or_local_reference: str
    classification: str = "private_project"
    created_at: str = Field(default_factory=utc_now_iso)
    updated_at: str = Field(default_factory=utc_now_iso)


class RequirementRecord(BaseModel):
    requirement_id: str
    project_id: str
    requirement_type: str
    statement: str
    priority: str = "must"
    source: str = "user_request"
    status: str = "confirmed"
    acceptance_criteria: list[str] = Field(default_factory=list)
    assumptions: list[str] = Field(default_factory=list)


class PlanRecord(BaseModel):
    plan_id: str
    project_id: str
    version: int = 1
    content: str
    content_hash: str = ""
    scope: list[str] = Field(default_factory=list)
    expected_files: list[str] = Field(default_factory=list)
    exclusions: list[str] = Field(default_factory=list)
    risks: list[str] = Field(default_factory=list)
    test_strategy: dict[str, Any] = Field(default_factory=dict)
    status: ApprovalStatus = ApprovalStatus.DRAFT
    created_at: str = Field(default_factory=utc_now_iso)

    def model_post_init(self, __context: Any) -> None:
        if not self.content_hash:
            self.content_hash = compute_sha256_json({
                "plan_id": self.plan_id,
                "project_id": self.project_id,
                "version": self.version,
                "content": self.content,
                "scope": self.scope,
                "expected_files": self.expected_files,
                "exclusions": self.exclusions,
            })


class ADRRecord(BaseModel):
    adr_id: str
    project_id: str
    title: str
    context: str
    requirements_and_constraints: list[str] = Field(default_factory=list)
    assumptions: list[str] = Field(default_factory=list)
    options: list[dict[str, Any]] = Field(default_factory=list)
    decision: str
    rationale: str
    tradeoffs: list[str] = Field(default_factory=list)
    risks: list[dict[str, str]] = Field(default_factory=list)
    consequences: list[str] = Field(default_factory=list)
    knowledge_sources: list[dict[str, str]] = Field(default_factory=list)
    confidence: DecisionConfidence = DecisionConfidence.EVIDENCE_BACKED
    approval_id: Optional[str] = None
    verification_plan: str = ""
    supersedes_adr_id: Optional[str] = None
    superseded_by_adr_id: Optional[str] = None
    status: ADRStatus = ADRStatus.PROPOSED
    created_at: str = Field(default_factory=utc_now_iso)


class ApprovalRecord(BaseModel):
    approval_id: str
    project_id: str
    plan_id: str
    plan_version: int
    plan_hash: str
    approved_scope: list[str] = Field(default_factory=list)
    excluded_scope: list[str] = Field(default_factory=list)
    allowed_actions: list[str] = Field(default_factory=list)
    restricted_actions: list[str] = Field(default_factory=list)
    status: ApprovalStatus = ApprovalStatus.READY_FOR_APPROVAL
    approver_reference: str = ""
    created_at: str = Field(default_factory=utc_now_iso)
    decided_at: Optional[str] = None


class EngineeringChangeRecord(BaseModel):
    change_id: str
    project_id: str
    request_reference: str
    plan_id: str
    approval_id: str
    baseline_commit: str = ""
    git_state_before: str = ""
    files_changed: list[str] = Field(default_factory=list)
    symbols_changed: list[str] = Field(default_factory=list)
    knowledge_sources_used: list[str] = Field(default_factory=list)
    impact_analysis_id: str = ""
    test_run_ids: list[str] = Field(default_factory=list)
    evaluation_id: str = ""
    final_diff_reference: str = ""
    status: str = HonestStatus.IN_PROGRESS.value
    created_at: str = Field(default_factory=utc_now_iso)


class TestRunRecord(BaseModel):
    test_run_id: str
    project_id: str
    change_id: str = ""
    test_level: str
    command: str
    environment: str = "local"
    started_at: str = Field(default_factory=utc_now_iso)
    finished_at: str = Field(default_factory=utc_now_iso)
    exit_code: int
    passed_count: int = 0
    failed_count: int = 0
    skipped_count: int = 0
    flaky_count: int = 0
    pre_existing_failures: list[str] = Field(default_factory=list)
    new_failures: list[str] = Field(default_factory=list)
    result_uri: str = ""
    baseline_comparison: dict[str, Any] = Field(default_factory=dict)
    status: HonestStatus = HonestStatus.NOT_RUN


class EvaluationRecord(BaseModel):
    evaluation_id: str
    project_id: str
    change_id: str = ""
    evaluation_type: str
    criteria: dict[str, Any] = Field(default_factory=dict)
    scores: dict[str, float] = Field(default_factory=dict)
    evidence_ids: list[str] = Field(default_factory=list)
    limitations: list[str] = Field(default_factory=list)
    status: HonestStatus = HonestStatus.PASSED
    created_at: str = Field(default_factory=utc_now_iso)


class SemanticRelationClass(str, Enum):
    """Distinguishes exact canonical work identity from aliases, verified equivalents, related-only, and unresolved."""

    EXACT_WORK = "EXACT_WORK"
    SAME_WORK_ALIAS_OR_EDITION = "SAME_WORK_ALIAS_OR_EDITION"
    VERIFIED_EQUIVALENT = "VERIFIED_EQUIVALENT"
    RELATED_RESOURCE_ONLY = "RELATED_RESOURCE_ONLY"
    PARTIAL_SOURCE = "PARTIAL_SOURCE"
    UNRESOLVED_NOT_ACQUIRED = "UNRESOLVED_NOT_ACQUIRED"


class DocsCompletenessClass(str, Enum):
    """Documentation corpus completeness state separate from raw download attempt status."""

    COMPLETE = "COMPLETE"
    PARTIAL = "PARTIAL"
    ONLINE_ONLY_VERIFIED = "ONLINE_ONLY_VERIFIED"
    UNAVAILABLE = "UNAVAILABLE"
    FAILED = "FAILED"


class BookEquivalenceEvidence(BaseModel):
    """Structured evidence record substantiating semantic mapping between a catalog Book ID and a physical asset."""

    evidence_id: str
    book_id: str
    canonical_work_id: str
    asset_id: str
    canonical_source_title: str
    source_url: str
    repository_url: str = ""
    license_or_provenance: str = ""
    source_title: str
    source_authors: str = ""
    edition_or_version: str = ""
    publication_release_meta: str = ""
    toc_outline: list[str] = Field(default_factory=list)
    target_subject_coverage: str = ""
    substantiating_sections: list[str] = Field(default_factory=list)
    matched_topics: list[str] = Field(default_factory=list)
    uncovered_topics: list[str] = Field(default_factory=list)
    semantic_relation: SemanticRelationClass
    decision: str
    reviewer_rule_id: str
    confidence: float = 0.0
    rationale: str = ""
    evaluated_at: str = Field(default_factory=utc_now_iso)
    internal_subpath: str = ""
    chapter_boundaries: list[str] = Field(default_factory=list)


class LicenseRightsStatus(str, Enum):
    """Explicit license verification state separated from access availability."""

    LICENSE_VERIFIED = "LICENSE_VERIFIED"
    PUBLIC_ACCESS_RIGHTS_UNVERIFIED = "PUBLIC_ACCESS_RIGHTS_UNVERIFIED"
    LICENSE_NOT_FOUND = "LICENSE_NOT_FOUND"
    RESTRICTED_OR_PERMISSION_REQUIRED = "RESTRICTED_OR_PERMISSION_REQUIRED"
    LICENSE_CONFLICT = "LICENSE_CONFLICT"


class CatalogBook(BaseModel):
    """Canonical requested catalog work specification independent of physical storage."""

    book_id: str
    work_id: str
    target_title: str
    target_authors: str = ""
    target_edition: str = ""
    publication_year: Optional[int] = None
    categories: list[str] = Field(default_factory=list)
    subcategories: list[str] = Field(default_factory=list)


class PhysicalAsset(BaseModel):
    """Authoritative description of an actual stored file/archive on disk."""

    asset_id: str
    canonical_asset_title: str
    source_title: str
    source_authors: str = ""
    source_edition: str = ""
    source_repository_url: str = ""
    direct_download_url: str = ""
    resolved_final_url: str = ""
    file_path: str
    file_size_bytes: int
    sha256: str
    mime_type: str = ""
    source_license_id: str = "UNVERIFIED"
    license_evidence_url: str = ""
    license_file_path: str = ""
    access_status: str = "unknown"
    rights_status: LicenseRightsStatus = LicenseRightsStatus.PUBLIC_ACCESS_RIGHTS_UNVERIFIED
    redistribution_allowed: bool = False
    redistribution_notes: str = ""
    license_verification_timestamp: str = Field(default_factory=utc_now_iso)
    page_count: int = 0
    chapter_count: int = 0
    word_count: int = 0
    actual_toc: list[str] = Field(default_factory=list)
    verification_status: str = "verified"
    verification_method: str = ""
    verified_at: str = Field(default_factory=utc_now_iso)


class BookAssetMapping(BaseModel):
    """Explicit semantic & coverage mapping between a CatalogBook and a PhysicalAsset."""

    book_id: str
    asset_id: str
    semantic_relation: SemanticRelationClass
    counts_as_covered: bool
    same_work_available: bool = False
    requested_edition_satisfied: bool = False
    matched_topics: list[str] = Field(default_factory=list)
    missing_topics: list[str] = Field(default_factory=list)
    confidence: float = 0.0
    rationale: str = ""
    evidence_reference: str = ""
    internal_subpath: str = ""
    evidence_file_paths: list[str] = Field(default_factory=list)
    chapter_boundaries: list[str] = Field(default_factory=list)
