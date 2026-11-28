"""prune_tractograms.py -- delete a subject's QSIRecon tractogram only after its
connectome is verified; otherwise move it to a hold folder and fail loudly.

The tractogram is ~9 GB per subject (213 subjects ~ 1.9 TB) and the finish tool
cannot commit a file that large (2026-11-27: setkey's 30 s timeout stranded it in
.git/annex/tmp for studies 019 and 040). Everything derived from it -- the
connectome, SIFT2 mu and weights -- is small. "Delete if we are sure the atlas
worked" is made per subject: the check below.

The matrix loader is injected: the real one (scipy) exists only inside the
QSIRecon container, not on the host python the tests run on.
"""
import gzip
import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts"))

import prune_tractograms as pt

NESTED = "derivatives/qsirecon-MRtrix3_fork-SS3T_act-HSVS"
PREFIX = "sub-01_ses-1_acq-Dsb_run-1_space-ACPC"


def _square(n, empty_row=None, asym=False):
    m = [[1.0 if i != j else 0.0 for j in range(n)] for i in range(n)]
    if empty_row is not None:
        for j in range(n):
            m[empty_row][j] = m[j][empty_row] = 0.0
    if asym:
        m[0][1] = 5.0
    return m


def good_mats(**over):
    mats = {
        "atlas_A1_radius2_count_connectivity": _square(3),
        "atlas_A1_sift_radius2_count_connectivity": _square(3),
        "atlas_A1_region_labels": ["a", "b", "c"],
        "atlas_A2_radius2_count_connectivity": _square(2),
        "atlas_A2_region_labels": ["x", "y"],
    }
    mats.update(over)
    return mats


@pytest.fixture
def world(tmp_path):
    out = tmp_path / "out"
    dwi = out / NESTED / "sub-01" / "ses-1" / "dwi"
    dwi.mkdir(parents=True)
    tck = dwi / f"{PREFIX}_model-ifod2_streamlines.tck.gz"
    with gzip.open(tck, "wb") as f:
        f.write(b"mrtrix tracks\ncount: 5\ndatatype: Float32LE\nfile: . 100\nEND\n" + b"\0" * 64)
    (dwi / f"{PREFIX}_model-sift2_streamlineweights.csv").write_text(
        "# command_history: tcksift2 ...\n0.1,0.2,0.3,0.4,0.5\n")
    (dwi / f"{PREFIX}_model-sift2_mu.txt").write_text("0.0123\n")
    (dwi / f"{PREFIX}_connectivity.mat").write_bytes(b"placeholder")
    atlases = tmp_path / "atlases" / "tpl-X"
    atlases.mkdir(parents=True)
    (atlases / "tpl-X_atlas-A1_res-01_dseg.tsv").write_text("index\tname\n1\ta\n2\tb\n3\tc\n")
    (atlases / "tpl-X_atlas-A2_res-01_dseg.tsv").write_text("index\tname\n1\tx\n2\ty\n")
    return {"out": out, "dwi": dwi, "tck": tck, "atlas_dir": tmp_path / "atlases", "hold": tmp_path / "hold"}


def run(world, mats=None, subject="sub-01", extra=("--delete",)):
    loader = lambda path: mats if mats is not None else good_mats()
    return pt.main(
        [str(world["out"]), subject, "--atlas-dir", str(world["atlas_dir"]),
         "--atlases", "A1", "A2", "--hold-dir", str(world["hold"]), *extra],
        loader=loader,
    )


def held(world):
    return sorted(p.name for p in world["hold"].rglob("*.tck.gz"))


def test_without_delete_a_verified_tractogram_is_kept_in_the_hold_folder(world):
    # Deleting is irreversible and the checks prove the matrix is well formed, not
    # that it is right. Default: keep it; deleting needs an explicit --delete.
    assert run(world, extra=()) == 0
    assert not world["tck"].exists()  # moved out of the dataset ...
    kept = list(world["hold"].rglob("*.tck.gz"))
    assert [p.name for p in kept] == [world["tck"].name]  # ... not deleted
    assert "verified" in kept[0].relative_to(world["hold"]).parts


def test_verified_connectome_deletes_the_tractogram(world):
    assert run(world) == 0
    assert not world["tck"].exists()
    assert held(world) == []


@pytest.mark.parametrize("label,mats", [
    ("empty region", good_mats(atlas_A1_radius2_count_connectivity=_square(3, empty_row=1))),
    ("asymmetric", good_mats(atlas_A1_sift_radius2_count_connectivity=_square(3, asym=True))),
    ("wrong size", good_mats(atlas_A2_radius2_count_connectivity=_square(3))),
    ("labels differ", good_mats(atlas_A1_region_labels=["a", "c", "b"])),
    ("atlas missing", {k: v for k, v in good_mats().items() if "A2" not in k}),
])
def test_bad_connectome_holds_the_tractogram_and_fails(world, label, mats):
    assert run(world, mats) == 3, label
    assert not world["tck"].exists()
    assert held(world) == [world["tck"].name]  # kept, not deleted


def test_unreadable_connectome_file_holds_the_tractogram_not_a_crash(world):
    def broken(path):
        raise OSError("not a valid MAT-file")

    rc = pt.main([str(world["out"]), "sub-01", "--atlas-dir", str(world["atlas_dir"]),
                  "--atlases", "A1", "A2", "--hold-dir", str(world["hold"])], loader=broken)
    assert rc == 3
    assert held(world) == [world["tck"].name]


def test_weights_count_must_equal_streamline_count(world):
    (world["dwi"] / f"{PREFIX}_model-sift2_streamlineweights.csv").write_text("# c\n0.1,0.2,0.3\n")
    assert run(world) == 3
    assert held(world) == [world["tck"].name]


@pytest.mark.parametrize("missing", ["_model-sift2_mu.txt", "_model-sift2_streamlineweights.csv", "_connectivity.mat"])
def test_missing_derived_file_holds_the_tractogram(world, missing):
    (world["dwi"] / f"{PREFIX}{missing}").unlink()
    assert run(world) == 3
    assert held(world) == [world["tck"].name]


def test_non_positive_mu_holds_the_tractogram(world):
    (world["dwi"] / f"{PREFIX}_model-sift2_mu.txt").write_text("0\n")
    assert run(world) == 3
    assert held(world) == [world["tck"].name]


def test_other_subjects_and_no_tractogram_are_left_alone(world, tmp_path):
    other = world["out"] / NESTED / "sub-02" / "ses-1" / "dwi"
    other.mkdir(parents=True)
    (other / "sub-02_x_streamlines.tck.gz").write_bytes(b"x")
    assert run(world) == 0
    assert (other / "sub-02_x_streamlines.tck.gz").exists()
    assert run(world, subject="sub-99") == 0  # nothing to prune is not an error


def test_dry_run_reports_but_changes_nothing(world):
    rc = pt.main([str(world["out"]), "sub-01", "--atlas-dir", str(world["atlas_dir"]),
                  "--atlases", "A1", "A2", "--hold-dir", str(world["hold"]), "--dry-run"],
                 loader=lambda p: good_mats())
    assert rc == 0 and world["tck"].exists()
