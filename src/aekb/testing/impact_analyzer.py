"""3-tier multi-language change impact analyzer (Python AST + Tree-sitter + Contracts/SQL + Conservative Fallback)."""

from __future__ import annotations

import ast
import os
import re
import subprocess
from pathlib import Path
from typing import Any, Optional

EXT_TO_LANG: dict[str, str] = {
    ".py": "python",
    ".js": "javascript",
    ".jsx": "javascript",
    ".mjs": "javascript",
    ".ts": "typescript",
    ".tsx": "tsx",
    ".java": "java",
    ".cs": "csharp",
    ".c": "c",
    ".h": "c",
    ".cpp": "cpp",
    ".hpp": "cpp",
    ".cc": "cpp",
    ".go": "go",
    ".rs": "rust",
    ".sql": "sql",
}

HIGH_BLAST_FILES: tuple[str, ...] = (
    "dockerfile",
    "docker-compose",
    "pyproject.toml",
    "package.json",
    "go.mod",
    "cargo.toml",
    "openapi",
    "schema.sql",
    "alembic",
    "migration",
)


def _walk_tree_sitter_identifiers(node: Any, source_bytes: bytes, symbols: list[str], imports: list[str]) -> None:
    ntype = node.type
    text = source_bytes[node.start_byte : node.end_byte].decode("utf-8", errors="replace")
    if ntype in (
        "import_statement",
        "import_from_statement",
        "import_declaration",
        "using_directive",
        "preproc_include",
        "use_declaration",
        "import_spec",
    ):
        imports.append(" ".join(text.split())[:200])
    elif ntype in (
        "function_definition",
        "function_declaration",
        "method_declaration",
        "class_definition",
        "class_declaration",
        "interface_declaration",
        "struct_item",
        "function_item",
        "create_table",
        "alter_table",
    ):
        # Extract first identifier child
        for ch in node.children:
            if "identifier" in ch.type or ch.type in ("name", "type_identifier", "object_reference"):
                sym = source_bytes[ch.start_byte : ch.end_byte].decode("utf-8", errors="replace").strip()
                if sym:
                    symbols.append(sym)
                break
    for child in node.children:
        _walk_tree_sitter_identifiers(child, source_bytes, symbols, imports)


def analyze_file_symbols_and_imports(file_path: Path) -> dict[str, Any]:
    """Extract symbols and imports using native Python AST or Tree-sitter, falling back honestly if unavailable."""
    ext = file_path.suffix.lower()
    raw_bytes = file_path.read_bytes() if file_path.exists() and file_path.is_file() else b""
    text = raw_bytes.decode("utf-8", errors="replace")

    if ext == ".py":
        try:
            tree = ast.parse(text)
            syms: list[str] = []
            imps: list[str] = []
            for node in ast.walk(tree):
                if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef)):
                    syms.append(node.name)
                elif isinstance(node, ast.Import):
                    imps.extend(a.name for a in node.names)
                elif isinstance(node, ast.ImportFrom) and node.module:
                    imps.append(node.module)
            return {"language": "python", "parser_tier": "python_ast", "symbols": sorted(set(syms)), "imports": sorted(set(imps)), "confidence": 0.95}
        except SyntaxError:
            pass

    lang = EXT_TO_LANG.get(ext)
    if lang:
        try:
            from tree_sitter_language_pack import get_parser  # type: ignore

            parser = get_parser(lang)
            tree = parser.parse(raw_bytes)
            syms_ts: list[str] = []
            imps_ts: list[str] = []
            _walk_tree_sitter_identifiers(tree.root_node, raw_bytes, syms_ts, imps_ts)
            # SQL table names fallback
            if lang == "sql":
                syms_ts.extend(re.findall(r"(?:CREATE|ALTER|FROM|JOIN|INTO)\s+([a-zA-Z_][a-zA-Z0-9_\.]*)", text, re.IGNORECASE))
            return {
                "language": lang,
                "parser_tier": "tree_sitter",
                "symbols": sorted(set(syms_ts)),
                "imports": sorted(set(imps_ts)),
                "confidence": 0.88 if not tree.root_node.has_error else 0.65,
            }
        except Exception:
            pass

    # Structural regex fallback
    fb_syms = re.findall(r"(?:def|class|function|interface|struct|fn|CREATE\s+TABLE)\s+([A-Za-z_][A-Za-z0-9_]*)", text)
    fb_imps = re.findall(r"(?:import|from|require|using|#include|use)\s+[\"'<]?([A-Za-z0-9_./:-]+)", text)
    return {
        "language": lang or "config_or_unknown",
        "parser_tier": "structural_fallback",
        "symbols": sorted(set(fb_syms)),
        "imports": sorted(set(fb_imps)),
        "confidence": 0.45 if ext not in (".md", ".txt") else 0.8,
    }


def _is_test_file(rel_path: str) -> bool:
    low = rel_path.replace("\\", "/").lower()
    name = Path(low).name
    return (
        "/tests/" in f"/{low}"
        or "/test/" in f"/{low}"
        or name.startswith("test_")
        or name.endswith(("_test.py", ".test.ts", ".test.tsx", ".test.js", ".spec.ts", ".spec.js", "test.java", "tests.cs", "_test.go"))
    )


class MultiLanguageImpactAnalyzer:
    """Computes cross-language blast radius and test selection with conservative fallback expansion."""

    def analyze(
        self,
        repo_path: Path,
        changed_files: Optional[list[str]] = None,
        diff_text: Optional[str] = None,
    ) -> dict[str, Any]:
        root = Path(repo_path).resolve()
        files = list(changed_files or [])
        if not files and (root / ".git").exists():
            proc = subprocess.run(
                ["git", "diff", "--name-only", "HEAD"],
                cwd=str(root),
                capture_output=True,
                text=True,
                timeout=10,
            )
            if proc.returncode == 0:
                files = [ln.strip() for ln in proc.stdout.splitlines() if ln.strip()]

        file_analyses: list[dict[str, Any]] = []
        changed_stems: set[str] = set()
        changed_symbols: set[str] = set()
        high_blast_reasons: list[str] = []
        min_confidence = 1.0
        tiers_used: set[str] = set()

        for rel in files:
            fpath = (root / rel).resolve()
            rel_norm = rel.replace("\\", "/")
            low_rel = rel_norm.lower()
            if any(marker in low_rel for marker in HIGH_BLAST_FILES) or low_rel.endswith((".tf", ".proto", ".graphql", ".yml", ".yaml")):
                high_blast_reasons.append(f"High-blast-radius config/schema/contract file changed: {rel_norm}")
            if any(sec in low_rel for sec in ("auth", "security", "tenant", "permission", "approval", "migration")):
                high_blast_reasons.append(f"Security/data-critical path changed: {rel_norm}")

            info = analyze_file_symbols_and_imports(fpath) if fpath.exists() else {
                "language": EXT_TO_LANG.get(Path(rel).suffix.lower(), "unknown"),
                "parser_tier": "structural_fallback",
                "symbols": [],
                "imports": [],
                "confidence": 0.4,
            }
            tiers_used.add(info["parser_tier"])
            min_confidence = min(min_confidence, float(info["confidence"]))
            changed_stems.add(Path(rel).stem.lower())
            for s in info["symbols"]:
                changed_symbols.add(s)
            file_analyses.append({"file": rel_norm, **info})

        # Scan repo files to find reverse dependents & candidate tests
        repo_tests: list[str] = []
        impacted_modules: set[str] = {fa["file"] for fa in file_analyses}
        impacted_tests: set[str] = set()

        skip_dirs = {".git", ".venv", "venv", "node_modules", "__pycache__", ".pytest_cache", "backups", "25-FULL-TEXT-BOOKS", "36-WAVE5-MASSIVE-BOOK-ACQUISITION"}
        for dirpath, dirnames, filenames in os.walk(root):
            dirnames[:] = [d for d in dirnames if d not in skip_dirs]
            for fn in filenames:
                full = Path(dirpath) / fn
                rel = os.path.relpath(full, root).replace("\\", "/")
                is_t = _is_test_file(rel)
                if is_t:
                    repo_tests.append(rel)
                if full.suffix.lower() not in EXT_TO_LANG:
                    continue
                if full.stat().st_size > 250_000:
                    continue
                content = full.read_text(encoding="utf-8", errors="replace")
                low_c = content.lower()
                stem_hit = any(st in low_c for st in changed_stems if len(st) >= 3)
                sym_hit = any(re.search(rf"\b{re.escape(sym)}\b", content) for sym in changed_symbols if len(sym) >= 4)
                if stem_hit or sym_hit:
                    impacted_modules.add(rel)
                    if is_t:
                        impacted_tests.add(rel)

        conservative_full_run = (
            bool(high_blast_reasons)
            or min_confidence < 0.70
            or "structural_fallback" in tiers_used
            or not impacted_tests
        )

        return {
            "repo_path": str(root),
            "changed_files": [fa["file"] for fa in file_analyses],
            "file_analyses": file_analyses,
            "parser_tiers_used": sorted(tiers_used),
            "confidence": round(min_confidence if file_analyses else 0.5, 2),
            "affected_modules": sorted(impacted_modules),
            "selected_tests": sorted(impacted_tests) if not conservative_full_run else sorted(set(repo_tests) | impacted_tests),
            "targeted_tests": sorted(impacted_tests),
            "conservative_full_run": conservative_full_run,
            "conservative_reasons": high_blast_reasons
            + (["Low parser confidence or fallback parser triggered conservative expansion."] if min_confidence < 0.70 or "structural_fallback" in tiers_used else [])
            + (["No direct test match found; expanding conservatively to all discovered tests."] if not impacted_tests and repo_tests else []),
        }
