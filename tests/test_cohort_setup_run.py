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

    def run(datasets, *args, env=None, input_tpl=None, output_tpl=None, make_study=True):
        for ds in datasets if make_study else []:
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


@pytest.fixture
def git_stub(tmp_path):
    """Puts a git in front of the real one ($GIT) that runs `body` first."""
    stub = tmp_path / "bin" / "git"
    real = shutil.which("git")

    def install(body):
        stub.write_text(f'#!/usr/bin/env bash\nGIT={real}\n{body}\nexec "$GIT" "$@"\n')
        stub.chmod(0o755)
        return stub

    return install


FAIL_COMMIT = '[[ "$1" != commit-tree ]] || exit 1'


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


def test_failed_registration_fails_the_dataset(run_setup, marker, git_stub):
    run_setup(["a"])
    git_stub(FAIL_COMMIT)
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


def staged(study):
    return git_out(study, "diff-index", "--cached", "--name-only", "HEAD")


def commit_file(study, env, name, text):
    (study / name).parent.mkdir(parents=True, exist_ok=True)
    (study / name).write_text(text)
    for args in (["add", name], ["commit", "-q", "-m", name]):
        subprocess.run(["git", "-C", str(study), *args], check=True, env=env)


def register_other_app(study, env):
    """app1 already committed on the study's derivatives branch."""
    def git(*args):
        subprocess.run(["git", "-C", str(study), *args], check=True, env=env)

    git("checkout", "-q", "-b", "derivatives")
    (study / ".gitmodules").write_text(
        '[submodule "derivatives/app1"]\n\tpath = derivatives/app1\n\turl = ./derivatives/app1\n'
    )
    git("add", ".gitmodules")
    sha = git_out(study, "rev-parse", "HEAD")
    git("update-index", "--add", "--cacheinfo", f"160000,{sha},derivatives/app1")
    git("commit", "-q", "-m", "app1")
    git("checkout", "-q", "master")


def snapshot(study):
    """What colleagues see: HEAD, default branch, index, and every file outside
    .git and the app's own dataset."""
    files = {
        str(f.relative_to(study)): f.read_bytes()
        for f in study.rglob("*")
        if f.is_file() and not str(f.relative_to(study)).startswith((".git/", "derivatives/app"))
    }
    index = study / ".git" / "index"
    return (
        (study / ".git" / "HEAD").read_text(),
        git_out(study, "rev-parse", "master"),
        index.read_bytes() if index.exists() else None,
        (study / ".git" / "config").read_text(),
        files,
    )


@pytest.fixture
def study(run_setup, server, base_env):
    """A study repo with a tracked file under derivatives/ and no such branch."""
    run_setup(["a"], "--dry-run")
    commit_file(server / "a", base_env, "derivatives/notes.txt", "committed\n")
    return server / "a"


def registered_paths(study):
    text = git_out(study, "config", "--blob", "derivatives:.gitmodules",
                   "--get-regexp", r"\.path$")
    return [line.split(" ", 1)[1] for line in text.splitlines()]


def test_unstaged_edit_under_derivatives_survives(run_setup, study):
    (study / "derivatives" / "notes.txt").write_text("my edit\n")
    before = snapshot(study)
    result = run_setup(["a"])
    assert result.returncode == 0, result.stdout + result.stderr
    assert snapshot(study) == before
    assert registered_paths(study) == ["derivatives/app"]
    assert git_out(study, "show", "derivatives:derivatives/notes.txt") == "committed"


@pytest.mark.parametrize("tracked", [False, True])
def test_uncommitted_gitmodules_is_left_alone_and_not_committed(
    run_setup, study, base_env, tracked
):
    if tracked:
        commit_file(study, base_env, ".gitmodules", "# committed\n")
    (study / ".gitmodules").write_text("# my edit\n")
    before = snapshot(study)
    result = run_setup(["a"])
    assert result.returncode == 0, result.stdout + result.stderr
    assert snapshot(study) == before
    committed = git_out(study, "show", "derivatives:.gitmodules")
    assert "my edit" not in committed and ("# committed" in committed) == tracked


def test_registration_commit_adds_only_the_subdataset(run_setup, study):
    before = snapshot(study)
    assert run_setup(["a"]).returncode == 0
    assert snapshot(study) == before
    assert git_out(study, "rev-parse", "derivatives^") == git_out(study, "rev-parse", "master")
    assert git_out(study, "diff-tree", "-r", "--name-only", "master", "derivatives", "--").split() == [
        ".gitmodules", "derivatives/app"]
    assert git_out(study, "ls-tree", "derivatives", "derivatives/app").split()[:3] == [
        "160000", "commit", git_out(study / "derivatives" / "app", "rev-parse", "HEAD")]
    assert git_out(study, "log", "-1", "--format=%s", "derivatives", "--") == (
        "Register app derivatives subdataset")
    git_out(study, "fsck", "--strict")


def test_second_app_registers_next_to_the_first(run_setup, server, study, base_env, tmp_path):
    assert run_setup(["a"]).returncode == 0
    result = run_setup(
        ["a"], output_tpl=f"ssh://fakehost{server}/{{dataset_id}}/derivatives/app2")
    assert result.returncode == 0, result.stdout + result.stderr
    assert registered_paths(study) == ["derivatives/app", "derivatives/app2"]

    clone = tmp_path / "clone"
    for args in (["clone", "-q", "-b", "derivatives", str(study), str(clone)],
                 ["-C", str(clone), "-c", "protocol.file.allow=always",
                  "submodule", "--quiet", "update", "--init"]):
        subprocess.run(["git", *args], check=True, env=base_env)
    for app in ("app", "app2"):
        path = f"derivatives/{app}"
        assert git_out(clone, "config", f"submodule.{path}.url") == str(study / path)
        assert git_out(clone / path, "rev-parse", "HEAD") == git_out(
            study / path, "rev-parse", "HEAD")


def test_rerun_on_a_registered_study_moves_nothing(run_setup, marker, study):
    assert run_setup(["a"]).returncode == 0
    (study / "derivatives" / "notes.txt").write_text("my edit\n")
    (study / ".gitmodules").write_text("# my edit\n")
    before, refs = snapshot(study), git_out(study, "show-ref")
    objects = git_out(study, "count-objects")
    result = run_setup(["a"])
    assert git_out(study, "count-objects") == objects
    assert result.returncode == 0, result.stdout + result.stderr
    assert marker("a").exists()
    assert snapshot(study) == before and git_out(study, "show-ref") == refs


def test_unreadable_gitmodules_entry_never_drops_other_registrations(
    run_setup, study, base_env, git_stub
):
    register_other_app(study, base_env)
    before = git_out(study, "rev-parse", "derivatives")
    git_stub('[[ "$1 $4" != "ls-tree .gitmodules" ]] || exit 1')
    assert run_setup(["a"]).returncode == 1
    assert git_out(study, "rev-parse", "derivatives") == before


def test_registered_on_the_default_branch_creates_no_derivatives_branch(
    run_setup, study, base_env
):
    assert run_setup(["a"]).returncode == 0
    for args in (["merge", "-q", "--ff-only", "derivatives"], ["branch", "-q", "-d", "derivatives"]):
        subprocess.run(["git", "-C", str(study), *args], check=True, env=base_env)
    result = run_setup(["a"])
    assert result.returncode == 0, result.stdout + result.stderr
    assert git_out(study, "for-each-ref", "--format=%(refname)") == "refs/heads/master"


@pytest.mark.parametrize("branch_exists", [False, True])
def test_lost_swap_keeps_the_other_registration(
    run_setup, study, base_env, git_stub, tmp_path, branch_exists
):
    # A colleague's app1 registration lands between our read and our swap.
    register_other_app(study, base_env)
    theirs = git_out(study, "rev-parse", "derivatives")
    ref = "refs/heads/derivatives"
    subprocess.run(
        ["git", "-C", str(study), "update-ref", *([ref, "master"] if branch_exists else ["-d", ref])],
        check=True, env=base_env)
    once = tmp_path / "once"
    git_stub(f'if [[ "$1" == update-ref && ! -e "{once}" ]]; then\n'
             f'    touch "{once}"; "$GIT" update-ref {ref} {theirs}\nfi')
    result = run_setup(["a"])
    assert result.returncode == 0, result.stdout + result.stderr
    assert once.exists()
    assert registered_paths(study) == ["derivatives/app1", "derivatives/app"]
    assert git_out(study, "rev-parse", "derivatives^") == theirs


def test_swap_that_never_succeeds_fails_the_dataset(run_setup, marker, study, git_stub):
    before = snapshot(study)
    git_stub('[[ "$1" != update-ref ]] || exit 1')
    result = run_setup(["a"])
    assert result.returncode == 1, result.stdout + result.stderr
    assert snapshot(study) == before and not marker("a").exists()
    assert git_out(study, "for-each-ref", "--format=%(refname)") == "refs/heads/master"


def test_derivatives_checked_out_after_the_precheck_is_refused(
    run_setup, marker, study, git_stub
):
    # The colleague switches branch while Setup creates the output dataset.
    git_stub('if [[ "$*" == *receive.denyCurrentBranch* ]]; then\n'
             f'    "$GIT" -C "{study}" checkout -q -b derivatives\nfi')
    result = run_setup(["a"])
    assert result.returncode == 1, result.stdout + result.stderr
    assert "checked out" in result.stderr and not marker("a").exists()
    assert git_out(study, "rev-parse", "derivatives") == git_out(study, "rev-parse", "master")


@pytest.mark.parametrize("other_app", [False, True])
def test_rerun_after_failed_commit_completes_the_registration(
    run_setup, marker, server, base_env, git_stub, other_app
):
    run_setup(["a"], "--dry-run")  # creates the study repo only
    study = server / "a"
    if other_app:
        register_other_app(study, base_env)
    before = snapshot(study)
    stub = git_stub(FAIL_COMMIT)
    result = run_setup(["a"])
    assert result.returncode == 1, result.stdout + result.stderr
    assert snapshot(study) == before
    assert (study / "derivatives" / "app" / ".git").is_dir()

    stub.unlink()
    result = run_setup(["a"])
    assert result.returncode == 0, result.stdout + result.stderr
    assert marker("a").exists() and snapshot(study) == before
    assert registered_paths(study) == ["derivatives/app1"] * other_app + ["derivatives/app"]


def test_tracked_files_under_the_app_path_are_not_replaced(run_setup, server, base_env):
    run_setup(["a"], "--dry-run")
    study = server / "a"
    subprocess.run(
        ["git", "-C", str(study), "checkout", "-q", "-b", "derivatives"], check=True, env=base_env)
    commit_file(study, base_env, "derivatives/app/f", "data\n")
    subprocess.run(["git", "-C", str(study), "checkout", "-q", "master"], check=True, env=base_env)

    result = run_setup(["a"])
    assert result.returncode == 1, result.stdout + result.stderr
    assert git_out(study, "symbolic-ref", "--short", "HEAD") == "master"
    assert staged(study) == ""
    assert git_out(study, "show", "derivatives:derivatives/app/f") == "data"


@pytest.mark.parametrize("outer_repo", [False, True])
def test_study_that_is_not_its_own_repo_is_not_registered(
    run_setup, marker, server, base_env, outer_repo
):
    server.mkdir()
    if outer_repo:
        subprocess.run(["git", "init", "-q", "-b", "master", str(server)], check=True, env=base_env)
        commit_file(server, base_env, "a/README", "outer\n")
        (server / "a" / "README").write_text("edit\n")
        before, refs = snapshot(server)[:4], git_out(server, "show-ref")
    result = run_setup(["a"], make_study=False)
    assert result.returncode == 0, result.stdout + result.stderr
    assert marker("a").exists()
    assert "registration skipped" in result.stdout
    assert not (server / "a" / ".gitmodules").exists()
    if outer_repo:
        assert snapshot(server)[:4] == before and git_out(server, "show-ref") == refs
        assert (server / "a" / "README").read_text() == "edit\n"
        assert not (server / ".gitmodules").exists()


def test_registers_the_folder_of_the_output_url_not_the_app_name(run_setup, server, study):
    result = run_setup(
        ["a"], output_tpl=f"ssh://fakehost{server}/{{dataset_id}}/derivatives/app_v2/")
    assert result.returncode == 0, result.stdout + result.stderr
    assert registered_paths(study) == ["derivatives/app_v2"]
