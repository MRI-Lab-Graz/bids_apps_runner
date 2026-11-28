#!/usr/bin/env python3
"""Nightly check of recorded cohort jobs: report, and retry failed tasks once.

Reads the records job_record.py wrote at submit time. Only talks to sacct,
squeue and sbatch (plus annex_schedule_batch to unlock before a bids retry),
so it is safe on the login node. Design:
docs/superpowers/specs/2026-11-28-nightly-job-check-design.md
"""
import getpass
import json
import re
import subprocess
from dataclasses import dataclass, field
from pathlib import Path

ACTIVE = {"PENDING", "RUNNING", "COMPLETING", "CONFIGURING", "REQUEUED", "SUSPENDED", "RESIZING"}
RETRYABLE = {"FAILED", "NODE_FAIL", "OUT_OF_MEMORY", "TIMEOUT"}


@dataclass
class Action:
    kind: str  # wait | done | retry | needs_you
    text: str
    indices: list[int] = field(default_factory=list)
    mem_factor: int = 1
    time_factor: int = 1


def _run(cmd: list[str]) -> str | None:
    try:
        done = subprocess.run(cmd, capture_output=True, text=True, timeout=120)
    except (OSError, subprocess.TimeoutExpired):
        return None
    return done.stdout if done.returncode == 0 else None


def _indices(spec: str) -> list[int]:
    """'4' -> [4]; '[3-4,7%25]' (a pending range row) -> [3, 4, 7]."""
    out = []
    for part in spec.strip("[]").split("%")[0].split(","):
        low, _, high = part.partition("-")
        out.extend(range(int(low), int(high or low) + 1))
    return out


def task_states(job_id: str) -> dict[int, str] | None:
    """Array index -> state (a plain job is index 0); None if Slurm cannot say."""
    out = _run(["sacct", "-j", job_id, "-X", "-n", "-P", "--format=JobID,State"])
    states = {}
    for line in (out or "").splitlines():
        job, _, state = line.partition("|")
        if not state:
            continue
        _, _, index = job.partition("_")
        for i in _indices(index) if index else [0]:
            states[i] = state.split()[0]  # "CANCELLED by 2002"
    return states or None


def queued_jobs() -> list[tuple[str, str]] | None:
    out = _run(["squeue", "-h", "-u", getpass.getuser(), "-o", "%j|%Z"])
    if out is None:
        return None
    return [tuple(line.split("|", 1)) for line in out.splitlines() if "|" in line]


def is_busy(record: dict, queued: list[tuple[str, str]]) -> bool:
    """Any queued job on this dataset: finish jobs share the output clone."""
    name = re.compile(rf"(?<![A-Za-z0-9]){re.escape(record['dataset'])}(?![A-Za-z0-9])")
    return any(name.search(job) or workdir == record["output_path"] for job, workdir in queued)


def assess(record: dict, states: dict[int, str] | None, finish_state: str | None, busy: bool) -> Action:
    if states is None:
        return Action("needs_you", "Slurm has no state for this job")
    if finish_state in ACTIVE or ACTIVE & set(states.values()):
        return Action("wait", "still queued or running")
    failed = sorted(i for i, s in states.items() if s in RETRYABLE)
    odd = sorted({s for s in states.values() if s not in RETRYABLE and s != "COMPLETED"})
    counts = ", ".join(f"{sum(v == s for v in states.values())} {s}" for s in sorted(set(states.values())))
    if not failed and not odd:
        if finish_state == "COMPLETED":
            return Action("done", f"all {len(states)} tasks succeeded")
        return Action("needs_you", f"all tasks succeeded but the finish job is {finish_state or 'unknown'}")
    if record["retry"] is not None:
        return Action("needs_you", f"already retried once, still failing ({counts})")
    if odd:
        return Action("needs_you", f"not retrying tasks in state {', '.join(odd)} ({counts})")
    if busy:
        return Action("wait", f"{counts}; waiting, the dataset has other jobs queued")
    text = counts
    if record["kind"] == "bids" and finish_state != "COMPLETED":
        text += f"; finish job {finish_state}, so a batch chain may be stalled"
    kinds = {states[i] for i in failed}
    return Action("retry", text, failed, 2 if "OUT_OF_MEMORY" in kinds else 1, 2 if "TIMEOUT" in kinds else 1)


def _subjects(record_dir: Path) -> list[str]:
    return (record_dir / "subjects.txt").read_text().split()


def assess_all(root: Path) -> list[tuple[Path, dict | None, Action]]:
    """Every open record with what to do about it, oldest first."""
    loaded, found = [], []
    for record_dir in sorted(p for p in root.glob("*") if p.is_dir()):
        try:
            record = json.loads((record_dir / "record.json").read_text())
            subjects = _subjects(record_dir)
            record["submitted"], record["dataset"], record["closed"]
        except (OSError, ValueError, KeyError):
            found.append((record_dir, None, Action("needs_you", f"unreadable record {record_dir}")))
            continue
        loaded.append((record_dir, record, subjects))
    queued = queued_jobs()
    for record_dir, record, subjects in sorted(loaded, key=lambda r: r[1]["submitted"]):
        if record["closed"]:
            continue
        ids = record["retry"] or record
        states = task_states(ids.get("array_id", record["array_id"]))
        finish = task_states(ids.get("finish_id", record["finish_id"]))
        busy = queued is None or is_busy(record, queued)
        action = assess(record, states, finish.get(0) if finish else None, busy)
        if action.kind in ("retry", "needs_you"):
            # A later submission (by hand or not) that covers what failed here
            # takes over; the next batch covers other subjects and does not.
            lines = [subjects[i] for i in action.indices if i < len(subjects)] or subjects
            newer = {s for _, other, subs in loaded
                     if other["submitted"] > record["submitted"]
                     and all(other[k] == record[k] for k in ("kind", "dataset", "output_path"))
                     for s in subs}
            if newer and set(lines) <= newer:
                action = Action("done", "superseded by a newer submission")
        found.append((record_dir, record, action))
    return found
