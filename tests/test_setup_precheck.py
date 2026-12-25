"""Runs the real setup_precheck_remote.sh against real temporary git repos, with
a stand-in datalad on PATH."""
import os
import subprocess
from pathlib import Path

import pytest

SCRIPT = Path(__file__).resolve().parent.parent / "scripts" / "setup_precheck_remote.sh"


def _datalad(bindir, body):
    bindir.mkdir(exist_ok=True)
    (bindir / "datalad").write_text(f"#!/usr/bin/env bash\n{body}\n")
    (bindir / "datalad").chmod(0o755)
    return bindir


# Leaves a read-only file behind, as git-annex does.
WORKING = 'mkdir -p "$2/x" && touch "$2/x/obj" && chmod -R a-w "$2/x"'
FAILING = "exit 1"


@pytest.fixture
def tmpdir_env(tmp_path):
    d = tmp_path / "tmp"
    d.mkdir()
    return d


@pytest.fixture
def env(tmp_path, tmpdir_env):
    bindir = _datalad(tmp_path / "bin", WORKING)
    return dict(
        os.environ,
        PATH=f"{bindir}{os.pathsep}{os.environ['PATH']}",
        TMPDIR=str(tmpdir_env),
        HOME=str(tmp_path),
        GIT_AUTHOR_NAME="t", GIT_AUTHOR_EMAIL="t@t",
        GIT_COMMITTER_NAME="t", GIT_COMMITTER_EMAIL="t@t",
    )


@pytest.fixture
def precheck(env):
    def run(*args):
        return subprocess.run(
            ["bash", str(SCRIPT), *map(str, args)], env=env, capture_output=True, text=True
        )

    return run


class Study:
    def __init__(self, path, env):
        self.path, self.env = path, env
        self.git("init", "-q", "-b", "master", str(path), repo=False)
        (path / "README").write_text("a\n")
        self.git("add", "README")
        self.git("commit", "-q", "-m", "init")

    def git(self, *args, repo=True):
        at = ["-C", str(self.path)] if repo else []
        subprocess.run(["git", *at, *args], check=True, env=self.env)

    def make(self, state):
        if state == "derivatives_branch":
            self.git("checkout", "-q", "-b", "derivatives")
        elif state == "detached":
            self.git("checkout", "-q", "--detach")
        elif state == "staged":
            (self.path / "new").write_text("n\n")
            self.git("add", "new")
        elif state == "index_lock":
            (self.path / ".git" / "index.lock").touch()


@pytest.fixture
def study(tmp_path, env):
    return Study(tmp_path / "study", env)


@pytest.mark.parametrize("state,needle", [
    ("derivatives_branch", "derivatives"), ("detached", "detached"),
    ("staged", "staged"), ("index_lock", "index.lock")])
def test_refuses_bad_study_repo(study, precheck, state, needle):
    study.make(state)
    r = precheck(study.path)
    assert r.returncode == 1 and needle in r.stderr and "Fix:" in r.stderr
    assert all(line.startswith("PRECHECK: ") for line in r.stderr.splitlines())


def test_clean_repo_passes_and_leaves_no_temp_dir(study, precheck, tmpdir_env):
    r = precheck(study.path)
    assert r.returncode == 0, r.stderr
    assert list(tmpdir_env.iterdir()) == []


def test_unstaged_edit_does_not_block(study, precheck):
    (study.path / "README").write_text("changed\n")
    r = precheck(study.path)
    assert r.returncode == 0, r.stderr


def test_path_that_is_not_a_repo_warns_only(tmp_path, precheck):
    r = precheck(tmp_path / "nowhere")
    assert r.returncode == 0, r.stderr
    assert "not a git repository" in r.stdout


def test_plain_dir_inside_another_repo_does_not_check_that_repo(study, precheck):
    study.make("staged")
    (study.path / "sub").mkdir()
    r = precheck(study.path / "sub")
    assert r.returncode == 0, r.stderr
    assert "not a git repository" in r.stdout


def test_symlinked_study_path_is_still_checked(study, precheck, tmp_path):
    study.make("staged")
    (tmp_path / "link").symlink_to(study.path)
    r = precheck(tmp_path / "link")
    assert r.returncode == 1 and "staged" in r.stderr


def test_repo_git_cannot_read_is_reported(tmp_path, precheck):
    (tmp_path / "broken" / ".git").mkdir(parents=True)
    r = precheck(tmp_path / "broken")
    assert r.returncode == 1 and "PRECHECK: " in r.stderr


def test_broken_datalad_is_reported(study, precheck, tmp_path, tmpdir_env):
    _datalad(tmp_path / "bin", FAILING)
    r = precheck(study.path)
    assert r.returncode == 1 and "datalad" in r.stderr and "Fix:" in r.stderr
    assert list(tmpdir_env.iterdir()) == []


def test_remote_bin_is_used(study, precheck, tmp_path):
    _datalad(tmp_path / "bin", FAILING)
    good = _datalad(tmp_path / "venv", WORKING)
    r = precheck(study.path, good)
    assert r.returncode == 0, r.stderr


def test_refuses_a_folder_without_datalad(study, precheck, tmp_path, tmpdir_env):
    (tmp_path / "empty").mkdir()
    r = precheck(study.path, tmp_path / "empty")  # a working one is on PATH
    assert r.returncode == 1 and "no datalad in" in r.stderr and "Fix:" in r.stderr
    assert "cannot create a dataset" not in r.stderr
    assert list(tmpdir_env.iterdir()) == []
