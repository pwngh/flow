"""Optional stdio MCP proxy: forwards every message unchanged and keeps a
separate, view-only record of what each MCP server was asked and answered.

``python -m flowd.proxy.stdio --server <name> -- <command> [args...]``.
The record is never merged into a session and never used by the release gate.
"""
