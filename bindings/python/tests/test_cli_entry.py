"""The installed ``flow`` command."""

import os
import subprocess
import sysconfig
from importlib import metadata

import pytest

import flowd


def _flow():
    # The suite also runs from a bare checkout, where nothing is installed and
    # so there is no launcher. An installed package without one still fails.
    # Only site-packages counts: a build leaves pwngh_flow.egg-info in the
    # checkout, which is not an install.
    site = {sysconfig.get_path("purelib"), sysconfig.get_path("platlib")}
    names = {d.metadata["Name"] for d in metadata.distributions(path=sorted(site))}
    if "pwngh-flow" not in names:
        pytest.skip("pwngh-flow is not installed")
    name = "flow.exe" if os.name == "nt" else "flow"
    return os.path.join(sysconfig.get_path("scripts"), name)


def test_flow_console_script_runs():
    flow = _flow()
    assert os.path.exists(flow), f"no flow command at {flow}; is the package installed?"

    version = subprocess.run([flow, "--version"], capture_output=True, text=True, check=True)
    assert version.stdout.strip() == f"flow {flowd.__version__}"

    help_ = subprocess.run([flow, "--help"], capture_output=True, text=True, check=True)
    for command in ("gateway", "recorder", "agent", "retention"):
        assert command in help_.stdout


def test_planned_command_says_not_available():
    stub = subprocess.run([_flow(), "retention"], capture_output=True, text=True)
    assert stub.returncode == 2
    assert "not available" in stub.stderr
