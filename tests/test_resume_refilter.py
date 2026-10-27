"""--resume reuses an existing subject list, which skipped filter_subjects_by_input
(2026-10-27: ds003823 fMRIPrep list still held subjects with no anat). The list
is now re-filtered on resume; when that drops anyone, the stale batch splits
(built from the unfiltered list) are removed so they get re-split."""
import subprocess
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
SCRIPT = ROOT / "scripts" / "submit_bids_cohort.sh"


def _run(tmp_path, subjects, with_anat):
    bids = tmp_path / "bids"
    for s in subjects:
        d = bids / s / ("anat" if s in with_anat else "beh")
        d.mkdir(parents=True)
        (d / f"{s}_x.nii.gz" if s in with_anat else d / f"{s}_x.tsv").touch()
    lists = tmp_path / "lists"
    lists.mkdir()
    master = lists / "ds1_subjects.txt"
    master.write_text("".join(f"{s}\n" for s in subjects))
    (lists / "ds1_subjects_batch01.txt").write_text("sub-1\nsub-2\n")
    (lists / "ds1_subjects_batch02.txt").write_text("sub-3\n")
    func = subprocess.run(
        ["sed", "-n", "/^refilter_resumed_list()/,/^}/p", str(SCRIPT)], capture_output=True, text=True
    ).stdout
    assert func.strip(), "refilter_resumed_list not found"
    r = subprocess.run(
        ["bash", "-c", f'SCRIPT_DIR="{ROOT}/scripts"\n{func}\nrefilter_resumed_list "{bids}" "{master}" fmriprep'],
        capture_output=True, text=True,
    )
    return r, lists, master


def test_dropped_subjects_are_removed_and_stale_batches_deleted(tmp_path):
    r, lists, master = _run(tmp_path, ["sub-1", "sub-2", "sub-3"], with_anat={"sub-1", "sub-3"})
    assert r.returncode == 0, r.stderr
    assert master.read_text() == "sub-1\nsub-3\n"
    assert not list(lists.glob("*_batch*.txt"))


def test_nothing_dropped_leaves_batches_alone(tmp_path):
    r, lists, master = _run(tmp_path, ["sub-1", "sub-2", "sub-3"], with_anat={"sub-1", "sub-2", "sub-3"})
    assert r.returncode == 0, r.stderr
    assert len(list(lists.glob("*_batch*.txt"))) == 2


def test_no_usable_subject_fails_and_keeps_everything(tmp_path):
    r, lists, master = _run(tmp_path, ["sub-1", "sub-2", "sub-3"], with_anat=set())
    assert r.returncode != 0
    assert master.read_text() == "sub-1\nsub-2\nsub-3\n"
    assert len(list(lists.glob("*_batch*.txt"))) == 2


def test_resume_branch_calls_the_refilter():
    src = SCRIPT.read_text()
    assert "refilter_resumed_list \"$input_clone\" \"$subj_list\" \"$APP_NAME\"" in src
