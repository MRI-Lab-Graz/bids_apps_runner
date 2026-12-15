"""Does DataLad actually run where the SLURM job will run?

The GUI process lives on the login node, so `shutil.which("datalad")` there
says nothing about a compute node: the python3.10 .appsrunner venv worked on
the login node and was unusable on the python3.12 compute nodes, yet every
preflight item stayed green (2026-12-15). This asks a compute node, through
login_node_hygiene.compute_node_cmd, with the same PATH an sbatch job gets
(the GUI's venv first, then whatever was inherited).
"""

import os
import subprocess
import sys
import time
from pathlib import Path

import login_node_hygiene

_TIMEOUT_S = 45  # a GUI request waits on this; a busy queue means "unknown"
_CACHE_TTL_S = 300
_cache = {}


def datalad_works_on_compute_node(python=None):
    """Return (ok, detail). ok is None when the check timed out (unknown)."""
    python = python or sys.executable
    venv_bin = str(Path(python).parent)
    path = f"{venv_bin}:{os.environ.get('PATH', '')}"
    cmd = login_node_hygiene.compute_node_cmd(
        ["env", f"PATH={path}", "datalad", "--version"], time="00:02:00", mem="500M"
    )
    try:
        result = subprocess.run(cmd, capture_output=True, text=True, timeout=_TIMEOUT_S)
    except subprocess.TimeoutExpired:
        return None, f"Compute-node check timed out after {_TIMEOUT_S}s (queue busy?)."
    except OSError as exc:
        return False, f"Could not start the compute-node check: {exc}"
    if result.returncode == 0:
        return True, (result.stdout or "").strip()
    return False, (result.stderr or result.stdout or "").strip()[-500:]


def _cached_impl(python=None):
    """Same, remembered for a few minutes: status endpoints get polled."""
    key = python or sys.executable
    hit = _cache.get(key)
    if hit and time.monotonic() - hit[0] < _CACHE_TTL_S:
        return hit[1]
    result = datalad_works_on_compute_node(python)
    if result[0] is not None:  # never cache "unknown"
        _cache[key] = (time.monotonic(), result)
    return result


datalad_works_on_compute_node_cached = _cached_impl  # tests stub this name


def clear_cache():
    _cache.clear()
