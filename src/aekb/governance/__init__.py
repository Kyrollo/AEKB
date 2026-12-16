"""Project governance, two-domain approval gate, and host hook gate."""

from __future__ import annotations

from typing import Any

from aekb.governance.services import (
    ApprovalRequiredError,
    ProjectAccessDeniedError,
    ProjectGovernanceService,
)

__all__ = [
    "ApprovalRequiredError",
    "ProjectAccessDeniedError",
    "ProjectGovernanceService",
    "evaluate_pretooluse_payload",
]


def __getattr__(name: str) -> Any:
    if name == "evaluate_pretooluse_payload":
        from aekb.governance.hook_gate import evaluate_pretooluse_payload

        return evaluate_pretooluse_payload
    raise AttributeError(f"module {__name__!r} has no attribute {name!r}")
