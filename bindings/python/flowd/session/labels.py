"""Tool labels for display: ``read``, ``change`` or ``unknown``, with their source.

Labels help a person read a session. They are never permission to run
anything and never decide the release gate. The gateway sees only the tool
definitions sent to the model (name, description, input schema), so a label
comes from, in order:

1. ``user``: a label a person accepted, keyed by the tool's name and the
   SHA-256 of its definition, so it lapses when the definition changes.
2. ``name``: a fixed table for Claude Code's own tools, then the words in the
   tool's name, then the words in the first sentence of its description,
   against the word lists in ``label_rules.json``. When one step finds both
   read and change words, change wins.
3. ``none``: ``unknown``.

MCP hints are not used here; they appear only in the proxy's own record.
"""

from __future__ import annotations

import fcntl
import hashlib
import json
import os
import re
import tempfile
from dataclasses import dataclass
from functools import lru_cache
from pathlib import Path
from typing import Mapping

from . import jcs
from .home import ensure_dir

LABELS = ("read", "change", "unknown")
USER_LABELS = ("read", "change")
_MCP_PREFIX = re.compile(r"^mcp__.+?__")
# A sentence ends at . ? or ! before a space, or at a blank line; a single
# line break is a wrap, not an end.
_SENTENCE_END = re.compile(r"[.?!](\s|$)|\n\s*\n")


@dataclass(frozen=True)
class Label:
    label: str  # read | change | unknown
    source: str  # user | name | none
    why: str | None  # what matched, for display: "claude_code", "name: create", ...


@lru_cache(maxsize=1)
def rules() -> dict:
    """The packaged word lists and table (``label_rules.json``)."""
    return json.loads((Path(__file__).parent / "label_rules.json").read_text(encoding="utf-8"))


def definition_sha256(tool: Mapping) -> str:
    """SHA-256 of the tool definition as canonical JSON, without ``cache_control``,
    which clients move between requests."""
    definition = {k: v for k, v in tool.items() if k != "cache_control"}
    return hashlib.sha256(jcs.canonical(definition)).hexdigest()


def _words(text: str) -> list[str]:
    spaced = re.sub(r"([a-z0-9])([A-Z])", r"\1 \2", text)  # camelCase
    spaced = re.sub(r"([A-Z]+)([A-Z][a-z])", r"\1 \2", spaced)  # SQLQuery
    return re.findall(r"[a-z]+", spaced.lower())


def _forms(word: str) -> set[str]:
    forms = {word, word + "s", word + "es", word + "ed", word + "ing"}
    if word.endswith("e"):
        forms |= {word + "d", word[:-1] + "ing"}
    if word.endswith("y"):
        forms |= {word[:-1] + "ies", word[:-1] + "ied"}
    if re.fullmatch(r".*[^aeiou][aeiou][bdglmnprt]", word):  # stop -> stopped
        forms |= {word + word[-1] + "ed", word + word[-1] + "ing"}
    return forms


@lru_cache(maxsize=4)
def _index(kind: str) -> dict[str, str]:
    index: dict[str, str] = {}
    for label in ("read", "change"):
        for word in rules()[kind][label]:
            for form in _forms(word):
                if index.get(form) != "change":  # change wins a clash
                    index[form] = label
    return index


def _match(words: list[str], kind: str) -> tuple[str, str] | None:
    index = _index(kind)
    found = {w: index[w] for w in words if w in index}
    for label in ("change", "read"):
        hits = [w for w, lab in found.items() if lab == label]
        if hits:
            return label, hits[0]
    return None


def first_sentence(description: str) -> str:
    match = _SENTENCE_END.search(description)
    return description[:match.start()] if match else description


def label_tool(tool: Mapping, user: Mapping[tuple[str, str], str] | None = None) -> Label:
    """The label for one tool definition, as sent to the model."""
    name = str(tool.get("name") or "")
    if user:
        chosen = user.get((name, definition_sha256(tool)))
        if chosen in USER_LABELS:
            return Label(chosen, "user", None)
    table = rules()["claude_code"]
    if name in table:
        return Label(table[name], "name", "claude_code")
    hit = _match(_words(_MCP_PREFIX.sub("", name)), "name")
    if hit:
        return Label(hit[0], "name", f"name: {hit[1]}")
    description = tool.get("description")
    if isinstance(description, str):
        hit = _match(_words(first_sentence(description)), "description")
        if hit:
            return Label(hit[0], "name", f"description: {hit[1]}")
    return Label("unknown", "none", None)


# -- labels a person accepted ------------------------------------------------

def user_labels_path(home: Path) -> Path:
    return Path(home) / "labels.json"


def load_user_labels(home: Path) -> dict[tuple[str, str], str]:
    """``{(tool name, definition sha256): label}`` from ``FLOW_HOME/labels.json``."""
    try:
        raw = json.loads(user_labels_path(home).read_text(encoding="utf-8"))
    except FileNotFoundError:
        return {}
    return {(e["tool"], e["sha256"]): e["label"] for e in raw.get("labels", [])
            if e.get("label") in USER_LABELS}


def accept_label(home: Path, tool: Mapping, label: str) -> None:
    """Record a person's label for this exact tool definition (file 0600).

    A lock file serializes the read, change and replace across processes."""
    if label not in USER_LABELS:
        raise ValueError(f"a user label is read or change, not {label!r}")
    path = user_labels_path(ensure_dir(Path(home)))
    lock = os.open(path.with_name("labels.lock"), os.O_RDWR | os.O_CREAT, 0o600)
    try:
        fcntl.flock(lock, fcntl.LOCK_EX)
        labels = load_user_labels(home)
        labels[(str(tool.get("name") or ""), definition_sha256(tool))] = label
        entries = [{"tool": t, "sha256": h, "label": lab} for (t, h), lab in sorted(labels.items())]
        fd, tmp = tempfile.mkstemp(dir=path.parent, prefix=".labels-")  # new file, 0600
        try:
            with os.fdopen(fd, "w", encoding="utf-8") as f:
                json.dump({"version": 1, "labels": entries}, f, indent=1)
                f.flush()
                os.fsync(f.fileno())
            os.replace(tmp, path)
        except BaseException:
            os.unlink(tmp)
            raise
    finally:
        os.close(lock)  # releases the lock
