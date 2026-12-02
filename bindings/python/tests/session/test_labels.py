"""Tool labels: display only, from a person, the name, or nothing."""

import stat

import pytest

from flowd.session.labels import (Label, accept_label, definition_sha256, label_tool,
                                  load_user_labels, rules, user_labels_path)


def tool(name, description=None, **extra):
    t = {"name": name, "input_schema": {"type": "object"}}
    if description is not None:
        t["description"] = description
    return {**t, **extra}


def test_rules_ship_with_the_package():
    r = rules()
    assert r["version"] == 1
    assert set(r["claude_code"].values()) == {"read", "change"}
    for kind in ("name", "description"):
        assert r[kind]["read"] and r[kind]["change"]


def test_claude_code_table_first():
    assert label_tool(tool("Bash", "Lists files.")) == Label("change", "name", "claude_code")
    assert label_tool(tool("Read", "Writes nothing.")) == Label("read", "name", "claude_code")


def test_name_words_then_first_sentence():
    assert label_tool(tool("mcp__hr__list_employees", "Deletes rows.")).why == "name: list"
    got = label_tool(tool("mcp__crm__account", "Updates an account. Lists nothing."))
    assert got == Label("change", "name", "description: updates")
    # Only the first sentence counts.
    assert label_tool(tool("mcp__crm__ledger", "A ledger. Deletes entries.")).label == "unknown"


def test_server_name_is_not_read():
    # "deploy" is the server here, not the tool.
    assert label_tool(tool("mcp__deploy__frobnicate", "Frobnicates.")).label == "unknown"


def test_change_wins_a_clash():
    assert label_tool(tool("get_or_create_user")).label == "change"


def test_nothing_matches():
    assert label_tool(tool("frobnicate")) == Label("unknown", "none", None)


def test_user_label_keyed_by_exact_definition(tmp_path):
    t = tool("mcp__jira__create_issue", "Synthetic tracker.")
    accept_label(tmp_path, t, "read")
    user = load_user_labels(tmp_path)
    assert label_tool(t, user) == Label("read", "user", None)
    # Moving a cache marker keeps the definition; changing the text does not.
    assert label_tool({**t, "cache_control": {"type": "ephemeral"}}, user).source == "user"
    assert label_tool({**t, "description": "Changed."}, user) == Label("change", "name", "name: create")
    assert definition_sha256(t) == definition_sha256({**t, "cache_control": {"type": "x"}})
    assert stat.S_IMODE(user_labels_path(tmp_path).stat().st_mode) == 0o600


def test_user_label_must_be_read_or_change(tmp_path):
    with pytest.raises(ValueError):
        accept_label(tmp_path, tool("x"), "unknown")


def test_concurrent_accepts_keep_every_label(tmp_path):
    import multiprocessing

    tools = [tool(f"t{i}") for i in range(8)]
    ctx = multiprocessing.get_context("spawn")
    procs = [ctx.Process(target=accept_label, args=(tmp_path, t, "read")) for t in tools]
    for p in procs:
        p.start()
    for p in procs:
        p.join(30)
        assert p.exitcode == 0
    assert len(load_user_labels(tmp_path)) == len(tools)
