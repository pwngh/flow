"""A synthetic HR, Jira and Slack assistant's tools, as an MCP server over stdio.

    python synthetic_assistant.py

For milestone 1's capture run with Claude Code (see
``doc/measurements/m1.md``): every record here is made up, and no call
leaves this process. Writes are kept in memory and answered with an id.
"""

from mcp.server.mcpserver import MCPServer
from mcp.types import ToolAnnotations

EMPLOYEES = {
    "E-17": {"name": "Avery Example", "status": "on leave until 2026-05-04", "manager": "E-02"},
    "E-23": {"name": "Jordan Sample", "status": "active", "manager": "E-02"},
    "E-02": {"name": "Riley Placeholder", "status": "active", "manager": None},
}
TICKETS = [
    {"key": "HR-101", "summary": "Onboarding checklist for E-23", "status": "Open"},
    {"key": "HR-102", "summary": "Update the onboarding checklist template", "status": "Open"},
    {"key": "HR-090", "summary": "Leave paperwork for E-17", "status": "Done"},
]


def build() -> MCPServer:
    server = MCPServer("synthetic-assistant")
    read = ToolAnnotations(read_only_hint=True)
    write = ToolAnnotations(read_only_hint=False, destructive_hint=False)
    created: list[dict] = []
    posted: list[dict] = []

    @server.tool(annotations=read)
    def hr_lookup_employee(id: str) -> dict:
        """Look up an employee record by id, such as E-17."""
        return EMPLOYEES.get(id, {"error": f"no employee {id}"})

    @server.tool(annotations=read)
    def jira_search(text: str, status: str = "Open") -> list[dict]:
        """Search Jira tickets whose summary contains the text, with the given status."""
        return [t for t in TICKETS + created if text.lower() in t["summary"].lower() and t["status"] == status]

    @server.tool(annotations=write)
    def jira_create_ticket(summary: str) -> dict:
        """Create a Jira ticket in the HR project."""
        ticket = {"key": f"HR-{200 + len(created)}", "summary": summary, "status": "Open"}
        created.append(ticket)
        return ticket

    @server.tool(annotations=write)
    def slack_post_message(channel: str, text: str) -> dict:
        """Post a message to a Slack channel, such as #hr-team."""
        posted.append({"channel": channel, "text": text})
        return {"ok": True, "ts": f"1700000000.{len(posted):06d}"}

    return server


if __name__ == "__main__":
    build().run("stdio")
