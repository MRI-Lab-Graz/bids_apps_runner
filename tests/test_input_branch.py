"""Derivative inputs (qsiprep/fmriprep output) live on the `derivatives` branch
of their server repo; a clone made while the repo was empty sits on `master`,
so `update --how merge` merged an empty origin/master and `get sub-01/` failed
with "path does not exist" (2026-11-27, qsirecon pilot). An input can name the
branch it must follow: `datalad.input_branch` for the main input, `branch` on
an `extra_inputs` entry."""
import json
import subprocess
import sys
from pathlib import Path

SCRIPTS = Path(__file__).resolve().parents[1] / "scripts"
sys.path.insert(0, str(SCRIPTS))

import extra_inputs

SRC = (SCRIPTS / "submit_bids_cohort.sh").read_text()
LIB = SCRIPTS / "lib_prefetch.sh"


def _git(*args, cwd):
    subprocess.run(["git", *args], cwd=cwd, check=True, capture_output=True,
                   env={"GIT_AUTHOR_NAME": "t", "GIT_AUTHOR_EMAIL": "t@t", "GIT_COMMITTER_NAME": "t",
                        "GIT_COMMITTER_EMAIL": "t@t", "PATH": "/usr/bin:/bin"})


def _cmd(branch):
    out = subprocess.run(["bash", "-c", f'source "{LIB}"; checkout_branch_cmd "$1"', "_", branch],
                         capture_output=True, text=True)
    assert out.returncode == 0, out.stderr
    return out.stdout


def test_checkout_branch_cmd_moves_a_master_clone_onto_the_remote_branch(tmp_path):
    origin, clone = tmp_path / "origin", tmp_path / "clone"
    origin.mkdir()
    _git("init", "-q", "-b", "master", cwd=origin)
    _git("commit", "-q", "--allow-empty", "-m", "empty", cwd=origin)
    subprocess.run(["git", "clone", "-q", str(origin), str(clone)], check=True)
    # the data arrives later, on a different branch
    _git("checkout", "-q", "-b", "derivatives", cwd=origin)
    (origin / "sub-01").mkdir()
    (origin / "sub-01" / "f.txt").write_text("x")
    _git("add", ".", cwd=origin)
    _git("commit", "-q", "-m", "data", cwd=origin)
    _git("checkout", "-q", "master", cwd=origin)

    assert not (clone / "sub-01").exists()
    r = subprocess.run(["bash", "-c", _cmd("derivatives") + "true"], cwd=clone, capture_output=True, text=True)
    assert r.returncode == 0, r.stderr
    assert (clone / "sub-01" / "f.txt").exists()
    # idempotent: a second run on the already-switched clone still works
    r = subprocess.run(["bash", "-c", _cmd("derivatives") + "true"], cwd=clone, capture_output=True, text=True)
    assert r.returncode == 0, r.stderr


def test_no_branch_means_no_command():
    assert _cmd("").strip() == ""


def test_extra_input_spec_carries_its_branch_and_list_prints_it(tmp_path):
    cfg = {"paths": {"shared_input_base": "/x"}, "extra_inputs": [
        {"name": "fmriprep", "url_template": "u/{dataset_id}", "mount": "/fmriprep",
         "branch": "derivatives"},
        {"name": "other", "url_template": "u2", "mount": "/o"}]}
    s = extra_inputs.specs(cfg, "ds")
    assert [x["branch"] for x in s] == ["derivatives", ""]
    p = tmp_path / "c.json"
    p.write_text(json.dumps(cfg))
    out = subprocess.run([sys.executable, str(SCRIPTS / "extra_inputs.py"), "list", str(p), "ds"],
                         capture_output=True, text=True).stdout.splitlines()
    assert out[0].split("\t")[3] == "derivatives" and out[1].split("\t")[3] == ""


def test_main_input_prefetch_also_fetches_root_dataset_description():
    # A derivative input (qsiprep/fmriprep output) has dataset_description.json
    # ANNEXED; fetching only sub-X/ left a dangling link and the app died with
    # "'dataset_description.json' is missing from project root" (2026-11-27).
    fn = SRC[SRC.find("prefetch_cohort_subjects() {") : SRC.find("# Path a given batch")]
    assert 'targets_arr+=("dataset_description.json")' in fn
    assert fn.find('targets_arr+=("dataset_description.json")') < fn.find('log "[$ds] Fetching content..."')


def test_submit_script_applies_both_branches_before_update():
    assert 'INPUT_BRANCH="$(jq -r \'.datalad.input_branch // ""\'' in SRC
    main = SRC[SRC.find("update_main_input() {") : SRC.find("filter_extra_inputs() {")]
    assert 'checkout_branch_cmd "$INPUT_BRANCH"' in main
    assert main.find("checkout_branch_cmd") < main.find("update --how merge")
    extra = SRC[SRC.find("prefetch_extra_inputs() {") : SRC.find("prefetch_cohort_subjects() {")]
    assert 'checkout_branch_cmd "$branch"' in extra
    assert extra.find("checkout_branch_cmd") < extra.find("update --how merge")
