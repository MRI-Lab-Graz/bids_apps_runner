# Slice 2b: step 5 layout, single-job retirement, toggle removal (design)

Part of `2026-12-17-gui-workflow-redesign-design.md`. Slice 2a (pilot gate) is
merged; 2c (setup prechecks, failure causes, subregions) follows.

## Intent
On a SLURM host, steps 4 and 5 still show the old two-mode page: a Local/HPC
toggle, a Local panel full of settings that do not apply on a cluster, and on
the HPC side a stack of five unrelated blocks with two different ways to submit.
Make the cluster workflow read top to bottom: Resources (step 4), then Setup,
Pilot, Submit, Status (step 5).

## Decided with the user (2026-12-17)
- The single-job HPC path ("Preview & Submit", `run_bids_apps.py` through one
  `sbatch`) is **retired**. The cohort (SLURM array) path is the only cluster
  submit path.

## Goals
- Remove the single-job path: UI block, its JS, and the four routes
  (`/generate_hpc_script`, `/submit_hpc_job`, `/get_hpc_job_status`,
  `/get_hpc_job_log`). They have no other callers (checked); no tests exist for
  them. `prism_hpc.py` and the CLI stay (the CLI still uses them). The two docs
  that describe the routes get a one-line "retired" note.
- `/global_settings` gains `execution_target`: `"slurm"` when `sbatch` exists
  (today's `slurm_available`), else `"local"`. On `"slurm"` the Local/HPC
  toggle and the Local panel (Local run, Runner Overrides, Resource Controls,
  pilot estimator) are not shown; the HPC flow is the page. On `"local"` the
  toggle and HPC panel are not shown. The 409 refusal and `execute_local()`
  guard stay as backstops. `applyGuiNodeMode` keeps working (it only needs the
  button to be absent-safe).
- The "SLURM Job Settings" card (partition, time, memory, CPUs, Save, and the
  Advanced disclosure) moves under a `Step 4 · Resources (SLURM)` header so the
  Resources step actually contains the resources. Same ids, same JS.
- Step 5 becomes one card with four substeps in order **Setup, Pilot, Submit,
  Status**, each with a small badge (green/red/grey):
  - Setup: green/red from the last Setup job of this GUI session; grey when
    none (there is no durable "setup done" signal yet).
  - Pilot: the pilot state from 2a (`done`/`waived` green; `failed`/`stale`
    red; others grey).
  - Submit: green when the gate allows it, red with the reason when not.
  - Status: running/idle/last result of the tracked cohort job.
  The cohort card is expanded by default and keeps all its current buttons.
- A one-line read-only recap of step 4 (partition, time, mem, CPUs) at the top
  of step 5.

## Non-goals
Setup prechecks / failure-cause table / subregions (2c); a durable setup-done
marker (2c); single Save and machine drawer (slice 3); landing page redesign.

## Approaches
1. Keep the single-job path as a collapsed option — rejected by the user.
2. **Retire it, restructure in place (chosen).** Move blocks, add one small JS
   module for the substep badges, keep ids so existing JS keeps working.
3. Rebuild step 5 as a wizard — rejected earlier (stepper in place, slice 1).

## Calls I made (flag if wrong)
1. **Runner Overrides and Resource Controls are not merged into step 4.** The
   parent spec said to merge them, but they are Local-run settings; with the
   Local panel hidden on SLURM hosts there is nothing to merge. They stay in
   the Local panel for non-SLURM machines.
2. The Setup badge is session-only (see above); a durable marker needs a
   definition of "setup done" that belongs with 2c's prechecks.
3. The four routes are deleted, not just hidden: dead routes that can submit
   jobs are a liability.

## Design notes
- New `static/js/step5_flow.js` (+ tests): `substepStates({pilot, submitGate,
  setupJob, statusJob}) -> [{id, state, note}]` pure function, and a small
  renderer into `<span data-substep>` badges. Fed by the pilot panel's
  `onState`, the cohort job tracker, and the readiness check.
- `execution_target` handling lives in `static/js/execution_target.js` (+
  tests), replacing the toggle logic in `switchRunMode` for the slurm case;
  `gui_node_mode.js` stays.
- Backend: `gui/gui_system_routes.py` (`execution_target`), delete the four
  routes in `gui/gui_run_routes.py`.

## Left to the builder
Exact markup and style of the substep badges and recap line; wording; which
now-dead helpers in `index.html` (`toggleHPCPreview`, `submitHPCJob`, job log
poller, the `hpcPreviewBtn` preflight bits) to delete along with the block.

## Tests
Python: `/global_settings` target for slurm/non-slurm, deleted routes return
404, no remaining references to the four route names outside docs. JS:
`substepStates` per state combination, `execution_target` visibility rules for
both targets, markup tests (moved card keeps its ids, one Step 5 card, no
`hpcSubmitBtn`). Full suites. Manual: load a project on the cluster GUI, check
the order Resources → Setup → Pilot → Submit → Status and that Save for SLURM
settings still works.
