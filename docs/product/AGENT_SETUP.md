# Multi-Agent Integration & Setup Guide

AEKB uses declarative project-local adapters (`src/aekb/adapters/agents.py`) so every supported coding agent discovers the open `aekb-engineering` Skill cleanly and connects to the shared local AEKB server without altering global home-directory configurations.

## Supported Agent Adapters

| Adapter Flag (`--agent`) | Skills Copy Destination | MCP Config File & Merge Format | Status Summary |
|---|---|---|---|
| `antigravity` | `.agents/skills/aekb-engineering/` | `.agents/mcp.json` (`mcpServers.aekb`) | **VERIFIED** (installer, MCP config, live 45-task evaluation) |
| `codex` | `.agents/skills/aekb-engineering/` | `.codex/config.toml` (`[mcp_servers.aekb]` block) | **VERIFIED locally** (installer, TOML merge, `codex-cli` binary + `query_aekb.py`; live cloud turn `NOT TESTED`) |
| `claude-code` | `.claude/skills/aekb-engineering/` | `.mcp.json` (`mcpServers.aekb`, `type: "stdio"`) | **Config and local stdio handshake verified; live Claude Code discovery/invocation NOT TESTED** (`claude` CLI unavailable on test host) |
| `generic` | `skills/aekb-engineering/` | `None` (uses `scripts/query_aekb.py` or HTTP `AEKB_API_URL`) | **VERIFIED** |

## Installing Multiple Agents at Once

Windows PowerShell:

```powershell
.\.venv\Scripts\python.exe -m aekb.cli install C:\path\to\project --agent all --pack core --surface public
```

macOS / Linux (including Ubuntu):

```sh
./.venv/bin/python -m aekb.cli install /path/to/project --agent all --pack core --surface public
```

The installer selects `.venv/Scripts/python.exe` on Windows and `.venv/bin/python` on POSIX when present. The generated Claude Code project config uses stdio MCP and the Skill is placed at `.claude/skills/aekb-engineering/`.

Pass `--with-maintainer` only for repositories that manage Knowledge Packs or ingestion workflows (`aekb-knowledge-maintainer`).

## Choosing an MCP Surface (`AEKB_MCP_SURFACE`)

- **`public` (Recommended for coding agents)**: Exposes 7 focused read-only evidence tools (`aekb_search_evidence`, `aekb_get_source`, `aekb_get_passage`, `aekb_find_examples`, `aekb_get_related_evidence`, `aekb_check_evidence`, `aekb_health`) and 3 MCP resources (`aekb://catalog/sources`, `aekb://taxonomy/domains`, `aekb://runtime/health`).
- **`maintainer`**: Adds `aekb_list_packs`, `aekb_verify_pack`, and `aekb_switch_index` on top of `public`.
- **`legacy_v1` (Default when unset)**: Exposes the original 42-tool platform suite for backward compatibility.
- **`all`**: Exposes all 52 tools (`public` + `maintainer` + `legacy_v1`).

## Non-Destructive Merge Guarantees

- **JSON configs (`.agents/mcp.json`, `.mcp.json`)**: Pre-existing `mcpServers` keys and top-level custom settings are preserved; `aekb uninstall` removes only `mcpServers.aekb`.
- **Codex TOML (`.codex/config.toml`)**: AEKB writes a delimited `# BEGIN AEKB MANAGED MCP ... # END AEKB MANAGED MCP` block for `[mcp_servers.aekb]`; `aekb uninstall` removes only that block, leaving all other TOML settings intact.
- **Standalone HTTP Bridge**: Any agent without MCP support can run against `aekb serve-api` by setting `AEKB_API_URL=http://127.0.0.1:8765` (plus `AEKB_API_TOKEN` if configured) and calling `query_aekb.py`.
