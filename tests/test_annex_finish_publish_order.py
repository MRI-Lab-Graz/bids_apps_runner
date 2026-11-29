"""The server must never list a file whose content it does not have.

Real incident (2026-11-28, poly fMRIPrep batch 3 of 065 and 100): a stale
.git/index.lock stopped annex-slurm-finish after `git push` of the branch and
before the content copy -- ~7000 files listed on the server without content,
and committed locally, so a re-run would have skipped them and reported OK.

Real git and git-annex on throwaway repos; skipped where they are missing.
"""
import os
import shutil
import subprocess

import pytest

from test_annex_finish_location_log import ENV, FINISH, _repos, run

pytestmark = pytest.mark.skipif(
    shutil.which("git-annex", path=ENV["PATH"]) is None, reason="git-annex not installed"
)


def finish(clone, env=ENV):
    return subprocess.run(["bash", str(FINISH), "-m", "m", "a.txt"], cwd=clone, env=env,
                          capture_output=True, text=True)


def head(repo):
    return run("git", "rev-parse", "master", cwd=repo)


def test_failed_content_copy_publishes_nothing_and_leaves_it_to_a_rerun(tmp_path):
    origin, clone, _ = _repos(tmp_path)
    (clone / "a.txt").write_text("data\n")
    stub = tmp_path / "stub"
    stub.mkdir()
    (stub / "rsync").write_text("#!/bin/sh\nexit 23\n")
    (stub / "rsync").chmod(0o755)
    before = head(origin), head(clone)

    r = finish(clone, {**ENV, "PATH": f"{stub}:{ENV['PATH']}"})

    assert r.returncode != 0
    assert (head(origin), head(clone)) == before  # not committed, so a re-run picks it up
    r = finish(clone)
    assert r.returncode == 0, r.stderr
    assert (origin / "a.txt").read_text() == "data\n"


def test_rejected_push_leaves_the_local_branch_alone(tmp_path):
    origin, clone, _ = _repos(tmp_path)
    (clone / "a.txt").write_text("data\n")
    hook = origin / ".git" / "hooks" / "pre-receive"
    hook.write_text("#!/bin/sh\nexit 1\n")
    hook.chmod(0o755)
    before = head(clone)

    assert finish(clone).returncode != 0
    assert head(clone) == before


def test_stale_index_lock_never_leaves_a_listed_file_without_content(tmp_path):
    origin, clone, _ = _repos(tmp_path)
    (clone / "a.txt").write_text("data\n")
    (clone / ".git" / "index.lock").touch()

    finish(clone)

    listed = run("git", "ls-tree", "--name-only", "master", cwd=origin)
    if "a.txt" in listed:
        assert (origin / "a.txt").read_text() == "data\n"
    else:
        assert head(clone) == head(origin)
