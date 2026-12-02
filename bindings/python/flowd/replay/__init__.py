"""Fixture-only replay: a recorded chain on a candidate model or prompt.

Every tool result comes from the recording. Replay has no route to any tool:
it imports no MCP client, no process or HTTP library, and talks only to the
model, through the model client it is given.
"""
