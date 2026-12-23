"""cmd_setup registers the new output dataset as a subdataset of the STUDY
dataset. For a derivative-on-derivative cohort (qsirecon on qsiprep output,
xcp_d on fmriprep output) the main input is itself a derivative, so the old
"register in the input dataset" step tried `git submodule add` inside the
qsiprep/fmriprep repo (2026-11-27: failed, and left those server repos checked
out on a fresh `derivatives` branch). The study dataset is the parent of
<study>/derivatives/<app> in output_url_template, whatever the input is."""
from pathlib import Path

SRC = (Path(__file__).resolve().parent.parent / "scripts" / "submit_bids_cohort.sh").read_text()
SETUP = SRC[SRC.find("cmd_setup() {") : SRC.find("prefetch_extra_inputs() {")]


def test_registration_parent_comes_from_output_url_not_input_url():
    assert 'reg_path="${remote_path%/derivatives/*}"' in SETUP
    assert 'run ssh "$reg_host" bash -s -- "$reg_path" "$APP_NAME"' in SETUP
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
    assert 'bash -s -- "$reg_path" "$APP_NAME" "$REMOTE_BIN"' in SETUP
    assert 'export PATH="$3:$PATH"' in SETUP


def test_registration_commits_only_gitmodules_and_the_new_subdataset():
    assert '-- .gitmodules "derivatives/${app_name}"' in SETUP
    assert "datalad save" not in SETUP.split("REMOTE_SCRIPT'")[1]


def test_registration_restores_the_default_branch_even_when_it_fails():
    # a failed `git submodule add` used to leave the shared study repo on `derivatives`
    assert "trap restore EXIT" in SETUP
    assert 'git checkout "$default_branch" >/dev/null 2>&1 ||' in SETUP
