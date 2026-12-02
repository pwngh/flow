"""Optional, batteries-included integrations (extra dependencies).

``flowd.contrib.anthropic`` needs the ``anthropic`` SDK; install it with the
``[anthropic]`` extra (``pip install "flowd[anthropic]"``).

``flowd.contrib.mcp`` serves a Flow program to MCP clients and needs the
``mcp`` SDK; install it with the ``[mcp]`` extra (``pip install "flowd[mcp]"``).

``flowd.contrib.mcp_tools`` is the other direction: a flow's declared tools are
served by MCP servers. It needs the same extra.
"""
