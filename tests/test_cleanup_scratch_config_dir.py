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


def _scratch_repo(tmp_path):
    scripts = tmp_path / "repo" / "scripts"
    scripts.mkdir(parents=True)
    shutil.copy(SCRIPT, scripts)
    configs = tmp_path / "project" / "configs"
    configs.mkdir(parents=True)
    scratch = tmp_path / "project" / "scratch"
    scratch.mkdir()
    (configs / "app.json").write_text(json.dumps({"paths": {"scratch_dir": str(scratch)}}))
    return scripts / "cleanup_scratch.sh", configs.parent, scratch


def _old(path):
    os.utime(path, (0, 0))
    return path


def _clean(script, project, tmp_path, *extra):
    return subprocess.run(
        ["bash", str(script), "--config-dir", str(project), "--scope-prefix", str(tmp_path), *extra],
        capture_output=True, text=True,
    )


def test_stale_pybids_databases_and_build_sandboxes_are_reaped_not_other_old_things(tmp_path):
    script, project, scratch = _scratch_repo(tmp_path)
    db = scratch / "144122" / ".bids_db-20261215-1847"
    db.mkdir(parents=True)
    _old(db), _old(db.parent)
    fresh_db = scratch / "144131" / ".bids_db-new"
    fresh_db.mkdir(parents=True)
    sandbox = scratch / "apptainer_build_abc" / "sandbox" / "usr" / "sbin"
    sandbox.mkdir(parents=True)
    (sandbox / "tool").write_text("x")
    sandbox.chmod(0o555)  # apptainer leaves read-only directories behind
    _old(scratch / "apptainer_build_abc")
    cache = scratch / "apptainer_cache"              # a cache is not a leftover
    cache.mkdir()
    keep = scratch / "study" / "results"             # old, but not a known leftover shape
    keep.mkdir(parents=True)
    _old(cache), _old(keep)

    dry = _clean(script, project, tmp_path)
    assert f"would delete {db}" in dry.stdout and db.is_dir()

    _clean(script, project, tmp_path, "--live")
    assert not db.exists() and not db.parent.exists()   # emptied parent goes too
    assert not (scratch / "apptainer_build_abc").exists()
    assert fresh_db.is_dir() and cache.is_dir() and keep.is_dir()
