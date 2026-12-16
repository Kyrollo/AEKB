"""Structured telemetry, secret redaction, and backup/restore utilities for AEKB."""

from __future__ import annotations

import hashlib
import json
import logging
import re
import shutil
from pathlib import Path
from typing import Any

from aekb.config import AEKBSettings
from aekb.domain.models import utc_now_iso

SECRET_RE = re.compile(r"(Bearer\s+[A-Za-z0-9._-]+|sk-[A-Za-z0-9]{10,}|ghp_[A-Za-z0-9]{10,}|password\s*=\s*\S+)", re.IGNORECASE)


def redact_sensitive(text: str) -> str:
    return SECRET_RE.sub("[REDACTED_SECRET]", text)


def log_structured_event(logger: logging.Logger, event: str, **fields: Any) -> None:
    safe_fields = {k: redact_sensitive(str(v)) if isinstance(v, str) else v for k, v in fields.items()}
    logger.info(json.dumps({"timestamp": utc_now_iso(), "event": event, **safe_fields}))


def create_platform_backup(settings: AEKBSettings, label: str = "manual") -> dict[str, Any]:
    ts = utc_now_iso().replace(":", "").replace("-", "")
    bdir = settings.backups_dir / f"{label}_{ts}"
    bdir.mkdir(parents=True, exist_ok=True)
    targets = [
        settings.library_search_db,
        settings.source_registry_db,
        settings.semantic_vectors_npz,
        settings.platform_db,
        settings.legacy_acquisition_db,
    ]
    hashes: dict[str, str] = {}
    for src in targets:
        if src.exists():
            dst = bdir / src.name
            shutil.copy2(src, dst)
            hashes[src.name] = hashlib.sha256(dst.read_bytes()).hexdigest()
    manifest = {"created_at": utc_now_iso(), "backup_dir": str(bdir), "files_sha256": hashes}
    (bdir / "BACKUP_MANIFEST.json").write_text(json.dumps(manifest, indent=2), encoding="utf-8")
    return manifest


def restore_platform_backup(settings: AEKBSettings, backup_dir: Path) -> dict[str, Any]:
    bdir = Path(backup_dir).resolve()
    manifest_p = bdir / "BACKUP_MANIFEST.json"
    if not manifest_p.exists():
        raise FileNotFoundError(f"Missing BACKUP_MANIFEST.json in {bdir}")
    manifest = json.loads(manifest_p.read_text(encoding="utf-8"))
    dest_map = {
        settings.library_search_db.name: settings.library_search_db,
        settings.source_registry_db.name: settings.source_registry_db,
        settings.semantic_vectors_npz.name: settings.semantic_vectors_npz,
        settings.platform_db.name: settings.platform_db,
        settings.legacy_acquisition_db.name: settings.legacy_acquisition_db,
    }
    restored: list[str] = []
    for fname, expected_h in manifest.get("files_sha256", {}).items():
        src = bdir / fname
        if not src.exists():
            raise FileNotFoundError(f"Backup file missing: {src}")
        actual_h = hashlib.sha256(src.read_bytes()).hexdigest()
        if actual_h != expected_h:
            raise ValueError(f"Backup corruption detected for {fname}")
        if fname in dest_map:
            dest_map[fname].parent.mkdir(parents=True, exist_ok=True)
            shutil.copy2(src, dest_map[fname])
            restored.append(fname)
    return {"restored_at": utc_now_iso(), "backup_dir": str(bdir), "restored_files": restored}
