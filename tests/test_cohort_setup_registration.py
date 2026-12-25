"""cmd_setup registers the new output dataset as a subdataset of the STUDY
dataset. For a derivative-on-derivative cohort (qsirecon on qsiprep output,
xcp_d on fmriprep output) the main input is itself a derivative, so the old
"register in the input dataset" step tried `git submodule add` inside the
qsiprep/fmriprep repo (2026-11-27: failed, and left those server repos checked
out on a fresh `derivatives` branch). The study dataset is the parent of
<study>/derivatives/<app> in output_url_template, whatever the input is."""
import json
import os
import subprocess
import threading
from pathlib import Path

import pytest

import gui.gui_cohort_routes as cohort
import prism_app_runner
from test_gui_cohort_pilot_routes import client, proj  # noqa: F401 -- fixtures

SRC = (Path(__file__).resolve().parent.parent / "scripts" / "submit_bids_cohort.sh").read_text()
SETUP = SRC[SRC.find("cmd_setup() {") : SRC.find("prefetch_extra_inputs() {")]


def test_registration_parent_comes_from_output_url_not_input_url():
    assert 'reg_path="${remote_path%/derivatives/*}"' in SETUP
    assert 'run ssh "$reg_host" bash -s -- "$reg_path" "$reg_app"' in SETUP
    assert "input_remote_path" not in SETUP


def test_input_url_is_only_the_fallback_for_non_derivatives_output_paths():
    assert '"$remote_path" == */derivatives/*' in SETUP
    assert 'reg_path="${input_url#*:}"' in SETUP


# The lab server's system datalad (2022) crashes against its patched git
# (2026-12-17: "git --git-dir= config ... empty string is not a valid path"),
# so setup could not create the output dataset. datalad.remote_bin points both
# remote calls at a user-owned venv instead of touching the shared server.
def test_remote_bin_is_read_from_config_and_defaults_to_empty():
    assert "REMOTE_BIN=\"$(jq -r '.datalad.remote_bin // \"\"' \"$CONFIG\")\"" in SRC


def test_remote_bin_prefixes_the_remote_create_and_the_registration_script():
    assert "export PATH='${REMOTE_BIN}':" in SETUP
    assert '"${remote_path_prefix}mkdir -p' in SETUP
    assert 'bash -s -- "$reg_path" "$reg_app" "$REMOTE_BIN"' in SETUP
    assert 'export PATH="$3:$PATH"' in SETUP


def test_registration_never_touches_the_shared_worktree_or_index():
    # 2026-12-17: a checkout-based registration left the shared study repo on
    # `derivatives` with 37 staged paths. Behaviour: test_cohort_setup_run.py.
    remote = SETUP.split("REMOTE_SCRIPT'")[1].split("\nREMOTE_SCRIPT\n")[0]
    for command in ("datalad", "git checkout", "git add", "git submodule", "git commit "):
        assert command not in remote


def _line(marker):
    return next(line for line in SRC.splitlines() if marker in line)


@pytest.mark.parametrize("study,env,cluster,expected", [
    ("/s", "/e", "/c", "/s"),
    ("", "/e", "/c", "/e"),
    ("", "", "/c", "/c"),
    ("", "", "", ""),
])
def test_remote_bin_precedence(tmp_path, study, env, cluster, expected):
    for name, value in (("study", study), ("cluster", cluster)):
        data = {"datalad": {"remote_bin": value}} if value else {}
        (tmp_path / f"{name}.json").write_text(json.dumps(data))
    block = SRC[SRC.index('REMOTE_BIN="$(jq') :]
    block = block[: block.index("\n", block.index("cluster_cfg '.datalad.remote_bin'"))]
    script = "\n".join([
        "set -euo pipefail", 'CONFIG="$1"; cluster_file="$2"',
        _line("cluster_cfg() {"), block, 'printf %s "$REMOTE_BIN"'])
    run_env = {k: v for k, v in os.environ.items() if k != "PRISM_REMOTE_BIN"}
    if env:
        run_env["PRISM_REMOTE_BIN"] = env
    r = subprocess.run(
        ["bash", "-c", script, "bash", tmp_path / "study.json", tmp_path / "cluster.json"],
        env=run_env, capture_output=True, text=True, check=True)
    assert r.stdout == expected


def test_cohort_job_gets_the_extra_environment(tmp_path, monkeypatch):
    monkeypatch.delenv("PRISM_REMOTE_BIN", raising=False)
    monkeypatch.setitem(cohort._cohort_jobs, "j", {})
    log = tmp_path / "j.log"
    cohort._run_cohort_async("j", ["bash", "-c", "echo $PRISM_REMOTE_BIN"], log,
                             extra_env={"PRISM_REMOTE_BIN": "/u/bin"})
    assert log.read_text() == "/u/bin\n"


@pytest.mark.parametrize("setting,expected", [
    ("/u/bin", {"PRISM_REMOTE_BIN": "/u/bin"}), ("", None)])
def test_setup_gets_the_users_folder(client, proj, monkeypatch, setting, expected):  # noqa: F811
    seen, started = [], threading.Event()

    def stub(job_id, cmd, log_file, extra_env=None):
        seen.append(extra_env)
        started.set()

    monkeypatch.setattr(cohort, "_run_cohort_async", stub)
    monkeypatch.setattr(prism_app_runner, "_get_effective_machine_settings",
                        lambda: {"server_datalad_bin": setting})
    r = client.post("/cohort/run", json={
        "command": "setup", "project_id": proj["id"], "pipeline_id": "default",
        "dry_run": True})
    assert r.status_code == 200, r.get_json()
    assert started.wait(5)  # the route calls it on a thread
    assert seen == [expected]
