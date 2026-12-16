"""Verify protected assets and the health of the currently selected V3.6 or V3.7 index."""

from __future__ import annotations

import hashlib
import json
from pathlib import Path
from typing import Any

from aekb.config import AEKBSettings
from aekb.retrieval.index_config import resolve_active_index_config


def _sha256_file(path: Path) -> str:
    h = hashlib.sha256()
    with path.open("rb") as fh:
        for blk in iter(lambda: fh.read(4 * 1024 * 1024), b""):
            h.update(blk)
    return h.hexdigest()


def _release_state_is_valid(payload: dict[str, Any]) -> bool:
    """Accept a healthy V3.6 fallback or a healthy, explicitly selected V3.7 index."""
    return (
        payload.get("all_12_match") is True
        and payload.get("default_degraded") is False
        and payload.get("default_active_version") in {"V3_6", "V3_7"}
    )


def verify_protected_hashes(settings: AEKBSettings | None = None) -> dict[str, Any]:
    cfg = settings or AEKBSettings()
    pre_path = cfg.root_dir / "reports" / "final_implementation" / "PRE_IMPLEMENTATION_SHA256_MANIFEST.json"
    pre = json.loads(pre_path.read_text(encoding="utf-8"))

    results: dict[str, Any] = {}
    all_match = True
    for rel_path, expected in pre["files"].items():
        fpath = cfg.root_dir / Path(rel_path)
        exists = fpath.exists()
        actual_size = fpath.stat().st_size if exists else -1
        actual_sha = _sha256_file(fpath) if exists else ""
        matched = exists and actual_size == expected["size_bytes"] and actual_sha == expected["sha256"]
        if not matched:
            all_match = False
        results[rel_path] = {
            "exists": exists,
            "size_bytes": actual_size,
            "sha256": actual_sha,
            "expected_size_bytes": expected["size_bytes"],
            "expected_sha256": expected["sha256"],
            "matched": matched,
        }

    active_pointer_path = cfg.indexes_dir / "ACTIVE_INDEX.json"
    resolved_default = resolve_active_index_config(cfg, verify_hashes=True)
    resolved_v37 = (
        resolved_default
        if resolved_default.active_version == "V3_7"
        else resolve_active_index_config(cfg, requested_version="V3_7", verify_hashes=True)
    )

    payload = {
        "pre_manifest": str(pre_path),
        "protected_files_count": len(results),
        "all_12_match": all_match,
        "active_index_pointer_exists": active_pointer_path.exists(),
        "default_active_version": resolved_default.active_version,
        "default_degraded": resolved_default.degraded,
        "v37_opt_in_available": resolved_v37.active_version == "V3_7" and not resolved_v37.degraded,
        "files": results,
    }
    post_path = cfg.root_dir / "reports" / "final_implementation" / "POST_IMPLEMENTATION_SHA256_MANIFEST.json"
    post_path.write_text(json.dumps(payload, indent=2) + "\n", encoding="utf-8")
    return payload


if __name__ == "__main__":
    out = verify_protected_hashes()
    print(
        json.dumps(
            {k: v for k, v in out.items() if k != "files"},
            indent=2,
        )
    )
    if not _release_state_is_valid(out):
        raise SystemExit(1)
