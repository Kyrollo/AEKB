# Generic MCP Client Setup

**Maintainer:** Kerollos Mansour  
**Verification Notice:** Runtime MCP startup is **DEFERRED — NOT RUN** in this file-only phase.

![Local Agent and MCP Integration](../../assets/diagrams/06_Local_Agent_MCP_Integration.png)

Any MCP-compatible client can launch AEKB over `stdio`:

- **Command:** `<AEKB_ROOT>/.venv/Scripts/python.exe` (Windows) or `<AEKB_ROOT>/.venv/bin/python` (Linux/macOS)
- **Args:** `["-m", "aekb.mcp.server"]`
- **Environment:**
  - `AEKB_ROOT=<path-to-AEKB>`
  - `AEKB_MCP_SURFACE=public` (or `maintainer`, `legacy_v1`, `all`)
  - `AEKB_MCP_TRANSPORT=stdio`

After connecting, invoke `aekb_health` first to confirm `status`, `active_index`, `degraded`, and `checks`.
