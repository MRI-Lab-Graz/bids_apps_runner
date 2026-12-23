"""Runs the real `submit_bids_cohort.sh setup` against local stand-ins for the
server (ssh runs locally) and for datalad (plain git repos)."""
import json
import os
import shutil
import subprocess
from pathlib import Path

import pytest

SCRIPTS = Path(__file__).resolve().parent.parent / "scripts"

SSH_STUB = """#!/usr/bin/env bash
host="$1"; shift
echo "$host $*" >> "$SSH_LOG"
exec bash -c "$*"
"""

DATALAD_STUB = """#!/usr/bin/env bash
set -e
case "$1" in
    --version) echo "datalad 0.0"; exit 0 ;;
    clone)     [[ "$2" != *BROKEN* ]] || exit 1; dir="$3" ;;
    create)    [[ -z "${FAIL_CREATE:-}" || "$2" != */derivatives/* ]] || exit 1; dir="$2" ;;
    *)         exit 1 ;;
esac
git init -q "$dir"
mkdir "$dir/.datalad"
git -C "$dir" commit -q --allow-empty -m init
"""


@pytest.fixture
def server(tmp_path):
    return tmp_path / "server"


@pytest.fixture
def url(server):
    return lambda ds: f"ssh://fakehost{server}/{ds}/derivatives/app"


@pytest.fixture
def marker(tmp_path):
    return lambda ds: tmp_path / "out" / ds / "app" / ".git" / "prism_setup_done"


@pytest.fixture
def base_env(tmp_path):
    bindir = tmp_path / "bin"
    bindir.mkdir()
    for name, body in (("ssh", SSH_STUB), ("datalad", DATALAD_STUB)):
        (bindir / name).write_text(body)
        (bindir / name).chmod(0o755)
    return dict(
        os.environ,
        PATH=f"{bindir}{os.pathsep}{os.environ['PATH']}",
        HOME=str(tmp_path),
        SSH_LOG=str(tmp_path / "ssh.log"),
        CLUSTER_CONFIG=str(tmp_path / "no_cluster.json"),
        GIT_AUTHOR_NAME="t", GIT_AUTHOR_EMAIL="t@t",
        GIT_COMMITTER_NAME="t", GIT_COMMITTER_EMAIL="t@t",
    )


@pytest.fixture
def ssh_log(tmp_path):
    log = tmp_path / "ssh.log"
    return lambda: log.read_text().splitlines() if log.exists() else []


@pytest.fixture
def run_setup(tmp_path, server, url, base_env):
    shutil.copytree(SCRIPTS, tmp_path / "scripts")

    def run(datasets, *args, env=None, input_tpl=None, output_tpl=None):
        for ds in datasets:
            study = server / ds
            if not (study / ".git").exists():
                for cmd in (
                    ["init", "-q", "-b", "master", str(study)],
                    ["-C", str(study), "commit", "-q", "--allow-empty", "-m", "init"],
                ):
                    subprocess.run(["git", *cmd], check=True, env=base_env)
        config = tmp_path / "cohort.json"
        config.write_text(json.dumps({
            "paths": {
                "shared_input_base": str(tmp_path / "in"),
                "shared_output_base": str(tmp_path / "out"),
                "subject_lists_dir": str(tmp_path / "lists"),
                "log_dir": str(tmp_path / "logs"),
            },
            "datalad": {
                "input_url_template": input_tpl or str(tmp_path / "raw" / "{dataset_id}"),
                "output_url_template": output_tpl or url("{dataset_id}"),
            },
            "bids_app": {"app_name": "app"},
            "datasets": datasets,
        }))
        return subprocess.run(
            ["bash", str(tmp_path / "scripts" / "submit_bids_cohort.sh"),
             "setup", "-c", str(config), *args],
            env={**base_env, **(env or {})}, capture_output=True, text=True,
        )

    return run


@pytest.fixture
def break_server(server, base_env):
    def brk(ds):
        shutil.rmtree(server / ds / "derivatives" / "app" / ".datalad")
        base_env["FAIL_CREATE"] = "1"

    return brk


def git_out(repo, *args):
    return subprocess.run(
        ["git", "-C", str(repo), *args], capture_output=True, text=True, check=True
    ).stdout.strip()


def test_success_writes_marker(run_setup, marker, url, server):
    result = run_setup(["a"])
    assert result.returncode == 0, result.stdout + result.stderr
    date, output_url = marker("a").read_text().splitlines()
    assert len(date) == 10 and date[4] == date[7] == "-"
    assert output_url == url("a")
    study = server / "a"
    assert "derivatives/app" in git_out(study, "show", "derivatives:.gitmodules")
    assert git_out(study, "symbolic-ref", "--short", "HEAD") == "master"


def test_one_failure_exits_nonzero_and_others_complete(run_setup, marker):
    result = run_setup(["BROKEN", "b"])
    assert result.returncode == 1, result.stdout + result.stderr
    assert marker("b").exists() and not marker("BROKEN").exists()


def test_failed_rerun_removes_the_old_marker(run_setup, marker, break_server):
    run_setup(["a"])
    assert marker("a").exists()
    break_server("a")
    assert run_setup(["a"]).returncode == 1
    assert not marker("a").exists()


def test_dry_run_touches_nothing(run_setup, marker, ssh_log):
    run_setup(["a"])
    before = marker("a").read_text()
    calls = len(ssh_log())
    assert run_setup(["a"], "--dry-run").returncode == 0
    assert marker("a").read_text() == before and len(ssh_log()) == calls


def test_dry_run_on_a_new_dataset_writes_no_marker(run_setup, marker, ssh_log):
    result = run_setup(["a"], "--dry-run")
    assert result.returncode == 0, result.stdout + result.stderr
    assert not marker("a").exists() and ssh_log() == []


def test_failed_registration_fails_the_dataset(run_setup, marker, server):
    run_setup(["a"])
    study = server / "b"
    run_setup(["b"], "--dry-run")  # creates the study repo only
    hook = study / ".git" / "hooks" / "pre-commit"
    hook.write_text("#!/bin/sh\nexit 1\n")
    hook.chmod(0o755)
    result = run_setup(["b", "a"])
    assert result.returncode == 1, result.stdout + result.stderr
    assert not marker("b").exists() and marker("a").exists()


def test_failed_push_setting_fails_the_dataset(run_setup, marker, server):
    run_setup(["a"])
    (server / "a" / "derivatives" / "app" / ".git" / "config.lock").touch()
    result = run_setup(["a"])
    assert result.returncode == 1, result.stdout + result.stderr
    assert not marker("a").exists()


def test_ssh_input_url_is_the_registration_fallback(
    run_setup, tmp_path, server, base_env, ssh_log
):
    study = tmp_path / "raw" / "a"
    for repo in (study, study / "derivatives" / "app"):
        subprocess.run(["git", "init", "-q", "-b", "master", str(repo)], check=True, env=base_env)
        subprocess.run(
            ["git", "-C", str(repo), "commit", "-q", "--allow-empty", "-m", "init"],
            check=True, env=base_env,
        )
    result = run_setup(
        ["a"],
        input_tpl=f"ssh://fakehost{tmp_path}/raw/{{dataset_id}}",
        output_tpl=f"ssh://fakehost{server}/{{dataset_id}}/app_out",
    )
    assert result.returncode == 0, result.stdout + result.stderr
    assert any(line.startswith(f"fakehost bash -s -- {study} app") for line in ssh_log())
    assert "derivatives/app" in git_out(study, "show", "derivatives:.gitmodules")


def test_bad_study_repo_stops_the_dataset_before_any_server_write(
    run_setup, marker, server, base_env
):
    run_setup(["a"], "--dry-run")  # creates the study repo only
    study = server / "a"
    (study / "new").write_text("n")
    subprocess.run(["git", "-C", str(study), "add", "new"], check=True, env=base_env)
    result = run_setup(["a", "b"])
    assert result.returncode == 1, result.stdout + result.stderr
    assert "PRECHECK:" in result.stderr
    assert not (study / "derivatives" / "app").exists()
    assert marker("b").exists() and not marker("a").exists()
    assert git_out(study, "symbolic-ref", "--short", "HEAD") == "master"
    assert git_out(study, "diff-index", "--cached", "--name-only", "HEAD") == "new"


def test_rerun_after_failed_commit_completes_the_registration(
    run_setup, marker, server, base_env
):
    run_setup(["a"], "--dry-run")
    study = server / "a"
    hook = study / ".git" / "hooks" / "pre-commit"
    hook.write_text("#!/bin/sh\nexit 1\n")
    hook.chmod(0o755)

    def unstage():
        subprocess.run(["git", "-C", str(study), "reset", "-q"], check=True, env=base_env)

    assert run_setup(["a"]).returncode == 1
    assert run_setup(["a"]).returncode == 1  # leftovers still staged
    unstage()
    assert run_setup(["a"]).returncode == 1  # hook still failing
    unstage()
    hook.unlink()
    result = run_setup(["a"])
    assert result.returncode == 0, result.stdout + result.stderr
    assert marker("a").exists()
    assert "derivatives/app" in git_out(study, "show", "derivatives:.gitmodules")
    assert git_out(study, "show", "--name-only", "--format=", "derivatives", "--").split() == [
        ".gitmodules", "derivatives/app"]
    assert git_out(study, "symbolic-ref", "--short", "HEAD") == "master"
