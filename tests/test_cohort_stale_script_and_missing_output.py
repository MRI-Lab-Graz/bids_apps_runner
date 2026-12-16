"""Two rounds sharing one generated/ dir (2026-11-30, XCP-D 040):

* --resume kept the morning round's array script, so the new array re-ran ten
  finished subjects instead of the ten in its list.
* The finish job warned "no output found" ten times, then reported success.
"""
import os
import subprocess
from pathlib import Path

import pytest

SCRIPT = Path(__file__).resolve().parents[1] / "scripts" / "submit_bids_cohort.sh"


def _schedule_one_batch() -> str:
    src = SCRIPT.read_text()
    return src[src.index("schedule_one_batch() {") : src.index("\ncmd_submit() {")]


def test_resume_regenerates_an_existing_array_script(tmp_path):
    subjects = tmp_path / "subjects.txt"
    subjects.write_text("sub-1\n")
    array = tmp_path / "array.sh"
    array.write_text("SUBJECT_LIST=/some/other/rounds/list.txt\n")
    (tmp_path / "out" / ".datalad").mkdir(parents=True)
    harness = f"""
set -euo pipefail
SCRIPT_DIR=/s CONFIG=c.json RESUME=true DRY_RUN=true
log() {{ :; }}; warn() {{ :; }}; run() {{ echo "RUN $*"; }}
{_schedule_one_batch()}
schedule_one_batch ds1 {tmp_path}/out {subjects} {array} {tmp_path}/finish.sh "" "" "" {tmp_path}/log
"""
    r = subprocess.run(["bash", "-c", harness], capture_output=True, text=True)
    assert r.returncode == 0, r.stderr
    assert f"--subject-list {subjects} --output {array}" in r.stdout


def _run_finish_job(tmp_path, finish_rc: int):
    """Render the finish-job heredoc as submit would, then run the result."""
    src = _schedule_one_batch()
    start = src.index('cat > "$finish_script" <<EOF')
    heredoc = src[start : src.index("\nEOF\n", start) + len("\nEOF\n")]
    repo = tmp_path / "repo" / "scripts"
    repo.mkdir(parents=True)
    out = tmp_path / "out"
    out.mkdir()
    subprocess.run(["git", "init", "-q"], cwd=out, check=True)
    subprocess.run(
        ["git", "-c", "user.name=t", "-c", "user.email=t@t", "commit", "-q", "--allow-empty", "-m", "x"],
        cwd=out, check=True,
    )
    calls = tmp_path / "calls"
    for name, body in (
        ("annex_cohort_finish.sh", f'echo "finish $*" >> {calls}; exit {finish_rc}'),
        ("notify_ntfy.sh", f'echo "notify $1" >> {calls}'),
    ):
        (repo / name).write_text(f"#!/bin/bash\n{body}\n")
        (repo / name).chmod(0o755)
    job = tmp_path / "finish.sh"
    render = f"""
set -euo pipefail
ds=ds1 job_id=1 job_name_suffix= finish_node_line= LOG_DIR_BASE={tmp_path} mail_lines=
module_load_line= batch_label= n_subjects=2 REPO_DIR={tmp_path}/repo output_clone={out}
subj_list=l commit_prefix= APP_NAME=app finish_script={job} scratch_base=
continue_block='echo CONTINUE >> {calls}'
cfg() {{ echo p; }}
{heredoc}
"""
    subprocess.run(["bash", "-c", render], check=True, capture_output=True, text=True)
    env = {**os.environ, "SLURM_JOB_ID": "1"}
    r = subprocess.run(["bash", str(job)], capture_output=True, text=True, env=env)
    return r, calls.read_text()


def test_finish_job_succeeds_and_continues_when_all_output_is_there(tmp_path):
    r, calls = _run_finish_job(tmp_path, finish_rc=0)
    assert r.returncode == 0, r.stderr
    assert "--flag-missing" in calls
    assert "CONTINUE" in calls and "Cohort finish OK" in calls


def test_missing_output_fails_the_job_but_still_continues_the_chain(tmp_path):
    r, calls = _run_finish_job(tmp_path, finish_rc=3)
    assert r.returncode == 3, r.stderr
    assert "CONTINUE" in calls
    assert "Cohort finish FAILED" in calls and "Cohort finish OK" not in calls


@pytest.mark.parametrize("rc", [1, 2])
def test_commit_failure_stops_the_chain(tmp_path, rc):
    r, calls = _run_finish_job(tmp_path, finish_rc=rc)
    assert r.returncode == rc
    assert "CONTINUE" not in calls
    assert "Cohort finish FAILED" in calls
