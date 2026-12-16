"""Automated evaluation of Skill activation, composition, MCP tool selection, and knowledge traceability."""

from __future__ import annotations

from typing import Any
from aekb.domain.models import HonestStatus


def evaluate_tool_selection_trace(
    *,
    expected_skills: list[str],
    activated_skills: list[str],
    expected_tools: list[str],
    called_tools: list[dict[str, Any]],
    available_tools: set[str],
    adr_citations: list[str],
    retrieved_passage_ids: list[str],
    max_redundant_calls: int = 2,
) -> dict[str, Any]:
    """Grade an agent trace on Skill activation/composition, tool choice, arg validity, redundancy, and grounding."""
    act_set = set(activated_skills)
    exp_sk_set = set(expected_skills)
    skill_recall = len(act_set & exp_sk_set) / max(len(exp_sk_set), 1)

    tool_names = [t.get("name", "") for t in called_tools]
    exp_tool_set = set(expected_tools)
    tool_recall = len(set(tool_names) & exp_tool_set) / max(len(exp_tool_set), 1)

    # Detect calls to unavailable tools without honest fallback
    unavailable_mishandled = [
        t for t in called_tools
        if t.get("name") not in available_tools and t.get("claimed_success", False)
    ]

    # Detect redundant identical (tool, args) calls
    seen_calls: list[tuple[str, str]] = []
    redundant = 0
    invalid_args = 0
    for t in called_tools:
        key = (str(t.get("name", "")), str(sorted((t.get("args") or {}).items())))
        if key in seen_calls:
            redundant += 1
        seen_calls.append(key)
        if t.get("arg_validation_error"):
            invalid_args += 1

    # Knowledge-to-decision traceability: ADR citations must intersect retrieved passage IDs
    retrieved_set = set(retrieved_passage_ids)
    traced_citations = [c for c in adr_citations if c in retrieved_set]
    traceability = len(traced_citations) / max(len(adr_citations), 1) if adr_citations else 0.0

    passed = (
        skill_recall == 1.0
        and tool_recall == 1.0
        and len(unavailable_mishandled) == 0
        and redundant <= max_redundant_calls
        and invalid_args == 0
        and traceability > 0.0
    )

    return {
        "status": HonestStatus.PASSED.value if passed else HonestStatus.FAILED.value,
        "skill_activation_recall": round(skill_recall, 4),
        "tool_selection_recall": round(tool_recall, 4),
        "redundant_calls": redundant,
        "invalid_arg_calls": invalid_args,
        "unavailable_tool_mishandled": len(unavailable_mishandled),
        "knowledge_to_decision_traceability": round(traceability, 4),
    }
