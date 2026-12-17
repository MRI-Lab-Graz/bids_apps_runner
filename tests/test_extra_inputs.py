import subprocess
import sys
from pathlib import Path

SCRIPTS = Path(__file__).resolve().parents[1] / "scripts"
sys.path.insert(0, str(SCRIPTS))

import extra_inputs
import hpc_datalad_runner

FMRIPREP = {
    "name": "fmriprep",
    "url_template": "ssh://datalad/derivs/{dataset_id}/fmriprep",
    "mount": "/fmriprep",
    "get": ["dataset_description.json", "{subject}", "sourcedata/freesurfer/{subject}"],
}


def _cfg(**paths):
    return {
        "paths": {"shared_input_base": "/cl_tmp/in", **paths},
        "extra_inputs": [FMRIPREP],
        "datasets": ["019_Poly"],
    }


def test_specs_resolve_url_and_clone_next_to_main_input():
    (s,) = extra_inputs.specs(_cfg(), "019_Poly")
    assert s["url"] == "ssh://datalad/derivs/019_Poly/fmriprep"
    assert s["clone"] == "/cl_tmp/in/019_Poly_fmriprep"
    assert s["mount"] == "/fmriprep"


def test_specs_follow_input_dir_override():
    (s,) = extra_inputs.specs(_cfg(input_dir="/cl_tmp/x/bids"), "019_Poly")
    assert s["clone"] == "/cl_tmp/x/bids_fmriprep"


def test_no_extra_inputs_means_no_specs():
    assert extra_inputs.specs({"paths": {}}, "ds") == []


def test_get_targets_expand_subject_and_warn_on_missing(tmp_path):
    (tmp_path / "sub-01" / "anat").mkdir(parents=True)
    (tmp_path / "dataset_description.json").write_text("{}")
    (tmp_path / "sourcedata" / "freesurfer").mkdir(parents=True)  # no sub-01 inside
    targets, missing = extra_inputs.get_targets(FMRIPREP["get"], str(tmp_path), ["sub-01"])
    assert targets == ["dataset_description.json", "sub-01"]
    assert missing == ["sourcedata/freesurfer/sub-01"]


def test_filter_subjects_drops_those_missing_in_extra_input(tmp_path):
    (tmp_path / "sub-01").mkdir()
    kept, dropped = extra_inputs.filter_subjects(str(tmp_path), ["sub-01", "sub-02"])
    assert (kept, dropped) == (["sub-01"], ["sub-02"])


def test_cli_filter_rewrites_list_and_fails_when_nothing_left(tmp_path):
    import json

    clone = tmp_path / "in" / "019_Poly_fmriprep"
    (clone / "sub-01").mkdir(parents=True)
    cfg = tmp_path / "c.json"
    cfg.write_text(json.dumps(_cfg() | {"paths": {"shared_input_base": str(tmp_path / "in")}}))
    lst = tmp_path / "subj.txt"
    lst.write_text("sub-01\nsub-02\n")
    run = lambda: subprocess.run(
        [sys.executable, str(SCRIPTS / "extra_inputs.py"), "filter", str(cfg), "019_Poly", str(lst)],
        capture_output=True, text=True,
    )
    assert run().returncode == 0
    assert lst.read_text() == "sub-01\n"
    lst.write_text("sub-09\n")
    assert run().returncode == 1


def test_cli_targets_prints_nothing_when_no_path_exists(tmp_path):
    # A blank line would reach the shell as ONE empty target, defeating its
    # "nothing to fetch" guard and running `datalad get ''`.
    import json

    (tmp_path / "in" / "019_Poly_fmriprep").mkdir(parents=True)
    cfg = tmp_path / "c.json"
    cfg.write_text(json.dumps(_cfg() | {"paths": {"shared_input_base": str(tmp_path / "in")}}))
    lst = tmp_path / "subj.txt"
    lst.write_text("sub-01\n")
    out = subprocess.run(
        [sys.executable, str(SCRIPTS / "extra_inputs.py"), "targets", str(cfg), "019_Poly", "fmriprep", str(lst)],
        capture_output=True, text=True,
    )
    assert out.returncode == 0
    assert out.stdout == ""
    assert "WARN" in out.stderr


def test_array_script_binds_extra_input_read_only(tmp_path):
    cfg = {
        "paths": {"shared_input_base": "/cl_tmp/in", "shared_output_base": "/cl_tmp/out",
                  "scratch_dir": "/cl_tmp/s", "container": "/c/qsirecon.sif", "log_dir": "/cl_tmp/l"},
        "hpc": {"partition": "hpc", "time": "04:00:00", "mem": "32G", "cpus": 8},
        "bids_app": {"app_name": "qsirecon", "analysis_level": "participant",
                     "output_dir_name": "qsirecon", "options": []},
        "extra_inputs": [FMRIPREP],
    }
    lst = tmp_path / "s.txt"
    lst.write_text("sub-01\n")
    script = hpc_datalad_runner.BidsAppComputeScriptGenerator(cfg, "019_Poly", str(lst), 1).generate_script()
    assert "-B /cl_tmp/in/019_Poly_fmriprep:/fmriprep:ro" in script
    assert '-B "${BIDS_DIR}":/bids:ro' in script


class TestCohortScriptWiring:
    """submit_bids_cohort.sh is pinned by source inspection (same as
    test_submit_bids_cohort_finish_templates.py)."""

    SRC = (SCRIPTS / "submit_bids_cohort.sh").read_text()

    def test_setup_clones_extra_inputs(self):
        setup = self.SRC[self.SRC.find("cmd_setup() {") : self.SRC.find("prefetch_cohort_subjects() {")]
        assert 'extra_inputs.py" list' in setup and "clone" in setup

    def test_submit_filters_subjects_before_prefetch(self):
        submit = self.SRC[self.SRC.find("cmd_submit() {") :]
        assert 'extra_inputs.py" filter' in self.SRC
        first, last = submit.find("filter_extra_inputs"), submit.rfind("filter_extra_inputs")
        assert 0 <= first < last < submit.find('prefetch_cohort_subjects "$DS"')
        assert first < submit.find('pick_pilot_subject "$DS"')  # pilot can't draw a dropped subject

    def test_main_input_update_is_opt_in_and_runs_before_subject_list(self):
        # derivative inputs (qsirecon/xcp_d) grow between runs; the subject
        # list is discovered from the clone, so update before listing it.
        submit = self.SRC[self.SRC.find("cmd_submit() {") :]
        assert "datalad.update_input" in self.SRC
        pos = submit.find("update_main_input")
        assert 0 <= pos < submit.find("Building subject list")
        fn = self.SRC[self.SRC.find("update_main_input() {") :]
        assert "run_prefetch" in fn[:600] and "update --how merge" in fn[:600]

    def test_prefetch_updates_and_gets_via_run_prefetch(self):
        fn = self.SRC[self.SRC.find("prefetch_extra_inputs() {") : self.SRC.find("prefetch_cohort_subjects() {")]
        assert "update --how merge" in fn and "run_prefetch" in fn and 'extra_inputs.py" targets' in fn
