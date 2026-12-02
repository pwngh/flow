"""``flow view``: a local page of recorded sessions.

A standard-library HTTP server on 127.0.0.1 and a random port. Every request
must carry the random token printed at start (``?t=``, which every link on
the page carries too; no cookie, since a cookie for 127.0.0.1 would reach
any other local port), a ``Host`` of this address (so a web page can't
reach it by rebinding a domain name), and no foreign ``Origin``. Pages are plain HTML
with every recorded value escaped, no script, and a policy that loads
nothing from elsewhere. It only reads.
"""

from __future__ import annotations

import hmac
import html
import json
import secrets
import sys
from datetime import datetime, timezone
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import parse_qs, quote, urlsplit

from ..session import index
from ..session.chains import derive
from ..session.home import PrivacyError, read_key
from ..session.reader import UnsupportedSession, read_session

_CSS = """
body{font:14px/1.45 -apple-system,system-ui,sans-serif;margin:24px;max-width:1100px;color:#1b1b1b;background:#fff}
h1{font-size:20px}h2{font-size:16px;margin-top:28px}h3{font-size:14px;margin:18px 0 6px}
table{border-collapse:collapse;width:100%}td,th{border-bottom:1px solid #ddd;padding:4px 8px;text-align:left;
vertical-align:top}th{font-weight:600}.st{font-weight:600}.eligible,.sealed{color:#17663a}
.ineligible,.incomplete{color:#8a5a00}.rejected,.invalid,.unreadable{color:#a11}
pre{white-space:pre-wrap;word-break:break-word;background:#f6f6f6;padding:6px 8px;margin:4px 0;max-height:320px;
overflow:auto}.muted{color:#666}a{color:#1a4f9c}
@media (prefers-color-scheme: dark){body{background:#151515;color:#e6e6e6}pre{background:#222}
td,th{border-color:#333}.muted{color:#999}a{color:#8ab4f8}}
"""
_CSP = "default-src 'none'; style-src 'unsafe-inline'; img-src 'none'; form-action 'none'; base-uri 'none'"


def _e(value) -> str:
    return html.escape("" if value is None else str(value), quote=True)


def _when(ms) -> str:
    return datetime.fromtimestamp(ms / 1000, timezone.utc).strftime("%Y-%m-%d %H:%M UTC") if ms else "?"


def _page(title: str, body: str) -> bytes:
    return (f"<!doctype html><html><head><meta charset=utf-8><meta name=viewport content='width=device-width'>"
            f"<title>{_e(title)}</title><style>{_CSS}</style></head><body>{body}</body></html>").encode()


def _json(value) -> str:
    return _e(json.dumps(value, indent=2, ensure_ascii=False))


def _text_of(content) -> str:
    if isinstance(content, str):
        return content
    if isinstance(content, list):
        return "\n".join(b.get("text", "") for b in content if isinstance(b, dict) and b.get("type") == "text")
    return json.dumps(content, ensure_ascii=False)


def _label_for(name: str, tools: list, user_labels=None) -> str:
    """The display label (read, change, unknown) and its source, from
    ``flowd.session.labels`` when it is there. Display only: a label grants
    nothing and decides nothing."""
    try:
        from ..session import labels
    except ImportError:
        return ""
    tools = tools if isinstance(tools, list) else []
    tool = next((t for t in tools if isinstance(t, dict) and t.get("name") == name), {"name": name})
    try:
        label = labels.label_tool(tool, user_labels)
    except Exception:  # a display helper never breaks the page
        return ""
    return f"{label.label} ({label.source})"


def _user_labels(home: Path):
    try:
        from ..session import labels
        return labels.load_user_labels(home)
    except Exception:
        return None


class Viewer:
    def __init__(self, home: Path):
        self.home = Path(home)
        self.key = read_key(self.home)
        self.token = secrets.token_urlsafe(24)

    def sessions_page(self) -> bytes:
        index.refresh(self.home)
        rows = index.sessions(self.home, limit=500)
        body = ["<h1>Recorded sessions</h1>",
                f"<p class=muted>{len(rows)} newest. Labels are for reading only; they grant nothing.</p>",
                "<table><tr><th>Started</th><th>Status</th><th>Chains eligible</th><th>Session</th>"
                "<th>Reason</th></tr>"]
        for r in rows:
            link = f"/session?t={quote(self.token)}&file=" + quote(r["file"])
            body.append(
                f"<tr><td>{_e(_when(r['started_ms']))}</td><td class='st {_e(r['status'])}'>{_e(r['status'])}</td>"
                f"<td>{r['eligible_chains']} of {r['chains']}</td><td><a href='{_e(link)}'>{_e(r['file'])}</a></td>"
                f"<td>{_e(r['reason'])}</td></tr>")
        body.append("</table>")
        return _page("Flow sessions", "".join(body))

    def session_page(self, rel: str) -> bytes | None:
        index.refresh(self.home)
        if index.find(self.home, rel) is None:
            return None  # only files the index knows; never a path from the URL
        path = self.home / "sessions" / rel
        try:
            s = read_session(path, self.key)
        except (UnsupportedSession, OSError) as exc:
            return _page(rel, f"<h1>{_e(rel)}</h1><p class='st unreadable'>unreadable: {_e(exc)}</p>")
        d = derive(s)
        user_labels = _user_labels(self.home)  # per page, never shared between requests
        out = [f"<p><a href='/?t={_e(quote(self.token))}'>All sessions</a></p><h1>{_e(rel)}</h1>",
               f"<p>Agent session <b>{_e((s.header.get('agent') or {}).get('session_id'))}</b>, "
               f"upstream {_e(s.header.get('upstream'))}, data {_e(s.header.get('data'))}, started "
               f"{_e(s.header.get('started_at'))}.</p>",
               f"<p>File: <span class='st {_e(s.status)}'>{_e(s.status)}</span> {_e('; '.join(s.reasons))}</p>",
               f"<p class=muted>{len(s.events)} events, {len(d.chains)} chains, {len(d.side)} side requests "
               f"(listed apart, never joined). Identity, if any, is what the agent reported.</p>"]
        for c in d.chains:
            out.append(f"<h2>Chain at event {c.first_n}: <span class='st {_e(c.status)}'>{_e(c.status)}</span></h2>")
            if c.reasons:
                out.append("<ul>" + "".join(f"<li>{_e(r)}</li>" for r in c.reasons) + "</ul>")
            out.append(f"<p class=muted>model {_e(c.model)}, prompt {_e(c.prompt_id)}, request class "
                       f"{_e(c.request_class)}, user {_e(c.user)} (advisory)</p>")
            # A chain starts with exactly one user message.
            first = (c.rounds[0].body.get("messages") or [None])[0] if c.rounds else None
            if isinstance(first, dict):
                out.append(f"<h3>User message</h3><pre>{_e(_text_of(first.get('content')))}</pre>")
            for i, rnd in enumerate(c.rounds):
                ok = "complete" if rnd.ok else "did not complete"
                retries = f", after {len(rnd.attempts)} earlier attempt(s)" if rnd.attempts else ""
                out.append(f"<h3>Round {i + 1}: request {rnd.request_n}, answer {_e(rnd.response_n)} ({ok}{retries})</h3>")
                tools = rnd.body.get("tools") or []
                for b in (rnd.answer or {}).get("content") or []:
                    if not isinstance(b, dict):
                        continue
                    if b.get("type") == "text":
                        out.append(f"<pre>{_e(b.get('text'))}</pre>")
                    elif b.get("type") == "tool_use":
                        call = next((t for t in c.tool_calls if t.id == b.get("id")), None)
                        label = _label_for(b.get("name"), tools, user_labels)
                        out.append(f"<p>Tool call <b>{_e(b.get('name'))}</b> <span class=muted>{_e(b.get('id'))}"
                                   f"{' · ' + _e(label) if label else ''}</span></p><pre>{_json(b.get('input'))}</pre>")
                        if call and call.answered:
                            err = " (error)" if call.is_error else ""
                            out.append(f"<p class=muted>Result{err}</p><pre>{_e(_text_of(call.result))}</pre>")
                        elif call:
                            out.append("<p class=muted>No result recorded.</p>")
                    else:
                        out.append(f"<p class=muted>{_e(b.get('type'))} block</p>")
        if d.side:
            out.append("<h2>Side requests</h2><p class=muted>Requests that start no chain and extend none: "
                       "shown apart, never joined.</p>")
            events = {e["n"]: e for e in s.events}
            answers = {e["content"].get("request_n"): e for e in s.events if e.get("kind") == "response"}
            for n in d.side:
                req = events[n]["content"]
                b = (req.get("body") or {}).get("json")
                b = b if isinstance(b, dict) else {}
                msgs = b.get("messages") if isinstance(b.get("messages"), list) else []
                last = next((m for m in reversed(msgs) if isinstance(m, dict) and m.get("role") == "user"), None)
                out.append(f"<h3>Request {n}: {_e(req.get('method'))} {_e(req.get('path'))}, "
                           f"model {_e(b.get('model'))}, request class {_e(events[n].get('request_class'))}</h3>")
                if last is not None:
                    out.append(f"<p class=muted>Last user message</p><pre>{_e(_text_of(last.get('content')))}</pre>")
                resp = answers.get(n)
                message = resp["content"].get("message") if resp else None
                for blk in (message or {}).get("content") or []:
                    if isinstance(blk, dict) and blk.get("type") == "text":
                        out.append(f"<pre>{_e(blk.get('text'))}</pre>")
                    elif isinstance(blk, dict) and blk.get("type") == "tool_use":
                        label = _label_for(blk.get("name"), b.get("tools") or [], user_labels)
                        out.append(f"<p>Tool call <b>{_e(blk.get('name'))}</b>"
                                   f"{' <span class=muted>' + _e(label) + '</span>' if label else ''}</p>"
                                   f"<pre>{_json(blk.get('input'))}</pre>")
                if resp and message is None:
                    out.append(f"<p class=muted>Answer: status {_e(resp['content'].get('status'))}</p>"
                               f"<pre>{_json(resp['content'].get('json'))}</pre>")
        return _page(rel, "".join(out))


def make_handler(viewer: Viewer, port_ref: list):
    class Handler(BaseHTTPRequestHandler):
        server_version = "flow-view"
        sys_version = ""

        def log_message(self, *args):  # no request lines (they hold paths and tokens)
            pass

        def _send(self, status: int, body: bytes, extra=()):
            self.send_response(status)
            self.send_header("Content-Type", "text/html; charset=utf-8")
            self.send_header("Content-Security-Policy", _CSP)
            self.send_header("X-Content-Type-Options", "nosniff")
            self.send_header("Referrer-Policy", "no-referrer")
            self.send_header("Cache-Control", "no-store")
            self.send_header("Content-Length", str(len(body)))
            for k, v in extra:
                self.send_header(k, v)
            self.end_headers()
            self.wfile.write(body)

        def do_GET(self):
            port = port_ref[0]
            hosts = {f"127.0.0.1:{port}", f"localhost:{port}"}
            if self.headers.get("Host") not in hosts:
                return self._send(403, b"wrong host")
            origin = self.headers.get("Origin")
            if origin is not None and origin not in {f"http://{h}" for h in hosts}:
                return self._send(403, b"foreign origin")
            url = urlsplit(self.path)
            query = parse_qs(url.query)
            given = (query.get("t") or [""])[0]
            if not hmac.compare_digest(given.encode(), viewer.token.encode()):
                return self._send(403, b"open the address flow view printed")
            try:
                if url.path == "/":
                    return self._send(200, viewer.sessions_page())
                if url.path == "/session":
                    page = viewer.session_page((query.get("file") or [""])[0])
                    return self._send(200, page) if page else self._send(404, b"no such session")
            except PrivacyError as exc:
                return self._send(503, _page("Flow sessions", f"<p>{_e(exc)}</p>"))
            return self._send(404, b"not found")

    return Handler


def serve(home: Path, port: int = 0, ready=None) -> ThreadingHTTPServer:
    viewer = Viewer(home)
    port_ref = [port]
    server = ThreadingHTTPServer(("127.0.0.1", port), make_handler(viewer, port_ref))
    port_ref[0] = server.server_address[1]
    server.viewer = viewer
    server.url = f"http://127.0.0.1:{port_ref[0]}/?t={viewer.token}"
    return server


def run(port: int = 0) -> int:
    import os

    from ..session.home import PrivacyError, check_private, flow_home

    os.umask(0o077)
    home = flow_home()
    try:
        check_private(home)
        server = serve(home, port)
    except (PrivacyError, FileNotFoundError) as exc:
        msg = exc if isinstance(exc, PrivacyError) else "nothing has been recorded yet"
        print(f"flow view: {msg}", file=sys.stderr)
        return 2
    print(f"Open {server.url}\nPress Ctrl-C to stop.", flush=True)
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        pass
    finally:
        server.server_close()
    return 0
