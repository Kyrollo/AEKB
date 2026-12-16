"""Generate FINAL_ARTIFACT_MANIFEST.json with exact byte sizes and SHA-256 digests for all deliverables."""

from __future__ import annotations

import hashlib
import json
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

from aekb.config import AEKBSettings


def _sha256(path: Path) -> str:
    h = hashlib.sha256()
    with path.open("rb") as fh:
        for blk in iter(lambda: fh.read(4 * 1024 * 1024), b""):
            h.update(blk)
    return h.hexdigest()


def _record_entry(root: Path, path: Path, category: str) -> dict[str, Any]:
    return {
        "path": path.relative_to(root).as_posix(),
        "category": category,
        "size_bytes": path.stat().st_size,
        "sha256": _sha256(path),
    }


def build_final_artifact_manifest(settings: AEKBSettings | None = None) -> dict[str, Any]:
    cfg = settings or AEKBSettings()
    root = cfg.root_dir
    out_dir = root / "reports" / "final_implementation"

    entries: list[dict[str, Any]] = []

    report_files = [
        "FINAL_IMPLEMENTATION_REPORT.md",
        "REQUIREMENTS_TRACEABILITY_MATRIX.md",
        "IMPLEMENTATION_STATUS_MATRIX.md",
        "AGENT_COMPATIBILITY_REPORT.md",
        "SKILL_ADOPTION_EVALUATION.md",
        "RETRIEVAL_BENCHMARK_REPORT.md",
        "KNOWLEDGE_FACTORY_REPORT.md",
        "KNOWLEDGE_PACK_REPORT.md",
        "PERFORMANCE_AND_RESOURCE_REPORT.md",
        "SECURITY_AND_REGRESSION_REPORT.md",
        "RELEASE_AND_ROLLBACK_REPORT.md",
    ]
    for name in report_files:
        p = out_dir / name
        if not p.is_file():
            raise FileNotFoundError(f"Missing mandatory final report: {p}")
        entries.append(_record_entry(root, p, "final_report"))

    json_evidence_files = [
        "PRE_IMPLEMENTATION_SHA256_MANIFEST.json",
        "POST_IMPLEMENTATION_SHA256_MANIFEST.json",
        "v3_7_retrieval_benchmark_results.json",
        "performance_benchmark_results.json",
        "skill_adoption_subagent_map.json",
        "skill_adoption_raw_traces.json",
        "skill_adoption_eval_results.json",
    ]
    for name in json_evidence_files:
        p = out_dir / name
        if p.is_file():
            entries.append(_record_entry(root, p, "evidence_json"))

    schemas_dir = root / "schemas"
    if schemas_dir.is_dir():
        for sp in sorted(schemas_dir.glob("*.schema.json")):
            entries.append(_record_entry(root, sp, "contract_schema"))

    if cfg.skills_dir.is_dir():
        for sk in sorted(p for p in cfg.skills_dir.rglob("*") if p.is_file()):
            entries.append(_record_entry(root, sk, "portable_skill"))

    if cfg.packs_dir.is_dir():
        for pm in sorted(cfg.packs_dir.glob("*/PACK_MANIFEST.json")):
            entries.append(_record_entry(root, pm, "knowledge_pack_manifest"))

    manifest = {
        "manifest_version": "1.0.0",
        "generated_at_utc": datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ"),
        "project_root": str(root),
        "total_artifacts": len(entries),
        "artifacts": entries,
    }
    out_path = out_dir / "FINAL_ARTIFACT_MANIFEST.json"
    out_path.write_text(json.dumps(manifest, indent=2) + "\n", encoding="utf-8")
    return manifest


if __name__ == "__main__":
    res = build_final_artifact_manifest()
    print(json.dumps({"total_artifacts": res["total_artifacts"], "manifest": "reports/final_implementation/FINAL_ARTIFACT_MANIFEST.json"}, indent=2))
