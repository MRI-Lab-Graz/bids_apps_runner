# Nightly Job Check Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** A nightly cron job reports submitted cohort jobs and retries each failed array task once.

**Architecture:** Submit scripts call `scripts/job_record.py` to snapshot each array/finish script pair. `scripts/nightly_job_check.py` reads those records, asks `sacct`/`squeue`, and resubmits from the snapshot with rewritten `#SBATCH` lines.

**Tech Stack:** Python 3.10 standard library only (cron runs `/usr/bin/python3`), bash, pytest with fake `sacct`/`squeue`/`sbatch` on PATH.

**Spec:** `docs/superpowers/specs/2026-11-28-nightly-job-check-design.md`

## Global Constraints

- Records: `/cl_tmp/mrilabgraz/job_records/<array_job_id>/`; env `PRISM_JOB_RECORDS` overrides. `tests/conftest.py` must set it to a tmp dir (autouse) so no test writes there.
- The checker calls only `sacct`, `squeue`, `sbatch` (bids retries also `annex_schedule_batch`), and `scripts/notify_ntfy.sh`.
- One retry per record. Never submit new subjects or next batches, never run `setup`.
- A failed record write warns and never blocks a submit. `--dry-run` writes and submits nothing.
- Needs-human items repeat for 14 nights. No message when there is nothing to say.
- TDD; `python3 -m pytest tests/` passes the 80% gate.
- Branch: new branch off the current `feature/extra-inputs-xcp-d` HEAD, in a worktree.

## Review Focus

- `sacct` fails or returns nothing for a record: no submission, report says so (Task 3).
- Pending range rows (`123_[32-115%25]`): counted as still running (Task 3).
- Corrupt or half-written record: reported and skipped, others still processed (Task 3).
- User already resubmitted by hand (a newer record, same pipeline, dataset and output): older one is closed as superseded, never retried (Task 3).
- Retry `sbatch` fails: record stays marked retried, report says "needs you" (Task 4).

---

### Task 1: Job records

**Files:** Create `scripts/job_record.py`, `tests/test_job_record.py`; modify `tests/conftest.py`.

**Interfaces (Produces):**
- `records_root() -> Path`
- `write_record(kind: str, dataset: str, array_id: str, finish_id: str, array_script: Path, finish_script: Path, subject_list: Path, output_path: str, root: Path | None = None) -> Path`; `kind` is `"bids"` or `"connectoflow"`.
- Record dir contains `array.sh`, `finish.sh`, `subjects.txt`, `record.json` (the arguments above plus `submitted` ISO time, `closed: false`, `retry: null`, `reported: 0`). `record.json` is written last, atomically.
- CLI: `job_record.py --kind K --dataset D --array-id N --finish-id N --array-script P --finish-script P --subject-list P --output-path P`

- [ ] **Step 1: Failing tests**

```python
def test_copies_point_at_copied_subject_list(tmp_path):
    # array script has SUBJECT_LIST='<orig>', finish has -s "<orig>"
    rec = write_record(...)
    for name in ("array.sh", "finish.sh"):
        text = (rec / name).read_text()
        assert str(orig_list) not in text
        assert str(rec / "subjects.txt") in text

def test_finish_copy_drops_continue_block_and_pinned_node(tmp_path):
    text = (rec / "finish.sh").read_text()
    assert "_continue-batch" not in text
    assert "#SBATCH --nodelist" not in text
    assert "annex_cohort_finish.sh" in text
```
Continue block is delimited by lines `# >>> continue >>>` and `# <<< continue <<<`.

- [ ] **Step 2:** `python3 -m pytest tests/test_job_record.py --no-cov` fails (no module).
- [ ] **Step 3:** Implement; add the autouse fixture.
- [ ] **Step 4:** Same command passes.
- [ ] **Step 5:** Commit `feat: record submitted cohort jobs for later retry`.

### Task 2: Record from both submit scripts

**Files:**
- Modify `scripts/submit_bids_cohort.sh` (`schedule_one_batch`: markers around `${continue_block}`; call after the `submission_log` line), `tests/test_submit_bids_cohort_finish_templates.py`.
- Modify in worktree `connectoflow-slurm-worktrees/slurm-array-adaptation`: `scripts/submit_connectoflow_cohort.sh` (`cmd_submit`), `configs/megastudy_openneuro_connectoflow.json` (new key `job_record_bin`: absolute path to `job_record.py`); test `tests/integration/test_submit_records_jobs.py`.

**Interfaces:** Consumes the Task 1 CLI. bids passes `--output-path "$output_clone"`; connectoflow passes the project root.

- [ ] **Step 1: Failing tests.** bids template test: both marker lines surround `${continue_block}`, and `job_record.py` appears after the `>> "$submission_log"` line with `|| warn`. connectoflow (fake `sbatch`, modeled on `test_submit_refuses_missing_inputs.py`): real submit calls the configured recorder once per dataset with `--kind connectoflow`; `--dry-run` never calls it; a recorder exiting 1 leaves submit exit 0.
- [ ] **Step 2:** Run both test files; they fail.
- [ ] **Step 3:** Implement. No `job_record_bin` in the config means no record and a warning.
- [ ] **Step 4:** Both pass; `bash -n` both scripts.
- [ ] **Step 5:** Commit in each repo.

### Task 3: Assess records

**Files:** Create `scripts/nightly_job_check.py`, `tests/test_nightly_job_check.py`.

**Interfaces (Produces):**
- `task_states(job_id: str) -> dict[int, str] | None` (`None` = Slurm unavailable or unknown job; `CANCELLED by N` becomes `CANCELLED`)
- `assess(record: dict, states, finish_state, busy: bool) -> Action`, with `Action(kind: str, indices: list[int], mem_factor: int, time_factor: int, text: str)`; `kind` in `wait | done | retry | needs_you`
- `is_busy(record, queued_names_and_workdirs) -> bool`: a queued job's name contains the dataset ID, or its WorkDir equals `output_path`

- [ ] **Step 1: Failing tests.** One parametrized case per row of the spec's table, asserting `kind`, `indices` and factors, e.g.:

```python
@pytest.mark.parametrize("states,finish,kind,idx,mem,time", [
    ({0: "COMPLETED"}, "COMPLETED", "done", [], 1, 1),
    ({0: "RUNNING"}, "PENDING", "wait", [], 1, 1),
    ({0: "FAILED", 1: "COMPLETED"}, "FAILED", "retry", [0], 1, 1),
    ({0: "NODE_FAIL"}, "COMPLETED", "retry", [0], 1, 1),
    ({0: "OUT_OF_MEMORY"}, "FAILED", "retry", [0], 2, 1),
    ({0: "TIMEOUT"}, "FAILED", "retry", [0], 1, 2),
    ({0: "CANCELLED"}, "COMPLETED", "needs_you", [], 1, 1),
    ({0: "COMPLETED"}, "FAILED", "needs_you", [], 1, 1),
])
```
Plus: retried record with failures is `needs_you`; busy is `wait`; `None` states is `needs_you` with no indices; `123_[32-115%25]|PENDING` parses to waiting; corrupt `record.json` is reported and the next record still assessed; newer record with same kind, dataset and output closes the older as superseded.
Any other unfinished-looking state (`PREEMPTED`, unknown) is `needs_you`; `PENDING/RUNNING/COMPLETING/REQUEUED/SUSPENDED` are `wait`.

- [ ] **Step 2:** Tests fail. **Step 3:** Implement. **Step 4:** Tests pass. **Step 5:** Commit.

### Task 4: Retry

**Files:** Modify `scripts/nightly_job_check.py`, its test.

**Interfaces (Produces):** `retry(record_dir: Path, action: Action, dry_run: bool) -> tuple[str, str]` (new array ID, finish ID). After a retry, assessment uses the IDs in `record["retry"]`.

Behaviour: write `retry.sh` from `array.sh` with `#SBATCH --array=<indices>` (keep any `%N`), `--mem` doubled (cap `128G`), `--time` doubled (cap `20-00:00:00`). Save `record["retry"] = {}` **before** submitting. bids: write failed subjects' lines (line `index+1`) to `retry_names.txt`, then `bash -c 'source lib_annex_paths.sh; annex_schedule_batch "$@"' _ <output_path> retry_names.txt retry.sh --root-files`. connectoflow: `sbatch --parsable retry.sh`. Both: `sbatch --parsable --dependency=afterany:<new> finish.sh`.

- [ ] **Step 1: Failing tests** (fake `sbatch` logging argv; `ANNEX_SLURM_SCHEDULE` fake):

```python
assert "#SBATCH --array=0,3%25" in retry_sh
assert "#SBATCH --mem=16G" in retry_sh          # from 8G, OOM
assert "#SBATCH --time=04:00:00" in retry_sh    # from 02:00:00, TIMEOUT
assert f"--dependency=afterany:{new_id}" in finish_argv
```
Also: bids unlock gets only the failed subjects' names; second run submits nothing; `sbatch` failing leaves `retry` set and reports needs-you; `dry_run=True` leaves the record dir byte-identical and calls no `sbatch`.

- [ ] **Step 2–4:** Fail, implement, pass. **Step 5:** Commit.

### Task 5: Report, CLI and rollout

**Files:** Modify `scripts/nightly_job_check.py`, its test, `CLAUDE.md` (short section: what records are, the one-retry rule).

**Interfaces:** `main(argv) -> int`, flags `--dry-run`. `PRISM_NOTIFY_CMD` overrides `notify_ntfy.sh` (tests).

Behaviour: `flock` on `<records_root>/.lock`, second run exits 0; `signal.alarm(1800)`; one message titled `Nightly job check` with sections `Retried`, `Finished`, `Needs you`; `done` closes and is mentioned once; needs-you increments `reported` and closes at 14; unrecorded `FAILED/OUT_OF_MEMORY/TIMEOUT` jobs from the last 24 h of `sacct` are listed by name with counts.

- [ ] **Step 1: Failing tests:** no records and no failures sends nothing; 15th run of a needs-you item is silent; Slurm unavailable sends a message saying so and submits nothing; unrecorded failure is listed; held lock exits 0 without calling `sacct`.
- [ ] **Step 2–4:** Fail, implement, pass; then full `python3 -m pytest tests/`.
- [ ] **Step 5:** Commit.
- [ ] **Step 6: Real cycle.** With `PRISM_JOB_RECORDS` in `/cl_tmp/mrilabgraz/tmp`, submit a two-task array where task 1 exits 1 only on its first run, record it (`--kind connectoflow`), run the checker, confirm exactly one retry of index 1, then `done`.
- [ ] **Step 7:** Run `--dry-run` for real, show the output and this line to the user, and install it only after approval:
`0 6 * * * /usr/bin/python3 <repo>/scripts/nightly_job_check.py >>/cl_tmp/mrilabgraz/job_records/nightly.log 2>&1`
