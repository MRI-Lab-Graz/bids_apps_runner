#!/usr/bin/env python3
"""Snapshot a submitted array/finish job pair so nightly_job_check.py can retry it.

Slurm stores no job scripts here and the generated ones get overwritten by
later submits, so the submit scripts call this right after sbatch. Records
live in PRISM_JOB_RECORDS (default /cl_tmp/mrilabgraz/job_records)/<array id>/.
"""
import argparse
import json
import os
import re
import sys
from datetime import datetime
from pathlib import Path

DEFAULT_ROOT = "/cl_tmp/mrilabgraz/job_records"
# A retry must never start the next batch, and the node picked as idle at
# submit time may not be idle (or up) any more.
_CONTINUE_BLOCK = re.compile(r"^# >>> continue >>>$.*?^# <<< continue <<<$\n?", re.M | re.S)
_NODELIST = re.compile(r"^#SBATCH --nodelist=.*\n", re.M)


def records_root() -> Path:
    return Path(os.environ.get("PRISM_JOB_RECORDS") or DEFAULT_ROOT)


def save_json(path: Path, data: dict) -> None:
    tmp = path.with_suffix(".tmp")
    tmp.write_text(json.dumps(data, indent=1) + "\n")
    tmp.replace(path)


def set_retry(record_dir: str, array_id: str, finish_id: str) -> None:
    """Called by a bids retry's launcher job once it knows the new job ids."""
    path = Path(record_dir) / "record.json"
    record = json.loads(path.read_text())
    record["retry"] = {"array_id": array_id, "finish_id": finish_id}
    save_json(path, record)


def write_record(kind: str, dataset: str, array_id: str, finish_id: str, array_script: Path,
                 finish_script: Path, subject_list: Path, output_path: str,
                 root: Path | None = None, concat_script: Path | None = None) -> Path:
    rec = (root or records_root()) / array_id
    rec.mkdir(parents=True, exist_ok=True)
    subjects = rec / "subjects.txt"
    subjects.write_text(Path(subject_list).read_text())
    # Remembered before the block is cut: a failed finish job stalls the chain.
    has_next = "_continue-batch" in Path(finish_script).read_text()
    scripts = [("array.sh", array_script), ("finish.sh", finish_script)]
    if concat_script:
        scripts.append(("concat.sh", concat_script))
    for name, source in scripts:
        text = Path(source).read_text().replace(str(subject_list), str(subjects))
        if name == "finish.sh":
            text = _NODELIST.sub("", _CONTINUE_BLOCK.sub("", text))
        (rec / name).write_text(text)
    # Written last: a record without record.json is an interrupted write.
    save_json(rec / "record.json", {
        "kind": kind, "dataset": dataset, "array_id": array_id, "finish_id": finish_id,
        "array_script": str(array_script), "finish_script": str(finish_script),
        "subject_list": str(subject_list), "output_path": str(output_path),
        "submitted": datetime.now().isoformat(timespec="seconds"),
        "closed": False, "retry": None, "reported": 0, "has_next": has_next,
    })
    return rec


def main(argv: list[str] | None = None) -> int:
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument("--kind", required=True, choices=["bids", "subregions", "connectoflow"])
    for flag in ("--dataset", "--array-id", "--finish-id", "--array-script",
                 "--finish-script", "--subject-list", "--output-path"):
        p.add_argument(flag, required=True)
    p.add_argument("--concat-script")
    a = p.parse_args(argv)
    write_record(a.kind, a.dataset, a.array_id, a.finish_id, Path(a.array_script),
                 Path(a.finish_script), Path(a.subject_list), a.output_path,
                 concat_script=a.concat_script and Path(a.concat_script))
    return 0


if __name__ == "__main__":
    sys.exit(main())
