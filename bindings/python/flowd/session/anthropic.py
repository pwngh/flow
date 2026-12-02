"""The Anthropic Messages API, as the recorder and reader need it.

``assemble`` turns a response body (a server-sent event stream or one JSON
object) into the answer it carries. ``server_tool_reasons`` finds what a
replay with client-side fixtures can never reproduce: tools Anthropic runs
itself, and its MCP connector.

The server tool names were checked against Anthropic's documentation on
December 2, 2026 (platform.claude.com: tool-use/tool-reference,
tool-use/web-fetch-tool, tool-use/code-execution-tool,
tool-use/tool-search-tool, mcp-connector, build-with-claude/streaming).
"""

from __future__ import annotations

import gzip
import json
import zlib

# ``type`` prefixes of tools Anthropic executes (web search, web fetch, code
# execution, the advisor, tool search) and the MCP connector's toolset.
SERVER_TOOL_TYPES = (
    "web_search_", "web_fetch_", "code_execution_", "advisor_", "tool_search_tool_",
    "mcp_toolset",
)
# ``type`` prefixes of tools the client executes, though Anthropic defines them.
CLIENT_TOOL_TYPES = (
    "custom", "bash_", "text_editor_", "memory_", "computer_", "browser_toolset_",
)
# Answer blocks that only a server-run tool or the MCP connector produces.
SERVER_BLOCKS = {"server_tool_use", "mcp_tool_use", "mcp_tool_result", "mcp_tool_listing"}


def _is_server_block(kind) -> bool:
    return isinstance(kind, str) and (
        kind in SERVER_BLOCKS or (kind.endswith("_tool_result") and kind != "tool_result")
    )


def server_tool_reasons(body: dict | None = None, answer: dict | None = None) -> list[str]:
    """Why a request body or an answer used a provider-executed tool."""
    reasons = []
    if isinstance(body, dict):
        if body.get("mcp_servers"):
            reasons.append("uses the MCP connector (mcp_servers)")
        for tool in body.get("tools") or []:
            kind = tool.get("type") if isinstance(tool, dict) else None
            if kind is None:
                continue
            if kind.startswith(SERVER_TOOL_TYPES):
                reasons.append(f"declares server tool {kind}")
            elif not kind.startswith(CLIENT_TOOL_TYPES):
                reasons.append(f"declares unknown tool type {kind}")
    if isinstance(answer, dict):
        for block in answer.get("content") or []:
            kind = block.get("type") if isinstance(block, dict) else None
            if _is_server_block(kind):
                reasons.append(f"answer has a {kind} block")
    return reasons


def decode_body(body: bytes, encoding: str | None) -> bytes | None:
    """Undo a Content-Encoding. None if it can't be undone here."""
    encoding = (encoding or "identity").strip().lower()
    try:
        if encoding == "identity":
            return body
        if encoding == "gzip":
            return gzip.decompress(body)
        if encoding == "deflate":
            try:
                return zlib.decompress(body)
            except zlib.error:
                return zlib.decompress(body, -zlib.MAX_WBITS)
        if encoding == "zstd":
            from compression import zstd  # Python 3.14

            return zstd.decompress(body)
    except Exception:
        return None
    return None


def _merge(into: dict, update: dict) -> None:
    for k, v in update.items():
        if isinstance(v, dict) and isinstance(into.get(k), dict):
            _merge(into[k], v)
        else:
            into[k] = v


def assemble_sse(text: str) -> dict:
    """Rebuild the answer from a Messages stream.

    Returns ``{"message", "stopped", "events", "error", "problems", "broken"}``:
    ``stopped`` is true only if ``message_stop`` arrived; ``problems`` lists
    anything that could not be read; ``broken`` is true when one of them
    leaves the answer wrong (event data or tool input that is not JSON, a
    block that never stopped, a delta for a block that never started). Unknown event and delta
    types are noted but not fatal.
    """
    message = None
    partial: dict[int, str] = {}
    stopped = False
    events = 0
    error = None
    problems: list[str] = []
    broken = False

    for raw in text.replace("\r\n", "\n").split("\n\n"):
        data_lines = [line[5:].lstrip(" ") for line in raw.split("\n") if line.startswith("data:")]
        if not data_lines:
            continue
        try:
            data = json.loads("\n".join(data_lines))
        except ValueError:
            problems.append("an event's data is not JSON")
            broken = True  # it may have carried part of the answer
            continue
        events += 1
        kind = data.get("type")
        if kind == "message_start":
            message = dict(data.get("message") or {})
            message["content"] = list(message.get("content") or [])
            message["usage"] = dict(message.get("usage") or {})
        elif message is None:
            if kind == "error":
                error = data.get("error")
            elif kind != "ping":
                problems.append(f"{kind} before message_start")
        elif kind == "content_block_start":
            i = data.get("index")
            block = dict(data.get("content_block") or {})
            content = message["content"]
            while len(content) <= i:
                content.append(None)
            content[i] = block
            if block.get("type") in ("tool_use", "server_tool_use", "mcp_tool_use"):
                partial[i] = ""
        elif kind == "content_block_delta":
            i, delta = data.get("index"), data.get("delta") or {}
            block = message["content"][i] if 0 <= i < len(message["content"]) else None
            dtype = delta.get("type")
            if block is None:
                problems.append(f"delta for unknown block {i}")
                broken = True
            elif dtype == "text_delta":
                block["text"] = block.get("text", "") + delta.get("text", "")
            elif dtype == "input_json_delta":
                partial[i] = partial.get(i, "") + delta.get("partial_json", "")
            elif dtype == "thinking_delta":
                block["thinking"] = block.get("thinking", "") + delta.get("thinking", "")
            elif dtype == "signature_delta":
                block["signature"] = delta.get("signature", "")
            elif dtype == "citations_delta":
                block.setdefault("citations", []).append(delta.get("citation"))
            else:
                problems.append(f"unknown delta {dtype}")
        elif kind == "content_block_stop":
            i = data.get("index")
            if i in partial:
                text_in = partial.pop(i)
                try:
                    message["content"][i]["input"] = json.loads(text_in) if text_in else {}
                except ValueError:
                    problems.append(f"tool input of block {i} is not JSON")
                    broken = True
        elif kind == "message_delta":
            for k, v in (data.get("delta") or {}).items():
                message[k] = v
            _merge(message["usage"], data.get("usage") or {})
        elif kind == "message_stop":
            stopped = True
        elif kind == "error":
            error = data.get("error")
        elif kind != "ping":
            problems.append(f"unknown event {kind}")

    if partial:
        problems.append("a tool block never stopped")
        broken = True
    return {"message": message, "stopped": stopped, "events": events, "error": error, "problems": problems,
            "broken": broken}


def assemble(status: int, body: bytes, content_type: str | None, encoding: str | None) -> dict:
    """The answer a response carries, plus what is known about how it ended.

    ``ok`` is true only for a 200 whose stream reached ``message_stop`` (or a
    200 with a whole JSON message).
    """
    decoded = decode_body(body, encoding)
    if decoded is None:
        return {"ok": False, "message": None, "problems": [f"cannot decode content-encoding {encoding}"]}
    text = decoded.decode("utf-8", "replace")
    if (content_type or "").split(";")[0].strip().lower() == "text/event-stream":
        out = assemble_sse(text)
        out["ok"] = (status == 200 and out["stopped"] and out["error"] is None and out["message"] is not None
                     and not out["broken"])
        return out
    try:
        value = json.loads(text)
    except ValueError:
        return {"ok": False, "message": None, "body_text": text, "problems": ["body is not JSON"]}
    if status == 200 and isinstance(value, dict) and value.get("type") == "message":
        return {"ok": True, "message": value, "problems": []}
    # An error body, or another endpoint's answer (count_tokens): kept as is.
    return {"ok": False, "message": None, "json": value, "problems": []}
