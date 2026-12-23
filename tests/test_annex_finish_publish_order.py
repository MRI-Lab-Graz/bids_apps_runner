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


PER_FILE = {**ENV, "ANNEX_SLURM_BULK": "0"}  # these pin the damaged-repo path


def finish(clone, env=PER_FILE):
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

    r = finish(clone, {**PER_FILE, "PATH": f"{stub}:{ENV['PATH']}"})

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


def test_lock_left_by_a_killed_setkey_is_removed(tmp_path):
    # 2026-11-30, poly fMRIPrep: a setkey killed on its timeout left an empty
    # index.lock; every later index write of the finish job failed on it.
    origin, clone, _ = _repos(tmp_path)
    (clone / "a.txt").write_text("data\n")
    stub = tmp_path / "stub"
    stub.mkdir()
    # `timeout --kill-after=10 30 CMD...`: run CMD, then die as if SIGKILLed.
    (stub / "timeout").write_text('#!/bin/sh\nshift 2\n"$@"\n: > .git/index.lock\nexit 137\n')
    (stub / "timeout").chmod(0o755)

    r = finish(clone, {**PER_FILE, "PATH": f"{stub}:{ENV['PATH']}"})

    assert r.returncode == 0, r.stderr
    assert not (clone / ".git" / "index.lock").exists()
    assert "a.txt" in run("git", "ls-files", cwd=clone)
    assert (origin / "a.txt").read_text() == "data\n"


def test_a_lock_that_was_there_before_setkey_is_not_removed(tmp_path):
    _, clone, _ = _repos(tmp_path)
    (clone / "a.txt").write_text("data\n")
    lock = clone / ".git" / "index.lock"
    lock.touch()
    stub = tmp_path / "stub"
    stub.mkdir()
    (stub / "timeout").write_text('#!/bin/sh\nshift 2\n"$@"\nexit 137\n')
    (stub / "timeout").chmod(0o755)

    finish(clone, {**PER_FILE, "PATH": f"{stub}:{ENV['PATH']}"})

    assert lock.exists()
