"""start_gui.sh prints a login-node hint (and keeps going) on a bare SLURM login node."""
import os
import shutil
import subprocess
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
HINT = "start_gui_on_node.sh"


def _run(tmp_path, with_sbatch, env_extra=None):
    script = tmp_path / "start_gui.sh"
    shutil.copy(ROOT / "start_gui.sh", script)  # no .appsrunner next to it -> exits 1
    bindir = tmp_path / "bin"
    bindir.mkdir()
    # Restricted PATH: only what the script needs, so sbatch is truly absent.
    for tool in ("dirname", "bash"):
        (bindir / tool).symlink_to(shutil.which(tool))
    if with_sbatch:
        fake = bindir / "sbatch"
        fake.write_text("#!/bin/sh\nexit 0\n")
        fake.chmod(0o755)
    env = {"PATH": str(bindir), "HOME": str(tmp_path)}
    env.update(env_extra or {})
    return subprocess.run(
        [shutil.which("bash"), str(script)], env=env, capture_output=True, text=True
    )


def test_hint_shown_on_bare_login_node(tmp_path):
    r = _run(tmp_path, with_sbatch=True)
    assert HINT in r.stderr
    assert r.returncode == 1  # continued past the hint to the venv check


def test_no_hint_inside_allocation(tmp_path):
    r = _run(tmp_path, with_sbatch=True, env_extra={"SLURM_JOB_ID": "1"})
    assert HINT not in r.stderr


def test_no_hint_without_sbatch(tmp_path):
    r = _run(tmp_path, with_sbatch=False)
    assert HINT not in r.stderr
