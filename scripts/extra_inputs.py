#!/usr/bin/env python3
"""Extra DataLad input datasets for a cohort (config key ``extra_inputs``).

Some apps need a second derivative dataset beside the main input, e.g. QSIRecon
reads QSIPrep output (main input) plus fMRIPrep's FreeSurfer output. Each entry:

    {"name": "fmriprep",
     "url_template": "ssh://datalad/<path>/{dataset_id}/fmriprep",
     "mount": "/fmriprep",
     "get": ["dataset_description.json", "{subject}", "sourcedata/freesurfer/{subject}"],
     "branch": "derivatives"}   # optional: branch the clone must follow

The clone lives next to the main input clone as ``<input clone>_<name>`` and is
bound read-only at ``mount``. ``{subject}`` expands to ``sub-<label>``.

CLI (used by submit_bids_cohort.sh; pure path checks, no data is read):
  list    CONFIG DS                 -> "name<TAB>url<TAB>clone<TAB>branch" per entry
  filter  CONFIG DS SUBJECT_LIST    -> drop subjects absent in any extra input;
                                       exit 1 if none are left
  targets CONFIG DS NAME SUBJECT_LIST -> existing paths to `datalad get`, one
                                       per line (missing ones warn on stderr)
"""
import json
import os
import sys


def specs(config, dataset_id):
    paths = config.get("paths", {})
    main = paths.get("input_dir") or f"{paths.get('shared_input_base', '/shared/input')}/{dataset_id}"
    return [
        {
            "name": e["name"],
            "url": e["url_template"].replace("{dataset_id}", dataset_id),
            "clone": f"{main}_{e['name']}",
            "mount": e["mount"],
            "get": list(e.get("get") or []),
            "branch": e.get("branch") or "",
        }
        for e in config.get("extra_inputs") or []
    ]


def get_targets(patterns, clone, subjects):
    """Expand ``{subject}`` per subject; split into (existing, missing) paths."""
    targets, missing = [], []
    for p in dict.fromkeys(p.replace("{subject}", s) for p in patterns for s in subjects):
        (targets if os.path.lexists(os.path.join(clone, p)) else missing).append(p)
    return targets, missing


def filter_subjects(clone, subjects):
    kept = [s for s in subjects if os.path.isdir(os.path.join(clone, s))]
    return kept, [s for s in subjects if s not in kept]


def _read(path):
    return [x.strip() for x in open(path).read().split() if x.strip()]


def main(argv):
    cmd, cfg_path, ds, rest = argv[1], argv[2], argv[3], argv[4:]
    all_specs = specs(json.load(open(cfg_path)), ds)
    if cmd == "list":
        for s in all_specs:
            print(f"{s['name']}\t{s['url']}\t{s['clone']}\t{s['branch']}")
    elif cmd == "filter":
        subjects = _read(rest[0])
        for s in all_specs:
            subjects, dropped = filter_subjects(s["clone"], subjects)
            if dropped:
                print(f"{len(dropped)} subject(s) missing in extra input '{s['name']}', skipped: {' '.join(dropped)}", file=sys.stderr)
        if not subjects:
            print("ERROR: no subject exists in every extra input -- refusing to submit", file=sys.stderr)
            return 1
        open(rest[0], "w").write("".join(f"{s}\n" for s in subjects))
    elif cmd == "targets":
        s = next(s for s in all_specs if s["name"] == rest[0])
        targets, missing = get_targets(s["get"], s["clone"], _read(rest[1]))
        for m in missing:
            print(f"WARN: '{m}' not found in extra input '{s['name']}' (skipping)", file=sys.stderr)
        for t in targets:
            print(t)
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv))
