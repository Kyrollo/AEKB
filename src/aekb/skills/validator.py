"""Antigravity Skill format, YAML frontmatter, dependency DAG, and MCP-tool mapping validator."""

from __future__ import annotations

import ast
import json
import re
from pathlib import Path
from typing import Any

import yaml

from aekb.mcp.server import create_mcp_server

PORTABLE_SKILL_NAMES: tuple[str, ...] = (
    "aekb-engineering",
    "aekb-knowledge-maintainer",
)

FORBIDDEN_PORTABLE_PATTERNS: tuple[tuple[str, re.Pattern[str]], ...] = (
    ("windows_drive_path", re.compile(r"[A-Za-z]:\\(?:Users|AEKB|Projects)", re.IGNORECASE)),
    ("gemini_host_path", re.compile(r"\.gemini(?:/|\\)", re.IGNORECASE)),
    ("claude_host_path", re.compile(r"\.claude(?:/|\\)", re.IGNORECASE)),
    ("codex_host_path", re.compile(r"\.codex(?:/|\\)", re.IGNORECASE)),
)


def parse_frontmatter(md_text: str) -> dict[str, Any]:
    m = re.match(r"^---\s*\n(.*?)\n---\s*\n", md_text, re.DOTALL)
    if not m:
        raise ValueError("Missing YAML frontmatter block (`--- ... ---`).")
    data = yaml.safe_load(m.group(1))
    if not isinstance(data, dict):
        raise ValueError("Frontmatter must be a YAML mapping.")
    return data


def validate_skills_directory(
    skills_root: Path,
    available_mcp_tools: set[str] | None = None,
) -> dict[str, Any]:
    """Validate all AEKB Skills under `skills_root` against Antigravity 2.37.0.0 & MCP contracts."""
    if available_mcp_tools is None:
        srv = create_mcp_server()
        available_mcp_tools = {t.name for t in srv._tool_manager.list_tools()}

    errors: list[str] = []
    validated: list[str] = []
    metas: dict[str, dict[str, Any]] = {}

    if not skills_root.exists():
        return {"valid": False, "errors": [f"Missing skills directory: {skills_root}"], "validated": []}

    # Auto-detect consolidated portable Skills layout (W3) vs legacy 12-skill `.agents/skills` layout
    if (
        (skills_root / "aekb-engineering" / "SKILL.md").exists()
        and not (skills_root / "aekb-engineering" / "resources" / "skill.meta.json").exists()
        and not (skills_root / "aekb-engineering-orchestration").exists()
    ):
        return validate_portable_skills_directory(skills_root)

    for sdir in sorted(p for p in skills_root.iterdir() if p.is_dir() and p.name.startswith("aekb-")):
        skill_md = sdir / "SKILL.md"
        meta_file = sdir / "resources" / "skill.meta.json"
        if not skill_md.exists():
            errors.append(f"{sdir.name}: Missing SKILL.md")
            continue
        text = skill_md.read_text(encoding="utf-8")
        try:
            fm = parse_frontmatter(text)
        except Exception as exc:
            errors.append(f"{sdir.name}: Invalid YAML frontmatter: {exc}")
            continue

        if fm.get("name") != sdir.name:
            errors.append(f"{sdir.name}: Frontmatter name '{fm.get('name')}' != directory name '{sdir.name}'")
        desc = str(fm.get("description", "")).strip()
        if len(desc) < 20:
            errors.append(f"{sdir.name}: Description too short for reliable progressive disclosure.")
        if len(text.splitlines()) > 250:
            errors.append(f"{sdir.name}: SKILL.md exceeds 250 lines (keep concise procedural instructions, no book dumps).")

        # Check relative markdown links
        for link_m in re.finditer(r"\[[^\]]+\]\(\./([^)]+)\)", text):
            rel = link_m.group(1)
            if not (sdir / rel).exists():
                errors.append(f"{sdir.name}: Broken relative link './{rel}'")

        if not meta_file.exists():
            errors.append(f"{sdir.name}: Missing resources/skill.meta.json")
            continue

        meta = json.loads(meta_file.read_text(encoding="utf-8"))
        metas[sdir.name] = meta
        for tool_name in meta.get("required_mcp_tools", []):
            if tool_name not in available_mcp_tools:
                errors.append(f"{sdir.name}: References unknown MCP tool '{tool_name}'")

        validated.append(sdir.name)

    # Acyclic dependency check
    for sname, meta in metas.items():
        for dep in meta.get("dependencies", []):
            if dep not in metas:
                errors.append(f"{sname}: Unknown dependency '{dep}'")
    visiting: set[str] = set()
    visited: set[str] = set()

    def _has_cycle(node: str) -> bool:
        if node in visiting:
            return True
        if node in visited:
            return False
        visiting.add(node)
        for dep in metas.get(node, {}).get("dependencies", []):
            if dep in metas and _has_cycle(dep):
                return True
        visiting.remove(node)
        visited.add(node)
        return False

    for sname in metas:
        if _has_cycle(sname):
            errors.append(f"Cycle detected in skill dependencies involving '{sname}'")

    return {
        "valid": len(errors) == 0 and len(validated) == 12,
        "skills_count": len(validated),
        "validated": validated,
        "errors": errors,
    }


def validate_portable_skills_directory(
    skills_root: Path,
    *,
    required_skills: tuple[str, ...] = PORTABLE_SKILL_NAMES,
    max_skill_lines: int = 250,
) -> dict[str, Any]:
    """Validate consolidated portable Agent Skills (`aekb-engineering`, `aekb-knowledge-maintainer`)."""
    errors: list[str] = []
    validated: list[str] = []
    details: dict[str, Any] = {}

    if not skills_root.exists():
        return {
            "valid": False,
            "skills_count": 0,
            "validated": [],
            "errors": [f"Missing portable skills directory: {skills_root}"],
            "details": {},
        }

    for skill_name in required_skills:
        sdir = skills_root / skill_name
        skill_md = sdir / "SKILL.md"
        if not skill_md.exists():
            errors.append(f"{skill_name}: Missing SKILL.md")
            continue

        text = skill_md.read_text(encoding="utf-8")
        try:
            fm = parse_frontmatter(text)
        except Exception as exc:
            errors.append(f"{skill_name}: Invalid YAML frontmatter: {exc}")
            continue

        if fm.get("name") != skill_name:
            errors.append(f"{skill_name}: Frontmatter name {fm.get('name')!r} != {skill_name!r}")

        desc = str(fm.get("description") or "").strip()
        if len(desc) < 40:
            errors.append(f"{skill_name}: Frontmatter description too short for reliable Agent activation.")
        if "not" not in desc.lower():
            errors.append(f"{skill_name}: Frontmatter description should state explicit non-activation boundaries.")

        lines = text.splitlines()
        if len(lines) > max_skill_lines:
            errors.append(f"{skill_name}: SKILL.md has {len(lines)} lines (max {max_skill_lines}).")

        # Validate progressive-disclosure relative links
        linked_files: list[str] = []
        for link_m in re.finditer(r"\[[^\]]+\]\(\./([^)]+)\)", text):
            rel = link_m.group(1)
            linked_files.append(rel)
            target = (sdir / rel).resolve()
            if not target.exists() or target.stat().st_size == 0:
                errors.append(f"{skill_name}: Broken or empty progressive-disclosure link './{rel}'")

        # Reject machine-specific paths and syntax-check any Python helper scripts
        for subfile in sdir.rglob("*"):
            if not subfile.is_file():
                continue
            rel_sub = subfile.relative_to(sdir).as_posix()
            if subfile.suffix.lower() in {".md", ".py", ".json", ".txt", ".yaml", ".yml"}:
                content = subfile.read_text(encoding="utf-8", errors="replace")
                for label, pat in FORBIDDEN_PORTABLE_PATTERNS:
                    if pat.search(content):
                        errors.append(f"{skill_name}/{rel_sub}: Contains forbidden non-portable pattern ({label})")
            if subfile.suffix.lower() == ".py":
                try:
                    ast.parse(subfile.read_text(encoding="utf-8"), filename=str(subfile))
                except SyntaxError as exc:
                    errors.append(f"{skill_name}/{rel_sub}: Python syntax error: {exc}")

        if skill_name == "aekb-engineering":
            if len(linked_files) < 5:
                errors.append(f"{skill_name}: Expected progressive-disclosure links to domain references/")
            if not (sdir / "scripts" / "query_aekb.py").exists():
                errors.append(f"{skill_name}: Missing portable CLI bridge scripts/query_aekb.py")

        validated.append(skill_name)
        details[skill_name] = {
            "line_count": len(lines),
            "linked_references": linked_files,
            "byte_size": sum(p.stat().st_size for p in sdir.rglob("*") if p.is_file()),
        }

    return {
        "valid": len(errors) == 0 and len(validated) == len(required_skills),
        "skills_count": len(validated),
        "validated": validated,
        "errors": errors,
        "details": details,
    }
