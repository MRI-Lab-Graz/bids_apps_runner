#!/usr/bin/env python3
"""Verify a subject's QSIRecon connectome, then set its tractogram aside (or delete it).

The tractogram (*_streamlines.tck.gz) is ~9 GB per subject; the connectome, SIFT2
mu and SIFT2 weights derived from it are small. A tractogram is deleted ONLY if,
for its run (same filename prefix up to _space-...):
  * the connectivity .mat holds every requested atlas, each connectivity matrix
    square with as many regions as the atlas TSV, no empty region, symmetric, and
    its region labels identical (same order) to the atlas TSV names;
  * the SIFT2 mu file is a positive number;
  * the SIFT2 weights file has exactly as many values as the tractogram has
    streamlines (header `count:`).
These checks show the matrix is WELL FORMED, not that it is anatomically right,
and deletion cannot be undone. So by default a verified tractogram is MOVED to
--hold-dir/verified/ (kept, out of the output dataset); it is deleted only with
--delete. An unverified one is moved to --hold-dir/unverified/ and the exit status
is 3, so the array task is visibly failed. Nothing is lost without --delete.

Runs inside the QSIRecon container (scipy lives there). The checking logic is plain
Python on nested lists; only _scipy_loader needs scipy.

Usage: prune_tractograms.py OUT_DIR SUBJECT --atlas-dir DIR --atlases NAME... \
           --hold-dir DIR [--delete] [--dry-run]
"""
import argparse
import csv
import glob
import gzip
import os
import re
import shutil
import sys


def read_tck_count(path):
    """`count:` from the tractogram's text header (up to END)."""
    with gzip.open(path, "rb") as f:
        head = b""
        while b"\nEND\n" not in head and len(head) < 1 << 16:
            chunk = f.read(4096)
            if not chunk:
                break
            head += chunk
    m = re.search(rb"^count:\s*(\d+)", head, re.M)
    if not m:
        raise ValueError("no count: in tractogram header")
    return int(m.group(1))


def read_weights_count(path):
    with open(path) as f:
        text = "".join(line for line in f if not line.startswith("#"))
    return len(text.replace(",", " ").split())


def atlas_names(atlas_dir, atlas):
    tsv = glob.glob(os.path.join(atlas_dir, "tpl-*", f"tpl-*_atlas-{atlas}_res-01_dseg.tsv"))
    if not tsv:
        raise FileNotFoundError(f"atlas TSV for {atlas} not found under {atlas_dir}")
    with open(tsv[0]) as f:
        return [r["name"] for r in csv.DictReader(f, delimiter="\t")]


def check_connectome(mats, atlas, names):
    """Problems (list of str) for one atlas; empty list means verified."""
    problems = []
    keys = [k for k in mats if k.startswith(f"atlas_{atlas}_") and k.endswith("_connectivity")]
    if not keys:
        return [f"{atlas}: no connectivity matrix in the file"]
    for k in keys:
        m = mats[k]
        n = len(m)
        if n != len(names) or any(len(row) != n for row in m):
            problems.append(f"{k}: {n} rows, atlas has {len(names)} regions")
            continue
        if any(all(x == 0 for x in row) for row in m):
            problems.append(f"{k}: empty region (all-zero row)")
        if any(abs(m[i][j] - m[j][i]) > 1e-9 for i in range(n) for j in range(i + 1, n)):
            problems.append(f"{k}: not symmetric")
    labels = mats.get(f"atlas_{atlas}_region_labels")
    if labels is None:
        problems.append(f"{atlas}: region labels missing")
    elif list(labels) != list(names):
        problems.append(f"{atlas}: region labels differ from the atlas TSV")
    return problems


def _scipy_loader(path):
    """connectivity.mat -> {key: nested list | list of str}. Needs scipy (container)."""
    import numpy as np
    from scipy.io import loadmat

    out = {}
    for k, v in loadmat(path).items():
        if k.startswith("__"):
            continue
        a = np.asarray(v)
        if k.endswith("_region_labels"):
            out[k] = [str(np.asarray(x).ravel()[0]) for x in a.ravel()]
        elif a.ndim == 2 and a.dtype.kind in "fiu":
            out[k] = a.tolist()
    return out


def verify(tck, atlases, names_by_atlas, loader):
    """All problems for one tractogram (empty list: safe to delete)."""
    d = os.path.dirname(tck)
    prefix = os.path.basename(tck).split("_space-")[0] + "_space-"
    problems = []

    def sibling(suffix):
        hits = sorted(glob.glob(os.path.join(d, f"{prefix}*{suffix}")))
        return hits[0] if hits else None

    mat = sibling("_connectivity.mat")
    if mat is None:
        problems.append("connectivity .mat missing")
    else:
        try:
            mats = loader(mat)
        except Exception as e:  # corrupt/unreadable file: not verified, never a crash
            problems.append(f"connectivity .mat unreadable: {type(e).__name__}: {e}")
        else:
            for a in atlases:
                problems += check_connectome(mats, a, names_by_atlas[a])

    mu = sibling("_model-sift2_mu.txt")
    try:
        if mu is None or not float(open(mu).read().split()[0]) > 0:
            problems.append("SIFT2 mu missing or not positive")
    except (ValueError, IndexError):
        problems.append("SIFT2 mu unreadable")

    weights = sibling("_model-sift2_streamlineweights.csv")
    if weights is None:
        problems.append("SIFT2 weights missing")
    else:
        try:
            n_tck, n_w = read_tck_count(tck), read_weights_count(weights)
            if n_tck != n_w:
                problems.append(f"SIFT2 weights {n_w} != {n_tck} streamlines")
        except (OSError, ValueError) as e:
            problems.append(f"cannot compare weights with tractogram: {e}")
    return problems


def main(argv=None, loader=_scipy_loader):
    ap = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    ap.add_argument("out_dir")
    ap.add_argument("subject")
    ap.add_argument("--atlas-dir", required=True)
    ap.add_argument("--atlases", nargs="+", required=True)
    ap.add_argument("--hold-dir", required=True)
    ap.add_argument("--delete", action="store_true", help="delete verified tractograms (irreversible)")
    ap.add_argument("--dry-run", action="store_true")
    a = ap.parse_args(argv)

    names = {x: atlas_names(a.atlas_dir, x) for x in a.atlases}
    tcks = sorted(glob.glob(os.path.join(a.out_dir, "derivatives", "*", a.subject, "**", "*_streamlines.tck*"),
                            recursive=True))
    failed = 0
    for tck in tcks:
        rel = os.path.relpath(tck, a.out_dir)
        problems = verify(tck, a.atlases, names, loader)
        size = os.path.getsize(tck) / 1e9
        if not problems and a.delete:
            print(f"VERIFIED  {rel} ({size:.1f} GB): {'would delete' if a.dry_run else 'deleting'}")
            if not a.dry_run:
                os.remove(tck)
            continue
        state = "verified" if not problems else "unverified"
        dest = os.path.join(a.hold_dir, state, rel)
        if problems:
            failed += 1
            print(f"NOT VERIFIED  {rel} ({size:.1f} GB): " + "; ".join(problems), file=sys.stderr)
        else:
            print(f"VERIFIED  {rel} ({size:.1f} GB): {'would keep' if a.dry_run else 'keeping'} in {dest}")
        if not a.dry_run:
            os.makedirs(os.path.dirname(dest), exist_ok=True)
            shutil.move(tck, dest)
            if problems:
                print(f"  kept in {dest}", file=sys.stderr)
    return 3 if failed else 0


if __name__ == "__main__":
    sys.exit(main())
