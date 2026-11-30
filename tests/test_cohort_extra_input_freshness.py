"""The extra-input subject filter must look at an up-to-date clone.

2026-11-29: QSIRecon's round dropped all 29 subjects of 065 and 24 of 27 of 100
as "missing in extra input 'fmriprep'" and rewrote the list, although the server
had them -- the clone was only updated later, by the prefetch step. Runs the
real filter_extra_inputs() against real git repos; only the dispatch
(run_prefetch) and `datalad update` are stood in for.
"""
import json
import os
import subprocess
from pathlib import Path

SCRIPTS = Path(__file__).resolve().parents[1] / "scripts"


def _git(cwd, *args):
    subprocess.run(["git", "-c", "user.name=t", "-c", "user.email=t@t", *args],
                   cwd=cwd, check=True, capture_output=True)


def _commit_subject(repo, subject):
    (repo / subject).mkdir()
    (repo / subject / "f").write_text("x")
    _git(repo, "add", ".")
    _git(repo, "commit", "-m", subject)


def test_a_subject_added_to_the_extra_input_since_the_clone_is_kept(tmp_path):
    origin = tmp_path / "origin"
    origin.mkdir()
    _git(origin, "init", "-b", "main")
    _commit_subject(origin, "sub-01")
    clone = tmp_path / "in" / "ds1_fmriprep"
    _git(tmp_path, "clone", str(origin), str(clone))
    _commit_subject(origin, "sub-02")  # lands after the clone was made

    config = tmp_path / "c.json"
    config.write_text(json.dumps({
        "paths": {"shared_input_base": str(tmp_path / "in")},
        "extra_inputs": [{"name": "fmriprep", "url_template": str(origin), "mount": "/fmriprep"}],
    }))
    subjects = tmp_path / "subjects.txt"
    subjects.write_text("sub-01\nsub-02\n")
    datalad = tmp_path / "datalad"
    datalad.write_text("#!/bin/sh\n[ \"$1\" = update ] && exec git pull -q --ff-only\n")
    datalad.chmod(0o755)

    src = (SCRIPTS / "submit_bids_cohort.sh").read_text()
    start = src.index("filter_extra_inputs() {")
    function = src[start:src.index("\n}\n", start) + 3]
    harness = f"""
set -euo pipefail
SCRIPT_DIR='{SCRIPTS}' CONFIG='{config}' LOG_DIR_BASE='{tmp_path}/logs' DRY_RUN=false
source "$SCRIPT_DIR/lib_prefetch.sh"
log() {{ :; }}
warn() {{ echo "$*" >&2; }}
run() {{ "$@"; }}
run_prefetch() {{ shift; bash -c "$*"; }}
{function}
filter_extra_inputs ds1 '{subjects}'
"""
    result = subprocess.run(["bash", "-c", harness], capture_output=True, text=True,
                            env={**os.environ, "PREFETCH_DATALAD_BIN": str(datalad)})

    assert result.returncode == 0, result.stderr
    assert subjects.read_text() == "sub-01\nsub-02\n", result.stderr
