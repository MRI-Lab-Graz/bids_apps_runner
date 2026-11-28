# Nightly job check: report, and retry once

## Intent

Many cohorts run at once and failures go unnoticed for weeks. Once a night, a
cron job checks what was submitted, retries each failed task once, and sends an
`ntfy` summary.

## Goals / non-goals

- Goals: find failed tasks and finish jobs; retry failed array tasks once; say
  clearly what needs a human.
- Never: submit new subjects or next batches, run `setup`, repair
  repositories, or retry a task twice.
- **Not in this version:** reporting subjects that are ready but were never
  submitted, or datasets stuck at `setup`. Both need per-pipeline checks that
  read real files. They are a follow-up.

## Approaches

- **A. Record at submit time (chosen).** Submit scripts save what a retry
  needs. New cohorts are picked up automatically.
- B. Hand-kept project list, rerun with `submit --resume`. Forgotten projects
  are silently unchecked.
- C. Slurm history only. Slurm stores no job scripts here and generated scripts
  get overwritten, so a retry could run the wrong thing.

## Design

**Record.** After each submit, both `submit_bids_cohort.sh` and
`submit_connectoflow_cohort.sh` write one directory under
`/cl_tmp/mrilabgraz/job_records/<array_job_id>/`: copies of the array script,
finish script and subject list, plus pipeline, dataset, finish job ID and
output path. The copies refer to the copied subject list, not the original.
Batches chained by a finish job are recorded the same way. A failed record
write warns and never blocks a submit.

**Check** (`scripts/nightly_job_check.py`, login node, only `sacct`, `squeue`
and `sbatch`). For each record that is not closed:

| State | Action |
|---|---|
| Array or finish still queued or running | Leave for the next night |
| All succeeded | Close, mention once |
| Tasks FAILED, NODE_FAIL | Retry those indices |
| Tasks OUT_OF_MEMORY | Retry with double memory |
| Tasks TIMEOUT | Retry with double time, within the partition limit |
| Tasks CANCELLED | Report only (someone chose to) |
| Finish job failed, all tasks succeeded | Report only |
| Retry also failed | Report only |
| Dataset has other jobs queued or running | Wait; they share the output clone |

**Retry.** Submit the failed indices, then a new dependent finish job.

- bids cohorts: the checker submits a small launcher job that unlocks the
  existing output through `annex_schedule_batch`, as in a normal submit, and
  then submits the array and finish jobs (changed after review: the checker must
  not block on a busy cluster). The retry's finish script has
  the "continue with next batch" block removed, so a retry can never start a
  batch. A chain stalled by a failed finish job is reported.
- connectoflow: plain `sbatch`, as in a normal submit.

A retry is marked in the record **before** `sbatch`, so a crash can only cause
a missed retry, never a second one.

**Report.** One `ntfy` message per night through `scripts/notify_ntfy.sh`:
retried, finished, needs you. Items needing a human repeat for 14 nights. No
message when there is nothing to say. If Slurm cannot be queried, the message
says so and nothing is submitted.

**Safety.** `--dry-run` prints the report and the `sbatch` commands and changes
nothing. A lock file prevents overlapping runs. At most one retry per dataset per night;
a job still waiting after 7 days is mentioned. The process is time-limited, so
it cannot linger on the login node.

## Constraints

- Jobs submitted before this change, or by hand, appear in the report (from
  `sacct`, last 24 h) but are not retried.
- `submit_connectoflow_cohort.sh` lives in `connectoflow-slurm`, so this is a
  change in two repositories.
- Installing the crontab line is a separate step, shown for approval after a
  dry run.

## Testing

pytest with fake `sacct`, `squeue` and `sbatch` on PATH: one case per table
row, retry-only-once, no batch chaining from a retry, dry run changes nothing.
Then one real cycle with a deliberately failing two-task array.

## Left to the builder

Record file format, report wording, memory cap, time of night.
