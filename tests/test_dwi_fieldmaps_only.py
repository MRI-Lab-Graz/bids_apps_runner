"""bids_app.dwi_fieldmaps_only: the container sees, per session, only the
fieldmaps meant for DWI (IntendedFor names a dwi file).

Why: a task fieldmap named `dir-PA_epi` is inherited by `acq-X_dir-PA_epi`
(BIDS inheritance), QSIPrep rejects the dataset as ambiguous, and a
--bids-filter-file does not help (study 144, 2026-12-23). The raw data is not
changed: copies go to scratch and are bound over fmap/.
"""
import json
import subprocess
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "scripts"))

import hpc_datalad_runner  # noqa: E402


def _script(tmp_path, **bids_app):
    config = {
        "paths": {"input_dir": "/data/S1", "output_dir": "/out", "scratch_dir": "/scratch",
                  "container": "/c/qsiprep_1.0.sif", "log_dir": "/logs"},
        "hpc": {"partition": "p", "time": "01:00:00", "mem": "8G", "cpus": 1},
        "bids_app": {"app_name": "qsiprep", "analysis_level": "participant",
                     "output_dir_name": "o", "options": [], **bids_app},
    }
    subjects = tmp_path / "s.txt"
    subjects.write_text("sub-01\n")
    return hpc_datalad_runner.BidsAppComputeScriptGenerator(
        config, "S1", str(subjects), 1).generate_script()


def _run_block(tmp_path, sessions):
    """sessions: {session_dir_or_"": {fmap stem: IntendedFor}} under sub-01."""
    bids, work = tmp_path / "bids", tmp_path / "work"
    for ses, fmaps in sessions.items():
        base = bids / "sub-01" / ses
        (base / "dwi").mkdir(parents=True)
        (base / "fmap").mkdir()
        for stem, intended in fmaps.items():
            (base / "fmap" / f"{stem}.json").write_text(json.dumps({"IntendedFor": intended}))
            (base / "fmap" / f"{stem}.nii.gz").write_text("img")
    script = _script(tmp_path, dwi_fieldmaps_only=True)
    block = script[script.index("# >>> dwi fieldmaps >>>"):script.index("# <<< dwi fieldmaps <<<")]
    r = subprocess.run(
        ["bash", "-c", f'set -e\nBIDS_DIR={bids}\nWORK_DIR={work}\nSUBJECT_LABEL=01\n{block}\n'
                       'printf "%s\\n" "${FMAP_BINDS[@]}"'],
        capture_output=True, text=True)
    return r, work


def test_only_the_dwi_fieldmap_is_shown_per_session(tmp_path):
    fmaps = {
        "acq-d_dir-PA_epi": ["bids::sub-01/ses-1/dwi/sub-01_ses-1_dwi.nii.gz"],
        "dir-PA_epi": ["bids::sub-01/ses-1/func/sub-01_ses-1_task-rest_bold.nii.gz"],
    }
    r, work = _run_block(tmp_path, {"ses-1": fmaps, "ses-2": {
        "acq-d_dir-PA_epi": "ses-2/dwi/sub-01_ses-2_dwi.nii.gz"}})  # string form too
    assert r.returncode == 0, r.stderr
    view = work / "fmap_view" / "ses-1"
    assert sorted(p.name for p in view.iterdir()) == ["acq-d_dir-PA_epi.json", "acq-d_dir-PA_epi.nii.gz"]
    assert f"{view}:/bids/sub-01/ses-1/fmap:ro" in r.stdout
    assert ":/bids/sub-01/ses-2/fmap:ro" in r.stdout


def test_a_dataset_without_sessions_works(tmp_path):
    r, _ = _run_block(tmp_path, {"": {"dir-PA_epi": "dwi/sub-01_dwi.nii.gz"}})
    assert r.returncode == 0, r.stderr
    assert ":/bids/sub-01/fmap:ro" in r.stdout


def test_dwi_without_an_intended_fieldmap_stops_the_job(tmp_path):
    r, _ = _run_block(tmp_path, {"ses-1": {"dir-PA_epi": "ses-1/func/x_bold.nii.gz"}})
    assert r.returncode != 0
    assert "no fieldmap" in r.stderr


def test_the_binds_reach_the_container_call_only_when_enabled(tmp_path):
    on = _script(tmp_path, dwi_fieldmaps_only=True)
    assert on.index('-B "${BIDS_DIR}":/bids:ro') < on.index('"${FMAP_BINDS[@]}"') < on.index("/bids /output")
    assert "FMAP_BINDS" not in _script(tmp_path)
