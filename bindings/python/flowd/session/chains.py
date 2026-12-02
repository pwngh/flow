"""Chains: the single-message sessions a session file holds, and whether the
release gate may use each one.

A chain starts with a request whose ``messages`` is one user message of text.
The next request of the chain carries exactly the previous request's
messages, plus the answer as an assistant message, plus one user message
holding a ``tool_result`` for every ``tool_use`` in that answer. Every request
of a chain has the same model, system prompt, tools and settings (all body
fields but ``messages``, ``metadata`` and ``stream``). Bodies are compared as
RFC 8785 canonical JSON after normalization rule 1 (``RULE_VERSION``): the
API's ``cache_control`` markers are ignored where the API puts them (on
messages, content blocks, tool result blocks, system blocks and tool
definitions), because clients move cache breakpoints between rounds. Tool
inputs are compared as they are.

A request that starts no chain and extends none is a side request, listed
apart and never joined. Background (``auxiliary``) requests are always side
requests; ``compaction`` requests never start a chain.
"""

from __future__ import annotations

from dataclasses import dataclass, field

from . import anthropic, jcs

RULE_VERSION = 1

_MEDIA = {"image", "document", "file", "container_upload"}
# Not part of a chain's context. A top-level cache_control is a cache marker.
_SIDE_FIELDS = ("messages", "metadata", "stream", "cache_control")
_ABSENT = object()


def _strip(d):
    return {k: v for k, v in d.items() if k != "cache_control"} if isinstance(d, dict) else d


def _blocks(content):
    """Content blocks without cache markers; tool result blocks too."""
    if not isinstance(content, list):
        return content
    out = []
    for b in content:
        b = _strip(b)
        if isinstance(b, dict) and b.get("type") == "tool_result" and isinstance(b.get("content"), list):
            b = {**b, "content": [_strip(x) for x in b["content"]]}
        out.append(b)
    return out


def normalize_messages(messages: list) -> list:
    """Rule 1 on a message list."""
    out = []
    for m in messages:
        m = _strip(m)
        if isinstance(m, dict) and "content" in m:
            m = {**m, "content": _blocks(m["content"])}
        out.append(m)
    return out


def _context(body: dict) -> dict:
    ctx = {k: v for k, v in body.items() if k not in _SIDE_FIELDS}
    if isinstance(ctx.get("system"), list):
        ctx["system"] = [_strip(b) for b in ctx["system"]]
    if isinstance(ctx.get("tools"), list):
        ctx["tools"] = [_strip(t) for t in ctx["tools"]]
    return ctx


def _same(a, b) -> bool:
    return jcs.canonical(a) == jcs.canonical(b)


def _is_start(messages: list) -> bool:
    if len(messages) != 1 or not isinstance(messages[0], dict) or messages[0].get("role") != "user":
        return False
    content = messages[0].get("content")
    if isinstance(content, str):
        return True
    return isinstance(content, list) and bool(content) and all(
        isinstance(b, dict) and b.get("type") == "text" for b in content
    )


def _media_in_blocks(content) -> str | None:
    """A media block where content blocks go, including inside tool results.
    Tool inputs are not looked into."""
    if not isinstance(content, list):
        return None
    for b in content:
        if not isinstance(b, dict):
            continue
        if b.get("type") in _MEDIA:
            return b["type"]
        if b.get("type") == "tool_result":
            found = _media_in_blocks(b.get("content"))
            if found:
                return found
    return None


def _media(body: dict, answer: dict | None) -> str | None:
    for m in body.get("messages") or []:
        found = _media_in_blocks(m.get("content") if isinstance(m, dict) else None)
        if found:
            return found
    return _media_in_blocks(body.get("system")) or _media_in_blocks((answer or {}).get("content"))


def _tool_ids(content) -> set:
    if not isinstance(content, list):
        return set()
    return {b.get("id") for b in content
            if isinstance(b, dict) and b.get("type") == "tool_use" and isinstance(b.get("id"), str)}


def _header(content: dict, name: str):
    for n, v in content.get("headers") or []:
        if n == name:
            return v
    return None


@dataclass
class ToolCall:
    id: str
    name: str
    input: object
    round: int
    result: object = None
    is_error: bool | None = None
    answered: bool = False


@dataclass
class Round:
    request_n: int
    response_n: int | None
    body: dict
    answer: dict | None
    ok: bool
    attempts: list[int] = field(default_factory=list)  # request numbers of earlier attempts


@dataclass
class Chain:
    first_n: int
    prompt_id: str | None
    request_class: str | None
    agent_id: str | None
    model: str | None
    user: str | None  # metadata.user_id as the agent sent it; advisory
    rounds: list[Round] = field(default_factory=list)
    tool_calls: list[ToolCall] = field(default_factory=list)
    status: str = "eligible"
    reasons: list[str] = field(default_factory=list)
    _rejected: list[str] = field(default_factory=list, repr=False)
    _ineligible: list[str] = field(default_factory=list, repr=False)
    _messages: list = field(default_factory=list, repr=False)  # last round's, normalized
    _context: dict = field(default_factory=dict, repr=False)

    @property
    def eligible(self) -> bool:
        return self.status == "eligible"

    def reject(self, reason: str) -> None:
        if reason not in self._rejected:
            self._rejected.append(reason)

    def disqualify(self, reason: str) -> None:
        if reason not in self._ineligible:
            self._ineligible.append(reason)

    def last_answer_message(self):
        answer = self.rounds[-1].answer
        if answer is None:
            return None
        return normalize_messages([{"role": "assistant", "content": answer.get("content")}])[0]


@dataclass
class Derived:
    chains: list[Chain]
    side: list[int]  # request numbers listed apart


def derive(session) -> Derived:
    requests = [e for e in session.events if e.get("kind") == "request"]
    responses = {e["content"].get("request_n"): e for e in session.events if e.get("kind") == "response"}
    chains: list[Chain] = []
    side: list[int] = []
    failed: set[bytes] = set()  # canonical bodies whose attempt failed, session-wide

    for ev in requests:
        n = ev["n"]
        content = ev["content"]
        body = (content.get("body") or {}).get("json")
        path = (content.get("path") or "").split("?")[0]
        if (content.get("method") != "POST" or path != "/v1/messages" or not isinstance(body, dict)
                or not isinstance(body.get("messages"), list)):
            side.append(n)
            continue
        resp = responses.get(n)
        answer = resp["content"].get("message") if resp else None
        ok = bool(resp and resp["content"].get("ok"))
        messages = normalize_messages(body["messages"])
        whole = jcs.canonical(body)
        request_class = ev.get("request_class")
        if request_class == "auxiliary":
            side.append(n)
            continue
        compacted = request_class == "compaction" or _header(content, "x-claude-code-context-compacted") is not None

        def check(c: Chain) -> None:
            for reason in anthropic.server_tool_reasons(body, answer):
                c.reject(reason)
            media = _media(body, answer)
            if media:
                c.reject(f"has {media} content; only text is accepted")
            if whole in failed:
                c.disqualify("ambiguous: a request identical to a failed attempt (a retry or a new call)")
            if compacted:
                c.disqualify("compaction")
            ctx = _context(body)
            if ctx.get("model", _ABSENT) != c._context.get("model", _ABSENT):
                c.disqualify("the model changed within the chain")
            changed = sorted(k for k in (set(ctx) | set(c._context)) - {"model"}
                             if (k in ctx) != (k in c._context) or not _same(ctx.get(k), c._context.get(k)))
            if changed:
                c.disqualify("settings changed: " + ", ".join(changed))

        def set_round(c: Chain, i: int) -> None:
            """Fill round i from this request and its answer."""
            r = Round(n, resp["n"] if resp else None, body, answer, ok)
            if i < len(c.rounds):
                r.attempts = c.rounds[i].attempts + [c.rounds[i].request_n]
                c.rounds[i] = r
            else:
                c.rounds.append(r)
            c._messages = messages
            c.tool_calls[:] = [t for t in c.tool_calls if t.round != i]
            if ok:
                for b in (answer or {}).get("content") or []:
                    if isinstance(b, dict) and b.get("type") == "tool_use":
                        c.tool_calls.append(ToolCall(b.get("id"), b.get("name"), b.get("input"), i))

        def done() -> None:
            if not ok:
                failed.add(whole)

        same_first = [c for c in chains if messages and _same(c._messages[0], messages[0])]

        def replaced() -> None:
            """A compacted request that names no chain by its transcript or
            tool ids replaced the transcript: the one open chain of the same
            prompt and agent, if there is exactly one, is compacted."""
            if not compacted:
                return
            mine = [c for c in chains if c.prompt_id and not _ended(c)
                    and (c.prompt_id, c.agent_id) == (ev.get("prompt_id"), ev.get("agent_id"))]
            if len(mine) == 1:
                mine[0].disqualify("compaction")

        if _is_start(messages) and request_class != "compaction":
            replaced()
            meta = body.get("metadata") if isinstance(body.get("metadata"), dict) else {}
            c = Chain(n, ev.get("prompt_id"), request_class, ev.get("agent_id"), body.get("model"),
                      meta.get("user_id"))
            c._context = _context(body)
            chains.append(c)
            check(c)
            set_round(c, 0)
            done()
            continue

        prefixed = [c for c in same_first
                    if len(c._messages) <= len(messages) and _same(messages[:len(c._messages)], c._messages)]
        repeats = [c for c in prefixed if len(c._messages) == len(messages)]
        # A continuation names its chain by the answer it sends back.
        extends = [c for c in prefixed if len(c._messages) < len(messages)
                   and _same(messages[len(c._messages)], c.last_answer_message())]

        if repeats:
            c = repeats[-1]
            check(c)
            if c.rounds[-1].ok:
                c.disqualify("ambiguous: the same request was sent again after a complete answer")
            if jcs.canonical(c.rounds[-1].body) == whole:
                set_round(c, len(c.rounds) - 1)  # a retry: it replaces the round
            else:
                c.disqualify("ambiguous: the same messages were sent again with a different body")
            done()
            continue

        open_ = [c for c in extends if not _ended(c)]
        if len(open_) > 1:
            for c in open_:
                c.disqualify("ambiguous: a continuation matches more than one chain")
            side.append(n)
            done()
            continue
        if open_:
            _extend(open_[0], messages, check, set_round)
            done()
            continue

        # Not an exact continuation. Find the chain it came from, by its
        # history or by the tool calls it answers, and say what changed.
        echoed = set()
        for m in messages:
            if isinstance(m, dict) and m.get("role") == "assistant":
                echoed |= _tool_ids(m.get("content"))
        by_ids = [c for c in chains if echoed & {t.id for t in c.tool_calls if isinstance(t.id, str)}]
        # Tool ids name one chain; a shared history may name several.
        origin = by_ids[0] if len(by_ids) == 1 else (extends or prefixed or same_first or by_ids or [None])[-1]
        if origin is None or _ended(origin):
            # Unrelated, or a later turn after a chain that already ended.
            if origin is None:
                replaced()
            side.append(n)
        else:
            check(origin)
            if compacted:
                pass  # check() gave the reason
            elif len(messages) < len(origin._messages):
                origin.disqualify("compaction: the history shrank")
            elif prefixed:
                origin.disqualify("edited history: the answer sent back differs from the one received")
            else:
                origin.disqualify("edited history: an earlier message changed")
        done()

    for c in chains:
        _finish(c, session)
    return Derived(chains, side)


def _ended(c: Chain) -> bool:
    """The chain's last answer is whole and asks for no tool."""
    return c.rounds[-1].ok and not any(t.round == len(c.rounds) - 1 for t in c.tool_calls)


def _extend(c: Chain, messages: list, check, set_round) -> None:
    last = c.rounds[-1]
    calls = [t for t in c.tool_calls if t.round == len(c.rounds) - 1]
    if not last.ok:
        c.disqualify("edited history: it continues from an answer that did not complete")
    rest = messages[len(c._messages) + 1:]
    if len(rest) > 1:
        c.disqualify("inserted content: an extra message after the answer")
    if rest:
        m = rest[0]
        blocks = m.get("content") if isinstance(m, dict) and m.get("role") == "user" else None
        if not isinstance(blocks, list):
            c.disqualify("inserted content: the message after the answer holds no tool results")
            blocks = []
        by_id = {}
        for b in blocks:
            if isinstance(b, dict) and b.get("type") == "tool_result":
                by_id[b.get("tool_use_id")] = b
            else:
                c.disqualify("inserted content: text beside the tool results")
        for t in calls:
            b = by_id.pop(t.id, None)
            if b is not None:
                t.answered, t.result, t.is_error = True, b.get("content"), bool(b.get("is_error", False))
        if by_id:
            c.disqualify("a tool_result answers no tool_use")
    check(c)
    set_round(c, len(c.rounds))


def _finish(c: Chain, session) -> None:
    last = c.rounds[-1]
    incomplete = []
    if not last.ok:
        incomplete.append("the last answer did not complete")
    elif any(t.round == len(c.rounds) - 1 for t in c.tool_calls):
        incomplete.append("the tool results were never sent")
    if any(not t.answered and t.round < len(c.rounds) - 1 for t in c.tool_calls):
        incomplete.append("a tool_use has no tool_result")
    if session.status != "sealed":
        incomplete.append(f"the session file is {session.status}")
    if c._rejected:
        c.status, c.reasons = "rejected", c._rejected + c._ineligible + incomplete
    elif c._ineligible:
        c.status, c.reasons = "ineligible", c._ineligible + incomplete
    elif incomplete:
        c.status, c.reasons = "incomplete", incomplete
    else:
        c.status, c.reasons = "eligible", []
