"""start_gui_on_node.sh builds the srun command (fake srun; never real)."""
import os
import shutil
import subprocess
from pathlib import Path

REPO = Path(__file__).resolve().parent.parent
SCRIPT = REPO / "scripts" / "start_gui_on_node.sh"


def _fake_srun(tmp_path):
    d = tmp_path / "fakebin"
    d.mkdir()
    out = tmp_path / "argv.txt"
    srun = d / "srun"
    srun.write_text(f'#!/bin/bash\nprintf "%s\\n" "$@" > "{out}"\n')
    srun.chmod(0o755)
    return d, out


def _run(tmp_path, extra_env=None, script=SCRIPT):
    d, out = _fake_srun(tmp_path)
    env = {k: v for k, v in os.environ.items()
           if k not in ("SLURM_JOB_ID", "SLURM_JOBID",
                        "PRISM_COMPUTE_PARTITION", "PRISM_GUI_TIME")}
    env["PATH"] = f"{d}:{env['PATH']}"
    env.update(extra_env or {})
    r = subprocess.run(["bash", str(script)], env=env,
                       capture_output=True, text=True)
    argv = out.read_text().splitlines() if out.exists() else None
    return r, argv


def test_builds_srun_command_with_defaults(tmp_path):
    r, argv = _run(tmp_path)
    assert r.returncode == 0, r.stderr
    assert "--pty" in argv
    assert "--cpus-per-task=2" in argv
    assert "--mem=4G" in argv
    assert "--time=08:00:00" in argv
    assert any(a.startswith(
        "--export=ALL,PRISM_GUI_ON_NODE=1,PRISM_LOGIN_HOST=") for a in argv)
    assert argv[-1].endswith("start_gui.sh")


def test_partition_and_time_overrides(tmp_path):
    r, argv = _run(tmp_path, {"PRISM_COMPUTE_PARTITION": "short",
                              "PRISM_GUI_TIME": "01:00:00"})
    assert "--partition=short" in argv
    assert "--time=01:00:00" in argv


def test_no_partition_flag_when_unset(tmp_path):
    r, argv = _run(tmp_path)
    assert not any(a.startswith("--partition") for a in argv)


def test_missing_srun_exits_2_with_message(tmp_path):
    safe = tmp_path / "safebin"
    safe.mkdir()
    for tool in ("bash", "hostname", "dirname", "cat"):
        p = shutil.which(tool)
        if p:
            (safe / tool).symlink_to(p)
    env = {"PATH": str(safe)}
    r = subprocess.run([str(safe / "bash"), str(SCRIPT)], env=env,
                       capture_output=True, text=True)
    assert r.returncode == 2
    assert "srun not found" in r.stderr


def _alloc_setup(tmp_path):
    """Tmp copy of the script next to a stub start_gui.sh that records env."""
    (tmp_path / "scripts").mkdir()
    shutil.copy(SCRIPT, tmp_path / "scripts" / "start_gui_on_node.sh")
    rec = tmp_path / "rec.txt"
    stub = tmp_path / "start_gui.sh"
    stub.write_text(
        f'#!/bin/bash\necho "$PRISM_GUI_ON_NODE|$PRISM_GUI_HOST|$PRISM_LOGIN_HOST" > "{rec}"\n')
    stub.chmod(0o755)
    return tmp_path / "scripts" / "start_gui_on_node.sh", rec


def test_inside_allocation_does_not_nest_srun(tmp_path):
    script, rec = _alloc_setup(tmp_path)
    r, argv = _run(tmp_path, {"SLURM_JOB_ID": "1"}, script=script)
    assert argv is None  # fake srun never invoked


def test_inside_allocation_exports_marker_host_and_login_host(tmp_path):
    script, rec = _alloc_setup(tmp_path)
    host = subprocess.run(["hostname"], capture_output=True, text=True).stdout.strip()
    _run(tmp_path, {"SLURM_JOB_ID": "1"}, script=script)
    assert rec.read_text().strip() == f"1|{host}|{host}"


def test_inside_allocation_keeps_preset_login_host(tmp_path):
    script, rec = _alloc_setup(tmp_path)
    _run(tmp_path, {"SLURM_JOB_ID": "1", "PRISM_LOGIN_HOST": "login1"}, script=script)
    assert rec.read_text().strip().endswith("|login1")


def test_preset_login_host_in_srun_export(tmp_path):
    r, argv = _run(tmp_path, {"PRISM_LOGIN_HOST": "login1"})
    assert "--export=ALL,PRISM_GUI_ON_NODE=1,PRISM_LOGIN_HOST=login1" in argv


def test_inside_allocation_without_srun_does_not_exit_2(tmp_path):
    script, rec = _alloc_setup(tmp_path)
    safe = tmp_path / "safebin"
    safe.mkdir()
    for tool in ("bash", "hostname", "dirname"):
        (safe / tool).symlink_to(shutil.which(tool))
    r = subprocess.run([str(safe / "bash"), str(script)],
                       env={"PATH": str(safe), "SLURM_JOB_ID": "1"},
                       capture_output=True, text=True)
    assert r.returncode == 0, r.stderr
    assert rec.exists()
