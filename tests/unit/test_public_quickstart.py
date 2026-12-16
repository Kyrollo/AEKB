"""Minimal public release verification tests using synthetic demo data."""

from __future__ import annotations

import json
from pathlib import Path

import pytest
from fastapi.testclient import TestClient
from pydantic import ValidationError

from aekb.api.app import create_app
from aekb.config import AEKBSettings
from aekb.domain.contracts import EvidenceRetrievalMeta, export_json_schemas
from aekb.services.platform import AEKBPlatformService
from examples.seed_demo import seed_demo_workspace


def test_models_dir_override(tmp_path: Path, monkeypatch) -> None:
    custom_models = tmp_path / "custom_models"
    custom_models.mkdir()
    monkeypatch.setenv("AEKB_MODELS_DIR", str(custom_models))
    settings = AEKBSettings(root_dir=tmp_path)
    assert settings.models_dir == custom_models.resolve()


def test_evidence_contract_invariants_and_schemas(tmp_path: Path) -> None:
    with pytest.raises(ValidationError, match="reranker_score must be None"):
        EvidenceRetrievalMeta(
            index_version="V3_7",
            index_id="IDX-TEST",
            retrieval_method="hybrid",
            reranker_score=0.95,
        )
    exported = export_json_schemas(tmp_path / "schemas")
    assert "evidence_bundle" in exported
    schema = json.loads(exported["evidence_bundle"].read_text(encoding="utf-8"))
    assert schema["title"] == "EvidenceBundle"


def test_synthetic_demo_retrieval_and_api_health(tmp_path: Path) -> None:
    seed_demo_workspace(tmp_path)
    settings = AEKBSettings(
        root_dir=tmp_path,
        runtime_home_override=tmp_path / "home",
        runtime_db_override=tmp_path / "data" / "runtime" / "aekb_runtime.db",
    )
    svc = AEKBPlatformService(settings)
    bundle = svc.aekb_search_evidence(
        query="Transactional Outbox idempotency",
        top_k=3,
        mode="bm25",
    )
    assert bundle["items"], "Expected synthetic demo search results"
    assert bundle["items"][0]["provenance"]["title"] == "Transactional Outbox Pattern"

    app = create_app(service=svc)
    with TestClient(app) as client:
        h = client.get("/health")
        assert h.status_code == 200
        assert h.json()["status"] == "ok"

        r = client.get("/ready")
        assert r.status_code == 200
        assert r.json()["search_db_exists"] is True

        resp = client.post(
            "/v1/evidence/search",
            json={"query": "PostgreSQL MVCC snapshot isolation", "top_k": 3, "mode": "bm25"},
        )
        assert resp.status_code == 200
        data = resp.json()
        assert data["items"]
        assert data["items"][0]["provenance"]["source_id"] == "DEMO-DB-001"
