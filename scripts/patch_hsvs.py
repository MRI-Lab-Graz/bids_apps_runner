#!/usr/bin/env python3
"""Make a copy of MRtrix3 3.0.4's `5ttgen hsvs` that survives issue #2365.

voxel2mesh -> meshfilter smooth -> mesh2voxel on a structure of a few isolated
voxels can label the WHOLE image as inside it; hsvs then counts the whole brain
as CSF. https://github.com/MRtrix3/mrtrix3/issues/2365 (fixed upstream by PR
#3391, not in any release as of 2026-11). The copy checks each aseg structure:
if all eight image corners are "inside" (upstream's criterion), it uses the
structure's own FreeSurfer voxels instead. Otherwise nothing changes.

Each time it does that, it leaves
<output>/sub-X/sub-X_desc-<structure>_mrtrix2365.txt, committed with the
subject's output; count those files to report affected subjects.

The copy is bound read-only over the original in the container
(bids_app.apptainer_args). Standard library only. Usage:
    patch_hsvs.py ORIGINAL_hsvs.py PATCHED_hsvs.py
"""
import sys

GUARD = '''# The app's output directory as mounted in the container.
MARKER_ROOT = '/output'


def mark_filled_image(name, labels):
  """Record in the subject's output that the #2365 workaround was used (the warning does not reach the job log)."""
  subject = os.path.basename(os.path.abspath(app.ARGS.input)).split('_')[0]
  if not os.path.isdir(MARKER_ROOT):
    app.warn('no marker written: ' + MARKER_ROOT + ' is not mounted')
    return
  directory = os.path.join(MARKER_ROOT, subject)
  os.makedirs(directory, exist_ok=True)
  marker = os.path.join(directory, subject + '_desc-' + ''.join(c for c in name if c.isalnum()) + '_mrtrix2365.txt')
  if os.path.lexists(marker):  # a committed marker is a read-only annex link
    os.remove(marker)
  with open(marker, 'w') as handle:
    handle.write('MRtrix3 issue #2365: mesh2voxel filled the whole image; the FreeSurfer voxels were used instead.\\n'
                 'structure: ' + name + '\\nlabels: ' + ' '.join(str(label) for label in labels) + '\\n')


def guard_filled_image(name, labels, aparc_image, template_image):
  """Local workaround for MRtrix3 issue #2365 (mesh2voxel filling the whole image)."""
  size = image.Header(name + '.mif').size()
  corners = ' '.join('-coord %d 0,%d' % (axis, size[axis] - 1) for axis in range(3))
  lowest = run.command('mrconvert ' + name + '.mif ' + corners + ' - | mrstats - -output min').stdout
  if float(lowest.split()[0]) <= 0.5:
    return
  app.warn(name + ': mesh2voxel filled the whole image (MRtrix3 issue #2365); using the structure\\'s own voxels')
  mask = ' '.join(aparc_image + ' ' + str(label) + ' -eq' for label in labels) + ' -add' * (len(labels) - 1)
  target = name + '.mif -datatype float32 -force'
  if template_image == aparc_image:
    run.command('mrcalc ' + mask + ' ' + target)
  else:
    run.command('mrcalc ' + mask + ' - | mrgrid - regrid -template ' + template_image + ' -interp nearest ' + target)
  mark_filled_image(name, labels)


'''

# The mesh2voxel line shared by the single-label loop and the ventricle loop.
_ANCHOR = "    run.command('mesh2voxel ' + smoothed_mesh_path + ' ' + template_image + ' ' + name + '.mif')\n"
_LABELS = ("[index]", "[i for i, _, _ in VENTRICLE_CP_ASEG[hemi_index]]")


def patch(source):
    parts = source.split(_ANCHOR)
    if "guard_filled_image" in source or len(parts) != 3 or source.count("\ndef execute(") != 1:
        raise ValueError("not the expected unpatched MRtrix3 3.0.4 hsvs.py")
    calls = [f"    guard_filled_image(name, {labels}, aparc_image, template_image)\n" for labels in _LABELS]
    patched = parts[0] + _ANCHOR + calls[0] + parts[1] + _ANCHOR + calls[1] + parts[2]
    return patched.replace("\ndef execute(", "\n" + GUARD + "def execute(")


def main(argv=None):
    argv = sys.argv[1:] if argv is None else argv
    if len(argv) != 2 or argv[0] == argv[1]:
        print(__doc__, file=sys.stderr)
        return 2
    try:
        with open(argv[0]) as f:
            patched = patch(f.read())
    except ValueError as e:
        print(f"patch_hsvs: {argv[0]}: {e}", file=sys.stderr)
        return 2
    with open(argv[1], "w") as f:
        f.write(patched)
    return 0


if __name__ == "__main__":
    sys.exit(main())
