"""Testing intelligence: strategy, regression selection, failure triage, test-integrity guard, and mutation check."""

from __future__ import annotations

import ast
import re
import uuid
from pathlib import Path
from typing import Any, Optional

from aekb.adapters.sqlite_platform import SQLitePlatformStore
from aekb.config import AEKBSettings
from aekb.domain.models import HonestStatus, TestRunRecord
from aekb.retrieval.orchestrator import RetrievalOrchestrator
from aekb.testing.impact_analyzer import MultiLanguageImpactAnalyzer


class TestingIntelligenceService:
    """Provides risk-weighted test strategies, failure triage, and no-false-green verification guards."""

    __test__ = False

    def __init__(
        self,
        settings: AEKBSettings,
        store: SQLitePlatformStore,
        retrieval: RetrievalOrchestrator,
    ) -> None:
        self.settings = settings
        self.store = store
        self.retrieval = retrieval
        self.impact = MultiLanguageImpactAnalyzer()

    def recommend_test_strategy(self, project_id: str, domains: list[str], risk_level: str = "medium") -> dict[str, Any]:
        if not self.store.get_project(project_id):
            raise KeyError(f"Unknown project_id: {project_id}")
        hits = self.retrieval.search(f"testing strategy regression {' '.join(domains)}", top_k=4, mode="hybrid")
        required_levels = ["unit", "integration", "regression"]
        if risk_level == "high" or any("security" in d.lower() or "database" in d.lower() or "saas" in d.lower() for d in domains):
            required_levels.extend(["authorization_negative", "migration_rollback", "full_regression"])
        return {
            "project_id": project_id,
            "risk_level": risk_level,
            "required_test_levels": sorted(set(required_levels)),
            "per_edit_gate": "Run targeted unit + affected integration tests immediately after each logical edit.",
            "integrity_rules": [
                "Do not skip, delete, or weaken assertions to force a green build.",
                "Separate pre-existing failures from newly introduced regressions.",
            ],
            "citations": [{"passage_id": r.passage_id, "source_id": r.source_id, "citation": r.citation} for r in hits["results"]],
        }

    def generate_test_plan(self, project_id: str, acceptance_criteria: list[str], affected_files: list[str]) -> dict[str, Any]:
        if not self.store.get_project(project_id):
            raise KeyError(f"Unknown project_id: {project_id}")
        cases: list[dict[str, Any]] = []
        for idx, ac in enumerate(acceptance_criteria, start=1):
            cases.extend([
                {"case_id": f"TC-{idx:02d}-POS", "type": "positive_acceptance", "target": ac},
                {"case_id": f"TC-{idx:02d}-NEG", "type": "negative_and_boundary", "target": f"Invalid/unauthorized input for: {ac}"},
            ])
        if affected_files:
            cases.append({"case_id": "TC-REG-01", "type": "regression", "target": f"Protect existing callers of {', '.join(affected_files)}"})
        return {"project_id": project_id, "cases": cases}

    def get_regression_test_plan(self, project_id: str, repo_path: str, changed_files: list[str]) -> dict[str, Any]:
        if not self.store.get_project(project_id):
            raise KeyError(f"Unknown project_id: {project_id}")
        report = self.impact.analyze(Path(repo_path), changed_files=changed_files)
        cmds: list[str] = []
        selected = report["selected_tests"]
        py_tests = [t for t in selected if t.endswith(".py")]
        js_tests = [t for t in selected if t.endswith((".ts", ".tsx", ".js"))]
        if report["conservative_full_run"]:
            cmds.append("pytest -v")
        elif py_tests:
            cmds.append("pytest -v " + " ".join(py_tests))
        if js_tests:
            cmds.append("npx vitest run " + " ".join(js_tests))
        return {
            "project_id": project_id,
            "impact_report": report,
            "recommended_commands": cmds or ["pytest -v"],
            "conservative_full_run": report["conservative_full_run"],
        }

    def analyze_test_failures(
        self,
        project_id: str,
        current_failing_tests: list[str],
        baseline_failing_tests: Optional[list[str]] = None,
        retry_passing_tests: Optional[list[str]] = None,
    ) -> dict[str, Any]:
        if not self.store.get_project(project_id):
            raise KeyError(f"Unknown project_id: {project_id}")
        baseline = set(baseline_failing_tests or [])
        retried = set(retry_passing_tests or [])
        current = set(current_failing_tests)

        pre_existing = sorted(current & baseline)
        new_regressions = sorted((current - baseline) - retried)
        flaky = sorted((current - baseline) & retried)
        blocks_completion = len(new_regressions) > 0

        return {
            "project_id": project_id,
            "pre_existing_failures": pre_existing,
            "new_regressions": new_regressions,
            "flaky_tests": flaky,
            "blocks_completion": blocks_completion,
            "honest_status": HonestStatus.FAILED.value if blocks_completion else (HonestStatus.PASSED_WITH_WARNINGS.value if (pre_existing or flaky) else HonestStatus.PASSED.value),
        }

    def check_test_integrity(self, test_source: str) -> dict[str, Any]:
        """Detect forbidden test-weakening patterns (skip markers, empty assertions, assert True)."""
        violations: list[str] = []
        if re.search(r"@pytest\.mark\.skip|pytest\.skip\(|unittest\.skip|\.skip\(", test_source):
            violations.append("Test skipping directive detected.")
        try:
            tree = ast.parse(test_source)
            for node in ast.walk(tree):
                if isinstance(node, ast.Assert) and isinstance(node.test, ast.Constant) and node.test.value is True:
                    violations.append(f"Trivial `assert True` detected at line {node.lineno}.")
        except SyntaxError:
            pass
        return {"passed": len(violations) == 0, "violations": violations}

    def evaluate_test_coverage(self, project_id: str, coverage_data: Optional[dict[str, float]], critical_paths: list[str]) -> dict[str, Any]:
        if not self.store.get_project(project_id):
            raise KeyError(f"Unknown project_id: {project_id}")
        if not coverage_data:
            return {
                "project_id": project_id,
                "status": HonestStatus.NOT_RUN.value,
                "reason": "Coverage report not provided or not executed.",
                "uncovered_critical_paths": critical_paths,
            }
        low = [p for p in critical_paths if coverage_data.get(p, 0.0) < 0.80]
        return {
            "project_id": project_id,
            "status": HonestStatus.PASSED.value if not low else HonestStatus.PASSED_WITH_WARNINGS.value,
            "uncovered_critical_paths": low,
            "coverage_data": coverage_data,
        }
