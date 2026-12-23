"""Behaviour that must follow from the situation, not from a per-study config.

- An output dataset inside the BIDS root (<study>/derivatives/<app>, the lab
  layout) makes the BIDS validator choke on our own files (study 144: the
  fsaverage link). The adapter skips validation for every study in that layout.
- Cluster facts (remote tool path, broken nodes) come from
  configs/cluster.json, a study config only overrides.
"""
import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "scripts"))

import hpc_datalad_runner  # noqa: E402

SUBMIT = (Path(__file__).resolve().parents[1] / "scripts" / "submit_bids_cohort.sh").read_text()


def _script(tmp_path, app, output_dir, options=()):
    config = {
        "paths": {
            "input_dir": "/data/S1",
            "output_dir": output_dir,
            "scratch_dir": "/scratch",
            "container": f"/c/{app}_1.0.sif",
            "log_dir": "/logs",
        },
        "hpc": {"partition": "p", "time": "01:00:00", "mem": "8G", "cpus": 1},
        "bids_app": {"app_name": app.split("_")[0], "analysis_level": "participant",
                     "output_dir_name": "o", "options": list(options),
                     "execution_adapter": "freesurfer-bids" if app == "freesurfer_bids" else ""},
    }
    subjects = tmp_path / "s.txt"
    subjects.write_text("sub-01\n")
    return hpc_datalad_runner.BidsAppComputeScriptGenerator(
        config, "S1", str(subjects), 1
    ).generate_script()


@pytest.mark.parametrize("app,flag", [
    ("qsiprep", "--skip-bids-validation"),
    ("fmriprep", "--skip-bids-validation"),
    ("freesurfer_bids", "--skip_bids_validator"),
])
def test_validation_is_skipped_only_when_output_is_inside_the_bids_root(tmp_path, app, flag):
    assert _script(tmp_path, app, "/data/S1/derivatives/o").count(flag) == 1
    assert flag not in _script(tmp_path, app, "/elsewhere/o")


def test_a_configured_skip_flag_is_not_added_twice(tmp_path):
    script = _script(tmp_path, "qsiprep", "/data/S1/derivatives/o", ["--skip-bids-validation"])
    assert script.count("--skip-bids-validation") == 1


def test_cluster_facts_fall_back_to_the_cluster_config():
    assert "configs/cluster.json" in SUBMIT
    assert "cluster_cfg '.datalad.remote_bin'" in SUBMIT
    assert "cluster_cfg '.hpc.exclude_nodes'" in SUBMIT


def test_setup_and_submit_use_the_repo_venv_on_any_node():
    # ~/.local/bin/datalad is broken on some compute nodes (its python lacks the
    # package): setup's output clone failed there (study 144, 2026-12-23).
    header = SUBMIT.split("cmd_setup() {")[0]
    assert 'PATH="${REPO_DIR}/.datalad-slurm-venv/bin:$PATH"' in header
