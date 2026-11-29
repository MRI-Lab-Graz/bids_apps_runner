"""annex-slurm-schedule must not hang when `git annex unlock` does.

2026-10-29: on ds003823's MRIQC dataset a plain single-file `git annex unlock`
hung 20-30 min (0% CPU, zombie children) on login AND compute node -- the
keys-DB drift documented in docs/superpowers/specs/2026-09-09-annex-slurm-design.md.
The schedule step now bounds the call and, when it times out, unlocks the
annexed symlinks itself: replace each with a writable copy of its object. The
finish step re-annexes regular files via calckey/setkey, never the real index.

Hermetic: `git` and `sbatch` are stubs on PATH.
"""
import os
import stat
import subprocess
import time
from pathlib import Path

import pytest

TOOL = Path(__file__).resolve().parents[1] / "annex-slurm" / "bin" / "annex-slurm-schedule"

HANGING_GIT = "#!/bin/sh\necho \"$*\" >> \"$GIT_LOG\"\nsleep 60\n"
HEALTHY_GIT = "#!/bin/sh\necho \"$*\" >> \"$GIT_LOG\"\nexit 0\n"
SBATCH = "#!/bin/sh\necho \"$*\" > \"$SBATCH_LOG\"\n"


@pytest.fixture
def env(tmp_path):
    ds = tmp_path / "ds"
    (ds / ".git" / "annex" / "objects" / "ab").mkdir(parents=True)
    bindir = tmp_path / "bin"
    bindir.mkdir()
    (bindir / "sbatch").write_text(SBATCH)
    (bindir / "sbatch").chmod(0o755)
    return ds, bindir, tmp_path


def _annexed(ds, rel, content="hello\n", key="KEY1"):
    obj = ds / ".git" / "annex" / "objects" / "ab" / key
    obj.write_text(content)
    obj.chmod(0o444)
    link = ds / rel
    link.parent.mkdir(parents=True, exist_ok=True)
    link.symlink_to(os.path.relpath(obj, link.parent))
    return link


def _run(env, git_script, *paths, timeout="1"):
    ds, bindir, tmp = env
    (bindir / "git").write_text(git_script)
    (bindir / "git").chmod(0o755)
    flags = [a for p in paths for a in ("-o", p)]
    t0 = time.time()
    r = subprocess.run(
        ["bash", str(TOOL), *flags, "--", "--parsable", "job.sh"],
        cwd=ds, capture_output=True, text=True,
        env={**os.environ, "PATH": f"{bindir}:{os.environ['PATH']}", "GIT_LOG": str(tmp / "git.log"),
             "SBATCH_LOG": str(tmp / "sbatch.log"), "ANNEX_UNLOCK_TIMEOUT": timeout},
    )
    return r, time.time() - t0


def test_hanging_unlock_falls_back_to_a_writable_copy(env):
    ds, _, tmp = env
    link = _annexed(ds, "sub-01/a.html")
    r, _ = _run(env, HANGING_GIT, "sub-01/a.html")
    assert r.returncode == 0, r.stderr
    assert not link.is_symlink()
    assert link.read_text() == "hello\n"
    assert link.stat().st_mode & stat.S_IWUSR
    # the annexed object itself is untouched
    assert (ds / ".git/annex/objects/ab/KEY1").read_text() == "hello\n"
    assert (tmp / "sbatch.log").read_text().strip() == "--parsable job.sh"


def test_directory_entries_are_unlocked_recursively_on_fallback(env):
    ds, _, _ = env
    a = _annexed(ds, "sub-01/anat/a.html", key="K1")
    b = _annexed(ds, "sub-01/func/b.html", content="b\n", key="K2")
    r, _ = _run(env, HANGING_GIT, "sub-01")
    assert r.returncode == 0, r.stderr
    assert not a.is_symlink() and not b.is_symlink()
    assert b.read_text() == "b\n"


def test_after_one_hang_the_rest_skip_git_instead_of_waiting_again(env):
    ds, _, _ = env
    for i in range(4):
        _annexed(ds, f"sub-0{i}.html", key=f"K{i}")
    r, elapsed = _run(env, HANGING_GIT, *[f"sub-0{i}.html" for i in range(4)])
    assert r.returncode == 0, r.stderr
    assert all(not (ds / f"sub-0{i}.html").is_symlink() for i in range(4))
    assert elapsed < 6, f"waited out the timeout once per path ({elapsed:.1f}s)"


def test_healthy_git_annex_unlock_is_trusted_and_left_alone(env):
    ds, _, tmp = env
    link = _annexed(ds, "sub-01/a.html")
    r, _ = _run(env, HEALTHY_GIT, "sub-01/a.html")
    assert r.returncode == 0, r.stderr
    assert link.is_symlink()  # the stub 'unlocked' nothing; we did not second-guess it
    assert "annex unlock" in (tmp / "git.log").read_text()


def test_regular_files_are_never_handed_to_git(env):
    ds, _, tmp = env
    (ds / "plain.txt").write_text("x")
    r, _ = _run(env, HANGING_GIT, "plain.txt")
    assert r.returncode == 0, r.stderr
    assert not (tmp / "git.log").exists()


def test_symlinks_pointing_outside_the_annex_are_never_replaced(env):
    ds, _, tmp = env
    outside = tmp / "elsewhere.txt"
    outside.write_text("shared\n")
    (ds / "ext.txt").symlink_to(outside)
    (ds / "sub-01").mkdir()
    (ds / "sub-01/ext2.txt").symlink_to(outside)
    r, _ = _run(env, HANGING_GIT, "ext.txt", "sub-01")
    assert r.returncode == 0, r.stderr
    assert (ds / "ext.txt").is_symlink() and (ds / "sub-01/ext2.txt").is_symlink()


def test_broken_annexed_symlink_is_left_in_place_and_sbatch_still_runs(env):
    ds, _, tmp = env
    (ds / "sub-01").mkdir()
    (ds / "sub-01/gone.html").symlink_to("../.git/annex/objects/ab/MISSING")
    r, _ = _run(env, HANGING_GIT, "sub-01/gone.html")
    assert r.returncode == 0, r.stderr
    assert (ds / "sub-01/gone.html").is_symlink()
    assert (tmp / "sbatch.log").exists()


def test_only_the_job_id_reaches_stdout(env):
    """2026-11-28: `git annex unlock` prints "unlock <file> ok" on stdout, which
    reached annex_schedule_batch's job id. 415 MRIQC subjects were submitted
    with no finish job chained."""
    ds, bindir, _ = env
    (bindir / "sbatch").write_text("#!/bin/sh\necho 4242\n")
    _annexed(ds, "sub-01/a.html")
    r, _ = _run(env, "#!/bin/sh\necho 'unlock sub-01/a.html ok'\n", "sub-01/a.html")
    assert r.returncode == 0, r.stderr
    assert r.stdout == "4242\n"
    assert "unlock sub-01/a.html ok" in r.stderr


# An `unlock` that takes the index lock, like git does, and then hangs.
LOCKING_GIT = "#!/bin/sh\nmkdir -p .git; : > .git/index.lock\nsleep 60\n"


def test_lock_left_by_a_killed_unlock_is_removed(env):
    """2026-11-28: the timeout killed `git annex unlock` and its empty
    index.lock stayed, failing the next finish job on both repos."""
    ds, _, _ = env
    _annexed(ds, "sub-01/a.html")
    r, _ = _run(env, LOCKING_GIT, "sub-01/a.html")
    assert r.returncode == 0, r.stderr
    assert not (ds / ".git/index.lock").exists()


def test_a_lock_that_was_already_there_is_not_ours_to_remove(env):
    ds, _, _ = env
    _annexed(ds, "sub-01/a.html")
    (ds / ".git/index.lock").touch()
    r, _ = _run(env, HANGING_GIT, "sub-01/a.html")
    assert r.returncode == 0, r.stderr
    assert (ds / ".git/index.lock").exists()
