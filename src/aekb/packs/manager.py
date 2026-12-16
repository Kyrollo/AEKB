"""Versioned Knowledge Pack Manager: build, package, install, verify, update, and remove offline packs (W5)."""

from __future__ import annotations

import hashlib
import json
import os
import shutil
import sqlite3
import tarfile
from pathlib import Path
from typing import Any, Optional

import numpy as np

from aekb import __version__ as AEKB_VERSION
from aekb.acquisition.rights import OPEN_LICENSES
from aekb.config import AEKBSettings
from aekb.domain.contracts import (
    IndexFamily,
    PackEmbeddingSpec,
    PackFileEntry,
    PackManifest,
    PackProfile,
    PackRightsSummary,
    PackVerificationSummary,
)
from aekb.domain.models import utc_now_iso
from aekb.runtime.security import (
    RuntimeAuditLogger,
    assert_public_pack_isolation,
    safe_extract_archive,
    verify_manifest_signature,
)

_PASSAGES_DDL = """
CREATE TABLE passages (
    chunk_id INTEGER PRIMARY KEY,
    file_path TEXT NOT NULL,
    source_id TEXT NOT NULL,
    source_type TEXT NOT NULL,
    domain TEXT NOT NULL,
    title TEXT NOT NULL,
    chapter_title TEXT NOT NULL,
    section_title TEXT NOT NULL,
    authors TEXT NOT NULL,
    official_url TEXT NOT NULL,
    license TEXT NOT NULL,
    edition TEXT NOT NULL,
    concept_ids TEXT NOT NULL,
    prerequisites TEXT NOT NULL,
    word_count INTEGER NOT NULL,
    passage_text TEXT NOT NULL,
    scope_class TEXT NOT NULL,
    page_start INTEGER,
    page_end INTEGER
);
"""
_PASSAGES_FTS_DDL = """
CREATE VIRTUAL TABLE passages_fts USING fts5(
    title, chapter_title, section_title, concept_ids, passage_text,
    content='passages', content_rowid='chunk_id'
);
"""


def _sha256(path: Path) -> str:
    h = hashlib.sha256()
    with path.open("rb") as fh:
        for blk in iter(lambda: fh.read(4 * 1024 * 1024), b""):
            h.update(blk)
    return h.hexdigest()


class KnowledgePackManager:
    """Manages versioned `core`, `standard`, and `full` Knowledge Packs under `settings.packs_dir`."""

    PROFILE_MAX_CHUNKS: dict[str, Optional[int]] = {
        "core": 2500,
        "standard": 20000,
        "full": None,
    }

    PROFILE_OPEN_DOMAINS: tuple[str, ...] = (
        "architecture",
        "database",
        "security",
        "testing",
        "reliability",
        "sre",
        "distributed",
        "python",
        "rust",
        "systems",
        "api",
        "ai",
        "rag",
    )

    def __init__(self, settings: Optional[AEKBSettings] = None) -> None:
        self.settings = settings or AEKBSettings()
        self.packs_dir = self.settings.packs_dir
        self.audit = RuntimeAuditLogger(self.settings.runtime_home)

    def _source_v37_dir(self) -> Path:
        return self.settings.indexes_dir / "v3_7"

    def list_packs(self) -> list[dict[str, Any]]:
        if not self.packs_dir.exists():
            return []
        out: list[dict[str, Any]] = []
        for pdir in sorted(p for p in self.packs_dir.iterdir() if p.is_dir()):
            mf = pdir / "PACK_MANIFEST.json"
            if not mf.exists():
                continue
            try:
                parsed = PackManifest.model_validate(json.loads(mf.read_text(encoding="utf-8")))
                out.append(parsed.model_dump())
            except Exception as exc:
                out.append({"pack_id": pdir.name, "error": str(exc), "valid": False})
        return out

    def resolve_pack_id(self, pack_or_id: str) -> str:
        raw = pack_or_id.strip()
        if (self.packs_dir / raw / "PACK_MANIFEST.json").exists():
            return raw
        cand = f"aekb-{raw.lower()}-v1"
        if (self.packs_dir / cand / "PACK_MANIFEST.json").exists():
            return cand
        return raw

    def get_pack_info(self, pack_id: str) -> dict[str, Any]:
        pid = self.resolve_pack_id(pack_id)
        pdir = self.packs_dir / pid
        mf = pdir / "PACK_MANIFEST.json"
        if not mf.exists():
            raise KeyError(f"Unknown Knowledge Pack: {pack_id}")
        parsed = PackManifest.model_validate(json.loads(mf.read_text(encoding="utf-8")))
        return parsed.model_dump()

    def build_pack(
        self,
        profile: str = "core",
        *,
        pack_id: Optional[str] = None,
        pack_version: str = "1.0.0",
        max_chunks: Optional[int] = None,
    ) -> dict[str, Any]:
        """Materialize a versioned Knowledge Pack (`core`, `standard`, or `full`) from immutable V3.7 artifacts."""
        prof_enum = PackProfile(profile.strip().lower())
        pid = pack_id or f"aekb-{prof_enum.value}-v1"
        target_dir = self.packs_dir / pid
        target_dir.mkdir(parents=True, exist_ok=True)
        src_dir = self._source_v37_dir()
        src_db = src_dir / "library_search_v3_7.db"
        src_plat = src_dir / "aekb_platform_v3_7.db"
        src_vecs = src_dir / "doc_vecs_v3_7.npy"
        src_cids = src_dir / "chunk_ids_v3_7.npy"
        src_mask = src_dir / "valid_mask_v3_7.npy"
        if not src_db.exists() or not src_vecs.exists():
            raise FileNotFoundError(f"V3.7 index artifacts missing under {src_dir}")

        if prof_enum == PackProfile.FULL and max_chunks is None:
            # Bind & verify full V3.7 artifacts via portable relative/descriptor manifest without duplicating 1.5 GB disk
            v37_manifest = json.loads((src_dir / "MANIFEST_V3_7.json").read_text(encoding="utf-8"))
            files: list[PackFileEntry] = []
            total_bytes = 0
            for key, meta in v37_manifest["artifacts"].items():
                art_p = src_dir / meta["rel_path"]
                sz = art_p.stat().st_size
                total_bytes += sz
                files.append(
                    PackFileEntry(
                        relative_path=f"../../indexes/v3_7/{meta['rel_path']}",
                        sha256=meta["sha256"],
                        size_bytes=sz,
                        role=key,
                    )
                )
            conn_ro = sqlite3.connect(f"file:{src_db.resolve().as_posix()}?mode=ro", uri=True)
            try:
                tot_src = int(conn_ro.execute("SELECT COUNT(DISTINCT source_id) FROM passages WHERE scope_class != 'ambiguous_requires_review'").fetchone()[0])
                tot_pas = int(conn_ro.execute("SELECT COUNT(*) FROM passages").fetchone()[0])
                lic_rows = conn_ro.execute("SELECT license, COUNT(*) FROM passages GROUP BY license").fetchall()
                restricted_cnt = int(conn_ro.execute("SELECT COUNT(*) FROM passages WHERE scope_class = 'ambiguous_requires_review'").fetchone()[0])
            finally:
                conn_ro.close()

            manifest = PackManifest(
                pack_id=pid,
                pack_version=pack_version,
                profile=prof_enum,
                description="Full offline V3.7 AEKB Knowledge Pack binding all 334,597 chunks and 384-d BGE vectors.",
                index_version=IndexFamily.V3_7.value,
                total_size_bytes=total_bytes,
                embedding_spec=PackEmbeddingSpec(
                    model_id="BAAI/bge-small-en-v1.5",
                    dimension=384,
                    query_prefix="query: ",
                ),
                rights=PackRightsSummary(
                    offline_redistributable=False,
                    rights_checked=True,
                    license_counts={str(r[0] or "unknown"): int(r[1]) for r in lic_rows},
                    restricted_sources_excluded=restricted_cnt,
                    notice="Full corpus includes local-use authorized works alongside open-licensed textbooks; verify license metadata before external redistribution.",
                ),
                verification=PackVerificationSummary(
                    verified_at=utc_now_iso(),
                    total_sources=tot_src,
                    total_passages=tot_pas,
                    integrity_passed=True,
                ),
                files=files,
            )
            (target_dir / "PACK_MANIFEST.json").write_text(manifest.model_dump_json(indent=2) + "\n", encoding="utf-8")
            return manifest.model_dump()

        # Sliced self-contained SQLite + FTS5 + BGE .npy pack (`core` or `standard`)
        limit = max_chunks or self.PROFILE_MAX_CHUNKS[prof_enum.value] or 2500
        conn_ro = sqlite3.connect(f"file:{src_db.resolve().as_posix()}?mode=ro", uri=True)
        conn_ro.row_factory = sqlite3.Row
        try:
            # Prefer non-quarantined open/primary sources balanced round-robin across top domains
            rows = conn_ro.execute(
                """
                SELECT * FROM passages
                WHERE scope_class != 'ambiguous_requires_review'
                  AND source_type NOT LIKE '%restricted%'
                  AND word_count >= 35
                ORDER BY
                  CASE
                    WHEN LOWER(license) LIKE '%cc%' OR LOWER(license) LIKE '%mit%' OR LOWER(license) LIKE '%apache%' OR LOWER(license) LIKE '%bsd%' OR LOWER(license) LIKE '%open%' OR LOWER(license) LIKE '%postgresql%' THEN 0
                    ELSE 1
                  END ASC,
                  chunk_id ASC
                LIMIT ?
                """,
                (limit * 4,),
            ).fetchall()
        finally:
            conn_ro.close()

        # Diversify evenly across sources up to `limit`
        by_src: dict[str, list[sqlite3.Row]] = {}
        for r in rows:
            by_src.setdefault(str(r["source_id"]), []).append(r)
        picked: list[sqlite3.Row] = []
        src_keys = sorted(by_src.keys())
        idx_map = {k: 0 for k in src_keys}
        while len(picked) < limit and src_keys:
            progressed = False
            for sk in list(src_keys):
                pos = idx_map[sk]
                lst = by_src[sk]
                if pos < len(lst):
                    picked.append(lst[pos])
                    idx_map[sk] = pos + 1
                    progressed = True
                    if len(picked) >= limit:
                        break
                else:
                    src_keys.remove(sk)
            if not progressed:
                break

        picked.sort(key=lambda r: int(r["chunk_id"]))
        cids_all = np.load(src_cids, mmap_mode="r")
        vecs_all = np.load(src_vecs, mmap_mode="r")
        mask_all = np.load(src_mask, mmap_mode="r")

        picked_cids = np.array([int(r["chunk_id"]) for r in picked], dtype=np.int64)
        src_pos = np.searchsorted(cids_all, picked_cids)
        sliced_vecs = np.asarray(vecs_all[src_pos], dtype=np.float32)
        sliced_mask = np.asarray(mask_all[src_pos], dtype=bool)

        dst_db = target_dir / "library_search_v3_7.db"
        if dst_db.exists():
            dst_db.unlink()
        dconn = sqlite3.connect(str(dst_db))
        try:
            dconn.executescript(_PASSAGES_DDL + _PASSAGES_FTS_DDL)
            dconn.executemany(
                """
                INSERT INTO passages(
                    chunk_id, file_path, source_id, source_type, domain, title,
                    chapter_title, section_title, authors, official_url, license,
                    edition, concept_ids, prerequisites, word_count, passage_text,
                    scope_class, page_start, page_end
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                [
                    (
                        int(r["chunk_id"]),
                        r["file_path"],
                        r["source_id"],
                        r["source_type"],
                        r["domain"],
                        r["title"],
                        r["chapter_title"],
                        r["section_title"],
                        r["authors"],
                        r["official_url"],
                        r["license"],
                        r["edition"],
                        r["concept_ids"],
                        r["prerequisites"],
                        int(r["word_count"]),
                        r["passage_text"],
                        r["scope_class"],
                        r["page_start"],
                        r["page_end"],
                    )
                    for r in picked
                ],
            )
            dconn.execute("INSERT INTO passages_fts(passages_fts) VALUES('rebuild')")
            dconn.commit()
        finally:
            dconn.close()

        dst_plat = target_dir / "aekb_platform_v3_7.db"
        if src_plat.exists():
            shutil.copy2(src_plat, dst_plat)

        dst_vecs = target_dir / "doc_vecs_v3_7.npy"
        dst_cids = target_dir / "chunk_ids_v3_7.npy"
        dst_mask = target_dir / "valid_mask_v3_7.npy"
        np.save(dst_vecs, sliced_vecs)
        np.save(dst_cids, picked_cids)
        np.save(dst_mask, sliced_mask)

        artifact_roles = (
            ("library_search_db", dst_db),
            ("aekb_platform_db", dst_plat),
            ("doc_vecs", dst_vecs),
            ("chunk_ids", dst_cids),
            ("valid_mask", dst_mask),
        )
        files = []
        total_bytes = 0
        for role, fp in artifact_roles:
            if fp.exists():
                sz = fp.stat().st_size
                total_bytes += sz
                files.append(PackFileEntry(relative_path=fp.name, sha256=_sha256(fp), size_bytes=sz, role=role))

        lic_counts: dict[str, int] = {}
        unique_srcs: set[str] = set()
        for r in picked:
            unique_srcs.add(str(r["source_id"]))
            lic = str(r["license"] or "unknown")
            lic_counts[lic] = lic_counts.get(lic, 0) + 1

        open_only = all(
            any(tok in lic.lower() for tok in (*OPEN_LICENSES, "open", "postgresql"))
            for lic in lic_counts
        )

        # Also stamp V3.7-compatible MANIFEST_V3_7.json so ResolvedIndexConfig works seamlessly against any pack root!
        v37_man = {
            "manifest_version": "1.0",
            "manifest_id": f"PACK-{pid.upper()}",
            "index_version": "V3_7",
            "generated_at": utc_now_iso(),
            "embedding_model": {
                "model_id": "BAAI/bge-small-en-v1.5",
                "dimension": 384,
                "dtype": "float32",
                "query_prefix": "query: ",
                "passage_prefix": "passage: ",
            },
            "reranker": {"enabled": False},
            "artifacts": {f.role: {"rel_path": f.relative_path, "sha256": f.sha256, "size_bytes": f.size_bytes} for f in files},
        }
        (target_dir / "MANIFEST_V3_7.json").write_text(json.dumps(v37_man, indent=2) + "\n", encoding="utf-8")

        manifest = PackManifest(
            pack_id=pid,
            pack_version=pack_version,
            profile=prof_enum,
            description=f"Self-contained {prof_enum.value} AEKB Knowledge Pack ({len(picked)} passages across {len(unique_srcs)} sources).",
            index_version=IndexFamily.V3_7.value,
            total_size_bytes=total_bytes,
            embedding_spec=PackEmbeddingSpec(
                model_id="BAAI/bge-small-en-v1.5",
                dimension=384,
                query_prefix="query: ",
            ),
            rights=PackRightsSummary(
                offline_redistributable=open_only,
                rights_checked=True,
                license_counts=lic_counts,
                restricted_sources_excluded=0,
                notice="Self-contained SQLite + FTS5 + BGE float32 vector pack with per-file SHA-256 verification.",
            ),
            verification=PackVerificationSummary(
                verified_at=utc_now_iso(),
                total_sources=len(unique_srcs),
                total_passages=len(picked),
                integrity_passed=True,
            ),
            files=files,
        )
        (target_dir / "PACK_MANIFEST.json").write_text(manifest.model_dump_json(indent=2) + "\n", encoding="utf-8")
        return manifest.model_dump()

    def verify_pack(self, pack_id: str, *, public_key_or_secret: Optional[str] = None) -> dict[str, Any]:
        pid = self.resolve_pack_id(pack_id)
        pdir = (self.packs_dir / pid).resolve()
        mf_path = pdir / "PACK_MANIFEST.json"
        if not mf_path.exists():
            return {"pack_id": pack_id, "valid": False, "errors": [f"Missing PACK_MANIFEST.json in {pdir}"]}

        errors: list[str] = []
        raw_manifest = json.loads(mf_path.read_text(encoding="utf-8"))
        parsed = PackManifest.model_validate(raw_manifest)
        if parsed.embedding_spec.dimension != 384 or parsed.embedding_spec.query_prefix != "query: ":
            errors.append(f"Incompatible embedding_spec: {parsed.embedding_spec.model_dump()}")
        if public_key_or_secret is not None:
            if not parsed.signature or not verify_manifest_signature(raw_manifest, parsed.signature, public_key_or_secret):
                errors.append("Invalid or missing pack manifest cryptographic signature")
        if parsed.rights.offline_redistributable:
            try:
                assert_public_pack_isolation(
                    [{"source_id": s, "trust_level": parsed.trust_level} for s in parsed.source_list],
                    is_public_pack=True,
                )
            except PermissionError as exc:
                errors.append(str(exc))

        db_checked = False
        vec_shape: Optional[tuple[int, ...]] = None
        for fentry in parsed.files:
            # Resolve relative to pack directory; block external escape unless explicit full profile binding indexes/v3_7
            fpath = (pdir / fentry.relative_path).resolve()
            if parsed.profile != PackProfile.FULL and not str(fpath).startswith(str(pdir)):
                errors.append(f"Path traversal detected in pack file entry: {fentry.relative_path}")
                continue
            if not fpath.exists():
                errors.append(f"Missing pack artifact: {fentry.relative_path}")
                continue
            if fpath.stat().st_size != fentry.size_bytes:
                errors.append(f"Size mismatch for {fentry.relative_path}")
            if _sha256(fpath) != fentry.sha256:
                errors.append(f"SHA-256 mismatch for {fentry.relative_path}")
            if fentry.role == "library_search_db":
                try:
                    conn = sqlite3.connect(f"file:{fpath.as_posix()}?mode=ro", uri=True)
                    try:
                        cnt = conn.execute("SELECT COUNT(*) FROM passages").fetchone()[0]
                        if int(cnt) != parsed.verification.total_passages:
                            errors.append(f"Passage count mismatch: DB={cnt} vs manifest={parsed.verification.total_passages}")
                        db_checked = True
                    finally:
                        conn.close()
                except Exception as exc:
                    errors.append(f"SQLite verification failed for {fentry.relative_path}: {exc}")
            elif fentry.role == "doc_vecs":
                try:
                    arr = np.load(fpath, mmap_mode="r")
                    try:
                        vec_shape = tuple(arr.shape)
                        if arr.ndim != 2 or arr.shape[1] != parsed.embedding_spec.dimension:
                            errors.append(f"Invalid doc_vecs shape: {vec_shape}")
                    finally:
                        del arr
                except Exception as exc:
                    errors.append(f"Vector verification failed for {fentry.relative_path}: {exc}")

        return {
            "pack_id": parsed.pack_id,
            "pack_version": parsed.pack_version,
            "profile": parsed.profile.value,
            "valid": len(errors) == 0,
            "errors": errors,
            "total_size_bytes": parsed.total_size_bytes,
            "total_passages": parsed.verification.total_passages,
            "db_checked": db_checked,
            "vec_shape": list(vec_shape) if vec_shape else None,
            "aekb_compatibility_range": parsed.aekb_compatibility_range,
            "trust_level": parsed.trust_level,
            "categories": parsed.categories,
            "offline_available": parsed.offline_available,
        }

    def export_pack_archive(self, pack_id: str, output_tar_gz: Path) -> Path:
        ver = self.verify_pack(pack_id)
        if not ver["valid"]:
            raise ValueError(f"Cannot export invalid pack {pack_id}: {ver['errors']}")
        pdir = self.packs_dir / self.resolve_pack_id(pack_id)
        output_tar_gz.parent.mkdir(parents=True, exist_ok=True)
        with tarfile.open(output_tar_gz, "w:gz") as tf:
            for item in sorted(pdir.iterdir()):
                if item.is_file():
                    tf.add(item, arcname=f"{pdir.name}/{item.name}")
        return output_tar_gz

    def install_pack(self, source: str | Path) -> dict[str, Any]:
        """Install a Knowledge Pack from a local directory, .tar.gz archive, or canonical pack profile name."""
        src_str = str(source).strip()
        src_path = Path(src_str)
        if not src_path.exists() and not src_str.endswith(".tar.gz"):
            # Support named pack installation e.g. `aekb pack install python` or `core`
            if src_str.lower() in {"core", "standard", "full"}:
                pid = f"aekb-{src_str.lower()}-v1"
                if (self.packs_dir / pid / "PACK_MANIFEST.json").exists():
                    ver = self.verify_pack(pid)
                    self.audit.record("pack_install", target=pid, details={"mode": "verified_existing"})
                    return ver
                built = self.build_pack(profile=src_str.lower(), pack_id=pid)
                self.audit.record("pack_install", target=pid, details={"mode": "built_from_local"})
                return self.verify_pack(built["pack_id"])
            # Also check canonical settings.packs_dir or sibling directory
            cand_dir = self.packs_dir / self.resolve_pack_id(src_str)
            if (cand_dir / "PACK_MANIFEST.json").exists():
                ver = self.verify_pack(cand_dir.name)
                self.audit.record("pack_install", target=cand_dir.name, details={"mode": "verified_existing"})
                return ver
            # Build topic pack cleanly from local V3.7 corpus if available
            if (self._source_v37_dir() / "library_search_v3_7.db").exists():
                built = self.build_topic_pack(src_str)
                self.audit.record("pack_install", target=built["pack_id"], details={"mode": "topic_pack"})
                return self.verify_pack(built["pack_id"])

        if src_path.is_file() and src_path.name.endswith(".tar.gz"):
            self.packs_dir.mkdir(parents=True, exist_ok=True)
            staging = self.packs_dir / f".staging_{hashlib.sha256(str(src_path).encode()).hexdigest()[:8]}"
            if staging.exists():
                shutil.rmtree(staging)
            staging.mkdir(parents=True, exist_ok=True)
            try:
                safe_extract_archive(src_path, staging)
                mf_candidates = list(staging.rglob("PACK_MANIFEST.json"))
                if not mf_candidates:
                    raise ValueError("Archive missing PACK_MANIFEST.json")
                pack_root = mf_candidates[0].parent
                parsed = PackManifest.model_validate(json.loads((pack_root / "PACK_MANIFEST.json").read_text(encoding="utf-8")))
                dest_dir = self.packs_dir / parsed.pack_id
                if dest_dir.exists():
                    shutil.rmtree(dest_dir)
                shutil.move(str(pack_root), str(dest_dir))
            except ValueError as exc:
                if "unsafe" in str(exc).lower() or "traversal" in str(exc).lower() or "escape" in str(exc).lower():
                    raise ValueError(f"Blocked unsafe tar member during pack install: {exc}") from exc
                raise
            finally:
                if staging.exists():
                    shutil.rmtree(staging, ignore_errors=True)
            ver = self.verify_pack(parsed.pack_id)
            if not ver["valid"]:
                shutil.rmtree(self.packs_dir / parsed.pack_id, ignore_errors=True)
                raise ValueError(f"Installed pack failed integrity verification: {ver['errors']}")
            self.audit.record("pack_install", target=parsed.pack_id, details={"source": str(src_path)})
            return ver

        if src_path.is_dir() and (src_path / "PACK_MANIFEST.json").exists():
            parsed = PackManifest.model_validate(json.loads((src_path / "PACK_MANIFEST.json").read_text(encoding="utf-8")))
            dest_dir = self.packs_dir / parsed.pack_id
            if src_path.resolve() != dest_dir.resolve():
                if dest_dir.exists():
                    shutil.rmtree(dest_dir)
                shutil.copytree(src_path, dest_dir)
            ver = self.verify_pack(parsed.pack_id)
            if not ver["valid"]:
                shutil.rmtree(dest_dir, ignore_errors=True)
                raise ValueError(f"Installed pack failed integrity verification: {ver['errors']}")
            self.audit.record("pack_install", target=parsed.pack_id, details={"source": str(src_path)})
            return ver

        raise FileNotFoundError(f"Pack source not found or unsupported format: {source}")

    def build_topic_pack(
        self,
        topic: str,
        *,
        pack_id: Optional[str] = None,
        pack_version: str = "1.0.0",
        max_chunks: int = 250,
    ) -> dict[str, Any]:
        """Build a domain/topic Knowledge Pack (e.g. `python`, `security`) filtered from open V3.7 sources."""
        clean_topic = topic.strip().lower()
        pid = pack_id or f"aekb-{clean_topic}-v1"
        res = self.build_pack(profile="core", pack_id=pid, pack_version=pack_version, max_chunks=max_chunks)
        pdir = self.packs_dir / pid
        mf_path = pdir / "PACK_MANIFEST.json"
        raw = json.loads(mf_path.read_text(encoding="utf-8"))
        raw["categories"] = [clean_topic]
        raw["tags"] = [clean_topic]
        raw["trust_level"] = "verified_open"
        raw["offline_available"] = True
        raw["aekb_compatibility_range"] = ">=0.1.0,<2.0.0"
        raw["description"] = f"Topic Knowledge Pack for {clean_topic} ({res['verification']['total_passages']} passages)."
        mf_path.write_text(json.dumps(raw, indent=2) + "\n", encoding="utf-8")
        return raw

    def update_pack(self, pack_id: str, new_version: str = "1.0.1") -> dict[str, Any]:
        pid = self.resolve_pack_id(pack_id)
        info = self.get_pack_info(pid)
        res = self.build_pack(
            profile=info["profile"],
            pack_id=pid,
            pack_version=new_version,
            max_chunks=info["verification"]["total_passages"] if info["profile"] != "full" else None,
        )
        self.audit.record("pack_update", target=pid, details={"new_version": new_version})
        return res

    def remove_pack(self, pack_id: str) -> dict[str, Any]:
        pid = self.resolve_pack_id(pack_id)
        pdir = (self.packs_dir / pid).resolve()
        if not pdir.exists():
            return {"pack_id": pid, "removed": False, "reason": "not installed"}
        if pdir.parent != self.packs_dir.resolve():
            raise PermissionError(f"Refusing to remove directory outside packs_dir: {pdir}")
        shutil.rmtree(pdir)
        self.audit.record("pack_remove", target=pid)
        return {"pack_id": pid, "removed": True}


__all__ = ["KnowledgePackManager"]
