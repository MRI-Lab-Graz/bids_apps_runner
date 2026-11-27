"""annex-slurm-finish must leave the ORIGIN's location log saying the origin
holds the content it just rsynced.

Real incident (2026-11-27, poly fMRIPrep 019): the dataset root files
(dataset_description.json, desc-*_dseg.tsv) were on the server but the server's
`git-annex` branch listed only the HPC clone as holding them, so no other clone
could `get` them (XCP-D needs dataset_description.json). DataLad-created repos
set annex.alwayscommit=false: `setpresentkey` then only writes the journal, and
`git push origin git-annex` pushes the COMMITTED branch, so the last finish call
of a job (nothing runs git-annex afterwards) never delivered its entries.

Real git and git-annex on throwaway repos; skipped where they are missing.
"""
import os
import shutil
import subprocess
from pathlib import Path

import pytest

REPO = Path(__file__).resolve().parent.parent
FINISH = REPO / "annex-slurm" / "bin" / "annex-slurm-finish"
VENV_BIN = REPO / ".datalad-slurm-venv" / "bin"

ENV = {
    **os.environ,
    "PATH": f"{VENV_BIN}:{os.environ['PATH']}",
    "GIT_AUTHOR_NAME": "t", "GIT_AUTHOR_EMAIL": "t@t",
    "GIT_COMMITTER_NAME": "t", "GIT_COMMITTER_EMAIL": "t@t",
}

pytestmark = pytest.mark.skipif(
    shutil.which("git-annex", path=ENV["PATH"]) is None, reason="git-annex not installed"
)


def run(*cmd, cwd):
    r = subprocess.run(cmd, cwd=cwd, env=ENV, capture_output=True, text=True)
    assert r.returncode == 0, f"{cmd}: {r.stdout}{r.stderr}"
    return r.stdout.strip()


def _repos(tmp_path):
    origin, clone = tmp_path / "origin", tmp_path / "clone"
    origin.mkdir()
    run("git", "init", "-q", "-b", "master", cwd=origin)
    run("git", "config", "receive.denyCurrentBranch", "updateInstead", cwd=origin)
    run("git", "annex", "init", "-q", "origin", cwd=origin)
    run("git", "commit", "-q", "--allow-empty", "-m", "init", cwd=origin)
    run("git", "clone", "-q", str(origin), str(clone), cwd=tmp_path)
    run("git", "annex", "init", "-q", "hpc", cwd=clone)
    run("git", "config", "annex.alwayscommit", "false", cwd=clone)  # what DataLad sets
    origin_uuid = run("git", "config", "annex.uuid", cwd=origin)
    run("git", "config", "remote.origin.annex-uuid", origin_uuid, cwd=clone)
    return origin, clone, origin_uuid


def test_plain_relative_symlink_is_committed_as_the_link_itself(tmp_path):
    # recon-all makes surf/lh.pial -> lh.pial.T1 inside the subject dir. It is not
    # an annex link, so the tool used to skip it and the server never got it
    # (2026-11-27: qsirecon "surf/lh.pial missing: unable to make a HSV").
    origin, clone, _ = _repos(tmp_path)
    (clone / "surf").mkdir()
    (clone / "surf" / "lh.pial.T1").write_text("surface\n")
    os.symlink("lh.pial.T1", clone / "surf" / "lh.pial")
    run("bash", str(FINISH), "-m", "fs", "surf/lh.pial.T1", "surf/lh.pial", cwd=clone)

    assert run("git", "ls-tree", "master", "surf/lh.pial", cwd=origin).startswith("120000 blob")
    assert run("git", "cat-file", "-p", "master:surf/lh.pial", cwd=origin) == "lh.pial.T1"
    # the real file is still an annex link on the server, not confused with the plain one
    assert ".git/annex/objects" in run("git", "cat-file", "-p", "master:surf/lh.pial.T1", cwd=origin)


def test_origin_location_log_names_the_origin_after_the_last_finish_call(tmp_path):
    origin, clone, origin_uuid = _repos(tmp_path)

    (clone / "dataset_description.json").write_text('{"Name": "x"}\n')
    run("bash", str(FINISH), "-m", "root files", "dataset_description.json", cwd=clone)

    key = os.path.basename(os.readlink(clone / "dataset_description.json"))
    log = run("git", "annex", "examinekey", "--format=${hashdirlower}${key}.log", key, cwd=origin)
    locations = run("git", "show", f"git-annex:{log}", cwd=origin)
    assert origin_uuid in locations, f"origin does not know it holds the content:\n{locations}"
