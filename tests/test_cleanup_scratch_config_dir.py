"""cleanup_scratch.sh only found scratch_dir values in the repo's own configs, so
a project whose configs live elsewhere (poly) was never cleaned."""
import json
import os
import shutil
import subprocess
from pathlib import Path

SCRIPT = Path(__file__).resolve().parents[1] / "scripts" / "cleanup_scratch.sh"


def test_config_dir_adds_scratch_roots_from_outside_the_repo(tmp_path):
    # A copy in an empty repo layout: no repo configs, and no ntfy script to fire.
    scripts = tmp_path / "repo" / "scripts"
    scripts.mkdir(parents=True)
    shutil.copy(SCRIPT, scripts)
    configs = tmp_path / "project" / "configs" / "cohort"
    configs.mkdir(parents=True)
    scratch = tmp_path / "project" / "scratch"
    (configs / "app.json").write_text(json.dumps({"paths": {"scratch_dir": str(scratch)}}))
    task = scratch / "study" / "123_4"
    task.mkdir(parents=True)
    os.utime(task, (0, 0))

    r = subprocess.run(
        ["bash", str(scripts / "cleanup_scratch.sh"),
         "--config-dir", str(configs.parent), "--scope-prefix", str(tmp_path)],
        capture_output=True, text=True,
    )

    assert r.returncode == 0, r.stderr
    assert f"would delete {task}" in r.stdout
    assert task.is_dir()  # dry run
