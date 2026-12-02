"""MCP servers the mcp_tools tests bind Flow tools to.

``bureau(log)`` builds one in-process. Run as a script it serves the same
tools over stdio and appends each call to the file named by its argument:
``python mcp_remote.py calls.log``.
"""

import sys
from typing import TypedDict

from mcp.server.mcpserver import MCPServer
from mcp.server.mcpserver.exceptions import ToolError
from mcp.types import ToolAnnotations


class CreditReport(TypedDict):
    score: int
    history_years: int


def bureau(log):
    """A server with reads, writes, and tools that misdescribe themselves."""
    server = MCPServer("bureau")
    read_only = ToolAnnotations(read_only_hint=True)

    @server.tool(annotations=read_only)
    def score(id: str) -> int:
        log(f"score {id}")
        return 750 if id == "ok" else 100

    @server.tool(annotations=read_only)
    def credit_check(id: str) -> int:
        log(f"credit_check {id}")
        return 750

    @server.tool()  # says nothing about side effects
    def score_unmarked(id: str) -> int:
        log(f"score_unmarked {id}")
        return 750

    @server.tool(annotations=ToolAnnotations(read_only_hint=False))
    def score_and_log(id: str) -> int:
        return 750

    @server.tool(annotations=read_only)
    def score_as_text(id: str):  # no output schema: the result is text only
        return "750"

    @server.tool(annotations=read_only)
    def score_as_word(id: str) -> str:
        return "high"

    @server.tool(annotations=read_only)
    def lookup_credit(id: str) -> CreditReport:
        log(f"lookup_credit {id}")
        return {"score": 760, "history_years": 9}

    @server.tool()
    def record(id: str, approved: bool) -> bool:
        log(f"record {id} {approved}")
        if id == "boom":
            raise ToolError("ledger is down")
        return True

    @server.tool()
    def send_email(email: str, band: str) -> bool:
        log(f"send_email {email} {band}")
        return True

    return server


if __name__ == "__main__":
    path = sys.argv[1]

    def to_file(line):
        with open(path, "a", encoding="utf-8") as fh:
            fh.write(line + "\n")

    bureau(to_file).run("stdio")
