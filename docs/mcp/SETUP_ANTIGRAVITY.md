# Google Antigravity MCP Setup

**Maintainer:** Kerollos Mansour  
**Verification Notice:** Global `~/.gemini/config/mcp_config.json` was intentionally left unchanged in this file-only phase; runtime handshake re-verification is **DEFERRED — NOT RUN**.

Configure `mcp_config.json` (`~/.gemini/config/mcp_config.json` or workspace `.agents/mcp_config.json`) using the canonical root's Python executable:

```json
{
  "mcpServers": {
    "aekb": {
      "command": "E:\\AEKB Skill\\.venv\\Scripts\\python.exe",
      "args": ["-m", "aekb.mcp.server"],
      "env": {
        "AEKB_ROOT": "E:\\AEKB Skill",
        "AEKB_MCP_SURFACE": "public",
        "AEKB_MCP_TRANSPORT": "stdio"
      }
    }
  }
}
```

- Use `AEKB_MCP_SURFACE=public` (7 read-only tools) for normal evidence queries.
- Use `AEKB_MCP_SURFACE=legacy_v1` (42 tools) or `all` (52 tools) only when AEKB project-governance / planning tools (`create_project_plan`, `submit_plan_for_approval`, `get_approval_status`) are required.
