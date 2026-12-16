"""Authoritative, idempotent Antigravity PreToolUse hook gate with default-deny shell & realpath boundary checks."""

from __future__ import annotations

import json
import os
import re
import sys
from pathlib import Path
from typing import Any, Optional

from aekb.adapters.sqlite_platform import SQLitePlatformStore
from aekb.config import AEKBSettings, ensure_seeded_runtime_db
from aekb.governance.services import ApprovalRequiredError, ProjectGovernanceService

MUTATING_FILE_TOOLS: frozenset[str] = frozenset({
    "write_file",
    "edit_file",
    "replace_file_content",
    "multi_replace_file_content",
    "delete_file",
})

SHELL_METACHAR_RE = re.compile(r"(&&|\|\||[;|<>`$]|\$\(|\r|\n)")
READONLY_GIT_RE = re.compile(
    r"^git\s+(status(?:\s+--short|\s+-s)?|diff(?:\s+--stat|\s+--name-only)?|log(?:\s+-n\s+\d+|\s+--oneline)*)$"
)
INTERPRETER_OR_DANGEROUS_RE = re.compile(
    r"\b(python|python3|py|node|npm|npx|powershell|pwsh|cmd|bash|sh|zsh|curl|wget|pip|rm|del|rmdir|erase|move|ren|copy|xcopy|robocopy|git\s+push|git\s+reset|git\s+clean|drop\s+table|truncate)\b",
    re.IGNORECASE,
)


def _resolve_real(path_str: str, base_dir: Path) -> Path:
    p = Path(path_str)
    if not p.is_absolute():
        p = base_dir / p
    return Path(os.path.realpath(str(p)))


def _is_within(real_target: Path, real_root: Path) -> bool:
    try:
        return os.path.commonpath([str(real_root).lower(), str(real_target).lower()]) == str(real_root).lower()
    except ValueError:
        return False


def _is_protected_path(rel_posix: str, real_target: Path) -> bool:
    low = rel_posix.lower()
    if low == ".git" or low.startswith(".git/"):
        return True
    home_gemini = os.path.realpath(str(Path.home() / ".gemini")).lower()
    if str(real_target).lower().startswith(home_gemini):
        return True
    return False


def evaluate_pretooluse_payload(
    payload: dict[str, Any],
    settings: Optional[AEKBSettings] = None,
    store: Optional[SQLitePlatformStore] = None,
) -> dict[str, Any]:
    """Evaluate Antigravity PreToolUse stdin JSON and return {decision, reason}."""
    cfg = settings or AEKBSettings()
    db = store or SQLitePlatformStore(ensure_seeded_runtime_db(cfg))
    gov = ProjectGovernanceService(db)

    tool_call = payload.get("toolCall", {})
    tool_name = str(tool_call.get("name", "")).lower()
    tool_id = str(tool_call.get("id", ""))
    args = tool_call.get("args", {}) or {}
    conv_id = str(payload.get("conversationId", "default"))
    step_idx = payload.get("stepIdx", 0)

    dedup_key = f"{conv_id}:{tool_id}:{step_idx}" if tool_id else ""
    if dedup_key:
        cached = db.get_or_record_hook_dedup(dedup_key)
        if cached:
            return {"decision": cached["decision"], "reason": cached["reason"]}

    workspace_paths = payload.get("workspacePaths") or []
    raw_root = workspace_paths[0] if workspace_paths else payload.get("cwd", "")
    if not raw_root:
        res = {"decision": "deny", "reason": "Default-deny: workspace root could not be resolved."}
        if dedup_key:
            db.get_or_record_hook_dedup(dedup_key, res["decision"], res["reason"])
        return res

    real_root = Path(os.path.realpath(str(raw_root)))
    project = db.find_project_by_path(str(real_root))
    project_id = project.project_id if project else ""

    def _finish(decision: str, reason: str) -> dict[str, Any]:
        if dedup_key:
            db.get_or_record_hook_dedup(dedup_key, decision, reason)
        if project_id:
            db.record_audit(project_id, "hook_gate", f"pretooluse:{tool_name}", "tool_call", tool_id or tool_name, decision, {"reason": reason})
        return {"decision": decision, "reason": reason}

    # 1. File-mutating tools: default-deny unless active approved plan + realpath inside root + in scope
    if tool_name in MUTATING_FILE_TOOLS:
        target_arg = args.get("Path") or args.get("TargetFile") or args.get("path") or ""
        if not target_arg:
            return _finish("deny", "Default-deny: mutating file tool missing target path.")
        real_target = _resolve_real(str(target_arg), real_root)
        if not _is_within(real_target, real_root):
            return _finish("deny", f"Boundary escape blocked: '{target_arg}' resolves outside workspace '{real_root}'.")

        rel_posix = os.path.relpath(str(real_target), str(real_root)).replace("\\", "/")
        if _is_protected_path(rel_posix, real_target):
            return _finish("deny", f"Protected path blocked: '{rel_posix}' cannot be modified by tool hook.")

        if not project_id:
            return _finish("deny", "Default-deny: workspace is not registered with an approved AEKB plan.")

        try:
            gov.authorize_workspace_mutation(project_id, touched_files=[rel_posix], action="write_in_scope_files")
            return _finish("allow", f"Approved plan verified for '{rel_posix}'.")
        except ApprovalRequiredError as exc:
            return _finish("deny", str(exc))

    # 2. Shell / command execution: strict default-deny pre-approval; flexible post-approval with unconditional destructive blocks
    if tool_name == "run_command":
        cmd = str(args.get("CommandLine") or args.get("command") or "").strip()
        if not cmd:
            return _finish("deny", "Default-deny: empty command rejected.")

        # Check destructive and out-of-bounds global-config commands regardless of approval
        if re.search(
            r"(\brm\s+-rf\b|\bgit\s+push\b|\bgit\s+reset\s+--hard\b|\bgit\s+clean\s+-[a-z]*f|\bdrop\s+table\b|\btruncate\s+table\b|[\\/]\.gemini\b|[\\/]\.claude\b|[\\/]\.codex\b)",
            cmd,
            re.IGNORECASE,
        ):
            return _finish("deny", "Blocked: destructive or global-config shell command.")

        # Read-only literal git status/diff/log allowed without plan approval
        if not SHELL_METACHAR_RE.search(cmd) and READONLY_GIT_RE.match(cmd):
            return _finish("allow", "Narrow literal read-only git inspection permitted.")

        # Before approval, deny shell metacharacters, interpreters, and mutating commands
        if not project_id:
            return _finish("deny", "Default-deny: shell/interpreter execution blocked without registered approved AEKB plan.")

        try:
            gov.authorize_workspace_mutation(project_id, touched_files=[], action="run_local_tests")
        except ApprovalRequiredError as exc:
            return _finish("deny", f"Default-deny pre-approval: {exc}")

        return _finish("allow", "Approved workspace command permitted under active plan.")

    return _finish("allow", "Non-mutating tool permitted.")


def main() -> None:
    raw = sys.stdin.read()
    try:
        payload = json.loads(raw) if raw.strip() else {}
    except Exception:
        print(json.dumps({"decision": "deny", "reason": "Invalid hook stdin JSON payload."}))
        return
    result = evaluate_pretooluse_payload(payload)
    print(json.dumps(result))


if __name__ == "__main__":
    main()
