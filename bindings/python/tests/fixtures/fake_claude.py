#!/usr/bin/env python3
"""A stand-in for the ``claude`` command, for ``claude mcp add-json`` and
``claude mcp remove`` only. It edits ``$HOME/.claude.json`` as Claude Code
does (user scope at the top, local scope under the current folder) and never
writes a project's ``.mcp.json``. Each call is appended to ``$FAKE_CLAUDE_LOG``.
"""

import json
import os
import sys
from pathlib import Path

args = sys.argv[1:]
with open(os.environ["FAKE_CLAUDE_LOG"], "a") as log:
    log.write(json.dumps(args) + "\n")
scope = args[args.index("--scope") + 1]
args = args[:args.index("--scope")]
if scope not in ("user", "local") or args[0] != "mcp":
    sys.exit(f"fake claude: unsupported {sys.argv[1:]}")
path = Path(os.environ["HOME"]) / ".claude.json"
data = json.loads(path.read_text()) if path.exists() else {}
if scope == "user":
    servers = data.setdefault("mcpServers", {})
else:
    servers = data.setdefault("projects", {}).setdefault(os.getcwd(), {}).setdefault("mcpServers", {})
if args[1] == "add-json":
    name, entry = args[2], json.loads(args[3])
    if name in servers:
        sys.exit(f"MCP server {name} already exists in {scope} config")
    servers[name] = entry
elif args[1] == "remove":
    if args[2] not in servers:
        sys.exit(f"No MCP server named {args[2]} in {scope} config")
    del servers[args[2]]
else:
    sys.exit(f"fake claude: unsupported {sys.argv[1:]}")
path.write_text(json.dumps(data, indent=2))
