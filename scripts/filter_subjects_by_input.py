#!/usr/bin/env python3
"""Drop subjects that have no image input for the app, before array submit.

Handoff contract (see CLAUDE.md): a subject is only worth an array task if it
has at least one *.nii/*.nii.gz under one of the app's input datatypes
(app_profiles.input_datatypes_for_app), directly or under ses-*. Real
incident 2026-10-23: ds003823 batch01 submitted beh-only subjects to MRIQC;
9/10 tasks failed in 8s with "Querying BIDS dataset got an empty result".

Names only (os.scandir), so annexed-but-unfetched symlinks count as present
and nothing is read from the data. Rewrites the list in place; exits 1 and
leaves it untouched if nothing would remain. Unknown apps: no-op.

Usage: filter_subjects_by_input.py BIDS_DIR SUBJECT_LIST APP_NAME
"""
import os
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
from app_profiles import input_datatypes_for_app


def _has_image(d):
    try:
        return any(e.name.endswith((".nii", ".nii.gz")) for e in os.scandir(d))
    except OSError:
        return False


def _uninstalled(d):
    """An empty directory is a subdataset that is not installed yet (one subdataset
    per subject): its images cannot be seen, so it cannot be judged."""
    try:
        return not any(True for _ in os.scandir(d))
    except OSError:
        return False


def filter_subjects(bids_dir, subjects, datatypes):
    bids_dir = Path(bids_dir)
    kept, dropped = [], []
    for s in subjects:
        if _uninstalled(bids_dir / s):  # keep: dropping it refused whole studies
            kept.append(s)
            continue
        roots = [bids_dir / s] + sorted(p for p in (bids_dir / s).glob("ses-*") if p.is_dir())
        ok = any(_has_image(r / dt) for r in roots for dt in datatypes)
        (kept if ok else dropped).append(s)
    return kept, dropped


def main(argv):
    bids_dir, list_path, app = argv[1:4]
    datatypes = input_datatypes_for_app(app)
    if not datatypes:
        return 0
    lst = Path(list_path)
    subjects = [x.strip() for x in lst.read_text().split() if x.strip()]
    kept, dropped = filter_subjects(bids_dir, subjects, datatypes)
    if dropped:
        print(f"{len(dropped)} subject(s) without {'/'.join(datatypes)} images for '{app}', dropped: {' '.join(dropped)}", file=sys.stderr)
    if not kept:
        print(f"ERROR: no subject has {'/'.join(datatypes)} images -- refusing to submit", file=sys.stderr)
        return 1
    lst.write_text("".join(f"{s}\n" for s in kept))
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv))
