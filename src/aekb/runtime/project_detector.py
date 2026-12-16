"""Phase 6 Project technology detection and pack recommendation engine."""

from __future__ import annotations

import json
import re
from pathlib import Path
from typing import Any, Iterable

from pydantic import BaseModel, ConfigDict, Field


class ProjectSignalReport(BaseModel):
    """Detected project technologies, signal files, and recommended Knowledge Packs."""

    model_config = ConfigDict(extra="forbid")

    project_root: str
    detected_signals: list[str] = Field(default_factory=list)
    signal_files: list[str] = Field(default_factory=list)
    recommended_packs: list[str] = Field(default_factory=list)
    formatted_summary: str = ""


_DEP_TO_PACK: tuple[tuple[str, str, str], ...] = (
    ("fastapi", "FastAPI", "fastapi"),
    ("pydantic", "Pydantic", "python"),
    ("pytest", "Pytest", "testing"),
    ("sqlite", "SQLite", "sqlite"),
    ("aiosqlite", "SQLite", "sqlite"),
    ("redis", "Redis", "redis"),
    ("psycopg", "PostgreSQL", "postgres"),
    ("asyncpg", "PostgreSQL", "postgres"),
    ("postgres", "PostgreSQL", "postgres"),
    ("sqlalchemy", "SQLAlchemy", "database"),
    ("react", "React", "frontend"),
    ("next", "Next.js", "frontend"),
    ("express", "Express", "node"),
)


def detect_project_signals(project_dir: Path) -> ProjectSignalReport:
    """Inspect standard build/infra manifests in `project_dir` and recommend AEKB packs."""
    root = Path(project_dir).resolve()
    signals: list[str] = []
    files_seen: list[str] = []
    packs: list[str] = []

    def _add_sig(sig: str) -> None:
        if sig not in signals:
            signals.append(sig)

    def _add_pack(pk: str) -> None:
        if pk not in packs:
            packs.append(pk)

    def _scan_text(txt: str) -> None:
        low = txt.lower()
        for tok, label, pk in _DEP_TO_PACK:
            if re.search(rf"\b{re.escape(tok)}\b", low):
                _add_sig(label)
                _add_pack(pk)

    if not root.exists():
        return ProjectSignalReport(
            project_root=str(root),
            detected_signals=[],
            signal_files=[],
            recommended_packs=["core"],
            formatted_summary="Detected: (none)\nRecommended packs: core",
        )

    for py_manifest in ("pyproject.toml", "requirements.txt"):
        fp = root / py_manifest
        if fp.is_file():
            files_seen.append(py_manifest)
            _add_sig("Python")
            _add_pack("python")
            _scan_text(fp.read_text(encoding="utf-8", errors="replace"))

    pkg_json = root / "package.json"
    if pkg_json.is_file():
        files_seen.append("package.json")
        _add_sig("Node.js")
        _add_pack("javascript")
        try:
            data = json.loads(pkg_json.read_text(encoding="utf-8"))
            all_deps = {
                **(data.get("dependencies") or {}),
                **(data.get("devDependencies") or {}),
            }
            _scan_text(" ".join(all_deps.keys()))
        except Exception:
            _scan_text(pkg_json.read_text(encoding="utf-8", errors="replace"))

    if (root / "go.mod").is_file():
        files_seen.append("go.mod")
        _add_sig("Go")
        _add_pack("go")
        _scan_text((root / "go.mod").read_text(encoding="utf-8", errors="replace"))

    if (root / "Cargo.toml").is_file():
        files_seen.append("Cargo.toml")
        _add_sig("Rust")
        _add_pack("rust")
        _scan_text((root / "Cargo.toml").read_text(encoding="utf-8", errors="replace"))

    if (root / "pom.xml").is_file():
        files_seen.append("pom.xml")
        _add_sig("Java")
        _add_pack("java")
        _scan_text((root / "pom.xml").read_text(encoding="utf-8", errors="replace"))

    for docker_file in ("Dockerfile", "docker-compose.yml", "docker-compose.yaml", "compose.yml", "compose.yaml"):
        df = root / docker_file
        if df.is_file():
            files_seen.append(docker_file)
            _add_sig("Docker")
            _add_pack("docker")
            _scan_text(df.read_text(encoding="utf-8", errors="replace"))

    for api_file in ("openapi.yaml", "openapi.yml", "openapi.json", "swagger.json", "swagger.yaml"):
        af = root / api_file
        if af.is_file():
            files_seen.append(api_file)
            _add_sig("OpenAPI")
            _add_pack("secure-api")

    if any(s in signals for s in ("FastAPI", "Express", "OpenAPI")):
        _add_pack("secure-api")

    wf_dir = root / ".github" / "workflows"
    has_ci = (
        (wf_dir.is_dir() and any(wf_dir.glob("*.y*ml")))
        or (root / ".gitlab-ci.yml").is_file()
        or (root / "Jenkinsfile").is_file()
    )
    if has_ci:
        if (root / ".gitlab-ci.yml").is_file():
            files_seen.append(".gitlab-ci.yml")
        elif (root / "Jenkinsfile").is_file():
            files_seen.append("Jenkinsfile")
        else:
            files_seen.append(".github/workflows")
        _add_sig("CI/CD")
        _add_pack("ci-cd")

    if not packs:
        _add_pack("core")

    sig_txt = ", ".join(signals) if signals else "(generic project)"
    pack_txt = ", ".join(packs)
    summary = f"Detected: {sig_txt}\nRecommended packs: {pack_txt}"

    return ProjectSignalReport(
        project_root=str(root),
        detected_signals=signals,
        signal_files=files_seen,
        recommended_packs=packs,
        formatted_summary=summary,
    )


def apply_recommendation_choice(
    report: ProjectSignalReport,
    choice: str | Iterable[str] = "accept_all",
) -> list[str]:
    """Filter recommended packs by user choice: 'accept_all', 'skip', or explicit subset."""
    if isinstance(choice, str):
        norm = choice.strip().lower()
        if norm in {"skip", "none"}:
            return []
        if norm in {"accept_all", "all", "yes"}:
            return list(report.recommended_packs)
        chosen = [c.strip() for c in choice.split(",") if c.strip()]
        return [p for p in chosen if p in report.recommended_packs] or chosen
    selected = [str(c).strip() for c in choice if str(c).strip()]
    return selected


__all__ = ["ProjectSignalReport", "apply_recommendation_choice", "detect_project_signals"]
