"""A stdio MCP server that uses the parts of the protocol a proxy must carry.

``python full_protocol_server.py events.log``. It appends what it sees to the
log: ``cancelled <tool>`` when a call is cancelled. Its tools:

- ``ask`` sends a server-initiated ``sampling/createMessage`` request and
  returns the client's answer.
- ``slow`` reports progress, then waits until it is cancelled.
- ``add_tool`` adds the tool ``extra`` and sends
  ``notifications/tools/list_changed``.
- ``look``, ``erase`` and ``plain`` carry tool hints set true, set false and
  left out.

Synthetic data only.
"""

import sys
import warnings

import anyio
from mcp.server.mcpserver import Context, MCPServer
from mcp.types import SamplingMessage, TextContent, ToolAnnotations

warnings.filterwarnings("ignore")


def build(log):
    server = MCPServer("full-protocol")

    @server.tool()
    async def ask(question: str, ctx: Context) -> str:
        result = await ctx.session.create_message(
            [SamplingMessage(role="user", content=TextContent(type="text", text=question))],
            max_tokens=50,
        )
        return result.content.text

    @server.tool()
    async def slow(ctx: Context) -> str:
        try:
            await ctx.report_progress(1, 2, "started")
            await anyio.sleep(60)
        except anyio.get_cancelled_exc_class():
            log("cancelled slow")
            raise
        return "done"

    @server.tool()
    async def add_tool(ctx: Context) -> str:
        @server.tool()
        def extra() -> str:
            return "extra"

        await ctx.session.send_tool_list_changed()
        return "added"

    @server.tool(annotations=ToolAnnotations(
        read_only_hint=True, destructive_hint=False,
        idempotent_hint=True, open_world_hint=False))
    def look(id: str) -> str:
        return "seen " + id

    @server.tool(annotations=ToolAnnotations(
        read_only_hint=False, destructive_hint=True,
        idempotent_hint=False, open_world_hint=True))
    def erase(id: str) -> str:
        return "erased " + id

    @server.tool()
    def plain(id: str) -> str:
        return id

    return server


if __name__ == "__main__":
    path = sys.argv[1]

    def to_file(line):
        with open(path, "a", encoding="utf-8") as fh:
            fh.write(line + "\n")

    build(to_file).run("stdio")
