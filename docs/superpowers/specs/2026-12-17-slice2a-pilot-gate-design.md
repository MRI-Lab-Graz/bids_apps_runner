# Slice 2a: pilot gate (design)

Part of `2026-12-17-gui-workflow-redesign-design.md` (slice 2 split into 2a
pilot gate, 2b step 5 layout + toggle removal, 2c setup prechecks / failure
causes / subregions).

## Intent
Step 5 "green" must mean the config was proven on one real subject, not just
that buttons are enabled. Today `submit --pilot` picks a random subject, nothing
records the result, and Submit is never gated on it.

## Goals
- User chooses the pilot subject (default: still random if left empty).
- Sessions pre-flight shown before the pilot starts.
- A pilot-done marker with the user-confirmed rule: the pilot's **finish job**
  is COMPLETED in `sacct`, the subject's output is in the study dataset's
  `HEAD` (ref-level `git ls-tree`, never `git status`), and
  `check_app_output.py` passes for that subject. Stale when the steps 2-4
  settings change.
- Submit (non-dry-run) refused until pilot done and not stale, in the UI and
  server-side.
- `pilot_done` becomes a step 5 check in the step bar.

## Non-goals
Layout move into step 5 and toggle removal (2b); DataLad/server prechecks,
failure-cause table, subregions (2c); the local "Pilot (1 Sub)" estimator.

## Ordering correction to the parent spec
The parent spec lists Pilot before Cohort setup. The script refuses `submit`
(including `--pilot`) when the input is not cloned ("run setup first"), and the
subject list for the chooser comes from that clone. Real order is
**Setup → Pilot → Submit → Status**. 2b uses this order.

## Design
- `scripts/submit_bids_cohort.sh`: new `--pilot-subject <sub-id>` (implies
  `--pilot`). Replaces the `shuf` pick; the subject must be in the
  input-filtered list, otherwise the dataset is skipped with a clear warning.
- `scripts/pilot_marker.py` (new, pure functions, no shell):
  `settings_hash(project_cfg, pipeline_id)` (canonical JSON of the pipeline's
  common/app/hpc minus volatile keys such as `option_help_cache`);
  `read_marker/write_marker` (JSON under `PRISM_JOB_RECORDS`' sibling
  `pilot_markers/<project>__<pipeline>.json`, atomic replace);
  `pilot_state(...) -> {state, subject, detail}` with states `not_run`,
  `running`, `failed`, `needs_verify`, `done`, `stale`, `waived`.
  It finds the pilot's job record (record dataset matches, `subject_list`
  path contains `_pilot`, submitted at or after the marker's `started_at`),
  reads the finish job's `sacct` state, then does the `HEAD` check, then runs
  the output check once (through `compute_node_cmd`) and stores the result in
  the marker so polling never repeats it.
- `gui/gui_cohort_routes.py`:
  - `/cohort/run` with a pilot writes the marker (hash, subject, started_at)
    before launching, and accepts `pilot_subject`.
  - `/cohort/run` `submit` (not dry-run, not pilot) returns 409 with the
    pilot state reason unless state is `done` or `waived`.
  - `GET /cohort/pilot_candidates?project_id&pipeline_id`: subjects in the
    input clone, sessions per subject (os.scandir depth 2, timeout via the
    existing `run_with_timeout`), single-session ones flagged, plus the
    existing pilot subject-list file's content for the overwrite warning.
  - `/cohort/readiness` gains a `pilot_done` check (blocking); step 5.
- `static/js/pilot_panel.js` (+ tests): subject field with datalist, sessions
  summary, overwrite warning, "Run pilot", state line, "Verify now"; Submit
  button disabled with the reason as its title while not done.
- `step_status.js` CHECK_TABLE: `pilot_done` → step 5.

## Calls I made (flag if wrong)
1. **Waiver.** Existing cohorts (129/134) have no pilot and would be locked
   out. An explicit "Pilot not needed for this config" action writes a marker
   with `waived: true` and the current hash. It goes stale on settings change
   like a real pilot. Without it the gate would block already-validated work.
2. **Sessions flag is informational**, never blocking. Single-session subjects
   get a note ("cross-sectional only").
3. The step bar gets `pilot_done` through the existing cohort readiness
   source, not a new source.
4. Output check runs once per pilot via `compute_node_cmd`, never per poll.

## Left to the builder
Exact volatile-key list for the hash, wording of states, visual style.

## Tests
Python: hash stable/changes (partition change → stale; option cache change →
not stale); state machine per state with fake `sacct`/`ls-tree`/output-check
callables; submit refused/allowed; `--pilot-subject` shell behaviour with the
existing script-test pattern; candidates endpoint. JS: panel states, Submit
gating, overwrite warning. Real-scheduler pilot remains a manual check.
