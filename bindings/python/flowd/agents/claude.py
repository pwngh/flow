"""``flow agent on | off | status claude``: route Claude Code through Flow.

``on`` points Claude Code's model address (``env.ANTHROPIC_BASE_URL`` in
``~/.claude/settings.json``) at the gateway, after installing and starting
the gateway and recorder as user services and seeing the gateway answer. A
base URL already set there, or in the environment, becomes the gateway's
upstream. It also turns on Claude Code's gateway hint headers
(``CLAUDE_CODE_GATEWAY_HINT_HEADERS``), which carry the prompt id and request
class the chain rule reads.

The write is atomic (a temporary file in the same folder, synced, renamed),
keeps the file's mode, and is idempotent. The original bytes, their SHA-256
and the SHA-256 of what Flow wrote are kept under
``$FLOW_HOME/agents/claude/`` (0600). ``off`` writes the original bytes back
only if the file is still exactly what Flow wrote; otherwise it shows the
difference and changes nothing. Then it stops and removes the services.
"""

from __future__ import annotations

import contextlib
import difflib
import fcntl
import hashlib
import json
import os
import socket
import subprocess
import sys
import time
from dataclasses import dataclass
from pathlib import Path
from xml.sax.saxutils import escape

from ..session.home import ensure_dir, flow_home

DEFAULT_PORT = 47820
DEFAULT_UPSTREAM = "https://api.anthropic.com"
LABEL = "com.pwngh.flow"
SERVICES = ("gateway", "recorder")


class AgentError(RuntimeError):
    """A plain message for the user; nothing was changed."""


def settings_path() -> Path:
    return Path.home() / ".claude" / "settings.json"


def state_dir() -> Path:
    return flow_home() / "agents" / "claude"


def _sha(data: bytes | None) -> str | None:
    return None if data is None else hashlib.sha256(data).hexdigest()


def _read(path: Path) -> bytes | None:
    try:
        return path.read_bytes()
    except FileNotFoundError:
        return None


_UNSET = object()


def _write_atomic(path: Path, data: bytes, mode: int, expect=_UNSET) -> None:
    """Replace ``path`` with ``data``. With ``expect`` (bytes, or None for no
    file), the file is checked once more right before the rename, and a
    change raises AgentError with nothing replaced."""
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_name(f".{path.name}.flow-{os.getpid()}")
    fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
    try:
        with os.fdopen(fd, "wb") as f:
            f.write(data)
            f.flush()
            os.fsync(f.fileno())
        os.chmod(tmp, mode)
        if expect is not _UNSET and _read(path) != expect:
            raise AgentError(f"{path} changed while Flow was writing it")
        os.replace(tmp, path)
    except BaseException:
        with contextlib.suppress(FileNotFoundError):
            os.unlink(tmp)
        raise
    # The new file is in place; syncing its folder only makes the rename
    # durable sooner, so a failure here does not undo the write.
    with contextlib.suppress(OSError):
        dirfd = os.open(path.parent, os.O_RDONLY)
        try:
            os.fsync(dirfd)
        finally:
            os.close(dirfd)


@contextlib.contextmanager
def _lock():
    folder = ensure_dir(state_dir())
    fd = os.open(folder / "lock", os.O_WRONLY | os.O_CREAT, 0o600)
    try:
        fcntl.flock(fd, fcntl.LOCK_EX)
        yield
    finally:
        os.close(fd)


def _private_write(path: Path, data: bytes) -> None:
    _write_atomic(path, data, 0o600)


# -- the services ------------------------------------------------------------


@dataclass
class Services:
    """The user service manager: a LaunchAgent per program on macOS, a
    systemd user unit on Linux. ``run`` executes a command; tests replace it."""

    run: object = None

    started: list = None  # services whose start command ran (it may have changed something), in this run

    def __post_init__(self):
        self.started = []
        if self.run is None:
            self.run = _run_command
        # Each run returns something with a returncode.

    @staticmethod
    def program(name: str, port: int, upstream: str) -> list[str]:
        argv = [sys.executable, "-m", "flowd", name]
        if name == "gateway":
            argv += ["--port", str(port), "--upstream", upstream]
        return argv

    def files(self) -> dict[str, Path]:
        if sys.platform == "darwin":
            folder = Path.home() / "Library" / "LaunchAgents"
            return {n: folder / f"{LABEL}.{n}.plist" for n in SERVICES}
        folder = Path.home() / ".config" / "systemd" / "user"
        return {n: folder / f"flow-{n}.service" for n in SERVICES}

    def render(self, name: str, port: int, upstream: str) -> bytes:
        argv = self.program(name, port, upstream)
        env = {"FLOW_HOME": str(flow_home())}
        log = flow_home() / "logs" / f"{name}.log"
        if sys.platform == "darwin":
            args = "".join(f"    <string>{escape(a)}</string>\n" for a in argv)
            envs = "".join(f"    <key>{escape(k)}</key><string>{escape(v)}</string>\n" for k, v in env.items())
            return (
                '<?xml version="1.0" encoding="UTF-8"?>\n'
                '<!DOCTYPE plist PUBLIC "-//Apple//DTD PLIST 1.0//EN" '
                '"http://www.apple.com/DTDs/PropertyList-1.0.dtd">\n'
                '<plist version="1.0">\n<dict>\n'
                f"  <key>Label</key><string>{LABEL}.{name}</string>\n"
                f"  <key>ProgramArguments</key>\n  <array>\n{args}  </array>\n"
                f"  <key>EnvironmentVariables</key>\n  <dict>\n{envs}  </dict>\n"
                "  <key>RunAtLoad</key><true/>\n  <key>KeepAlive</key><true/>\n"
                f"  <key>StandardErrorPath</key><string>{escape(str(log))}</string>\n"
                "</dict>\n</plist>\n"
            ).encode()
        quoted = " ".join(_systemd_quote(a) for a in argv)
        envs = "".join(f"Environment={_systemd_quote(f'{k}={v}')}\n" for k, v in env.items())
        return (
            f"[Unit]\nDescription=Flow {name}\n\n[Service]\nExecStart={quoted}\n{envs}"
            f"Restart=always\nStandardError=append:{log}\n\n[Install]\nWantedBy=default.target\n"
        ).encode()

    def install(self, port: int, upstream: str) -> None:
        logs = ensure_dir(flow_home() / "logs")
        for name, path in self.files().items():
            log = logs / f"{name}.log"
            if not log.exists():
                os.close(os.open(log, os.O_WRONLY | os.O_CREAT, 0o600))
            path.parent.mkdir(parents=True, exist_ok=True)
            _write_atomic(path, self.render(name, port, upstream), 0o600)
        for name in ("recorder", "gateway"):  # the recorder first, so no copy is lost
            if sys.platform == "darwin":
                self.run(["launchctl", "bootout", self._target(name)])  # if a stale one is loaded
                argv = ["launchctl", "bootstrap", f"gui/{os.getuid()}", str(self.files()[name])]
            else:
                self.run(["systemctl", "--user", "daemon-reload"])
                argv = ["systemctl", "--user", "enable", "--now", f"flow-{name}.service"]
            result = self.run(argv)
            if result.returncode != 127:  # the manager ran: it may have loaded or enabled something
                self.started.append(name)
            if result.returncode != 0:
                raise AgentError(f"could not start the {name} service ({' '.join(argv[:2])} "
                                 f"exited {result.returncode})")

    def forget(self) -> None:
        """Delete the service files without asking the manager (nothing started)."""
        for path in self.files().values():
            with contextlib.suppress(FileNotFoundError):
                path.unlink()

    def _target(self, name: str) -> str:
        return f"gui/{os.getuid()}/{LABEL}.{name}"

    def running(self, name: str) -> bool:
        """Whether the service still runs. A query that fails for another
        reason than "no such service" or "inactive" raises."""
        if sys.platform == "darwin":
            rc = self.run(["launchctl", "print", self._target(name)]).returncode
            gone = (113,)  # launchctl: could not find the service
        else:
            rc = self.run(["systemctl", "--user", "is-active", "--quiet", f"flow-{name}.service"]).returncode
            gone = (3, 4)  # systemctl: inactive, or no such unit
        if rc == 0:
            return True
        if rc in gone:
            return False
        raise AgentError(f"could not tell whether the {name} service stopped (exit {rc}); "
                         "run `flow agent off claude` again")

    def remove(self) -> None:
        """Stop both services and delete their files. Raises AgentError if
        one is still running; the files are then kept, for a retry."""
        # The gateway first: it seals every session on SIGTERM, while the
        # recorder still listens.
        for name in ("gateway", "recorder"):
            if sys.platform == "darwin":
                self.run(["launchctl", "bootout", self._target(name)])
            else:
                self.run(["systemctl", "--user", "disable", "--now", f"flow-{name}.service"])
        still = [name for name in ("gateway", "recorder") if self.running(name)]
        if still:
            raise AgentError(f"the {' and '.join(still)} service would not stop; run `flow agent off claude` again")
        for path in self.files().values():
            with contextlib.suppress(FileNotFoundError):
                path.unlink()
        if sys.platform != "darwin":
            self.run(["systemctl", "--user", "daemon-reload"])


def _run_command(argv):
    try:
        return subprocess.run(argv, check=False, capture_output=True)
    except OSError:
        return subprocess.CompletedProcess(argv, 127)  # the command is missing


def _systemd_quote(s: str) -> str:
    # % starts a systemd specifier; %% is a literal percent sign.
    return '"' + s.replace("\\", "\\\\").replace('"', '\\"').replace("%", "%%") + '"'


def port_answers(port: int, timeout: float = 0.5) -> bool:
    try:
        with socket.create_connection(("127.0.0.1", port), timeout=timeout):
            return True
    except OSError:
        return False


def free_port(start: int = DEFAULT_PORT) -> int:
    for port in range(start, start + 100):
        with socket.socket() as s:
            try:
                s.bind(("127.0.0.1", port))
                return port
            except OSError:
                continue
    raise AgentError(f"no free port from {start} to {start + 99}")


def recorder_listens(timeout: float = 0.5) -> bool:
    from ..session import wire

    with contextlib.suppress(OSError), socket.socket(socket.AF_UNIX) as s:
        s.settimeout(timeout)
        s.connect(str(wire.socket_path(flow_home())))
        return True
    return False


def wait_healthy(port: int, seconds: float = 10.0) -> bool:
    """Both services answer: the gateway on its port, the recorder on its socket."""
    deadline = time.monotonic() + seconds
    while time.monotonic() < deadline:
        if port_answers(port) and recorder_listens():
            return True
        time.sleep(0.1)
    return False


# -- on, off, status -----------------------------------------------------------


def _load_settings(data: bytes | None) -> dict:
    if data is None or not data.strip():
        return {}
    try:
        value = json.loads(data)
    except ValueError as exc:
        raise AgentError(f"{settings_path()} is not valid JSON ({exc}); fix it and try again") from None
    if not isinstance(value, dict):
        raise AgentError(f"{settings_path()} must hold a JSON object")
    return value


def on(*, services: Services | None = None, healthy=wait_healthy, port: int | None = None) -> str:
    services = services or Services()
    path = settings_path()
    with _lock():
        state_file = state_dir() / "state.json"
        current = _read(path)
        state = json.loads(state_file.read_text()) if state_file.exists() else None
        if state is not None and state.get("teardown_only"):
            raise AgentError("a service from an earlier `flow agent on` may still run; "
                             "run `flow agent off claude` first")
        if state is not None:
            if _sha(current) == state["after_sha256"]:
                return f"already on: Claude Code goes through the gateway on port {state['port']}"
            raise AgentError(
                f"{path} changed since `flow agent on`. Run `flow agent off claude` to see the difference first")
        if path.is_symlink():
            raise AgentError(f"{path} is a symbolic link; Flow only edits a plain settings file")
        settings = _load_settings(current)
        env = settings.get("env") if isinstance(settings.get("env"), dict) else {}
        upstream = env.get("ANTHROPIC_BASE_URL") or os.environ.get("ANTHROPIC_BASE_URL") or DEFAULT_UPSTREAM
        port = port or free_port()
        mode = os.stat(path).st_mode & 0o777 if current is not None else 0o600

        new = dict(settings)
        new["env"] = {**env, "ANTHROPIC_BASE_URL": f"http://127.0.0.1:{port}",
                      "CLAUDE_CODE_GATEWAY_HINT_HEADERS": "1"}
        after = (json.dumps(new, indent=2, ensure_ascii=False) + "\n").encode()
        folder = state_dir()

        def undo(reason: str) -> AgentError:
            for name in ("state.json", "settings.orig", "settings.flow"):
                with contextlib.suppress(FileNotFoundError):
                    (folder / name).unlink()
            note = ""
            if not services.started:
                services.forget()  # the manager never ran: only files to delete
            else:
                try:
                    services.remove()
                except AgentError as exc:
                    # Keep enough state for `off` to finish stopping them.
                    _private_write(state_file, json.dumps({"teardown_only": True}).encode())
                    note = f" Stopping the services failed too ({exc}); run `flow agent off claude` to retry"
            return AgentError(f"{reason}. Claude Code's settings were not changed.{note}")

        try:
            services.install(port, upstream)
        except AgentError as exc:
            raise undo(str(exc)) from None
        except OSError as exc:
            raise undo(f"could not install the services ({exc.strerror})") from None
        if not healthy(port):
            raise undo(f"the gateway or the recorder did not answer; see {flow_home() / 'logs'}")
        try:
            # The snapshots, then the state, then the settings: a failure at
            # any step is undone, so on and off never see a half-done switch.
            if current is not None:
                _private_write(folder / "settings.orig", current)
            _private_write(folder / "settings.flow", after)
            _private_write(state_file, json.dumps({
                "original_sha256": _sha(current), "after_sha256": _sha(after),
                "port": port, "upstream": upstream, "mode": mode,
            }, indent=2).encode())
        except OSError as exc:
            raise undo(f"could not save Flow's copies ({exc.strerror})") from None
        try:
            _write_atomic(path, after, mode, expect=current)
        except AgentError:
            raise undo(f"{path} changed while the services started; run this again") from None
        except OSError as exc:
            raise undo(f"could not write {path} ({exc.strerror})") from None
    return (f"on: Claude Code goes through the gateway on port {port}, then to {upstream}. "
            "Start a new Claude Code session for it to take effect.")


def off(*, services: Services | None = None) -> str:
    services = services or Services()
    path = settings_path()
    with _lock():
        folder = state_dir()
        state_file = folder / "state.json"
        if not state_file.exists():
            return "already off"
        state = json.loads(state_file.read_text())
        if state.get("teardown_only"):
            # `on` failed after starting a service it could not stop; the
            # settings were never switched.
            services.remove()
            state_file.unlink()
            return "off: the services are stopped; Claude Code's settings were never changed"
        current = _read(path)
        # A retry after a service would not stop: the restore was authorized
        # and the file holds the original again.
        restored = state.get("off_authorized", False) and _sha(current) == state["original_sha256"]
        if not restored and _sha(current) != state["after_sha256"]:
            wrote = (folder / "settings.flow").read_text().splitlines(keepends=True)
            now = (current or b"").decode("utf-8", "replace").splitlines(keepends=True)
            diff = "".join(difflib.unified_diff(wrote, now, "written by flow agent on", str(path)))
            raise AgentError(f"{path} changed since `flow agent on`, so it was left as it is:\n{diff}"
                             f"Save your changes, put back the file Flow wrote ({folder / 'settings.flow'}), "
                             "run `flow agent off claude`, then make your changes again")
        if not restored:
            _private_write(state_file, json.dumps({**state, "off_authorized": True}, indent=2).encode())
            if state["original_sha256"] is None:
                path.unlink()
            else:
                original = (folder / "settings.orig").read_bytes()
                if _sha(original) != state["original_sha256"]:
                    raise AgentError(f"the saved copy {folder / 'settings.orig'} is damaged; nothing was changed")
                _write_atomic(path, original, state["mode"])
        services.remove()  # raises, keeping the state, if a service will not stop
        for name in ("state.json", "settings.orig", "settings.flow"):
            with contextlib.suppress(FileNotFoundError):
                (folder / name).unlink()
    return "off: Claude Code's settings are restored. Start a new Claude Code session for it to take effect."


def status() -> str:
    from datetime import datetime, timezone

    from ..session import read_session, wire
    from ..session.home import read_key

    home = flow_home()
    state_file = state_dir() / "state.json"
    lines = []
    state = json.loads(state_file.read_text()) if state_file.exists() else None
    if state is not None and state.get("teardown_only"):
        lines.append("off, but a service from a failed `flow agent on` may still run: "
                     "run `flow agent off claude`")
    elif state is not None:
        lines.append(f"on: gateway port {state['port']}, upstream {state['upstream']}")
        lines.append(f"gateway: {'answering' if port_answers(state['port']) else 'not answering'}")
    else:
        lines.append("off")
    sock = wire.socket_path(home)
    up = False
    if sock.exists():
        with contextlib.suppress(OSError), socket.socket(socket.AF_UNIX) as s:
            s.settimeout(0.5)
            s.connect(str(sock))
            up = True
    lines.append(f"recorder: {'listening' if up else 'not listening'}")
    today = home / "sessions" / datetime.now(timezone.utc).strftime("%Y/%m/%d")
    files = sorted(today.glob("*.jsonl")) if today.is_dir() else []
    lines.append(f"sessions today: {len(files)}")
    try:
        key = read_key(home)
    except (FileNotFoundError, ValueError):
        key = None
    if key is not None:
        for f in files:
            try:
                s = read_session(f, key)
            except ValueError as exc:
                lines.append(f"  unreadable {f.name}: {exc}")
                continue
            if s.status == "invalid":
                lines.append(f"  disqualified {f.name}: {'; '.join(s.reasons)}")
    return "\n".join(lines)
