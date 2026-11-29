"""patch_hsvs.py -- work around MRtrix3 issue #2365 in `5ttgen hsvs`.

voxel2mesh -> smooth -> mesh2voxel on a structure of a few isolated voxels can
label the WHOLE image as inside it (3 of 60 poly subjects, 2-voxel vessel
labels). The patch detects that (all eight image corners inside, the criterion of
upstream PR #3391) and uses the structure's own voxels instead. It must do
nothing otherwise. The end-to-end check with real MRtrix runs on a compute node.
"""
import os
import sys
import types
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts"))

import patch_hsvs

# The two loops of MRtrix 3.0.4 hsvs.py that the patch hooks into.
ORIGINAL = """\
from mrtrix3 import app, run

def execute(): #pylint: disable=unused-variable
  for (index, tissue, name) in from_aseg:
    run.command('mesh2voxel ' + smoothed_mesh_path + ' ' + template_image + ' ' + name + '.mif')
    app.cleanup(smoothed_mesh_path)
  for hemi_index, hemi_name in enumerate(['Left', 'Right']):
    run.command('mesh2voxel ' + smoothed_mesh_path + ' ' + template_image + ' ' + name + '.mif')
    app.cleanup(smoothed_mesh_path)
"""


def test_guard_is_called_after_both_loops_with_the_right_labels():
    out = patch_hsvs.patch(ORIGINAL).splitlines()
    calls = [i for i, line in enumerate(out) if line.lstrip().startswith("guard_filled_image(") ]
    assert len(calls) == 2
    assert "[index]" in out[calls[0]]
    assert "VENTRICLE_CP_ASEG[hemi_index]" in out[calls[1]]
    assert all("mesh2voxel" in out[i - 1] for i in calls)
    compile("\n".join(out), "hsvs.py", "exec")


@pytest.mark.parametrize("source", [
    "def execute():\n  pass\n",                      # loops gone (other MRtrix version)
    ORIGINAL.split("  for hemi_index")[0],           # only one loop
    ORIGINAL.replace("def execute", "def run_it"),   # nowhere to define the guard
])
def test_unexpected_source_is_refused(source):
    with pytest.raises(ValueError):
        patch_hsvs.patch(source)


def test_patching_twice_is_refused():
    with pytest.raises(ValueError):
        patch_hsvs.patch(patch_hsvs.patch(ORIGINAL))


def run_guard(corner_min, template="aparc.mif", marker_root="/hsvs-no-such-dir", subject_dir="/fs/sub-14"):
    """Execute the inserted guard against a recording stand-in for MRtrix's `run`."""
    commands, warnings = [], []

    def command(cmd):
        commands.append(cmd)
        return types.SimpleNamespace(stdout=f"{corner_min}\n" if "mrstats" in cmd else "")

    scope = {
        "run": types.SimpleNamespace(command=command),
        "app": types.SimpleNamespace(warn=warnings.append, cleanup=lambda p: None,
                                     ARGS=types.SimpleNamespace(input=subject_dir)),
        "image": types.SimpleNamespace(Header=lambda p: types.SimpleNamespace(size=lambda: [256, 200, 100])),
        "os": os,
    }
    exec(patch_hsvs.GUARD, scope)
    scope["MARKER_ROOT"] = str(marker_root)
    scope["guard_filled_image"]("Left-vessel", [30], "aparc.mif", template)
    return commands, warnings


def test_a_normal_structure_is_left_alone():
    commands, warnings = run_guard(0.0)
    assert not warnings and not any("-force" in c for c in commands)
    assert "-coord 0 0,255 -coord 1 0,199 -coord 2 0,99" in commands[0]  # the eight corners


def test_a_filled_image_is_replaced_by_the_structures_own_voxels():
    commands, warnings = run_guard(1.0)
    replace = commands[-1]
    assert replace.startswith("mrcalc aparc.mif 30 -eq ") and "Left-vessel.mif" in replace and "-force" in replace
    assert "Left-vessel" in warnings[0] and "2365" in warnings[0]


def test_a_filled_image_leaves_a_marker_in_the_subjects_output(tmp_path):
    run_guard(1.0, marker_root=tmp_path, subject_dir="/fmriprep/sourcedata/freesurfer/sub-P112/")
    marker = tmp_path / "sub-P112" / "sub-P112_desc-Leftvessel_mrtrix2365.txt"
    assert "labels: 30" in marker.read_text()


def test_a_normal_structure_leaves_no_marker(tmp_path):
    run_guard(0.0, marker_root=tmp_path)
    assert not list(tmp_path.iterdir())


def test_a_rerun_replaces_a_locked_annexed_marker(tmp_path):
    marker = tmp_path / "sub-14" / "sub-14_desc-Leftvessel_mrtrix2365.txt"
    marker.parent.mkdir()
    marker.symlink_to(tmp_path / "gone" / "object")
    run_guard(1.0, marker_root=tmp_path)
    assert not marker.is_symlink() and "labels: 30" in marker.read_text()


def test_without_a_mounted_output_nothing_is_created(tmp_path):
    _, warnings = run_guard(1.0, marker_root=tmp_path / "absent")
    assert not (tmp_path / "absent").exists() and any("no marker" in w for w in warnings)


def test_several_labels_are_summed_and_regridded_to_a_separate_template():
    commands, warnings = [], []
    scope = {
        "run": types.SimpleNamespace(command=lambda c: commands.append(c) or types.SimpleNamespace(stdout="1\n")),
        "app": types.SimpleNamespace(warn=warnings.append, cleanup=lambda p: None,
                                     ARGS=types.SimpleNamespace(input="/fs/sub-14")),
        "image": types.SimpleNamespace(Header=lambda p: types.SimpleNamespace(size=lambda: [4, 4, 4])),
        "os": os,
    }
    exec(patch_hsvs.GUARD, scope)
    scope["MARKER_ROOT"] = "/hsvs-no-such-dir"
    scope["guard_filled_image"]("Left_LatVent_ChorPlex", [4, 31], "aparc.mif", "template.mif")
    assert "aparc.mif 4 -eq aparc.mif 31 -eq -add" in commands[-1]
    assert "mrgrid - regrid -template template.mif -interp nearest" in commands[-1]


def test_cli_writes_the_patched_file_and_never_over_the_original(tmp_path):
    src, dst = tmp_path / "hsvs.py", tmp_path / "patched.py"
    src.write_text(ORIGINAL)
    assert patch_hsvs.main([str(src), str(dst)]) == 0
    assert "guard_filled_image" in dst.read_text() and src.read_text() == ORIGINAL
    assert patch_hsvs.main([str(src), str(src)]) == 2
    src.write_text("nothing here")
    assert patch_hsvs.main([str(src), str(tmp_path / "x.py")]) == 2 and not (tmp_path / "x.py").exists()
