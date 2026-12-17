# GUI workflow redesign (design)

Date: 2026-12-17. Size: project (several slices, shipped one at a time).
Builds on `2026-12-17-gui-node-launcher-design.md` (GUI runs on a compute
node; Local is refused there).

## Intent and why

The Run App tab is organised around the code, not around what a person does.
Findings from the hostile assessment (2026-12-17):

- Numbering is broken (1-5, then unnumbered QSIRecon, then "6. Execution",
  then unnumbered Runner Overrides and Resource Controls below it).
- Settings are saved in three unrelated places with three buttons (Save
  Project, Save for This Machine, Save HPC Settings) and nothing says which
  scope an edit belongs to or whether anything is unsaved.
- "Local / HPC" is presented as a free choice. On the cluster Local is the
  hazard, and the explanation only appears as an error after the click.
- The real cluster workflow (cohort setup -> pilot -> submit -> finish) hides
  in collapsed cards; there are three different ways to submit.
- Readiness is computed four times (`evaluateRunnerPreflight`,
  `evaluateHpcPreflight` client-side; `_local_run_checks`, `/cohort/readiness`
  server-side) with different shapes, none linked to the field to fix.
- Sections start collapsed with no state, so nobody can see what is done.

Wanted: one top-to-bottom flow; each step shows a green badge when set up and
red when something is missing, with a link to the thing to fix.

## Goals

1. A vertical stepper on the Run App tab with five steps:
   1 Project and preset, 2 Data and containers, 3 App arguments,
   4 Resources, 5 Run on cluster. Machine settings are a drawer (see below),
   not a step.
2. A badge per step, green / red / grey (blocked or not started), with the
   failing checks listed on click and a "jump to field" link per check.
3. One badge model fed by one check shape,
   `{step, id, label, ok, blocking, fieldId, detail}`, merged from the
   existing client and server checklists. No duplicate checks.
4. "Green" means the artifact the next step needs exists, not that a field is
   non-empty (see table below).
5. One Save with a dirty counter and scope tags `[machine] [project]
   [this run]` on each field group.
6. Step 5 merges SLURM settings, the cohort card and the single-subject
   submit into one sequence: Resources -> Pilot (one subject) -> Cohort
   setup -> Submit -> Status (`squeue`/`sacct`).
7. The Local/HPC toggle is gone on SLURM hosts; the server reports
   `execution_target: "slurm" | "local"` and the page builds step 5 from it.

## Non-goals / anti-goals

- No remote-execution mode (GUI on the MacBook driving the cluster over SSH).
  The GUI runs on the cluster; the MacBook is only the browser.
- The non-SLURM "Run on this machine" variant is left as today; not
  restyled. (User does not use it; collaborators may.)
- No change to Check Output and Templates tabs.
- No new checks beyond the filesystem-based ones in the table; no change to
  what the backend enforces (`execute_local()` guard, 409 refusal, routes).
- Anti-goal: a green badge that lies. A step may never be green while a
  blocking check in it is red or still loading.
- Anti-goal: a second copy of project state. The stale-snapshot incident in
  `static/js/pipeline_form_sync.js` (Cohort Setup read an outdated snapshot)
  must not be reintroduced by the single Save.

## Constraints

- Repo rules (CLAUDE.md): new/changed JS goes in `static/js/*.js` with
  `tests_js/*.test.js`; new backend logic in `gui/gui_*_routes.py` or
  `scripts/*.py`; TDD; coverage gate 80%; nothing heavy on the login node
  (tests via `srun`/`sbatch`).
- `templates/index.html` (~6000 lines) stays the page; steps are extracted
  out of the inline script as they are touched, not all at once.
- Bulk-data paths must be under `/cl_tmp/mrilabgraz` (check in step 2).
- Handoff-contract rule: a consumer verifies its precondition before
  submitting work; step 5 stays disabled while steps 1-4 are not green.
- Known fragility: `static/js/collapsible_sections.js` only recognises direct
  child `.section-header` elements; Bootstrap `!important` utilities override
  inline `display`. New markup must respect both or replace the accordion.

## Green conditions

| Step | Green when | Typical red |
|---|---|---|
| 1 Project & preset | project loaded; one preset selected; no unsaved changes | no project; unsaved edits |
| 2 Data & containers | BIDS path exists and has `dataset_description.json`; container file exists; output/scratch under `/cl_tmp/...`; DataLad SSH reachable when source is remote | container missing; output under `/usr/people` |
| 3 App arguments | options loaded for the selected container; licence set where the app needs it; QSIRecon spec set when QSIRecon | options loading; licence missing |
| 4 Resources | partition, time, memory, CPUs valid; compute preset consistent | invalid memory format |
| 5 Run | pilot done for this config; cohort setup done; submit enabled only when 1-4 green | pilot not run |

Filesystem checks (existence, `dataset_description.json`, `/cl_tmp` prefix)
run server-side in one new endpoint so the browser never guesses.

## Approaches considered

A. **Stepper in place (chosen).** Reorder the Run App tab into steps, add a
   badge module fed by a unified check shape, extract each step's logic into
   `static/js` as it is touched. Incremental, shippable per slice. Keeps the
   fragile page but shrinks it.
B. New "Workflow" tab built from modules, old tab kept until parity. Avoids
   the CSS/accordion traps but means two UIs and shared state for weeks.
C. Wizard (one step at a time, Next/Back). Best for newcomers, slow for
   repeat edit-and-resubmit use. Rejected.

User did not object to A when it was recommended; treated as chosen.

## Design

### Check model
- New `static/js/step_status.js`: `mergeChecks(sources) -> {steps: [{id,
  state: 'green'|'red'|'grey', checks: [...]}]}` and a renderer for the
  header badges. Pure and testable; no DOM access in the merge.
- Each existing checklist is adapted to the unified shape in its own thin
  mapper (client preflights; server `/local_run_readiness` and
  `/cohort/readiness`). Check ids get a stable `step` assignment in one table.
- New endpoint `GET /run_readiness/fs` in a new `gui/gui_readiness_routes.py`
  returns the filesystem checks of step 2 in the same shape; the page merges
  it in.

### Single Save and scope
- Scope tags on field groups: machine (container engine defaults, folders),
  project/preset (app args, data paths, HPC), this run (pilot subject,
  overrides).
- One Save button persists machine settings and the project in one action
  (two existing endpoints), after `syncActivePipelineFromForm()`; the dirty
  counter comes from comparing form state with the last saved snapshot.
- HPC settings merge into the project save; `saveHPCSettings()` becomes a
  thin wrapper kept until step 5 ships.

### Machine drawer
- Machine settings leave the Projects tab body and open as a drawer from the
  header ("This machine"). No functional change.

### Step 5 on the cluster
- Order: a. Resources (read-only recap from step 4), b. Pilot, c. Cohort
  setup, d. Submit, e. Status. Each substep has its own badge. Existing
  routes and `scripts/submit_bids_cohort.sh` flows are reused unchanged.
- The "Advanced: SLURM Settings" card becomes an "Advanced" disclosure under
  step 4.
- Runner Overrides and Resource Controls merge into step 4.

### Execution target
- `/global_settings` gains `execution_target` (SLURM host => `"slurm"`).
  On `"slurm"` the toggle and Local panel are not rendered. The existing 409
  refusal and `execute_local()` guard stay as backstops.

## Delivery slices (each shippable)

1. Check model + badges on the existing sections, merged readiness, fs
   endpoint, renumbering. No layout move yet.
2. Step 5 merge (pilot -> cohort -> submit -> status), toggle removal.
3. Single Save + dirty counter + scope tags, machine drawer.
4. Extract remaining inline logic touched along the way.

## Left to the builder

- Exact visual style of badges and the jump-to-field behaviour.
- Which inline functions to extract per slice (only what is touched).
- Wording of check labels.

## Open / not verified

- Whether the cohort "pilot done" state is queryable from existing job
  records; if not, slice 2 adds the marker defined in "Decided with the user"
  below.

## Decided with the user: "pilot done"

(2026-12-17, user-approved.) The pilot is done when its job shows COMPLETED in
`sacct` AND `scripts/check_app_output.py` passes for that subject. It becomes
stale when anything in steps 2-4 changes, detected by comparing a hash of
those settings with the one stored at pilot time. The marker is a small JSON
file under the user's scratch root next to the project's job records. Submit
in step 5 stays disabled until the pilot is done and not stale.
- Browser matrix: Chrome/Safari on macOS only assumed.

## Calls made after the builder check (author's calls, flag if wrong)

- Five steps plus the machine drawer (the "six steps" wording was a typo).
- Check mapping: the builder derives the table of existing checks -> steps
  and the `blocking` flags from the current code (keep each check's existing
  `blocking`). On overlap between a client and a server check, the server
  result wins; the client check stays only for instant feedback while typing
  and may never turn a step green on its own. Exception: a client check that
  is blocking and red is kept over a server ok, so a green badge never
  coexists with a blocking red (e.g. an unsaved edit the server cannot see).
- Step 5 substeps: a red substep makes step 5 red; "Status" has no green, it
  is a live view and is shown without a badge.
- Off-SLURM hosts: steps 1-4 and their badges show as on the cluster, with
  step 4 showing engine limits (jobs/memory) instead of SLURM fields; step 5
  is replaced by today's Local panel, unchanged and without badges.
- Dirty counter: only persisted state counts (machine and project/preset).
  "This run" fields (pilot subject, overrides) are never dirty. Save writes
  the project first, then machine settings, and reports each part's result
  separately; no cross-endpoint atomicity (a failure leaves the other part
  saved and says so). `syncActivePipelineFromForm()` always runs first.
- `/run_readiness/fs`: per-check timeout 5 s; a timeout or error is "unknown"
  and counts as not green (grey, with detail). Runs on project load, after
  Save, and on a "Recheck" button, not on every keystroke. The remote DataLad
  SSH probe already exists in the page (`_datadadSSHCheck`); reuse it, it is
  not a new check.
- Slices 1 and 2 may leave three Save buttons; `saveHPCSettings()` stays as is
  until slice 3.
- The accordion: steps are always open in the stepper; `collapsible_sections.js`
  stays for the other tabs and is not extended.

## Addendum: field findings (user, 2026-12-17, from cohort 129/134/MRIQC work)

Checked against the code on this date. "Today" = what the repo does now.

| # | Finding | Today | Applies | Slice |
|---|---|---|---|---|
| 1a | Setup must verify the server's DataLad version through the configured remote binary before setup runs; a failed create is fatal for that dataset | only the compute-node DataLad check exists; no server check | yes | 2 (step 5c setup precheck; network probe via a wrapped script) |
| 1b | `app_name` must equal the output folder name (`output_dir_name`) | no such check | yes, cheap config check | 1 follow-up (Task 6) |
| 1c | Registration must never leave the shared repo dirty: a "server repo state" check (branch is master, index clean) | none | yes | 2 (ref-level read-only commands only; never `git status` on large annex repos) |
| 2a | User chooses the pilot subject; show the old pilot file before overwriting | `--pilot` picks one at random (`submit_bids_cohort.sh`) | yes | 2 (step 5b) |
| 2b | Pilot pre-flight on sessions: sessions per subject, single-session subjects flagged (cross-sectional only) | none | yes | 2 |
| 3a | Time default scales with sessions for freesurfer_bids (the 60 h profile hit the 36 h limit at 2 sessions; 5 sessions = 11 recon-all passes) | static per-app default | yes | 3 (step 4) |
| 3b | Independent "subfields after the main run" action and a `subregion_segmentation.enabled` switch, off by default for the main run | `submit-subregions` exists in the CLI; the GUI has `subregion_segmentation.js` | partly (verify GUI wiring and default) | 2 |
| 4a | Nothing runs bare on the login node; remote commands are built as wrapped scripts, not inline command strings | most routes use `compute_node_cmd`; the guard hook also blocks command text | yes (constraint on every new route) | all |
| 4b | Guest rules: write only to the study's own derivative dataset; never install on the server; never touch other users' files; per-user server venv in the machine settings with a "create / verify" button | none | yes | 3 (machine drawer) |
| 5a | Finish-job failures show a cause and suggested fix: missing subject-list file (pilot), truncated `.git/annex/index` cascading from one bad subject, "already exists with different content" after reruns | status shows only the state | yes | 2 (status panel, small message-to-fix table) |
| 5b | "Finished array" is not "committed" | pilot-done = COMPLETED + output check | **amends the pilot-done rule** | 2 |

### Amendment to "Decided with the user: pilot done"

The earlier rule (job COMPLETED in `sacct` and `check_app_output.py` passes) is
tightened by finding 5b: the pilot is done only when the pilot's **finish job**
is COMPLETED and the subject's output is present in the study dataset's `HEAD`
(checked with ref-level commands such as `git ls-tree`, not `git status`), in
addition to the output check. Stale rule unchanged. This is the repo's own
handoff-contract rule applied to the pilot. Confirmed by the user on
2026-12-17; it only affects slice 2.
