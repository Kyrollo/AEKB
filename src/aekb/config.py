"""Project-local configuration and centralized path resolution for AEKB."""

from __future__ import annotations

import os
import sqlite3
import threading
import uuid
from pathlib import Path
from typing import Optional
from pydantic import Field
from pydantic_settings import BaseSettings, SettingsConfigDict

LEGACY_AEKB_ROOTS: tuple[str, ...] = ()

LEGACY_PREFIX_MAP: tuple[tuple[str, str], ...] = (
    ("29-SOURCE-REGISTRY-AND-INDEX/v3_7/models", "models/embeddings/bge-small-en-v1.5"),
    ("29-SOURCE-REGISTRY-AND-INDEX/v3_7_staging", "data/indexes/v3_7_staging"),
    ("29-SOURCE-REGISTRY-AND-INDEX/v3_7", "data/indexes/v3_7"),
    ("29-SOURCE-REGISTRY-AND-INDEX/aekb_platform.db", "data/databases/platform/aekb_platform.db"),
    ("29-SOURCE-REGISTRY-AND-INDEX/source_registry.db", "data/databases/source-registry/source_registry.db"),
    ("29-SOURCE-REGISTRY-AND-INDEX/library_search.db", "data/databases/search/library_search.db"),
    ("29-SOURCE-REGISTRY-AND-INDEX/semantic_vectors.npz", "data/vectors/semantic_vectors.npz"),
    ("36-WAVE5-MASSIVE-BOOK-ACQUISITION/wave5_registry.db", "data/databases/source-registry/wave5_registry.db"),
    ("36-WAVE5-MASSIVE-BOOK-ACQUISITION/library/books", "knowledge/books/wave5-library"),
    ("36-WAVE5-MASSIVE-BOOK-ACQUISITION/library/official-docs", "knowledge/technical-documents/official-docs"),
    ("36-WAVE5-MASSIVE-BOOK-ACQUISITION/library/_staging", "knowledge/books/metadata/_staging"),
    ("25-FULL-TEXT-BOOKS", "knowledge/books/legacy-full-text"),
    ("26-RESEARCH-PAPERS", "knowledge/research-papers"),
    ("27-TECHNICAL-IMPLEMENTATION-LIBRARY", "knowledge/implementation-examples"),
    ("28-INGESTION-AND-INDEXING-PIPELINE", "scripts/pipeline"),
    ("30-STANDARDS-AND-SPECIFICATIONS", "knowledge/standards"),
    ("31-SCIENTIFIC-SYNTHESES-AND-FOUNDATIONS", "knowledge/extracted-content/scientific-syntheses"),
    ("32-WAVE3-4-REMEDIATION", "reports/historical/32-WAVE3-4-REMEDIATION"),
    ("33-WAVE3-5-REMEDIATION", "reports/historical/33-WAVE3-5-REMEDIATION"),
    ("34-WAVE3-MASTER-RECONCILIATION", "reports/historical/34-WAVE3-MASTER-RECONCILIATION"),
    ("35-WAVE4-ENGINEERING-EXPANSION/ingested-books", "knowledge/books/converted/wave4"),
    ("35-WAVE4-ENGINEERING-EXPANSION", "reports/historical/35-WAVE4-ENGINEERING-EXPANSION"),
    ("36-WAVE5-MASSIVE-BOOK-ACQUISITION", "reports/historical/36-WAVE5-MASSIVE-BOOK-ACQUISITION"),
    ("00-START-HERE", "docs/product/start-here"),
    ("01-SOFTWARE-ENGINEERING", "docs/historical/domain-stubs/01-SOFTWARE-ENGINEERING"),
    ("02-SYSTEM-DESIGN", "docs/historical/domain-stubs/02-SYSTEM-DESIGN"),
    ("03-SOFTWARE-ARCHITECTURE", "docs/historical/domain-stubs/03-SOFTWARE-ARCHITECTURE"),
    ("04-AI-AND-MACHINE-LEARNING", "docs/historical/domain-stubs/04-AI-AND-MACHINE-LEARNING"),
    ("05-LLM-AND-AGENTIC-AI", "docs/historical/domain-stubs/05-LLM-AND-AGENTIC-AI"),
    ("06-RAG-AND-KNOWLEDGE-SYSTEMS", "docs/historical/domain-stubs/06-RAG-AND-KNOWLEDGE-SYSTEMS"),
    ("07-DATABASE-ENGINEERING", "docs/historical/domain-stubs/07-DATABASE-ENGINEERING"),
    ("08-BACKEND-ENGINEERING", "docs/historical/domain-stubs/08-BACKEND-ENGINEERING"),
    ("09-FRONTEND-ENGINEERING", "docs/historical/domain-stubs/09-FRONTEND-ENGINEERING"),
    ("10-UI-UX-AND-DESIGN-SYSTEMS", "docs/historical/domain-stubs/10-UI-UX-AND-DESIGN-SYSTEMS"),
    ("11-API-ENGINEERING", "docs/historical/domain-stubs/11-API-ENGINEERING"),
    ("12-DISTRIBUTED-SYSTEMS", "docs/historical/domain-stubs/12-DISTRIBUTED-SYSTEMS"),
    ("13-DEVOPS-AND-CLOUD", "docs/historical/domain-stubs/13-DEVOPS-AND-CLOUD"),
    ("14-SECURITY-ENGINEERING", "docs/historical/domain-stubs/14-SECURITY-ENGINEERING"),
    ("15-TESTING-AND-QA", "docs/historical/domain-stubs/15-TESTING-AND-QA"),
    ("16-PERFORMANCE-ENGINEERING", "docs/historical/domain-stubs/16-PERFORMANCE-ENGINEERING"),
    ("17-SRE-AND-OBSERVABILITY", "docs/historical/domain-stubs/17-SRE-AND-OBSERVABILITY"),
    ("18-PRODUCT-AND-PLANNING", "docs/historical/domain-stubs/18-PRODUCT-AND-PLANNING"),
    ("19-TECHNICAL-RESEARCH", "docs/historical/domain-stubs/19-TECHNICAL-RESEARCH"),
    ("20-ENGINEERING-BOOKS", "docs/historical/domain-stubs/20-ENGINEERING-BOOKS"),
    ("21-CASE-STUDIES", "docs/historical/domain-stubs/21-CASE-STUDIES"),
    ("22-ARCHITECTURE-TEMPLATES", "docs/historical/domain-stubs/22-ARCHITECTURE-TEMPLATES"),
    ("23-CHECKLISTS", "docs/historical/domain-stubs/23-CHECKLISTS"),
    ("24-REFERENCE-IMPLEMENTATIONS", "docs/historical/domain-stubs/24-REFERENCE-IMPLEMENTATIONS"),
    ("backups/archived_duplicate_docs", "docs/historical/archived_duplicate_docs"),
    ("backups", "backups/project-snapshots"),
    ("reports/final_v3_6", "reports/gates/final_v3_6"),
    ("reports/gate_", "reports/gates/gate_"),
    ("reports/planning_v3_7", "reports/gates/planning_v3_7"),
    ("reports/recovery_audit_v3_6_1_2", "reports/gates/recovery_audit_v3_6_1_2"),
    ("evaluation", "tests/benchmarks/evaluation"),
)


def default_aekb_root() -> Path:
    env_root = os.environ.get("AEKB_ROOT")
    if env_root:
        return Path(env_root).resolve()
    return Path(__file__).resolve().parents[2]


def resolve_aekb_path(raw_path: str | Path, root: Path | None = None) -> Path:
    """Resolve relative, legacy C:, or pre-reorganization paths against active AEKB root."""
    base = (root or default_aekb_root()).resolve()
    s = str(raw_path).strip()
    if not s:
        return base
    s_norm = s.replace("/", "\\")
    rel_part: str | None = None
    for legacy in LEGACY_AEKB_ROOTS:
        leg_norm = legacy.replace("/", "\\").rstrip("\\")
        if s_norm.lower() == leg_norm.lower():
            return base
        if s_norm.lower().startswith(leg_norm.lower() + "\\"):
            rel_part = s_norm[len(leg_norm) + 1:].replace("\\", "/")
            break
    if rel_part is None:
        p = Path(s)
        if p.is_absolute():
            if p.exists():
                return p.resolve()
            return p.resolve()
        rel_part = s.replace("\\", "/").lstrip("./")

    direct = base / rel_part
    if direct.exists():
        return direct.resolve()
    for old_pref, new_pref in LEGACY_PREFIX_MAP:
        if rel_part == old_pref or rel_part.startswith(old_pref + "/"):
            mapped = base / (new_pref + rel_part[len(old_pref):])
            return mapped.resolve()
    if "/" not in rel_part:
        for folder in ("data/manifests", "reports/historical/root-reports"):
            cand = base / folder / rel_part
            if cand.exists():
                return cand.resolve()
    return direct.resolve()


_RUNTIME_SEED_LOCK = threading.Lock()


def _dir_writable(path: Path) -> bool:
    anchor = path
    while not anchor.exists() and anchor.parent != anchor:
        anchor = anchor.parent
    if not anchor.exists():
        return False
    probe = anchor / f".aekb_wprobe_{os.getpid()}_{threading.get_ident()}_{uuid.uuid4().hex[:6]}.tmp"
    try:
        probe.write_text("ok", encoding="utf-8")
        probe.unlink(missing_ok=True)
        return True
    except OSError:
        return False


class AEKBSettings(BaseSettings):
    model_config = SettingsConfigDict(env_prefix="AEKB_", extra="ignore")

    root_dir: Path = Field(default_factory=default_aekb_root)
    runtime_home_override: Path | None = Field(default=None, validation_alias="AEKB_HOME")
    platform_db_override: Path | None = Field(default=None, validation_alias="AEKB_PLATFORM_DB")
    runtime_db_override: Path | None = Field(default=None, validation_alias="AEKB_RUNTIME_DB")
    v37_index_dir_override: Path | None = Field(default=None, validation_alias="AEKB_V37_INDEX_DIR")
    models_dir_override: Path | None = Field(default=None, validation_alias="AEKB_MODELS_DIR")
    api_host: str = "127.0.0.1"
    api_port: int = 8765
    api_token: str = ""
    api_rate_limit_rpm: int = Field(default=600, validation_alias="AEKB_API_RATE_LIMIT_RPM")
    remote_api_url: str = Field(default="", validation_alias="AEKB_API_URL")
    postgres_dsn: str = Field(default="", validation_alias="AEKB_POSTGRES_DSN")
    duckdb_path: Path | None = Field(default=None, validation_alias="AEKB_DUCKDB_PATH")
    default_top_k: int = 8
    max_top_k: int = 50

    @property
    def runtime_home(self) -> Path:
        if self.runtime_home_override is not None:
            return Path(self.runtime_home_override).expanduser().resolve()
        env_home = os.environ.get("AEKB_HOME", "").strip()
        if env_home:
            return Path(env_home).expanduser().resolve()
        return (Path.home() / ".aekb").resolve()

    @property
    def data_dir(self) -> Path:
        return self.root_dir / "data"

    @property
    def registry_dir(self) -> Path:
        return self.data_dir / "databases"

    @property
    def manifests_dir(self) -> Path:
        return self.data_dir / "manifests"

    @property
    def source_registry_db(self) -> Path:
        return self.data_dir / "databases" / "source-registry" / "source_registry.db"

    @property
    def library_search_db(self) -> Path:
        return self.data_dir / "databases" / "search" / "library_search.db"

    @property
    def semantic_vectors_npz(self) -> Path:
        return self.data_dir / "vectors" / "semantic_vectors.npz"

    @property
    def platform_db(self) -> Path:
        return self.platform_db_override or (self.data_dir / "databases" / "platform" / "aekb_platform.db")

    @property
    def legacy_acquisition_db(self) -> Path:
        return self.data_dir / "databases" / "source-registry" / "wave5_registry.db"

    @property
    def books_dir(self) -> Path:
        return self.root_dir / "knowledge" / "books" / "legacy-full-text"

    @property
    def acquired_library_dir(self) -> Path:
        return self.root_dir / "knowledge" / "books" / "wave5-library"

    @property
    def pipeline_dir(self) -> Path:
        return self.root_dir / "scripts" / "pipeline"

    @property
    def backups_dir(self) -> Path:
        return self.root_dir / "backups" / "project-snapshots"

    @property
    def runtime_db(self) -> Path:
        if self.platform_db_override is not None or type(self).platform_db is not AEKBSettings.platform_db:
            return self.platform_db
        if self.runtime_db_override is not None:
            return self.runtime_db_override
        default_path = self.data_dir / "runtime" / "aekb_runtime.db"
        anchor = default_path.parent if default_path.parent.exists() else self.data_dir
        if _dir_writable(anchor):
            return default_path
        return self.runtime_home / "runtime" / "aekb_runtime.db"

    @property
    def indexes_dir(self) -> Path:
        return self.data_dir / "indexes"

    @property
    def packs_dir(self) -> Path:
        return self.data_dir / "packs"

    @property
    def models_dir(self) -> Path:
        if self.models_dir_override is not None:
            return Path(self.models_dir_override).expanduser().resolve()
        env_models = os.environ.get("AEKB_MODELS_DIR", "").strip()
        if env_models:
            return Path(env_models).expanduser().resolve()
        return self.root_dir / "models" / "embeddings" / "bge-small-en-v1.5"

    @property
    def skills_dir(self) -> Path:
        return self.root_dir / "skills"

    @property
    def docs_dir(self) -> Path:
        return self.root_dir / "docs"


def open_sqlite_ro(db_path: Path, *, timeout: float = 30.0) -> sqlite3.Connection:
    """Open a SQLite database in read-only mode, falling back to immutable=1 on read-only mounts."""
    uri_base = f"file:{Path(db_path).resolve().as_posix()}"
    last_error: sqlite3.OperationalError | None = None
    for suffix in ("?mode=ro", "?mode=ro&immutable=1"):
        conn: Optional[sqlite3.Connection] = None
        try:
            conn = sqlite3.connect(uri_base + suffix, uri=True, timeout=timeout)
            conn.row_factory = sqlite3.Row
            conn.execute("SELECT 1 FROM sqlite_master LIMIT 1").fetchone()
            return conn
        except sqlite3.OperationalError as exc:
            last_error = exc
            if conn is not None:
                conn.close()
    assert last_error is not None
    raise last_error


def ensure_seeded_runtime_db(settings: AEKBSettings, knowledge_db_path: Optional[Path] = None) -> Path:
    """Return mutable runtime DB path, seeding once via read-only SQLite backup from immutable platform DB."""
    dst = settings.runtime_db
    if dst == settings.platform_db:
        return dst
    if dst.exists() and dst.stat().st_size > 0:
        return dst
    with _RUNTIME_SEED_LOCK:
        if dst.exists() and dst.stat().st_size > 0:
            return dst
        dst.parent.mkdir(parents=True, exist_ok=True)
        src = knowledge_db_path or settings.platform_db
        if src.exists() and src.stat().st_size > 0:
            tmp = dst.with_name(f"{dst.stem}_{os.getpid()}_{threading.get_ident()}.db.tmp")
            if tmp.exists():
                tmp.unlink()
            src_conn = open_sqlite_ro(src, timeout=30.0)
            try:
                dst_conn = sqlite3.connect(str(tmp), timeout=30.0)
                try:
                    src_conn.backup(dst_conn)
                    dst_conn.commit()
                finally:
                    dst_conn.close()
            finally:
                src_conn.close()
            os.replace(tmp, dst)
    return dst
