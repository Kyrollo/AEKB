"""Collision-safe, trust-gated Knowledge Graph EntityLinker for AEKB V3.7 retrieval (W2 TD-05)."""

from __future__ import annotations

import json
import re
import sqlite3
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Optional

from aekb.config import open_sqlite_ro

EXCLUDED_REL_TYPES: frozenset[str] = frozenset({
    "RELATED_TO",
    "TESTED_BY",
    "DERIVED_FROM",
    "IS_EDITION_OF",
    "IS_EQUIVALENT_TO",
    "IS_EXACT_SOURCE_OF",
})

TECHNICAL_EXPANSION_REL_TYPES: frozenset[str] = frozenset({
    "REQUIRES",
    "DEPENDS_ON",
    "MITIGATES",
    "ALTERNATIVE_TO",
    "INTRODUCES_RISK",
    "IMPLEMENTS",
    "EXTENDS",
    "SOLVES",
})

_STOP_ALIAS: frozenset[str] = frozenset({
    "and", "for", "the", "with", "from", "data", "system", "systems", "service",
    "services", "design", "model", "models", "test", "testing", "code", "api",
})


@dataclass(frozen=True)
class EntityLinkResult:
    """Bounded result of entity linking and trust-gated graph expansion."""

    matched_entities: list[dict[str, Any]] = field(default_factory=list)
    expansion_terms: list[str] = field(default_factory=list)
    expansion_edges_used: list[dict[str, Any]] = field(default_factory=list)


class TrustGatedEntityLinker:
    """Boundary-aware EntityLinker enforcing strict KG edge-trust separation (default auto-expansion = 0)."""

    def __init__(self, platform_db_path: Path) -> None:
        self.platform_db_path = Path(platform_db_path)
        self._loaded = False
        self._nodes: dict[str, dict[str, Any]] = {}
        self._edges_by_src: dict[str, list[dict[str, Any]]] = {}
        self._term_patterns: list[tuple[re.Pattern[str], str, str]] = []

    def _ensure_loaded(self) -> None:
        if self._loaded:
            return
        self._loaded = True
        if not self.platform_db_path.exists():
            return
        conn = open_sqlite_ro(self.platform_db_path)
        try:
            tables = {
                r[0]
                for r in conn.execute(
                    "SELECT name FROM sqlite_master WHERE type='table'"
                ).fetchall()
            }
            if "knowledge_objects" not in tables:
                return
            for r in conn.execute(
                "SELECT knowledge_id, knowledge_type, name, domain, subdomain, confidence, payload_json FROM knowledge_objects"
            ).fetchall():
                kid = str(r["knowledge_id"])
                payload: dict[str, Any] = {}
                try:
                    payload = json.loads(r["payload_json"] or "{}")
                except Exception:
                    payload = {}
                aliases: list[str] = []
                raw_name = str(r["name"] or "").strip()
                if raw_name:
                    aliases.append(raw_name)
                if isinstance(payload.get("aliases"), list):
                    aliases.extend(str(a).strip() for a in payload["aliases"] if str(a).strip())
                # Also index canonical KN-* suffix cleanly if descriptive (>= 5 chars)
                node_rec = {
                    "knowledge_id": kid,
                    "knowledge_type": str(r["knowledge_type"]),
                    "name": raw_name,
                    "domain": str(r["domain"]),
                    "subdomain": str(r["subdomain"]),
                    "confidence": float(r["confidence"] or 0.0),
                    "aliases": aliases,
                }
                self._nodes[kid] = node_rec
                for alias in aliases:
                    clean = " ".join(alias.split())
                    if len(clean) < 3 or clean.lower() in _STOP_ALIAS:
                        continue
                    pat = re.compile(
                        rf"(?<![A-Za-z0-9_]){re.escape(clean)}(?![A-Za-z0-9_])",
                        re.IGNORECASE,
                    )
                    self._term_patterns.append((pat, kid, clean))

            if "knowledge_relationships" in tables:
                for r in conn.execute(
                    "SELECT relationship_id, from_knowledge_id, relationship_type, to_knowledge_id, confidence, relationship_status, rationale "
                    "FROM knowledge_relationships"
                ).fetchall():
                    edge = {
                        "relationship_id": str(r["relationship_id"]),
                        "from_knowledge_id": str(r["from_knowledge_id"]),
                        "relationship_type": str(r["relationship_type"]).upper(),
                        "to_knowledge_id": str(r["to_knowledge_id"]),
                        "confidence": float(r["confidence"] or 0.0),
                        "relationship_status": str(r["relationship_status"]).lower(),
                        "rationale": str(r["rationale"] or ""),
                    }
                    self._edges_by_src.setdefault(edge["from_knowledge_id"], []).append(edge)
        finally:
            conn.close()

    def link(
        self,
        query: str,
        *,
        allow_extracted: bool = False,
        min_confidence: float = 0.75,
        max_expansion_terms: int = 3,
    ) -> EntityLinkResult:
        """Link query terms using strict token boundaries and return trust-gated expansions."""
        self._ensure_loaded()
        text = " ".join((query or "").split())
        if not text:
            return EntityLinkResult()

        matched_ids: list[str] = []
        seen_ids: set[str] = set()
        matched_records: list[dict[str, Any]] = []

        for pat, kid, matched_alias in self._term_patterns:
            if kid in seen_ids:
                continue
            if pat.search(text):
                seen_ids.add(kid)
                matched_ids.append(kid)
                node = self._nodes[kid]
                matched_records.append(
                    {
                        "knowledge_id": kid,
                        "name": node["name"],
                        "knowledge_type": node["knowledge_type"],
                        "domain": node["domain"],
                        "matched_alias": matched_alias,
                    }
                )

        allowed_statuses = {"project_validated"}
        if allow_extracted:
            allowed_statuses.add("extracted")

        expansion_terms: list[str] = []
        expansion_edges: list[dict[str, Any]] = []
        seen_terms: set[str] = set()

        for kid in matched_ids:
            for edge in self._edges_by_src.get(kid, []):
                rtype = edge["relationship_type"]
                status = edge["relationship_status"]
                if rtype in EXCLUDED_REL_TYPES or rtype not in TECHNICAL_EXPANSION_REL_TYPES:
                    continue
                if status not in allowed_statuses:
                    continue
                if edge["confidence"] < min_confidence:
                    continue
                dst = self._nodes.get(edge["to_knowledge_id"])
                if not dst:
                    continue
                term = dst["name"].strip()
                if term and term.lower() not in text.lower() and term.lower() not in seen_terms:
                    seen_terms.add(term.lower())
                    expansion_terms.append(term)
                    expansion_edges.append(edge)
                    if len(expansion_terms) >= max_expansion_terms:
                        break
            if len(expansion_terms) >= max_expansion_terms:
                break

        return EntityLinkResult(
            matched_entities=matched_records[:8],
            expansion_terms=expansion_terms,
            expansion_edges_used=expansion_edges,
        )


__all__ = [
    "EXCLUDED_REL_TYPES",
    "EntityLinkResult",
    "TECHNICAL_EXPANSION_REL_TYPES",
    "TrustGatedEntityLinker",
]
