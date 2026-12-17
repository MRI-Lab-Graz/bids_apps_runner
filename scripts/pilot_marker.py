#!/usr/bin/env python3
"""Pilot-gate marker, settings hash and pilot-subject candidates."""
import hashlib
import json
import os
import re
import subprocess
from dataclasses import dataclass
from datetime import datetime, timedelta
from pathlib import Path
from typing import Callable

from job_record import records_root

# Cache/timestamp keys that change without the user changing settings.
VOLATILE_KEYS = frozenset({"option_help_cache"})
_ID = re.compile(r"[\w.-]+")
_SECTIONS = ("common", "app", "hpc")
# Step-5 settings: tweaking them before the full submit must not void the pilot.
HPC_EXCLUDED_KEYS = frozenset({"max_concurrent", "notify_email", "monitor_jobs"})


def _strip(obj):
    if isinstance(obj, dict):
        return {k: _strip(v) for k, v in obj.items() if k not in VOLATILE_KEYS}
    if isinstance(obj, list):
        return [_strip(v) for v in obj]
    return obj


def settings_hash(runtime_cfg: dict) -> str:
    sub = _strip({k: runtime_cfg.get(k) for k in _SECTIONS})
    if isinstance(sub.get("hpc"), dict):
        sub["hpc"] = {k: v for k, v in sub["hpc"].items() if k not in HPC_EXCLUDED_KEYS}
    blob = json.dumps(sub, sort_keys=True, separators=(",", ":"))
    return hashlib.sha256(blob.encode()).hexdigest()


def marker_path(project_id: str, pipeline_id: str, root: Path | None = None) -> Path:
    for i in (project_id, pipeline_id):
        if not _ID.fullmatch(i or "") or i == "." or ".." in i:
            raise ValueError(f"invalid id: {i!r}")
    root = root or records_root().parent / "pilot_markers"
    return Path(root) / project_id / f"{pipeline_id}.json"


def read_marker(project_id, pipeline_id, root=None) -> dict | None:
    try:
        return json.loads(marker_path(project_id, pipeline_id, root).read_text())
    except (OSError, ValueError):  # ValueError covers bad ids and bad JSON
        return None


def write_marker(project_id, pipeline_id, data: dict, root=None) -> Path:
    path = marker_path(project_id, pipeline_id, root)
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_suffix(".tmp")
    tmp.write_text(json.dumps(data, indent=1) + "\n")
    tmp.replace(path)
    return path


def _dirs(path, prefix):
    try:
        with os.scandir(path) as it:
            return sorted(e.name for e in it if e.name.startswith(prefix) and e.is_dir())
    except OSError:
        return []


def list_pilot_candidates(input_dir: str, pilot_list_file: str | None = None) -> dict:
    subjects = [{"id": s, "sessions": len(_dirs(os.path.join(input_dir, s), "ses-"))}
                for s in _dirs(input_dir, "sub-")]
    existing = None
    if pilot_list_file:
        try:
            lines = Path(pilot_list_file).read_text().splitlines()
            existing = lines[0].strip() if lines else None
        except OSError:
            pass
    return {"subjects": subjects,
            "single_session": [s["id"] for s in subjects if s["sessions"] < 2],
            "existing_pilot": existing or None}


# ---- state machine ----
_ISO = {"timespec": "seconds"}  # same timestamp format as job_record
_PENDING = frozenset({"PENDING", "RUNNING", "CONFIGURING", "COMPLETING",
                      "REQUEUED", "RESIZING", "SUSPENDED", ""})
SUBMIT_WINDOW = timedelta(hours=1)


@dataclass
class PilotFacts:
    find_record: Callable[[str, str], dict | None]
    sacct_state: Callable[[str], str]
    in_head: Callable[[str, str], bool]
    launch_status: Callable[[], str | None]  # running|completed|failed|None
    now: Callable[[], datetime]


def new_pilot_marker(subject, current_hash, launch_job_id, now) -> dict:
    return {"subject": subject, "hash": current_hash, "launch_job_id": launch_job_id,
            "started_at": now.isoformat(**_ISO)}


def waiver_marker(current_hash, now) -> dict:
    return {"waived": True, "hash": current_hash, "started_at": now.isoformat(**_ISO)}


def record_verification(project_id, pipeline_id, ok, detail, root=None) -> None:
    marker = read_marker(project_id, pipeline_id, root) or {}
    marker["verified"] = {"ok": ok, "detail": detail,
                          "at": datetime.now().isoformat(**_ISO)}
    write_marker(project_id, pipeline_id, marker, root)


def pilot_state(marker, current_hash, output_dir, facts) -> dict:
    subject = (marker or {}).get("subject")

    def out(state, detail=""):
        return {"state": state, "subject": subject, "detail": detail}

    if not marker:
        return out("not_run")
    if marker.get("hash") != current_hash:
        return out("stale", "Settings changed since the pilot")
    if marker.get("waived"):
        return out("waived")
    if facts.launch_status() == "failed":
        return out("failed", "launch failed")
    started = marker.get("started_at")
    try:
        started_dt = datetime.fromisoformat(started).replace(tzinfo=None)
    except (TypeError, ValueError):
        return out("failed", "marker is unreadable (started_at)")
    rec = facts.find_record(subject, started)
    if rec is None:
        launch = facts.launch_status()
        if launch == "running":
            return out("running", "submitting")
        if launch == "completed":
            return out("failed", "launch finished without submitting a job; see the cohort log")
        if facts.now().replace(tzinfo=None) - started_dt < SUBMIT_WINDOW:
            return out("running", "submitting")
        return out("failed", "no job record found")
    if not rec.get("finish_id"):
        return out("failed", "record has no finish id")
    state = facts.sacct_state(str(rec["finish_id"]))
    if state in _PENDING:
        return out("running", state or "finish job state unknown")
    if state != "COMPLETED":
        return out("failed", f"finish job {state}")
    if not facts.in_head(output_dir, subject):
        return out("failed", f"finish job completed but {subject} is not in the dataset HEAD")
    verified = marker.get("verified")
    if not verified:
        return out("needs_verify")
    if verified.get("ok") is True:
        return out("done")
    return out("failed", verified.get("detail", ""))


def real_find_record(subject, started_at, root=None, dataset=None, output_path=None) -> dict | None:
    best = None
    for d in sorted(Path(root or records_root()).glob("*/record.json")):
        try:
            rec = json.loads(d.read_text())
            subs = (d.parent / "subjects.txt").read_text().split("\n")
        except (OSError, ValueError):
            continue
        if not isinstance(rec, dict) or not isinstance(rec.get("submitted"), str):
            continue
        if [x.strip() for x in subs if x.strip()] != [subject]:
            continue
        if dataset is not None and rec.get("dataset") != dataset:
            continue
        if output_path is not None and rec.get("output_path") != output_path:
            continue
        if "_pilot" not in str(rec.get("subject_list", "")):
            continue
        sub = rec["submitted"]
        if sub >= started_at and (best is None or sub >= best["submitted"]):
            best = rec
    return best


def real_sacct_state(job_id) -> str:
    try:
        r = subprocess.run(["sacct", "-j", str(job_id), "-X", "-n", "-P", "-o", "State"],
                           capture_output=True, text=True, timeout=10)
    except (OSError, subprocess.SubprocessError):
        return ""
    toks = r.stdout.split()
    return toks[0].rstrip("+") if toks else ""


def real_in_head(output_dir, subject) -> bool:
    try:
        r = subprocess.run(["git", "-C", str(output_dir), "ls-tree", "--name-only",
                            "HEAD", "--", f"{subject}/"],
                           capture_output=True, text=True, timeout=10)
    except (OSError, subprocess.SubprocessError):
        return False
    return r.returncode == 0 and bool(r.stdout.strip())
