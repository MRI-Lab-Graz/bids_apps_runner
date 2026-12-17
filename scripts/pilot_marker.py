#!/usr/bin/env python3
"""Pilot-gate marker, settings hash and pilot-subject candidates."""
import hashlib
import json
import os
import re
from pathlib import Path

from job_record import records_root

# Cache/timestamp keys that change without the user changing settings.
VOLATILE_KEYS = frozenset({"option_help_cache"})
_ID = re.compile(r"[\w.-]+")
_SECTIONS = ("common", "app", "hpc")


def _strip(obj):
    if isinstance(obj, dict):
        return {k: _strip(v) for k, v in obj.items() if k not in VOLATILE_KEYS}
    if isinstance(obj, list):
        return [_strip(v) for v in obj]
    return obj


def settings_hash(runtime_cfg: dict) -> str:
    sub = _strip({k: runtime_cfg.get(k) for k in _SECTIONS})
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
