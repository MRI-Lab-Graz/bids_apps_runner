"""ANNEX_SLURM_BULK=1: annex with one `git annex add` instead of processes per file.

2026-12-21, study 144 FreeSurfer (~3700 files per subject): the per-file
calckey/setkey/contentlocation/hash-object/update-index loop ran at 0.82 s/file,
`git annex add -J4` at 0.026 -- the finish was heading for ~30 h, longer than
the analysis. The per-file path stays the default: it exists for repos with
keys-DB drift (dataset 134), where `git annex add` hangs.

Real git and git-annex on throwaway repos; skipped where they are missing.
"""
import os
import shutil
import subprocess
from pathlib import Path

import pytest

from test_annex_finish_location_log import ENV, FINISH, _repos, run

pytestmark = pytest.mark.skipif(
    shutil.which("git-annex", path=ENV["PATH"]) is None, reason="git-annex not installed"
)

BULK = {**ENV, "ANNEX_SLURM_BULK": "1"}
PATHS = ["a.txt", "sub/surf/lh pial.T1", "sub/surf/lh.pial", ".slurm_logs/x.out"]


def _output(clone):
    (clone / "sub" / "surf").mkdir(parents=True)
    (clone / ".slurm_logs").mkdir()
    (clone / "a.txt").write_text("data\n")
    (clone / "sub" / "surf" / "lh pial.T1").write_text("surface\n")
    (clone / "sub" / "surf" / "lh.pial").symlink_to("lh pial.T1")  # recon-all link
    (clone / ".slurm_logs" / "x.out").write_text("log\n")


def _finish(clone, env):
    return subprocess.run(["bash", str(FINISH), "-m", "m", *PATHS], cwd=clone, env=env,
                          capture_output=True, text=True)


def _no_per_file_setkey(tmp_path, env):
    stub = tmp_path / "stub"  # the per-file path runs setkey under `timeout`
    stub.mkdir()
    (stub / "timeout").write_text("#!/bin/sh\nexit 99\n")
    (stub / "timeout").chmod(0o755)
    return {**env, "PATH": f"{stub}:{env['PATH']}"}


def test_bulk_commits_and_delivers_everything(tmp_path):
    origin, clone, origin_uuid = _repos(tmp_path)
    # text2git-style rules must not divert outputs into plain git
    (clone / ".gitattributes").write_text("* annex.largefiles=nothing\n")
    _output(clone)

    r = _finish(clone, _no_per_file_setkey(tmp_path, BULK))

    assert r.returncode == 0, r.stdout + r.stderr
    for name in ("a.txt", "sub/surf/lh pial.T1", ".slurm_logs/x.out"):
        assert ".git/annex/objects/" in os.readlink(clone / name)
        assert (origin / name).read_text() == (clone / name).read_text()
        assert origin_uuid in run("git", "annex", "whereis", name, "--json", cwd=clone)
    assert os.readlink(origin / "sub" / "surf" / "lh.pial") == "lh pial.T1"
    assert run("git", "rev-parse", "master", cwd=origin) == run("git", "rev-parse", "master", cwd=clone)


def test_bulk_failed_copy_publishes_nothing_and_a_rerun_completes(tmp_path):
    origin, clone, _ = _repos(tmp_path)
    _output(clone)
    stub = tmp_path / "rsync_stub"
    stub.mkdir()
    (stub / "rsync").write_text("#!/bin/sh\nexit 23\n")
    (stub / "rsync").chmod(0o755)
    before = run("git", "rev-parse", "master", cwd=origin)

    assert _finish(clone, {**BULK, "PATH": f"{stub}:{BULK['PATH']}"}).returncode != 0
    assert run("git", "rev-parse", "master", cwd=origin) == before
    r = _finish(clone, BULK)
    assert r.returncode == 0, r.stdout + r.stderr
    assert (origin / "a.txt").read_text() == "data\n"


def test_cohort_config_opts_in():
    src = (Path(__file__).resolve().parents[1] / "scripts" / "submit_bids_cohort.sh").read_text()
    assert ".datalad.bulk_add" in src
    assert "export ANNEX_SLURM_BULK=1" in src
