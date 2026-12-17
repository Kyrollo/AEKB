# OpenAI Codex MCP Setup

**Maintainer:** Kerollos Mansour  
**Verification Notice:** MCP runtime cutover and live handshake tests are **DEFERRED — NOT RUN** in this file-only consolidation phase.

MCP is a client-server protocol (`stdio` or `streamable_http`), not a global package install. Point Codex's `~/.codex/config.toml` (or project `.codex/config.toml`) to your canonical root's `.venv`:

```toml
[mcp_servers.aekb]
command = "E:\\AEKB Skill\\.venv\\Scripts\\python.exe"
args = ["-m", "aekb.mcp.server"]

[mcp_servers.aekb.env]
AEKB_ROOT = "E:\\AEKB Skill"
AEKB_MCP_SURFACE = "public"
AEKB_MCP_TRANSPORT = "stdio"
```

## Public Surface Tools (`AEKB_MCP_SURFACE=public`)
- `aekb_health`
- `aekb_search_evidence`
- `aekb_get_source`
- `aekb_get_passage`
- `aekb_find_examples`
- `aekb_get_related_evidence`
- `aekb_check_evidence`
