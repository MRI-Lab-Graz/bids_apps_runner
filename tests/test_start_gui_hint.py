"""On a bare SLURM login node start_gui.sh hands over to the compute-node launcher."""
import os
import shutil
import subprocess
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
HANDOVER = "compute-node launcher ran"


def _run(tmp_path, with_sbatch, env_extra=None):
    script = tmp_path / "start_gui.sh"
    shutil.copy(ROOT / "start_gui.sh", script)  # no .appsrunner next to it -> exits 1
    (tmp_path / "scripts").mkdir()
    stub = tmp_path / "scripts" / "start_gui_on_node.sh"
    stub.write_text(f"#!/bin/bash\necho '{HANDOVER}'\n")
    stub.chmod(0o755)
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


def test_bare_login_node_starts_on_a_compute_node(tmp_path):
    r = _run(tmp_path, with_sbatch=True)
    assert HANDOVER in r.stdout
    assert r.returncode == 0  # replaced by the launcher, no GUI here


@pytest.mark.parametrize(
    "with_sbatch, env",
    [
        (True, {"SLURM_JOB_ID": "1"}),  # inside an allocation: no loop
        (True, {"PRISM_GUI_ON_LOGIN": "1"}),
        (False, {}),
    ],
)
def test_otherwise_starts_here(tmp_path, with_sbatch, env):
    r = _run(tmp_path, with_sbatch, env)
    assert HANDOVER not in r.stdout
    assert r.returncode == 1  # continued to the venv check
