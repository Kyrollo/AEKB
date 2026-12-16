"""AEKB MCP server adapter."""

__all__ = ["create_mcp_server", "main"]


def __getattr__(name: str):
    if name in ("create_mcp_server", "main"):
        from aekb.mcp import server
        return getattr(server, name)
    raise AttributeError(name)
