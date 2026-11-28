#!/usr/bin/env python3
"""Give XCP-D's time-limited matrix one name in every study.

XCP-D names a `--create-matrices <seconds>` matrix by volume count
(`desc-96volumes`), which depends on the TR, so the same 240 s request is a
different file name per study. This renames it to `desc-<seconds>s` and records
the volume count in a JSON sidecar. A file is renamed only if
volumes x RepetitionTime (from the matching desc-denoised_bold.json) is the
requested duration to within one TR; otherwise it is left alone and the exit
status is 3.

Standard library only (runs on the host). Usage:
    rename_timed_matrices.py OUT_DIR SUBJECT --seconds N [--dry-run]
"""
import argparse
import glob
import json
import os
import re
import sys

_TIMED = re.compile(r"^(?P<head>.+)_desc-(?P<n>\d+)volumes_relmat\.tsv$")


def repetition_time(func_dir, name):
    """TR of the BOLD data this matrix came from. XCP-D's combined-runs
    desc-denoised_bold.json carries no RepetitionTime -- only the per-run files
    do -- so read every one with the same leading entities; they must agree."""
    prefix = name.split("_space-")[0]
    trs = set()
    for path in glob.glob(os.path.join(func_dir, f"{prefix}_*desc-denoised_bold.json")):
        with open(path) as f:
            tr = json.load(f).get("RepetitionTime")
        if tr is not None:
            trs.add(float(tr))
    if len(trs) != 1:
        raise ValueError(f"need exactly one RepetitionTime, found {sorted(trs) or 'none'}")
    return trs.pop()


def main(argv=None):
    ap = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    ap.add_argument("out_dir")
    ap.add_argument("subject")
    ap.add_argument("--seconds", type=int, required=True)
    ap.add_argument("--dry-run", action="store_true")
    a = ap.parse_args(argv)

    found = sorted(glob.glob(os.path.join(a.out_dir, a.subject, "**", "*volumes_relmat.tsv"), recursive=True))
    failed = 0
    for path in found:
        func_dir, name = os.path.split(path)
        m = _TIMED.match(name)
        if not m:
            continue
        n = int(m["n"])
        try:
            tr = repetition_time(func_dir, name)
            if not abs(n * tr - a.seconds) <= tr:
                raise ValueError(f"{n} volumes x TR {tr} s = {n * tr:.1f} s, not {a.seconds} s")
        except (OSError, KeyError, ValueError) as e:
            failed += 1
            print(f"NOT RENAMED  {name}: {e}", file=sys.stderr)
            continue
        new = f"{m['head']}_desc-{a.seconds}s_relmat.tsv"
        print(f"{name} -> {new}  ({n} volumes x {tr} s = {n * tr:.1f} s)")
        if a.dry_run:
            continue
        os.replace(path, os.path.join(func_dir, new))  # a rerun replaces its own earlier result
        with open(os.path.join(func_dir, new[: -len(".tsv")] + ".json.tmp"), "w") as f:
            json.dump({"RequestedSeconds": a.seconds, "NumberOfVolumes": n, "RepetitionTime": tr,
                       "DurationSeconds": round(n * tr, 3), "XCPDFileName": name}, f, indent=2)
        os.replace(f.name, f.name[: -len(".tmp")])
    return 3 if failed else 0


if __name__ == "__main__":
    sys.exit(main())
