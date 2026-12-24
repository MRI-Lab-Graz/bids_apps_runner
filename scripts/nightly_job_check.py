#!/usr/bin/env python3
"""Nightly check of recorded cohort jobs: report, and retry what failed.

Failed tasks, or a failed finish job, are resubmitted up to MAX_RETRIES times,
one attempt per night.

Reads the records job_record.py wrote at submit time. Only talks to sacct,
squeue and sbatch (plus annex_schedule_batch to unlock before a bids retry),
so it is safe on the login node. Design:
docs/superpowers/specs/2026-11-28-nightly-job-check-design.md
"""
import argparse
import fcntl
import getpass
import json
import os
import re
import shlex
import signal
import subprocess
import sys
from dataclasses import dataclass, field
from datetime import datetime
from pathlib import Path

from job_record import records_root, save_json

SCRIPT_DIR = Path(__file__).resolve().parent
WAIT_MENTION_DAYS = 7
MAX_RETRIES = 3
MAX_MEM_MB = 128 * 1024
MAX_TIME_S = 20 * 24 * 3600  # the partition limit
ACTIVE = {"PENDING", "RUNNING", "COMPLETING", "CONFIGURING", "REQUEUED", "SUSPENDED", "RESIZING"}
RETRYABLE = {"FAILED", "NODE_FAIL", "OUT_OF_MEMORY", "TIMEOUT"}


@dataclass
class Action:
    kind: str  # wait | done | retry | finish | needs_you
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
    previous = record["retry"]
    # A retry without a finish job means submitting it broke down: its array id
    # may be the launcher's, so its task states say nothing about the subjects.
    broken = previous is not None and previous.get("finish_id", "none") == "none"
    tries = 0 if previous is None else record.get("retries", 1)
    if not failed and not odd:
        if finish_state == "COMPLETED":
            return Action("done", f"all {len(states)} tasks succeeded")
        text = f"all tasks succeeded but the finish job is {finish_state or 'unknown'}"
        # Already reported ones have been left to a person; do not revive them.
        if finish_state not in RETRYABLE or broken or tries >= MAX_RETRIES or record.get("reported", 0):
            return Action("needs_you", text)
        return Action("wait", f"{text}; waiting, the dataset has other jobs queued") if busy else Action("finish", text)
    if broken or tries >= MAX_RETRIES:
        return Action("needs_you", f"retried {tries} time(s), still failing ({counts})")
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
        # One odd record must not take down the report for all the others.
        try:
            found.append((record_dir, record, _assess_one(record, subjects, loaded, queued)))
        except Exception as error:
            found.append((record_dir, None, Action("needs_you", f"could not check {record_dir}: {error!r}")))
    return found


def _assess_one(record: dict, subjects: list[str], loaded: list, queued: list | None) -> Action:
    record["reported"], record["array_id"]  # fail here, not while reporting
    ids = record["retry"] or record
    states = task_states(ids.get("array_id", record["array_id"]))
    finish = task_states(ids.get("finish_id", record["finish_id"]))
    busy = queued is None or is_busy(record, queued)
    action = assess(record, states, finish.get(0) if finish else None, busy)
    if record.get("has_next") and not record.get("stalled"):
        original = finish if record["retry"] is None else task_states(record["finish_id"])
        state = original.get(0) if original else None
        record["stalled"] = state is not None and state not in ACTIVE | {"COMPLETED"}
    if action.kind in ("retry", "finish", "needs_you"):
        # A later submission (by hand or not) that covers what failed here
        # takes over; the next batch covers other subjects and does not.
        lines = [subjects[i] for i in action.indices if i < len(subjects)] or subjects
        newer = {s for _, other, subs in loaded
                 if other["submitted"] > record["submitted"]
                 and all(other[k] == record[k] for k in ("kind", "dataset", "output_path"))
                 for s in subs}
        if newer and set(lines) <= newer:
            return Action("done", "superseded by a newer submission")
    chain = "the original finish job failed, so the batch chain is stalled (next batch not submitted)"
    if record.get("stalled") and action.kind in ("done", "needs_you"):
        return Action("needs_you", f"{action.text}; {chain}")
    if record.get("stalled") and action.kind == "finish":
        action.text += f"; {chain}"
    days = (datetime.now() - datetime.fromisoformat(record["submitted"])).days
    if action.kind == "wait" and days >= WAIT_MENTION_DAYS:
        return Action("wait", f"still waiting after {days} days: {action.text}")
    return action


class RetryError(Exception):
    pass


def _seconds(value: str) -> int:
    """Slurm time: [D-]HH:MM:SS, MM:SS or plain minutes."""
    days, _, clock = value.rpartition("-")
    parts = [int(p) for p in clock.split(":")]
    if days:
        hours, minutes, seconds = (parts + [0, 0])[:3]
    elif len(parts) == 1:
        hours, minutes, seconds = 0, parts[0], 0
    else:
        hours, minutes, seconds = [0] * (3 - len(parts)) + parts
    return int(days or 0) * 86400 + hours * 3600 + minutes * 60 + seconds


def _slurm_time(seconds: int) -> str:
    days, rest = divmod(seconds, 86400)
    clock = f"{rest // 3600:02d}:{rest % 3600 // 60:02d}:{rest % 60:02d}"
    return f"{days}-{clock}" if days else clock


def scale_script(text: str, indices: list[int], mem_factor: int, time_factor: int) -> str:
    """The array script restricted to `indices`, with scaled --mem / --time."""
    def array(match):
        return f"{match[1]}{','.join(map(str, indices))}{match[2] or ''}"

    def mem(match):
        mb = int(match[2]) * (1024 if match[3] == "G" else 1)
        mb = max(mb, min(mb * mem_factor, MAX_MEM_MB))
        return f"{match[1]}{mb // 1024}G" if mb % 1024 == 0 else f"{match[1]}{mb}M"

    def limit(match):
        old = _seconds(match[2])
        return f"{match[1]}{_slurm_time(max(old, min(old * time_factor, MAX_TIME_S)))}"

    text = re.sub(r"^(#SBATCH --array=)[^%\n]+(%\d+)?", array, text, count=1, flags=re.M)
    if mem_factor > 1:
        text = re.sub(r"^(#SBATCH --mem=)(\d+)([GM])", mem, text, flags=re.M)
    if time_factor > 1:
        text = re.sub(r"^(#SBATCH --time=)([\d:-]+)", limit, text, flags=re.M)
    return text


def _sbatch(args: list[str]) -> str:
    out = _run(["sbatch", "--parsable", *args])
    job = (out or "").strip().split(";")[0]
    if not job.isdigit():
        raise RetryError(f"sbatch failed for {args[-1]}")
    return job


def _bids_launcher(record_dir: Path, record: dict, indices: list[int], script: Path) -> Path:
    """A small job that unlocks the failed subjects' partial output and submits,
    as a normal submit does. The unlock is real I/O, so it runs on a compute
    node, and the checker never blocks waiting for one."""
    names = record_dir / "retry_names.txt"
    subjects = _subjects(record_dir)
    names.write_text("".join(f"{subjects[i]}\n" for i in indices))
    partition = re.search(r"^#SBATCH --partition=\S+$", script.read_text(), re.M)
    q = shlex.quote
    finish = record_dir / "finish.sh"
    concat = record_dir / "concat.sh"
    # The same unlock scope as the original submit of each kind.
    scope = "--extra subregion_results" if record["kind"] == "subregions" else "--root-files"
    after = '"$array"'
    set_ids = (f"python3 -c 'import sys; sys.path.insert(0, sys.argv[1]); from job_record import set_retry; "
               f"set_retry(*sys.argv[2:])' {q(str(SCRIPT_DIR))} {q(str(record_dir))}")
    launcher = record_dir / "launch.sh"
    concat_lines = []
    if concat.exists():
        concat_lines = [f'concat=$(sbatch --parsable --dependency=afterany:"$array" {q(str(concat))})']
        after = '"${concat%%;*}"'
    launcher.write_text("\n".join([
        "#!/bin/bash",
        f"#SBATCH --job-name=retry_{record['dataset']}",
        *([partition[0]] if partition else []),
        "#SBATCH --time=02:00:00",
        "#SBATCH --mem=4G",
        f"#SBATCH --output={record_dir}/launch-%j.out",
        "set -euo pipefail",
        f"source {q(str(SCRIPT_DIR / 'lib_annex_paths.sh'))}",
        f"array=$(annex_schedule_batch {q(record['output_path'])} {q(str(names))} {q(str(script))} {scope})",
        f'{set_ids} "$array" none',
        *concat_lines,
        f'finish=$(sbatch --parsable --dependency=afterany:{after} {q(str(finish))})',
        f'{set_ids} "$array" "${{finish%%;*}}"',
    ]) + "\n")
    return launcher


def retry(record_dir: Path, record: dict, action: Action, dry_run: bool) -> tuple[str, str]:
    """Resubmit the failed indices plus a new finish job, or only the finish
    job. Marked in the record BEFORE sbatch: a crash may lose a retry, never
    submit one twice."""
    tries = 0 if record["retry"] is None else record.get("retries", 1)
    if action.kind == "finish":
        return _rerun_finish(record_dir, record, tries, dry_run)
    script = record_dir / "retry.sh"
    text = scale_script((record_dir / "array.sh").read_text(), action.indices,
                        action.mem_factor, action.time_factor)
    finish = str(record_dir / "finish.sh")
    if dry_run:
        print(f"would sbatch {script} (--array={action.indices}) and then {finish}")
        return "DRY", "DRY"
    script.write_text(text)
    script.chmod(0o755)
    record["retry"], record["retries"] = {}, tries + 1
    save_json(record_dir / "record.json", record)
    if record["kind"] in ("bids", "subregions"):
        # The launcher replaces these ids with the real array and finish jobs.
        launcher = _sbatch([str(_bids_launcher(record_dir, record, action.indices, script))])
        record["retry"] = {"array_id": launcher, "finish_id": "none"}
        save_json(record_dir / "record.json", record)
        return launcher, "none"
    array_id = _sbatch([str(script)])
    # "none" until the finish job exists, so the old one is never read instead.
    record["retry"] = {"array_id": array_id, "finish_id": "none"}
    save_json(record_dir / "record.json", record)
    record["retry"]["finish_id"] = _sbatch([f"--dependency=afterany:{array_id}", finish])
    save_json(record_dir / "record.json", record)
    return array_id, record["retry"]["finish_id"]


def _rerun_finish(record_dir: Path, record: dict, tries: int, dry_run: bool) -> tuple[str, str]:
    script = record_dir / "finish_retry.sh"
    array_id = (record["retry"] or record).get("array_id", record["array_id"])
    if dry_run:
        print(f"would sbatch {script}")
        return array_id, "DRY"
    # Its dependency is on a job long gone, which sbatch would reject.
    text = re.sub(r"^#SBATCH --dependency=.*\n", "", (record_dir / "finish.sh").read_text(), flags=re.M)
    script.write_text(text)
    script.chmod(0o755)
    record["retry"], record["retries"] = {}, tries + 1
    save_json(record_dir / "record.json", record)
    record["retry"] = {"array_id": array_id, "finish_id": _sbatch([str(script)])}
    save_json(record_dir / "record.json", record)
    return array_id, record["retry"]["finish_id"]


REPEAT_NIGHTS = 14
NTFY_LIMIT = 3800  # ntfy turns longer messages into attachments
# Slurm names an srun step after its command; these are interactive one-offs.
ONE_OFF_NAMES = {"apptainer", "bash", "env", "python", "python3", "srun", "uv"}


def _unrecorded(known: set[str]) -> list[str]:
    """Failures in the last day from jobs without a record (never retried)."""
    out = _run(["sacct", "-u", getpass.getuser(), "-S", "now-24hours", "-X", "-n", "-P",
                "--format=JobID,JobName,State"]) or ""
    counts = {}
    for line in out.splitlines():
        job, name, state = (line.split("|") + ["", ""])[:3]
        state = state.split(" ")[0]
        if state in RETRYABLE and name not in ONE_OFF_NAMES and job.split("_")[0] not in known:
            counts[name, state] = counts.get((name, state), 0) + 1
    return [f"{name}: {n} {state} (no record, not retried)" for (name, state), n in sorted(counts.items())]


def check(root: Path, dry_run: bool) -> str:
    """One pass over the records; returns the report ('' = nothing to say)."""
    if queued_jobs() is None:
        return "Needs you\n- Slurm could not be queried; nothing was checked or submitted"
    sections = {"Retried": [], "Finished": [], "Needs you": []}
    retried = set()  # finish jobs share the output clone: one retry per dataset per night
    for record_dir, record, action in assess_all(root):
        if record is None:
            sections["Needs you"].append(action.text)
            continue
        label = f"{record['kind']} {record['dataset']} (job {record['array_id']}): {action.text}"
        if action.kind in ("retry", "finish"):
            if retried & {record["dataset"], record["output_path"]}:
                continue
            retried |= {record["dataset"], record["output_path"]}
            try:
                array_id, finish_id = retry(record_dir, record, action, dry_run)
                job = finish_id if action.kind == "finish" else array_id
                sections["Retried"].append(f"{label} -> job {job}")
            except Exception as error:
                sections["Needs you"].append(f"{label}; retry failed: {error}")
            continue  # a failed retry is picked up as needs-you from tomorrow
        if action.kind == "done":
            sections["Finished"].append(label)
            record["closed"] = True
        elif action.kind == "needs_you":
            sections["Needs you"].append(label)
            record["reported"] += 1
            record["closed"] = record["reported"] >= REPEAT_NIGHTS
        elif action.text.startswith("still waiting"):
            sections["Needs you"].append(label)
            continue
        else:
            continue
        if not dry_run:
            save_json(record_dir / "record.json", record)
    known = set()
    for path in root.glob("*/record.json"):
        try:
            data = json.loads(path.read_text())
        except (OSError, ValueError):
            continue
        for ids in (data, data.get("retry") or {}):
            known |= {ids.get("array_id"), ids.get("finish_id")}
    sections["Needs you"] += _unrecorded(known)
    return "\n".join(f"{title}\n" + "\n".join(f"- {line}" for line in lines)
                     for title, lines in sections.items() if lines)


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--dry-run", action="store_true", help="print the report; submit and write nothing")
    args = parser.parse_args(argv)
    signal.alarm(1800)  # nothing on the login node may linger
    # cron's PATH lacks ~/.local/bin (uv); sbatch hands PATH on to the job.
    local_bin = str(Path.home() / ".local" / "bin")
    if local_bin not in os.environ["PATH"].split(":"):
        os.environ["PATH"] = f"{os.environ['PATH']}:{local_bin}"
    root = records_root()
    root.mkdir(parents=True, exist_ok=True)
    try:
        with open(root / ".lock", "a") as lock:
            try:
                fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
            except BlockingIOError:
                print("another nightly check is running")
                return 0
            report = check(root, args.dry_run)
    finally:
        signal.alarm(0)
    print(f"--- {datetime.now():%Y-%m-%d %H:%M} ---\n{report or 'nothing to report'}")
    if report and not args.dry_run:
        if len(report) > NTFY_LIMIT:
            report = report[:NTFY_LIMIT] + "\n... (full report in nightly.log)"
        notify = os.environ.get("PRISM_NOTIFY_CMD") or str(SCRIPT_DIR / "notify_ntfy.sh")
        subprocess.run([notify, "Nightly job check", report], timeout=60)
    return 0


if __name__ == "__main__":
    sys.exit(main())
