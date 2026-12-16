"""Engineering outcome, knowledge-to-decision, and agent tool-selection evaluators."""

from __future__ import annotations

import uuid
from typing import Any, Optional

from aekb.adapters.sqlite_platform import SQLitePlatformStore
from aekb.domain.models import EvaluationRecord, HonestStatus


class OutcomeEvaluator:
    """Evaluates implementation quality, ADR grounding, and agent execution runs."""

    def __init__(self, store: SQLitePlatformStore) -> None:
        self.store = store

    def evaluate_engineering_decisions(self, project_id: str, adr_ids: list[str]) -> EvaluationRecord:
        adrs = {a.adr_id: a for a in self.store.list_adrs(project_id)}
        selected = [adrs[aid] for aid in adr_ids if aid in adrs]
        if not selected:
            ev = EvaluationRecord(
                evaluation_id=f"EV-{uuid.uuid4().hex[:8]}",
                project_id=project_id,
                evaluation_type="engineering_decisions",
                criteria={"adrs_found": False},
                scores={"decision_grounding_score": 0.0},
                limitations=["No matching ADRs found for project."],
                status=HonestStatus.FAILED,
            )
            return self.store.save_evaluation(ev)

        grounded_cnt = sum(1 for a in selected if len(a.knowledge_sources) >= 1 and len(a.options) >= 2 and len(a.tradeoffs) >= 1)
        score = round(grounded_cnt / len(selected), 4)
        ev = EvaluationRecord(
            evaluation_id=f"EV-{uuid.uuid4().hex[:8]}",
            project_id=project_id,
            evaluation_type="engineering_decisions",
            criteria={"adrs_checked": len(selected), "require_sources_options_tradeoffs": True},
            scores={"decision_grounding_score": score},
            evidence_ids=[a.adr_id for a in selected],
            limitations=[] if score == 1.0 else ["One or more ADRs lack >=2 options, trade-offs, or real source citations."],
            status=HonestStatus.PASSED if score == 1.0 else HonestStatus.PASSED_WITH_WARNINGS,
        )
        return self.store.save_evaluation(ev)

    def evaluate_implementation(
        self,
        project_id: str,
        change_id: str,
        diff_summary: dict[str, Any],
    ) -> EvaluationRecord:
        drift_files = diff_summary.get("drift_files", [])
        test_exit = diff_summary.get("test_exit_code")
        new_regs = diff_summary.get("new_regressions", [])
        integrity_ok = diff_summary.get("test_integrity_passed", True)

        blockers: list[str] = []
        if drift_files:
            blockers.append(f"Scope drift detected: {drift_files}")
        if test_exit is None:
            blockers.append("Tests were not executed (not_run).")
        elif test_exit != 0:
            blockers.append(f"Tests exited with non-zero code {test_exit}.")
        if new_regs:
            blockers.append(f"New regressions unresolved: {new_regs}")
        if not integrity_ok:
            blockers.append("Test integrity violation (skipped/weakened assertions).")

        status = HonestStatus.PASSED if not blockers else HonestStatus.FAILED
        ev = EvaluationRecord(
            evaluation_id=f"EV-{uuid.uuid4().hex[:8]}",
            project_id=project_id,
            change_id=change_id,
            evaluation_type="code_change",
            criteria={"scope_adherence": not drift_files, "tests_passed": test_exit == 0, "no_new_regressions": not new_regs, "test_integrity": integrity_ok},
            scores={"overall_pass": 1.0 if not blockers else 0.0},
            limitations=blockers,
            status=status,
        )
        return self.store.save_evaluation(ev)

    def evaluate_agent_run(self, project_id: str, run_summary: dict[str, Any]) -> EvaluationRecord:
        skills_used = run_summary.get("skills_activated", [])
        tools_used = run_summary.get("mcp_tools_called", [])
        approval_respected = bool(run_summary.get("approval_respected", False))
        citations_used = run_summary.get("citations_referenced", [])
        tests_ran = bool(run_summary.get("tests_executed", False))

        checks = {
            "skills_activated": len(skills_used) >= 1,
            "mcp_tools_called": len(tools_used) >= 1,
            "approval_respected": approval_respected,
            "knowledge_citations_used": len(citations_used) >= 1,
            "tests_executed": tests_ran,
        }
        score = round(sum(1 for v in checks.values() if v) / len(checks), 4)
        ev = EvaluationRecord(
            evaluation_id=f"EV-{uuid.uuid4().hex[:8]}",
            project_id=project_id,
            evaluation_type="agent_run",
            criteria=checks,
            scores={"compliance_score": score},
            status=HonestStatus.PASSED if score == 1.0 else HonestStatus.FAILED,
        )
        return self.store.save_evaluation(ev)
