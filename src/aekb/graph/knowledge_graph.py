"""Typed Knowledge Graph (18 normative relationship types) with provenance and contradiction checks."""

from __future__ import annotations

import sqlite3
from typing import Any, Optional

from aekb.adapters.sqlite_platform import SQLitePlatformStore
from aekb.config import AEKBSettings
from aekb.domain.models import KnowledgeObject, KnowledgeRelationship, RelationshipType


SEED_RELATIONSHIPS: tuple[tuple[str, str, RelationshipType, str, str], ...] = (
    ("REL-01", "KN-MODULAR-MONOLITH", RelationshipType.ALTERNATIVE_TO, "KN-MICROSERVICES", "Compare operational complexity vs independent deployment needs."),
    ("REL-02", "KN-MICROSERVICES", RelationshipType.INTRODUCES_RISK, "KN-PREMATURE-MICROSERVICES", "Premature service splitting introduces network latency, distributed failure, and dual-write risks."),
    ("REL-03", "KN-MODULAR-MONOLITH", RelationshipType.MITIGATES, "KN-PREMATURE-MICROSERVICES", "Start with a modular monolith unless independent scaling/deployments are proven required."),
    ("REL-04", "KN-MICROSERVICES", RelationshipType.REQUIRES, "KN-TRANSACTIONAL-OUTBOX", "Async cross-service state changes require transactional outbox and idempotency."),
    ("REL-05", "KN-MICROSERVICES", RelationshipType.REQUIRES, "KN-OTEL-OBSERVABILITY", "Distributed calls require end-to-end distributed tracing and correlation IDs."),
    ("REL-06", "KN-MULTI-TENANT-ISOLATION", RelationshipType.REQUIRES, "KN-OWASP-ASVS-AUTHZ", "Tenant boundaries must be enforced at service and data layers per OWASP ASVS."),
    ("REL-07", "KN-MULTI-TENANT-ISOLATION", RelationshipType.TESTED_BY, "KN-REGRESSION-TEST-PYRAMID", "Tenant isolation requires automated negative cross-tenant authorization tests."),
    ("REL-08", "KN-OWASP-ASVS-AUTHZ", RelationshipType.DEPENDS_ON, "KN-OAUTH2-PKCE", "Authenticated identity feeds server-side authorization checks."),
    ("REL-09", "KN-HYBRID-RAG-PROVENANCE", RelationshipType.TESTED_BY, "KN-REGRESSION-TEST-PYRAMID", "Retrieval updates must pass Recall@k/MRR/NDCG regression benchmarks."),
    ("REL-10", "KN-TRANSACTIONAL-OUTBOX", RelationshipType.TESTED_BY, "KN-REGRESSION-TEST-PYRAMID", "Outbox and idempotency require crash-recovery and duplicate-delivery integration tests."),
)


class KnowledgeGraphService:
    """Manages typed engineering relationships, neighbor traversal, and integrity audits."""

    def __init__(self, settings: AEKBSettings, store: SQLitePlatformStore) -> None:
        self.settings = settings
        self.store = store

    def seed_core_relationships(self) -> int:
        cnt = 0
        for rel_id, src, rtype, dst, rationale in SEED_RELATIONSHIPS:
            src_obj = self.store.get_knowledge_object(src)
            prov = list(src_obj.provenance_ids[:2]) if src_obj else []
            self.store.upsert_relationship(
                KnowledgeRelationship(
                    relationship_id=rel_id,
                    from_knowledge_id=src,
                    relationship_type=rtype,
                    to_knowledge_id=dst,
                    provenance_ids=prov,
                    confidence=0.92 if prov else 0.8,
                    relationship_status="extracted" if prov else "inferred",
                    rationale=rationale,
                )
            )
            cnt += 1
        return cnt

    def upsert_node(self, obj: KnowledgeObject) -> None:
        self.store.upsert_knowledge_object(obj)

    def upsert_edge(self, rel: KnowledgeRelationship) -> None:
        self.store.upsert_relationship(rel)

    def get_neighbors(
        self,
        knowledge_id: str,
        relationship_types: Optional[list[str]] = None,
        depth: int = 1,
    ) -> dict[str, Any]:
        depth = max(1, min(int(depth), 3))
        visited: set[str] = {knowledge_id}
        frontier: set[str] = {knowledge_id}
        collected_edges: dict[str, KnowledgeRelationship] = {}
        allowed_types = {rt.upper() for rt in relationship_types} if relationship_types else None

        for _ in range(depth):
            next_frontier: set[str] = set()
            for nid in frontier:
                for rel in self.store.get_relationships_for(nid):
                    if allowed_types and rel.relationship_type.value not in allowed_types:
                        continue
                    collected_edges[rel.relationship_id] = rel
                    for neighbor in (rel.from_knowledge_id, rel.to_knowledge_id):
                        if neighbor not in visited:
                            visited.add(neighbor)
                            next_frontier.add(neighbor)
            frontier = next_frontier
            if not frontier:
                break

        nodes = [obj for nid in sorted(visited) if (obj := self.store.get_knowledge_object(nid)) is not None]
        return {
            "root_knowledge_id": knowledge_id,
            "nodes": [n.model_dump() for n in nodes],
            "edges": [e.model_dump() for e in collected_edges.values()],
        }

    def audit_integrity(self) -> dict[str, Any]:
        """Detect orphaned edges (missing source/target node) or contradictory edges."""
        with self.store._connect() as conn:
            node_ids = {r[0] for r in conn.execute("SELECT knowledge_id FROM knowledge_objects").fetchall()}
            rels = conn.execute("SELECT relationship_id, from_knowledge_id, relationship_type, to_knowledge_id FROM knowledge_relationships").fetchall()
        orphans = [
            r["relationship_id"]
            for r in rels
            if r["from_knowledge_id"] not in node_ids or r["to_knowledge_id"] not in node_ids
        ]
        # Detect symmetric contradictions (A CONTRASTS_WITH B and A IS_A B simultaneously)
        pair_types: dict[tuple[str, str], set[str]] = {}
        for r in rels:
            pair_types.setdefault((r["from_knowledge_id"], r["to_knowledge_id"]), set()).add(r["relationship_type"])
        contradictions = [
            pair for pair, types in pair_types.items()
            if "CONTRASTS_WITH" in types and ("IS_A" in types or "IMPLEMENTS" in types)
        ]
        return {
            "node_count": len(node_ids),
            "edge_count": len(rels),
            "orphan_edges": orphans,
            "contradictions": contradictions,
            "healthy": len(orphans) == 0 and len(contradictions) == 0,
        }
