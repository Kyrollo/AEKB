"""Cross-agent project-local configuration adapters (Antigravity, Claude Code, Codex, Generic) (W6)."""

from __future__ import annotations

import json
import os
import re
import shutil
import sys
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Optional

from aekb.config import AEKBSettings

SUPPORTED_AGENTS: tuple[str, ...] = ("antigravity", "claude-code", "codex", "generic")


@dataclass(frozen=True)
class AgentAdapterSpec:
    """Declarative project-local layout for a compatible AI coding agent."""

    agent_id: str
    skills_rel_dir: str
    mcp_config_rel_path: Optional[str]
    mcp_format: str  # "json_mcpServers" | "toml_codex" | "none"


ADAPTER_SPECS: dict[str, AgentAdapterSpec] = {
    "antigravity": AgentAdapterSpec(
        agent_id="antigravity",
        skills_rel_dir=".agents/skills",
        mcp_config_rel_path=".agents/mcp.json",
        mcp_format="json_mcpServers",
    ),
    "claude-code": AgentAdapterSpec(
        agent_id="claude-code",
        skills_rel_dir=".claude/skills",
        mcp_config_rel_path=".mcp.json",
        mcp_format="json_mcpServers",
    ),
    "codex": AgentAdapterSpec(
        agent_id="codex",
        skills_rel_dir=".agents/skills",
        mcp_config_rel_path=".codex/config.toml",
        mcp_format="toml_codex",
    ),
    "generic": AgentAdapterSpec(
        agent_id="generic",
        skills_rel_dir="skills",
        mcp_config_rel_path=None,
        mcp_format="none",
    ),
}


def resolve_python_command(settings: AEKBSettings) -> str:
    if os.name == "nt":
        venv_py = settings.root_dir / ".venv" / "Scripts" / "python.exe"
        if venv_py.exists():
            return str(venv_py)
    venv_unix = settings.root_dir / ".venv" / "bin" / "python"
    if venv_unix.exists():
        return str(venv_unix)
    return sys.executable


def build_aekb_mcp_entry(settings: AEKBSettings, *, surface: str = "public") -> dict[str, Any]:
    return {
        "command": resolve_python_command(settings),
        "args": ["-m", "aekb.mcp.server"],
        "env": {
            "PYTHONPATH": str(settings.root_dir / "src"),
            "AEKB_ROOT": str(settings.root_dir),
            "AEKB_MCP_SURFACE": surface,
        },
    }


def merge_json_mcp_config(config_path: Path, entry: dict[str, Any], *, server_key: str = "aekb") -> dict[str, Any]:
    existing: dict[str, Any] = {}
    if config_path.exists():
        try:
            existing = json.loads(config_path.read_text(encoding="utf-8"))
        except Exception:
            existing = {}
    if not isinstance(existing, dict):
        existing = {}
    servers = existing.get("mcpServers")
    if not isinstance(servers, dict):
        servers = {}
    servers[server_key] = entry
    existing["mcpServers"] = servers
    return existing


def remove_json_mcp_entry(config_path: Path, *, server_key: str = "aekb") -> bool:
    if not config_path.exists():
        return False
    try:
        data = json.loads(config_path.read_text(encoding="utf-8"))
    except Exception:
        return False
    if not isinstance(data, dict) or not isinstance(data.get("mcpServers"), dict):
        return False
    if server_key not in data["mcpServers"]:
        return False
    del data["mcpServers"][server_key]
    if data["mcpServers"] or len(data) > 1:
        config_path.write_text(json.dumps(data, indent=2) + "\n", encoding="utf-8")
    else:
        config_path.unlink()
    return True


def _toml_str(val: str) -> str:
    return json.dumps(val)


def render_codex_aekb_section(entry: dict[str, Any]) -> str:
    cmd = _toml_str(str(entry["command"]))
    args = ", ".join(_toml_str(str(a)) for a in entry["args"])
    env_items = ", ".join(f'{k} = {_toml_str(str(v))}' for k, v in entry["env"].items())
    return (
        "# BEGIN AEKB MANAGED MCP\n"
        "[mcp_servers.aekb]\n"
        f"command = {cmd}\n"
        f"args = [{args}]\n"
        f"env = {{ {env_items} }}\n"
        "# END AEKB MANAGED MCP\n"
    )


def merge_codex_toml(config_path: Path, entry: dict[str, Any]) -> str:
    block = render_codex_aekb_section(entry)
    if not config_path.exists():
        return block
    existing = config_path.read_text(encoding="utf-8")
    pattern = re.compile(r"# BEGIN AEKB MANAGED MCP\n.*?# END AEKB MANAGED MCP\n?", re.DOTALL)
    if pattern.search(existing):
        return pattern.sub(block, existing)
    # Strip any prior raw [mcp_servers.aekb] section safely if present without markers
    raw_sec = re.compile(r"(?ms)^\[mcp_servers\.aekb\]\n(?:(?!^\[).*\n?)*")
    cleaned = raw_sec.sub("", existing).rstrip()
    return (cleaned + "\n\n" + block) if cleaned else block


def remove_codex_toml_entry(config_path: Path) -> bool:
    if not config_path.exists():
        return False
    existing = config_path.read_text(encoding="utf-8")
    pattern = re.compile(r"# BEGIN AEKB MANAGED MCP\n.*?# END AEKB MANAGED MCP\n?", re.DOTALL)
    updated = pattern.sub("", existing).strip()
    if updated == existing.strip():
        return False
    if updated:
        config_path.write_text(updated + "\n", encoding="utf-8")
    else:
        config_path.unlink()
    return True


def expand_agent_selection(agent: str) -> list[str]:
    norm = (agent or "antigravity").strip().lower()
    if norm == "all":
        return list(SUPPORTED_AGENTS)
    parts = [p.strip().lower() for p in norm.split(",") if p.strip()]
    out: list[str] = []
    for p in parts:
        if p not in ADAPTER_SPECS:
            raise ValueError(f"Unsupported agent {p!r}; expected one of {SUPPORTED_AGENTS} or 'all'")
        if p not in out:
            out.append(p)
    return out


__all__ = [
    "ADAPTER_SPECS",
    "AgentAdapterSpec",
    "SUPPORTED_AGENTS",
    "build_aekb_mcp_entry",
    "expand_agent_selection",
    "merge_codex_toml",
    "merge_json_mcp_config",
    "remove_codex_toml_entry",
    "remove_json_mcp_entry",
    "resolve_python_command",
]
