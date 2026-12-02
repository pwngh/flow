"""Host for the stdio MCP test: ``python -m flowd.contrib.mcp --host mcp_host:Host``."""

from pathlib import Path

from flowd import load_ir

Onboard = load_ir(str(Path(__file__).parent / "onboard.ir.json"))

# Hosts print, at import as well as inside tools. Over stdio none of it may
# reach the protocol stream.
print("mcp_host loaded")


class Host(Onboard):
    def credit_check(self, id):
        return 750 if id == "ok" else 100

    def record_decision(self, id, approved):
        print(f"recorded {id}: {approved}")
        return True
