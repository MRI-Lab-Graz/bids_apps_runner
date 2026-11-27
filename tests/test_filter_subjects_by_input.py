import subprocess
import sys
from pathlib import Path

import pytest

SCRIPTS = Path(__file__).resolve().parents[1] / "scripts"
sys.path.insert(0, str(SCRIPTS))

import filter_subjects_by_input as f
from app_profiles import input_datatypes_for_app


def _touch(root, rel):
    p = root / rel
    p.parent.mkdir(parents=True, exist_ok=True)
    p.touch()


@pytest.fixture
def bids(tmp_path):
    # ds003823 shapes: beh-only, func with only events/physio, real anat
    _touch(tmp_path, "sub-5012/ses-pre/beh/sub-5012_ses-pre_task-x_beh.tsv")
    _touch(tmp_path, "sub-5055/ses-pre/func/sub-5055_ses-pre_task-x_events.tsv")
    _touch(tmp_path, "sub-5055/ses-pre/func/sub-5055_ses-pre_task-x_physio.tsv.gz")
    _touch(tmp_path, "sub-7011/ses-pre/anat/sub-7011_ses-pre_acq-wholebrain_T1w.nii.gz")
    _touch(tmp_path, "sub-8000/anat/sub-8000_T1w.nii")  # no session level
    return tmp_path


def test_keeps_only_subjects_with_image_files(bids):
    kept, dropped = f.filter_subjects(
        bids, ["sub-5012", "sub-5055", "sub-7011", "sub-8000"], ["anat", "func"]
    )
    assert kept == ["sub-7011", "sub-8000"]
    assert dropped == ["sub-5012", "sub-5055"]


def test_broken_annex_symlink_counts_as_present(tmp_path):
    d = tmp_path / "sub-1/anat"
    d.mkdir(parents=True)
    (d / "sub-1_T1w.nii.gz").symlink_to("../../.git/annex/objects/missing")
    kept, _ = f.filter_subjects(tmp_path, ["sub-1"], ["anat"])
    assert kept == ["sub-1"]


def test_uninstalled_subdataset_is_kept_not_dropped(bids):
    # poly's datasets are one subdataset per subject; a not-yet-installed one is
    # an EMPTY directory, so "no images here" cannot be told from "not looked at".
    # Dropping it refused every study (2026-11-27 full-run launch: "no subject has
    # anat images"). A directory WITH content but no images is still a real drop.
    (bids / "sub-9999").mkdir()
    kept, dropped = f.filter_subjects(bids, ["sub-9999", "sub-5012", "sub-7011"], ["anat", "func"])
    assert kept == ["sub-9999", "sub-7011"]
    assert dropped == ["sub-5012"]


def test_cli_keeps_a_list_made_only_of_uninstalled_subdatasets(tmp_path):
    for s in ("sub-1", "sub-2"):
        (tmp_path / s).mkdir()
    lst = tmp_path / "list.txt"
    lst.write_text("sub-1\nsub-2\n")
    r = subprocess.run([sys.executable, str(SCRIPTS / "filter_subjects_by_input.py"),
                        str(tmp_path), str(lst), "fmriprep"], capture_output=True, text=True)
    assert r.returncode == 0, r.stderr
    assert lst.read_text() == "sub-1\nsub-2\n"


def test_cli_rewrites_list_and_refuses_when_empty(bids, tmp_path):
    lst = tmp_path / "subjects.txt"
    lst.write_text("sub-5012\nsub-7011\n")
    run = lambda: subprocess.run(
        [sys.executable, str(SCRIPTS / "filter_subjects_by_input.py"), str(bids), str(lst), "mriqc"],
        capture_output=True, text=True,
    )
    r = run()
    assert r.returncode == 0
    assert lst.read_text() == "sub-7011\n"
    assert "sub-5012" in r.stderr

    lst.write_text("sub-5012\n")
    r = run()
    assert r.returncode == 1
    assert lst.read_text() == "sub-5012\n"  # untouched on refusal


def test_unrestricted_app_is_a_noop(bids, tmp_path):
    lst = tmp_path / "subjects.txt"
    lst.write_text("sub-5012\n")
    r = subprocess.run(
        [sys.executable, str(SCRIPTS / "filter_subjects_by_input.py"), str(bids), str(lst), "some_unknown_app"],
        capture_output=True, text=True,
    )
    assert r.returncode == 0
    assert lst.read_text() == "sub-5012\n"


def test_profiles_declare_inputs():
    assert set(input_datatypes_for_app("mriqc")) >= {"anat", "func"}
    assert input_datatypes_for_app("fmriprep") == ["anat"]
    assert input_datatypes_for_app("nope") is None


def test_submit_script_filters_before_pilot_pick():
    src = (SCRIPTS / "submit_bids_cohort.sh").read_text()
    flt = src.index("filter_subjects_by_input.py")
    assert flt < src.index("Picking 1 random subject for pilot")
