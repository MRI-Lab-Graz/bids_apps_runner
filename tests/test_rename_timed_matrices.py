"""rename_timed_matrices.py -- one file name for XCP-D's time-limited matrix.

XCP-D names a `--create-matrices <seconds>` matrix by VOLUME COUNT, which depends
on the TR: the same 240 s request is desc-96volumes, desc-137volumes or
desc-171volumes across studies, so downstream code cannot find it by name.
Rename to desc-<seconds>s, only if volumes x TR really is that duration, and keep
the volume count in a JSON sidecar.
"""
import json
import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts"))

import rename_timed_matrices as r

PRE = "sub-01_ses-1_task-rest_acq-Fsb"
SPACE = "space-MNI152NLin2009cAsym"


def make(tmp_path, volumes=96, tr=2.5, subject="sub-01"):
    func = tmp_path / subject / "ses-1" / "func"
    func.mkdir(parents=True, exist_ok=True)
    pre = PRE.replace("sub-01", subject)
    (func / f"{pre}_{SPACE}_res-2_desc-denoised_bold.json").write_text(json.dumps({"RepetitionTime": tr}))
    # a run-wise file has its own TR sidecar and must not be mixed up
    (func / f"{pre}_run-1_{SPACE}_res-2_desc-denoised_bold.json").write_text(json.dumps({"RepetitionTime": tr}))
    names = []
    for atlas in ("Poly244", "Ref156"):
        p = func / f"{pre}_{SPACE}_atlas-{atlas}_stat-pearsoncorrelation_desc-{volumes}volumes_relmat.tsv"
        p.write_text("x")
        names.append(p)
    full = func / f"{pre}_{SPACE}_atlas-Poly244_stat-pearsoncorrelation_relmat.tsv"
    full.write_text("all")
    return func, names, full


def run(tmp_path, *extra, subject="sub-01"):
    return r.main([str(tmp_path), subject, "--seconds", "240", *extra])


@pytest.mark.parametrize("volumes,tr", [(96, 2.5), (137, 1.74), (171, 1.4)])
def test_every_study_gets_the_same_name(tmp_path, volumes, tr):
    func, old, full = make(tmp_path, volumes, tr)
    assert run(tmp_path) == 0
    new = sorted(p.name for p in func.glob("*desc-240s_relmat.tsv"))
    assert [n.split("atlas-")[1].split("_")[0] for n in new] == ["Poly244", "Ref156"]
    assert not any(p.exists() for p in old)
    assert full.read_text() == "all"  # the all-volumes matrix is untouched
    side = json.loads((func / new[0].replace(".tsv", ".json")).read_text())
    assert side["NumberOfVolumes"] == volumes and side["RepetitionTime"] == tr
    assert side["XCPDFileName"].endswith(f"desc-{volumes}volumes_relmat.tsv")


def test_tr_comes_from_the_run_files_when_the_combined_json_has_none(tmp_path):
    # Real XCP-D layout (2026-11-28): the combined-runs denoised_bold.json carries
    # no RepetitionTime; only the per-run ones do.
    func, old, _ = make(tmp_path)
    (func / f"{PRE}_{SPACE}_res-2_desc-denoised_bold.json").write_text(json.dumps({"Sources": []}))
    assert run(tmp_path) == 0
    assert len(list(func.glob("*desc-240s_relmat.tsv"))) == 2


def test_runs_with_different_tr_are_refused(tmp_path):
    func, old, _ = make(tmp_path)
    (func / f"{PRE}_run-2_{SPACE}_res-2_desc-denoised_bold.json").write_text(json.dumps({"RepetitionTime": 1.4}))
    assert run(tmp_path) == 3
    assert all(p.exists() for p in old)


def test_a_volume_count_that_is_not_the_requested_duration_is_refused(tmp_path):
    func, old, _ = make(tmp_path, volumes=40, tr=2.5)  # 100 s, not 240 s
    assert run(tmp_path) == 3
    assert all(p.exists() for p in old)
    assert not list(func.glob("*desc-240s*"))


def test_missing_tr_is_refused(tmp_path):
    func, old, _ = make(tmp_path)
    for j in func.glob("*denoised_bold.json"):
        j.unlink()
    assert run(tmp_path) == 3
    assert all(p.exists() for p in old)


def test_running_twice_is_harmless_and_never_overwrites(tmp_path):
    func, old, _ = make(tmp_path)
    assert run(tmp_path) == 0
    assert run(tmp_path) == 0  # nothing left to rename
    old[0].write_text("again")  # a rerun of XCP-D writes the volume-named file again
    assert run(tmp_path) == 0  # replaces the previous renamed output
    assert (func / old[0].name.replace("96volumes", "240s")).read_text() == "again"


def test_dry_run_and_other_subjects_untouched(tmp_path):
    _, old, _ = make(tmp_path)
    _, other, _ = make(tmp_path, subject="sub-02")
    assert run(tmp_path, "--dry-run") == 0 and all(p.exists() for p in old)
    assert run(tmp_path) == 0
    assert all(p.exists() for p in other)
