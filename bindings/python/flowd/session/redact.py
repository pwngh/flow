"""Redaction before anything is written.

The recorder passes every event's content through ``Redactor.event`` before
the writer, an index or a log sees it. A redacted value becomes
``[redacted:<kind>:<hmac8>]``: the first 8 hex digits of a keyed hash of the
value, so equal values stay equal and nobody can test a guess without the
install key.

What is redacted:

- credential shapes (``flowd.redactors``' patterns: Anthropic, OpenAI, AWS and
  GitHub keys, bearer tokens), kind ``secret``;
- the configured ``patterns`` (regular expressions), kind ``pattern``;
- the whole value of any JSON key named in ``keys``, at any depth, kind ``key``;
- the values of headers on the deny-list, kind ``header``;
- a request body that is not JSON, which can't be searched: only its length
  is kept.

``event`` also returns which parts changed: ``model_input``,
``tool_arguments``, ``tool_results``, ``answer``, ``headers``. A session whose
redaction changed a replay input is excluded from the gate once real data is
allowed.
"""

from __future__ import annotations

import base64
import hashlib
import hmac
import json
import re

from ..redactors import _DEFAULT_PATTERNS

POLICY = "default"
VERSION = 1

DENY_HEADERS = {"authorization", "x-api-key", "cookie", "set-cookie", "proxy-authorization"}


class Redactor:
    def __init__(self, key: bytes, *, patterns=(), keys=(), deny_headers=DENY_HEADERS):
        self._key = key
        self._rules = [(re.compile(p.decode()), "secret") for p in _DEFAULT_PATTERNS]
        self._rules += [(re.compile(p), "pattern") for p in patterns]
        self._keys = set(keys)
        self._deny = {h.lower() for h in deny_headers}

    def token(self, value: str, kind: str) -> str:
        mac = hmac.new(self._key, b"redact\0" + value.encode("utf-8", "surrogatepass"), hashlib.sha256)
        return f"[redacted:{kind}:{mac.hexdigest()[:8]}]"

    def text(self, s: str) -> str:
        """Every rule's matches, found in the original string. Overlapping
        matches merge into one span, replaced once (with the first match's
        kind), so no part of either is left."""
        spans = sorted((m.start(), m.end(), kind) for rx, kind in self._rules
                       for m in rx.finditer(s) if m.end() > m.start())
        if not spans:
            return s
        merged = []
        for start, end, kind in spans:
            if merged and start < merged[-1][1]:
                merged[-1][1] = max(merged[-1][1], end)
            else:
                merged.append([start, end, kind])
        out, pos = [], 0
        for start, end, kind in merged:
            out += [s[pos:start], self.token(s[start:end], kind)]
            pos = end
        out.append(s[pos:])
        return "".join(out)

    def _walk(self, value, part, changed: set, path: tuple = ()):
        """Redact a JSON value. Key rules apply at every level. A message's
        content blocks (``_BLOCKS`` says where they are) count as the part
        they are, for everything inside them: a ``tool_use`` block's as tool
        arguments, a ``tool_result``'s as tool results."""
        if isinstance(value, str):
            out = self.text(value)
            if out != value:
                changed.add(part)
            return out
        if isinstance(value, list):
            return [self._walk(v, part, changed, path + (i,)) for i, v in enumerate(value)]
        if isinstance(value, dict):
            if _is_block(path) and isinstance(value.get("type"), str):
                part = {"tool_use": "tool_arguments", "tool_result": "tool_results"}.get(value["type"], part)
            out = {}
            for k, v in value.items():
                name = self.text(k)
                if name != k:
                    changed.add(part)
                if k in self._keys and v is not None:
                    changed.add(part)
                    out[name] = self.token(_flat(v), "key")
                else:
                    out[name] = self._walk(v, part, changed, path + (k,))
            return out
        return value

    def json(self, value):
        """Redact any JSON value (the proxy's records)."""
        return self._walk(value, "record", set())

    def _headers(self, headers, changed: set):
        out = []
        for pair in headers or []:
            name, value = pair[0], pair[1]
            if name.lower() in self._deny:
                changed.add("headers")
                value = self.token(value, "header")
            else:
                new = self.text(value)
                if new != value:
                    changed.add("headers")
                value = new
            out.append([name, value])
        return out

    def event(self, kind: str, content: dict) -> tuple[dict, list[str]]:
        changed: set[str] = set()
        content = dict(content)
        headers = self._headers(content.pop("headers", None), changed)
        if kind == "request":
            body = content.get("body") or {}
            if "base64" in body:
                changed.add("model_input")
                content["body"] = {"omitted_bytes": len(base64.b64decode(body["base64"]))}
            content = self._walk(content, "model_input", changed)
        else:
            content = self._walk(content, "answer", changed)
        content["headers"] = headers
        return content, sorted(changed)


# Where content blocks are, in the stored content: a request's
# body.json.messages[i].content[j], and a response's message.content[j].
_BLOCKS = (("body", "json", "messages", int, "content", int), ("message", "content", int))


def _is_block(path: tuple) -> bool:
    return any(len(path) == len(shape) and all(
        isinstance(p, int) if s is int else p == s for p, s in zip(path, shape)) for shape in _BLOCKS)


def _flat(value) -> str:
    return value if isinstance(value, str) else json.dumps(value, sort_keys=True, separators=(",", ":"))
