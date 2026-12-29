"""Stage 4.5: scripts/run_etl.ps1 with stand-ins for docker and the ETL. Skipped where PowerShell is not installed.

On Windows it runs in Windows PowerShell 5.1, the version used by the scheduled task.
"""

import json
import os
import shutil
import subprocess
import sys

import pytest

from src.etl.settings import REPO_ROOT

POWERSHELL = shutil.which("powershell") or shutil.which("pwsh")
needs_powershell = pytest.mark.skipif(POWERSHELL is None, reason="PowerShell is not installed")
SCRIPTS = REPO_ROOT / "scripts"

FAKE_DOCKER = """
import os, pathlib, sys
state = pathlib.Path(os.environ["FAKE_STATE"])
if sys.argv[1] == "start":
    state.write_text("running/healthy")
elif state.read_text() == "":
    sys.stderr.write("error during connect: docker is not running\\n")
    sys.exit(1)
else:
    print(state.read_text())
"""
FAKE_ETL = """
import json, os, pathlib, sys
pathlib.Path(os.environ["FAKE_CALL"]).write_text(json.dumps([sys.argv[1:], os.getcwd()]))
sys.exit(int(os.environ["FAKE_EXIT"]))
"""


@pytest.fixture
def start(tmp_path):
    """A repository in a path with a space and '&', like the real one. Returns run(state, exit_code, *arguments)."""
    root = tmp_path / "HR & Payroll"
    (root / "scripts").mkdir(parents=True)
    shutil.copy(SCRIPTS / "run_etl.ps1", root / "scripts")
    (root / "src" / "etl").mkdir(parents=True)
    (root / "src" / "etl" / "run.py").write_text(FAKE_ETL, encoding="utf-8")
    tools = tmp_path / "bin"
    tools.mkdir()
    (tools / "fake_docker.py").write_text(FAKE_DOCKER, encoding="utf-8")
    if os.name == "nt":
        (tools / "docker.cmd").write_text(f'@"{sys.executable}" "{tools / "fake_docker.py"}" %*\r\n', encoding="utf-8")
    else:
        docker = tools / "docker"
        docker.write_text(f'#!/bin/sh\nexec "{sys.executable}" "{tools / "fake_docker.py"}" "$@"\n', encoding="utf-8")
        docker.chmod(0o755)
    state, call = tmp_path / "state", tmp_path / "call.json"

    def run(container: str, exit_code: int, *arguments: str, python: str = sys.executable):
        state.write_text(container, encoding="utf-8")
        env = {**os.environ, "PATH": f"{tools}{os.pathsep}{os.environ['PATH']}", "FAKE_STATE": str(state),
               "FAKE_CALL": str(call), "FAKE_EXIT": str(exit_code)}
        policy = ["-ExecutionPolicy", "Bypass"] if os.name == "nt" else []
        done = subprocess.run(
            [POWERSHELL, "-NoProfile", "-NonInteractive", *policy, "-File", str(root / "scripts" / "run_etl.ps1"),
             "-Python", python, "-WaitSeconds", "2", "-PollSeconds", "1", *arguments],
            env=env, cwd=tmp_path, capture_output=True, text=True, timeout=120, check=False)
        log = (root / "logs" / "scheduler.log").read_text(encoding="utf-8-sig")
        return done, log, json.loads(call.read_text()) if call.exists() else None

    run.root = root
    return run


@needs_powershell
@pytest.mark.parametrize("code", [0, 1, 3])
def test_healthy_database_runs_the_etl_and_passes_its_exit_code_on(start, code):
    done, log, call = start("running/healthy", code, "-Source", "data\\my extract", "-Cutoff", "2026-09-30")
    assert done.returncode == code, done.stdout + done.stderr
    assert call[0] == ["--mode", "incremental", "--source", "data\\my extract", "--cutoff", "2026-09-30"]
    assert os.path.samefile(call[1], start.root)  # started elsewhere, runs in the repository
    assert f"finished: exit code {code}" in log


@needs_powershell
def test_stopped_container_is_started(start):
    done, log, call = start("exited/unhealthy", 0)
    assert done.returncode == 0 and call is not None
    assert "starting it" in log and "starting it" in done.stdout


@needs_powershell
@pytest.mark.parametrize("state", ["", "running/starting"])
def test_unavailable_database_has_its_own_exit_code_and_no_etl_run(start, state):
    done, log, call = start(state, 0)
    assert done.returncode == 4 and call is None
    assert "not healthy after 2 s" in log


@needs_powershell
def test_missing_python_is_reported(start):
    done, log, _ = start("running/healthy", 0, python="no-such-python")
    assert done.returncode == 1 and "Python not found" in log


@pytest.mark.parametrize("name", ["run_etl.ps1", "register_etl_task.ps1"])
def test_scripts_are_plain_ascii(name):
    """Windows PowerShell 5.1 reads a file without BOM in the ANSI code page: other characters would break."""
    assert (SCRIPTS / name).read_bytes().isascii()
