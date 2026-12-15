"""The GUI's DataLad status must reflect a compute node, not the login node.

2026-12-15: every preflight item was green ("DataLad SSH reachable", the
DataLad badge) while the submitted job could not import datalad -- the GUI
checked `shutil.which("datalad")` on the login node, where the python3.10
.appsrunner venv works; compute nodes run python 3.12.
"""

import subprocess
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts"))

import compute_node_check
import login_node_hygiene


def _stub_run(monkeypatch, returncode=0, stdout="", stderr="", raises=None):
    seen = {}

    def run(cmd, **kwargs):
        seen["cmd"] = cmd
        seen["kwargs"] = kwargs
        if raises:
            raise raises
        return subprocess.CompletedProcess(cmd, returncode, stdout, stderr)

    monkeypatch.setattr(compute_node_check.subprocess, "run", run)
    return seen


def test_runs_datalad_on_a_compute_node_with_the_venv_first_on_path(monkeypatch):
    monkeypatch.setattr(login_node_hygiene, "on_bare_slurm_login_node", lambda: True)
    monkeypatch.delenv("PRISM_COMPUTE_PARTITION", raising=False)
    seen = _stub_run(monkeypatch, stdout="datalad 1.6.0\n")
    ok, detail = compute_node_check.datalad_works_on_compute_node(
        python="/repo/.appsrunner/bin/python"
    )
    assert ok is True
    assert "1.6.0" in detail
    cmd = seen["cmd"]
    assert cmd[0] == "srun"
    # What the sbatch job sees: this venv's bin first, then the inherited PATH.
    env_idx = cmd.index("env")
    assert cmd[env_idx + 1].startswith("PATH=/repo/.appsrunner/bin:")
    assert cmd[env_idx + 2:] == ["datalad", "--version"]


def test_failure_carries_the_reason(monkeypatch):
    monkeypatch.setattr(login_node_hygiene, "on_bare_slurm_login_node", lambda: True)
    _stub_run(
        monkeypatch, returncode=1,
        stderr="ModuleNotFoundError: No module named 'datalad'",
    )
    ok, detail = compute_node_check.datalad_works_on_compute_node(python="/x/bin/python")
    assert ok is False
    assert "No module named 'datalad'" in detail


def test_timeout_is_unknown_not_a_pass_or_a_fail(monkeypatch):
    monkeypatch.setattr(login_node_hygiene, "on_bare_slurm_login_node", lambda: True)
    _stub_run(monkeypatch, raises=subprocess.TimeoutExpired("srun", 1))
    ok, detail = compute_node_check.datalad_works_on_compute_node(python="/x/bin/python")
    assert ok is None
    assert "timed out" in detail.lower()


def test_result_is_cached_so_status_polls_do_not_spawn_srun_each_time(monkeypatch):
    monkeypatch.setattr(login_node_hygiene, "on_bare_slurm_login_node", lambda: True)
    compute_node_check.clear_cache()
    calls = []

    def run(cmd, **kwargs):
        calls.append(cmd)
        return subprocess.CompletedProcess(cmd, 0, "datalad 1.6.0", "")

    monkeypatch.setattr(compute_node_check.subprocess, "run", run)
    # conftest stubs the public name for GUI tests; exercise the real one.
    compute_node_check._cached_impl(python="/x/bin/python")
    compute_node_check._cached_impl(python="/x/bin/python")
    assert len(calls) == 1
    compute_node_check.clear_cache()


def test_srun_missing_is_a_failure_not_a_crash(monkeypatch):
    monkeypatch.setattr(login_node_hygiene, "on_bare_slurm_login_node", lambda: True)
    _stub_run(monkeypatch, raises=FileNotFoundError("srun"))
    ok, detail = compute_node_check.datalad_works_on_compute_node(python="/x/bin/python")
    assert ok is False and "srun" in detail


def test_unknown_is_never_cached(monkeypatch):
    monkeypatch.setattr(login_node_hygiene, "on_bare_slurm_login_node", lambda: True)
    compute_node_check.clear_cache()
    calls = []

    def run(cmd, **kwargs):
        calls.append(cmd)
        raise subprocess.TimeoutExpired("srun", 1)

    monkeypatch.setattr(compute_node_check.subprocess, "run", run)
    compute_node_check._cached_impl(python="/x/bin/python")
    compute_node_check._cached_impl(python="/x/bin/python")
    assert len(calls) == 2
