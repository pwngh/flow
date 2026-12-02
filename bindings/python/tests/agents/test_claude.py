"""``flow agent on/off claude``, always in a temporary HOME. No real service
manager is ever called: the service runner records commands instead."""

import json
import os
import stat
from pathlib import Path

import pytest

from flowd.agents import claude

ORIGINAL = b'{\n  "model": "sonnet",\n  "permissions": {"allow": ["Bash(ls:*)"]}\n}\n'


@pytest.fixture
def home(tmp_path, monkeypatch):
    monkeypatch.setenv("HOME", str(tmp_path / "home"))
    monkeypatch.setenv("FLOW_HOME", str(tmp_path / "home" / ".flow"))
    monkeypatch.delenv("ANTHROPIC_BASE_URL", raising=False)
    (tmp_path / "home" / ".claude").mkdir(parents=True)
    assert Path.home() == tmp_path / "home"
    return tmp_path / "home"


class Result:
    def __init__(self, returncode):
        self.returncode = returncode


class FakeServices(claude.Services):
    """Records each command. A start fails if its verb is in ``fail``; a
    status query says running while ``stuck`` is true."""

    def __init__(self, fail=(), stuck=False):
        self.commands = []
        self.fail = set(fail)
        self.stuck = stuck
        super().__init__(run=self._run)

    def _run(self, argv):
        self.commands.append(argv)
        if "print" in argv or "is-active" in argv:
            if self.stuck == "unknown":
                return Result(5)
            return Result(0 if self.stuck else (113 if argv[0] == "launchctl" else 3))
        return Result(1 if any(a in self.fail for a in argv[1:3]) else 0)


def _on(**kw):
    return claude.on(services=kw.pop("services", FakeServices()), healthy=kw.pop("healthy", lambda port: True),
                     port=kw.pop("port", 47999))


def _settings(home):
    return home / ".claude" / "settings.json"


def test_on_off_restores_bytes(home):
    _settings(home).write_bytes(ORIGINAL)
    services = FakeServices()
    out = _on(services=services)
    assert "port 47999" in out and "new Claude Code session" in out
    now = json.loads(_settings(home).read_bytes())
    assert now["env"] == {"ANTHROPIC_BASE_URL": "http://127.0.0.1:47999", "CLAUDE_CODE_GATEWAY_HINT_HEADERS": "1"}
    assert now["permissions"] == {"allow": ["Bash(ls:*)"]}
    # The services were written into the temporary HOME, and started in order.
    for path in services.files().values():
        assert str(path).startswith(str(home)) and path.exists()
    assert services.commands, "the service manager was asked to start them"
    flat = [" ".join(c) for c in services.commands]
    assert any("recorder" in c for c in flat) and any("gateway" in c for c in flat)
    backup = home / ".flow" / "agents" / "claude"
    assert (backup / "settings.orig").read_bytes() == ORIGINAL
    assert stat.S_IMODE(os.stat(backup / "settings.orig").st_mode) == 0o600

    off = FakeServices()
    claude.off(services=off)
    assert _settings(home).read_bytes() == ORIGINAL
    assert not any(p.exists() for p in off.files().values())
    assert not (backup / "state.json").exists()


def test_on_without_settings_file_and_off_removes_it(home):
    _on()
    assert json.loads(_settings(home).read_bytes())["env"]["ANTHROPIC_BASE_URL"] == "http://127.0.0.1:47999"
    assert stat.S_IMODE(os.stat(_settings(home)).st_mode) == 0o600
    claude.off(services=FakeServices())
    assert not _settings(home).exists()


def test_on_twice_changes_nothing(home):
    _settings(home).write_bytes(ORIGINAL)
    _on()
    before = _settings(home).read_bytes()
    mtime = os.stat(_settings(home)).st_mtime_ns
    again = FakeServices()
    assert "already on" in _on(services=again)
    assert _settings(home).read_bytes() == before and os.stat(_settings(home)).st_mtime_ns == mtime
    assert again.commands == []


def test_off_refuses_after_edit_and_shows_diff(home):
    _settings(home).write_bytes(ORIGINAL)
    _on()
    edited = _settings(home).read_bytes().replace(b'"sonnet"', b'"opus"')
    _settings(home).write_bytes(edited)
    services = FakeServices()
    with pytest.raises(claude.AgentError) as err:
        claude.off(services=services)
    assert '-  "model": "sonnet",' in str(err.value) and '+  "model": "opus",' in str(err.value)
    assert _settings(home).read_bytes() == edited
    assert services.commands == []
    assert (home / ".flow" / "agents" / "claude" / "state.json").exists()


def test_existing_base_url_becomes_upstream(home, monkeypatch):
    settings = {"env": {"ANTHROPIC_BASE_URL": "https://gateway.example.com/anthropic", "OTHER": "kept"}}
    _settings(home).write_text(json.dumps(settings))
    services = FakeServices()
    _on(services=services)
    # The unit runs the gateway with exactly that upstream.
    expected = services.render("gateway", 47999, "https://gateway.example.com/anthropic")
    assert services.files()["gateway"].read_bytes() == expected
    assert json.loads(_settings(home).read_bytes())["env"]["OTHER"] == "kept"
    claude.off(services=FakeServices())
    # From the environment, when the settings file has none.
    _settings(home).write_bytes(ORIGINAL)
    monkeypatch.setenv("ANTHROPIC_BASE_URL", "https://env.example.com")
    services = FakeServices()
    _on(services=services)
    assert services.files()["gateway"].read_bytes() == services.render("gateway", 47999, "https://env.example.com")


def test_mode_kept(home):
    _settings(home).write_bytes(ORIGINAL)
    os.chmod(_settings(home), 0o640)
    _on()
    assert stat.S_IMODE(os.stat(_settings(home)).st_mode) == 0o640
    claude.off(services=FakeServices())
    assert stat.S_IMODE(os.stat(_settings(home)).st_mode) == 0o640
    assert _settings(home).read_bytes() == ORIGINAL


def test_unhealthy_gateway_changes_no_setting(home):
    _settings(home).write_bytes(ORIGINAL)
    services = FakeServices()
    with pytest.raises(claude.AgentError, match="did not answer"):
        _on(services=services, healthy=lambda port: False)
    assert _settings(home).read_bytes() == ORIGINAL
    assert not any(p.exists() for p in services.files().values())
    assert not (home / ".flow" / "agents" / "claude" / "state.json").exists()


def test_invalid_settings_refused(home):
    _settings(home).write_bytes(b"{not json")
    services = FakeServices()
    with pytest.raises(claude.AgentError, match="not valid JSON"):
        _on(services=services)
    assert services.commands == [] and _settings(home).read_bytes() == b"{not json"


def test_services_run_the_package_with_python_m():
    import subprocess
    import sys

    out = subprocess.run([sys.executable, "-m", "flowd", "--version"], capture_output=True, text=True, check=True)
    assert out.stdout.startswith("flow ")


def test_first_on_makes_a_private_flow_home(home):
    from flowd.session.home import check_private

    assert not (home / ".flow").exists()
    _on()
    check_private(home / ".flow")
    assert stat.S_IMODE(os.stat(home / ".flow").st_mode) == 0o700


def test_a_service_that_fails_to_start_changes_no_setting(home):
    _settings(home).write_bytes(ORIGINAL)
    verb = "bootstrap" if claude.sys.platform == "darwin" else "enable"
    services = FakeServices(fail=[verb])
    with pytest.raises(claude.AgentError, match="could not start the recorder service"):
        _on(services=services)
    assert _settings(home).read_bytes() == ORIGINAL
    assert not (home / ".flow" / "agents" / "claude" / "state.json").exists()
    # Nothing could start, so nothing is left behind.
    assert not any(p.exists() for p in claude.Services().files().values())


def test_unconfirmed_stop_after_a_failed_on_leaves_off_a_retry(home):
    _settings(home).write_bytes(ORIGINAL)
    verb = "bootstrap" if claude.sys.platform == "darwin" else "enable"

    class Half(FakeServices):
        def _run(self, argv):  # the recorder starts, the gateway does not, and stops can't be confirmed
            if verb in argv and any("gateway" in a for a in argv):
                self.commands.append(argv)
                return Result(1)
            return super()._run(argv)

    with pytest.raises(claude.AgentError, match="run `flow agent off claude` to retry"):
        _on(services=Half(stuck="unknown"))
    assert _settings(home).read_bytes() == ORIGINAL
    services = FakeServices()
    assert "never changed" in claude.off(services=services)
    assert services.commands and _settings(home).read_bytes() == ORIGINAL
    assert not (home / ".flow" / "agents" / "claude" / "state.json").exists()


def test_off_keeps_state_when_a_service_will_not_stop(home):
    _settings(home).write_bytes(ORIGINAL)
    _on()
    with pytest.raises(claude.AgentError, match="would not stop"):
        claude.off(services=FakeServices(stuck=True))
    # The settings are back; the state stays so a retry can finish.
    assert _settings(home).read_bytes() == ORIGINAL
    assert (home / ".flow" / "agents" / "claude" / "state.json").exists()
    assert "restored" in claude.off(services=FakeServices())
    assert not (home / ".flow" / "agents" / "claude" / "state.json").exists()


def test_settings_edited_while_services_start_aborts(home):
    _settings(home).write_bytes(ORIGINAL)

    def edit_then_ok(port):
        _settings(home).write_bytes(ORIGINAL.replace(b"sonnet", b"opus"))
        return True

    with pytest.raises(claude.AgentError, match="changed while the services started"):
        _on(healthy=edit_then_ok)
    assert b"opus" in _settings(home).read_bytes()
    assert not (home / ".flow" / "agents" / "claude" / "state.json").exists()


def test_percent_in_upstream_survives_a_systemd_unit(home, monkeypatch):
    monkeypatch.setattr(claude.sys, "platform", "linux")
    unit = claude.Services(run=lambda argv: Result(0)).render("gateway", 1, "https://x.example/a%2Fb").decode()
    assert '"https://x.example/a%%2Fb"' in unit


def test_symlinked_settings_refused(home):
    real = home / "elsewhere.json"
    real.write_bytes(ORIGINAL)
    _settings(home).symlink_to(real)
    services = FakeServices()
    with pytest.raises(claude.AgentError, match="symbolic link"):
        _on(services=services)
    assert services.commands == [] and _settings(home).is_symlink()


def test_settings_not_utf8_refused(home):
    _settings(home).write_bytes(b'{"x":"\xff"}')
    with pytest.raises(claude.AgentError, match="not valid JSON"):
        _on()


def test_off_does_not_mistake_a_deleted_file_for_a_retry(home):
    _on()  # no settings file before: Flow created it
    _settings(home).unlink()  # the user deleted it
    services = FakeServices()
    with pytest.raises(claude.AgentError, match="changed since"):
        claude.off(services=services)
    assert services.commands == [] and not _settings(home).exists()


def test_off_keeps_state_when_a_stop_cannot_be_confirmed(home):
    _settings(home).write_bytes(ORIGINAL)
    _on()
    with pytest.raises(claude.AgentError, match="could not tell"):
        claude.off(services=FakeServices(stuck="unknown"))
    assert (home / ".flow" / "agents" / "claude" / "state.json").exists()
    assert "restored" in claude.off(services=FakeServices())


def test_off_retry_after_the_marker_but_before_the_restore(home, monkeypatch):
    _settings(home).write_bytes(ORIGINAL)
    _on()
    real = claude._write_atomic

    def fail_restore(path, data, mode, expect=claude._UNSET):
        if path == _settings(home):
            raise OSError(28, "No space left on device")
        return real(path, data, mode, expect)

    monkeypatch.setattr(claude, "_write_atomic", fail_restore)
    with pytest.raises(OSError):
        claude.off(services=FakeServices())
    state = json.loads((home / ".flow" / "agents" / "claude" / "state.json").read_text())
    assert state["off_authorized"] is True  # written before the restore was tried
    monkeypatch.setattr(claude, "_write_atomic", real)
    # The file is still Flow's, so the retry restores it and stops the services.
    services = FakeServices()
    assert "restored" in claude.off(services=services)
    assert _settings(home).read_bytes() == ORIGINAL and services.commands


def test_missing_service_manager_is_reported_and_cleaned_up(home, monkeypatch):
    _settings(home).write_bytes(ORIGINAL)
    monkeypatch.setattr(claude.subprocess, "run", lambda *a, **k: (_ for _ in ()).throw(FileNotFoundError()))
    with pytest.raises(claude.AgentError) as err:
        claude.on(services=claude.Services(), healthy=lambda port: True, port=47999)
    assert "could not start" in str(err.value) and "settings were not changed" in str(err.value)
    assert _settings(home).read_bytes() == ORIGINAL
    assert not (home / ".flow" / "agents" / "claude" / "state.json").exists()


def test_a_start_that_ran_and_failed_is_torn_down_by_the_manager(home):
    _settings(home).write_bytes(ORIGINAL)
    verb = "bootstrap" if claude.sys.platform == "darwin" else "enable"
    services = FakeServices(fail=[verb])
    with pytest.raises(claude.AgentError):
        _on(services=services)
    # The manager was asked to stop what it may have half set up.
    assert any(("bootout" in c or "disable" in c) for c in services.commands[-4:])


def test_status_reports_a_pending_teardown(home):
    state = home / ".flow" / "agents" / "claude"
    state.mkdir(parents=True)
    (state / "state.json").write_text('{"teardown_only": true}')
    assert "may still run" in claude.status()
