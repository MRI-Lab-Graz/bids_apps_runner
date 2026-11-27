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
