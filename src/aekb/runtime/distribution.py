"""Phase 7 GitHub Release & static pack distribution manifest builder."""

from __future__ import annotations

import json
import subprocess
from pathlib import Path
from typing import Any, Optional

from aekb import __version__ as AEKB_VERSION
from aekb.config import AEKBSettings
from aekb.domain.models import utc_now_iso
from aekb.runtime.security import compute_sha256, sign_manifest_payload


def build_release_distribution_manifest(
    settings: Optional[AEKBSettings] = None,
    *,
    output_dir: Optional[Path] = None,
    signing_key: Optional[str] = None,
) -> dict[str, Any]:
    """Build versioned release manifest, pack catalog, schema checksums, and SHA256SUMS."""
    cfg = settings or AEKBSettings()
    root = cfg.root_dir
    try:
        git_rev = subprocess.check_output(["git", "rev-parse", "HEAD"], cwd=str(root), text=True).strip()
    except Exception:
        git_rev = "unknown"

    schemas: dict[str, dict[str, Any]] = {}
    schemas_dir = root / "schemas"
    if schemas_dir.exists():
        for sp in sorted(schemas_dir.glob("*.schema.json")):
            schemas[sp.name] = {
                "path": sp.relative_to(root).as_posix(),
                "size_bytes": sp.stat().st_size,
                "sha256": compute_sha256(sp),
            }

    packs: list[dict[str, Any]] = []
    sha_lines: list[str] = []
    if cfg.packs_dir.exists():
        for mf in sorted(cfg.packs_dir.glob("*/PACK_MANIFEST.json")):
            raw = json.loads(mf.read_text(encoding="utf-8"))
            mf_sha = compute_sha256(mf)
            sha_lines.append(f"{mf_sha}  {mf.relative_to(root).as_posix()}")
            packs.append(
                {
                    "pack_id": raw.get("pack_id"),
                    "pack_version": raw.get("pack_version"),
                    "profile": raw.get("profile"),
                    "total_size_bytes": raw.get("total_size_bytes"),
                    "offline_redistributable": (raw.get("rights") or {}).get("offline_redistributable", False),
                    "manifest_sha256": mf_sha,
                    "aekb_compatibility_range": raw.get("aekb_compatibility_range", ">=0.1.0,<2.0.0"),
                }
            )

    for sname, sinfo in schemas.items():
        sha_lines.append(f"{sinfo['sha256']}  {sinfo['path']}")

    manifest: dict[str, Any] = {
        "release_version": AEKB_VERSION,
        "contract_version": "1.0.0",
        "generated_at_utc": utc_now_iso(),
        "git_revision": git_rev,
        "schemas": schemas,
        "packs": packs,
    }
    if signing_key:
        manifest["signature"] = sign_manifest_payload(manifest, signing_key)

    if output_dir is not None:
        odir = Path(output_dir).resolve()
        odir.mkdir(parents=True, exist_ok=True)
        (odir / "RELEASE_MANIFEST.json").write_text(json.dumps(manifest, indent=2) + "\n", encoding="utf-8")
        (odir / "SHA256SUMS.txt").write_text("\n".join(sha_lines) + "\n", encoding="utf-8")

    return manifest


__all__ = ["build_release_distribution_manifest"]
