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
    create)    [[ -z "${FAIL_CREATE:-}" ]] || exit 1; dir="$2" ;;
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

    def run(datasets, *args, env=None):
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
                "input_url_template": str(tmp_path / "raw" / "{dataset_id}"),
                "output_url_template": url("{dataset_id}"),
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


def test_success_writes_marker(run_setup, marker, url):
    result = run_setup(["a"])
    assert result.returncode == 0, result.stdout + result.stderr
    date, output_url = marker("a").read_text().splitlines()
    assert len(date) == 10 and date[4] == date[7] == "-"
    assert output_url == url("a")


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
