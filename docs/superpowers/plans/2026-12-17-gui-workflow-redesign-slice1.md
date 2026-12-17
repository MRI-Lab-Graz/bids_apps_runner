# GUI Workflow Redesign, Slice 1 (step bar and badges) Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** A five-pill step bar on the Run App tab (green / red / grey per step, failing checks listed with jump-to-field), fed by one merged check model, plus a filesystem-based readiness endpoint and renumbered section headers.

**Architecture:** A pure module `static/js/step_status.js` maps checks from the existing four checklists (client runner preflight, client HPC preflight, server `/local_run_readiness`, server `/cohort/readiness`) plus a new `/run_readiness/fs` into five steps. `static/js/step_bar.js` renders and refreshes it. No layout move: existing section headers only get `data-step` attributes, a "Step N" prefix and a small badge.

**Tech Stack:** Flask routes (Python, pytest), classic-script JS modules (Vitest + jsdom), Bootstrap markup in `templates/index.html`.

**Spec:** `docs/superpowers/specs/2026-12-17-gui-workflow-redesign-design.md` (slice 1 of 4).

## Global Constraints

- New/changed JS goes in `static/js/*.js` with `tests_js/*.test.js`; inline `index.html` edits limited to markup, `data-step` attributes, HPC check `id` fields, two `<script src>` tags and one-line wiring calls. (CLAUDE.md: chip away at the monoliths.)
- New backend logic in `gui/gui_readiness_routes.py`; register it from `prism_app_runner.py` with one call, no logic added there.
- Coverage gate 80% (`pytest.ini`); TDD for all code.
- Nothing heavy on the login node: Python tests via `srun --partition=hpc --time=00:15:00 --mem=4G ~/.local/bin/uv run --no-project --with pytest --with pytest-cov --with flask --with waitress --with requests python -m pytest <file> -q --no-cov -p no:cacheprovider`; JS tests via `srun` with the portable node (`export PATH="/usr/people/mrilabgraz/github/bids_apps_runner/.node-runtime/bin:$PATH"`, see `tests_js/README.md`). Full suite once via `sbatch`, output under `/cl_tmp/mrilabgraz/tmp/`.
- Step set (spec): 1 Project and preset, 2 Data and containers, 3 App arguments, 4 Resources, 5 Run. Colours: green / red / grey. Anti-goal: a green badge may never coexist with a blocking check that is red or unknown/loading.
- Server result wins over a client result for the same canonical check id; a client check may never make a step green on its own.
- Filesystem endpoint: per-check timeout 5 s; timeout or error is "unknown" and counts as not green.
- Bulk-data paths must be under `/cl_tmp/...`, never under `/usr/people` (CLAUDE.md); the prefix check applies only when `/cl_tmp` exists on the host.
- Out of scope for this slice: single Save and dirty counter, machine drawer, step-5 merge, toggle removal, pilot-done marker (slices 2-3). The "no unsaved changes" part of step 1 is therefore not enforced; the existing `_isHpcDirty()` shows as a non-blocking note only.

## Review Focus

- No project loaded: step 1 red, steps 2-5 grey (never green). (Task 1)
- A source fails to load (fetch error, HTTP 500, timeout): the steps it feeds go grey with "unknown", never green. (Task 4)
- A check whose id is not in the table: counted as blocking in its source's default step so it cannot hide a failure; logged with `console.warn`. (Task 1)
- Stale response arrives after a newer refresh: ignored (generation guard). (Task 4)
- Remote (DataLad) BIDS source: `bids` is not a local path; the existence checks are skipped for it, not reported red. (Task 2)
- Output or scratch path under `/usr/people`, or with trailing spaces or a relative path: red with a clear detail. (Task 2)

---

## File Structure

- Create `static/js/step_status.js`: pure check-to-step mapping and state rules.
- Create `static/js/step_bar.js`: render, refresh, jump-to-field.
- Create `gui/gui_readiness_routes.py`: `/run_readiness/fs`.
- Modify `static/js/readiness_panel.js`: optional `onData` callback (additive).
- Modify `templates/index.html`: step bar container, `data-step` and renumbered headers, ids on HPC checks, script tags, wiring.
- Modify `prism_app_runner.py`: one `register_readiness_routes(...)` call.
- Tests: `tests_js/step_status.test.js`, `tests_js/step_bar.test.js`, `tests_js/step_markup.test.js`, `tests/test_gui_readiness_routes.py`.

### Task 1: `static/js/step_status.js` (the pure model)

**Files:**
- Create: `static/js/step_status.js`
- Test: `tests_js/step_status.test.js`

**Interfaces:**
- Produces (all on `window`, classic script):
  - `STEP_DEFS: [{id: 1..5, title: string}]` with titles "Project & preset", "Data & containers", "App arguments", "Resources", "Run".
  - `CHECK_TABLE: {[canonicalId]: {step: 1..5, fieldId?: string, aliases?: string[]}}` (contents below).
  - `SOURCE_DEFAULT_STEP: {clientRunner: 3, clientHpc: 4, serverLocal: 3, serverCohort: 5, serverFs: 2}`.
  - `mergeChecks(sources: Array<{source: string, ok: boolean, checks: Check[]}>) -> {steps: Array<{id, title, state: 'green'|'red'|'grey', checks: MergedCheck[]}>}` where `Check = {id?, label, ok, blocking, detail?, failNote?, pending?, state?}` and `MergedCheck = Check & {canonicalId, fieldId?, from: string, unknown: boolean}`. `source.ok === false` means the whole source failed to load.

`CHECK_TABLE` (canonical id: step; aliases are ids used by the other sources). Step 1: `project` (aliases none), `pipeline`. Step 2: `bids` (aliases `bids_folder`; fieldId `bids_folder`), `output` (aliases `output_folder`; fieldId `output_folder`), `container` (fieldId `container_select`), `templateflow_dir`, `container_engine`, `bids_exists`, `bids_dataset_description`, `container_file`, `output_location`, `scratch_location`, `datalad_ssh`. Step 3: `options`, `fs_license` (aliases `fs_license_file`; fieldId `fs_license_file`), `execution_adapter`. Step 4: `hpc_partition` (fieldId `hpc_partition`), `hpc_time` (`hpc_time`), `hpc_mem` (`hpc_mem`), `hpc_cpus` (`hpc_cpus`), `hpc_environment` (`hpc_environment`), `hpc_form`, `notify_email` (aliases `hpc_notify_email`; fieldId `hpc_notify_email`), `gpu_feasibility`, `hpc_dirty` (always non-blocking). Step 5: `datalad_compute`. The implementer confirms every `fieldId` exists as a DOM id in `templates/index.html` and corrects the table if not (`container_select` and others are best guesses).

State rules (the tests pin each):
- A step is red if any merged check in it is blocking and not ok (and not unknown).
- A step is grey if it has no checks yet, or any blocking check is unknown (its source failed, or `pending`, or `state === 'unknown'`), unless the step is already red.
- Otherwise green.
- No project (a `project` check that is not ok): step 1 red, steps 2-5 forced grey.
- Overlap: when two sources report the same canonical id, keep the server one (`serverLocal`, `serverCohort`, `serverFs`) over the client one.
- Unmapped id (or missing id): placed in `SOURCE_DEFAULT_STEP[source]`, kept blocking as given, `console.warn` once per id.

- [ ] **Step 1: Write the failing tests** in `tests_js/step_status.test.js` (load with `tests_js/helpers/loadScript.js`). Named cases with assertions on `mergeChecks(...).steps`:
  - `all blocking checks ok => step green`.
  - `one blocking failure => step red; non-blocking failure => still green`.
  - `no project => step1 red, steps 2-5 grey even if their checks are ok`.
  - `source ok:false => steps it feeds grey, never green`, with a check marked `pending: true` and one with `state: 'unknown'` behaving the same.
  - `server result wins on overlap`: client `bids ok:true` vs server `bids_folder ok:false` => red.
  - `client check alone cannot make a step green when the server source failed`.
  - `unmapped id lands in the source default step, stays blocking, and warns once` (spy on `console.warn`).
  - `empty sources => every step grey`.
- [ ] **Step 2: Run, expect FAIL** (`mergeChecks is not defined`).
- [ ] **Step 3: Implement** `STEP_DEFS`, `CHECK_TABLE`, `SOURCE_DEFAULT_STEP`, `mergeChecks` in `static/js/step_status.js`. Build an alias->canonical index once at load.
- [ ] **Step 4: Run, expect PASS.**
- [ ] **Step 5: Commit** "Add step_status.js: merge existing checklists into five steps".

### Task 2: `/run_readiness/fs` endpoint

**Files:**
- Create: `gui/gui_readiness_routes.py`
- Modify: `prism_app_runner.py` (one `register_readiness_routes(app, project_manager_getter=lambda: ProjectManager, extract_runtime_config=...)` call next to the other `register_*` calls; reuse the same `extract_runtime_config` that `register_run_routes` receives)
- Test: `tests/test_gui_readiness_routes.py`

**Interfaces:**
- Produces: `register_readiness_routes(app, *, project_manager_getter, extract_runtime_config, check_timeout=5.0)`; `GET /run_readiness/fs?project_id=&pipeline_id=` -> `200 {"ready": bool, "checks": [{"id","label","ok","blocking","detail","state"}]}` where `state` is `"ok"`, `"fail"` or `"unknown"`; unknown project -> the single `project` check not ok. Check ids (canonical, exactly those in Task 1's table): `bids_exists`, `bids_dataset_description`, `container_file`, `output_location`, `scratch_location`.
- Consumes: the project/pipeline loading used by `_local_run_checks` in `gui/gui_run_routes.py` (`project_manager_getter().load_project(project_id)` then `extract_runtime_config(project_json, pipeline_id or None)`); config keys `bids_folder`, `output_folder`, container path as `_local_run_checks` reads it, scratch/tmp dir key as found in `common` (implementer confirms the key name from `_local_run_checks` and project JSON).
- Pure helpers in the same file, unit-tested directly: `bulk_location_ok(path: str, cl_tmp_exists: bool) -> tuple[bool, str]` (strip whitespace; relative path -> fail "must be absolute"; under `/usr/people` or the user's home -> fail "bulk data belongs under /cl_tmp"; when `/cl_tmp` exists the path must start with `/cl_tmp/`; when it does not exist -> ok) and `run_with_timeout(fn, timeout) -> (state, value)`.

- [ ] **Step 1: Write failing tests** in `tests/test_gui_readiness_routes.py` (Flask test client with a minimal app and a fake project manager; `tmp_path` fixtures for real files):
  - `bids_exists`/`bids_dataset_description`: ok with a dir containing `dataset_description.json`; fail with `detail` naming the missing file when absent; **skipped (no such checks emitted, not red) when the BIDS value is a remote source** (a value that is not an absolute local path, e.g. `ssh://...` or a project with remote source mode; the implementer reads how `inferBidsSourceMode` in `static/js/bids_source_mode.js` decides and mirrors it).
  - `container_file`: ok for an existing file, fail for a missing one; not emitted when the engine is docker.
  - `bulk_location_ok`: `"/usr/people/x/out"` -> False; `"out"` -> False; `"  /cl_tmp/mrilabgraz/out  "` with `cl_tmp_exists=True` -> True (trailing spaces stripped); `"/tmp/x"` with `cl_tmp_exists=True` -> False; any absolute non-home path with `cl_tmp_exists=False` -> True.
  - `timeout`: a check function that sleeps longer than `check_timeout` (use 0.05 in the test) yields `state == "unknown"`, `ok == False`, and the response still returns promptly.
  - `unknown project_id` -> `ready False` and a single failing `project` check; `no project_id` same.
- [ ] **Step 2: Run, expect FAIL** (import error).
- [ ] **Step 3: Implement** the routes and helpers. Run each filesystem probe through `run_with_timeout` using a `ThreadPoolExecutor`; a timed-out probe is abandoned (it cannot be killed; note it in a comment) and reported unknown. All checks `blocking: True`.
- [ ] **Step 4: Run, expect PASS; run `tests/test_gui_compute_dispatch.py` to confirm the app still builds.**
- [ ] **Step 5: Commit** "Add /run_readiness/fs: filesystem-based readiness checks with timeout".

### Task 3: Markup (step bar container, renumbered headers, HPC check ids)

**Files:**
- Modify: `templates/index.html` (Run App tab only)
- Test: `tests_js/step_markup.test.js`

**Interfaces:**
- Produces in the DOM: `<div id="stepBar"></div>` placed directly under the card header of `#runnerTab` (above `#runnerProjectScopeNotice`); every `.section-header` inside `#runnerTab` has a `data-step="N"` attribute and visible text `Step N · <title>` (no leading numbers otherwise). Mapping: "Container & Tools" 2, "Data Locations" 2, "QSIRecon Settings" 3, "App-Specific Arguments" 3, "Custom Options & Mounts" 3, "Execution Parameters" 4, "Runner Overrides" 4, "Resource Controls" 4, "Execution" 5, "Preview & Submit" 5. `evaluateHpcPreflight()` checks gain ids: `hpc_partition`, `hpc_time`, `hpc_mem`, `hpc_cpus`, `hpc_environment`, `datalad_ssh`, `hpc_dirty` (non-blocking), `hpc_form`; `evaluateRunnerPreflight()` ids stay as they are. Two `<script src>` tags added next to the existing module tags: `step_status.js` before `step_bar.js`.

- [ ] **Step 1: Write the failing test** `tests_js/step_markup.test.js`: read `templates/index.html` as text (fs), parse into jsdom, assert (a) `#stepBar` exists inside `#runnerTab`, (b) every `.section-header` inside `#runnerTab` has `data-step` in 1..5 and text starting `Step <that number> ·`, (c) the two script tags appear in order, (d) the HPC preflight source text contains each of the ids listed above.
- [ ] **Step 2: Run, expect FAIL.**
- [ ] **Step 3: Edit the template.** Keep the header elements where they are (the accordion in `collapsible_sections.js` requires direct-child `.section-header`; do not nest or wrap them). Keep the header text a plain text node plus the existing link in the App-Specific Arguments header.
- [ ] **Step 4: Run the new test and the whole JS suite (`npm test`), expect PASS.**
- [ ] **Step 5: Commit** "Mark Run App sections with step numbers; add step bar container".

### Task 4: `static/js/step_bar.js` and wiring

**Files:**
- Create: `static/js/step_bar.js`
- Modify: `static/js/readiness_panel.js` (add optional `onData({ready, checks})` called after a successful render, additive), `templates/index.html` (wiring inside the existing `DOMContentLoaded` block near `initReadinessPanel`, plus one call at the end of `updateRunnerPreflightPanel()` and `updateHpcPreflightPanel()`-style update function that re-renders the HPC list)
- Test: `tests_js/step_bar.test.js`, extend `tests_js/readiness_panel.test.js` if present

**Interfaces:**
- Consumes: `mergeChecks`, `STEP_DEFS` (Task 1); `/run_readiness/fs` (Task 2); `evaluateRunnerPreflight()` and `evaluateHpcPreflight()` from the inline script (passed in as functions, no direct global reads in the module).
- Produces: `initStepBar({containerId, getClientRunner, getClientHpc, getParams, fetchFs}) -> {setServer(source: 'serverLocal'|'serverCohort', payload|null), refresh(), jumpToField(fieldId) -> boolean}`. `payload` is `{ready, checks}` or `null` when that source failed. Renders five pills (`.step-pill.step-green|step-red|step-grey`, title text = step title, `aria-label` with state), a detail list for the selected pill (labels of failing or unknown checks, each with a "go to field" button when `fieldId` is set), and a "Recheck" button. It also writes a small badge into every `.section-header[data-step]` showing that step's state.
- `refresh()` re-reads both client sources, calls `fetchFs(params)` with a generation guard (late responses ignored), and re-renders. A `fetchFs` rejection or non-OK response marks `serverFs` failed (`ok:false`). `jumpToField(id)`: finds `#id`, opens its `.main-accordion-item` ancestor (adds `is-open`, sets `aria-expanded`), scrolls it into view, focuses it, returns `true`; returns `false` if the element does not exist.

- [ ] **Step 1: Write failing tests** in `tests_js/step_bar.test.js` (jsdom DOM built in the test; stubs for the client functions and `fetchFs`):
  - `renders five pills with state classes from merged checks`.
  - `fetchFs rejection => the data steps render grey and never green` (Review Focus).
  - `a late fs response from an older refresh is ignored` (resolve the first promise after the second).
  - `jumpToField opens the closed accordion item and returns true; unknown id returns false`.
  - `section-header badges mirror the step state`.
  - `setServer(source, null) greys the steps that source feeds`.
  - Readiness panel: `onData` is called with `{ready, checks}` after a successful fetch and not on error.
- [ ] **Step 2: Run, expect FAIL.**
- [ ] **Step 3: Implement** `step_bar.js` and the `onData` addition. In the template wire: `initReadinessPanel(..., onData: (d) => stepBar.setServer('serverLocal', d))` for the local panel, `'serverCohort'` for the cohort panel, `stepBar.refresh()` on project load (find the existing post-load hook) and from the two preflight updaters; `fetchFs` = `fetch('/run_readiness/fs?...')` using `lastProjectId`/`currentPipelineId` via closure; `getParams` likewise. The step bar also calls `refresh()` on the existing 20 s cadence.
- [ ] **Step 4: Run JS suite and the Python tests touched, expect PASS.**
- [ ] **Step 5: Commit** "Add step bar: green/red/grey step badges with jump-to-field".

### Task 6 (added 2026-12-17 from field findings; run after Task 4, before Task 5): `app_name` equals output folder name

Spec addendum finding 1b: with `freesurfer_bids`, registration created a subdataset named differently from the one that was cloned, because `app_name` differed from the output folder name (`output_dir_name`). A cheap config-time check.

**Files:**
- Modify: `gui/gui_cohort_routes.py` (`_cohort_readiness_checks`: add one check), `static/js/step_status.js` (`CHECK_TABLE` entry, step 2)
- Test: `tests/test_gui_cohort_app_name_check.py` (or the existing cohort readiness test file if one fits), `tests_js/step_status.test.js` (one mapping case)

**Interfaces:**
- Produces: a cohort readiness check `{"id": "app_name_matches_output", "label": "App name matches output folder name", "ok": bool, "blocking": True, "detail": str}`; `ok` is True when the cohort config's `bids_app.app_name` equals the output directory name (the basename of the configured output folder, i.e. what the cohort scripts call `output_dir_name`; the implementer finds the exact key in `_cohort_readiness_checks`/`_build_cohort_config`). `detail` on failure names both values. Not emitted when either value is unavailable (the existing `bids_folder`/`output_folder` checks already report that). `CHECK_TABLE["app_name_matches_output"] = {step: 2}`.

- [ ] **Step 1: Write failing tests**: equal values => ok; differing (`freesurfer_bids` vs an output folder named `freesurfer`) => not ok with both names in `detail`; missing value => check not emitted; JS: the id merges into step 2 (red when not ok).
- [ ] **Step 2: Run, expect FAIL.**
- [ ] **Step 3: Implement** the check and the table entry.
- [ ] **Step 4: Run, expect PASS** (Python via `srun`, JS via `srun`; full JS suite once).
- [ ] **Step 5: Commit** "Add cohort check: app_name must equal the output folder name".

### Task 5: Verify and document

- [ ] Run the full Python suite once via `sbatch` and `npm test` via `srun`; record counts. Pre-existing failures in `tests/test_check_derivatives_conflicts.py` (2 tests, also failing on the base commit) are not this slice's; report them separately.
- [ ] Add a CHANGELOG entry under the current unreleased heading: "Run App: step bar with green/red/grey badges; `/run_readiness/fs`".
- [ ] Manual check (user, on the node-hosted GUI): load a project with a missing container file -> step 2 red with the jump link opening the right section; clear the output folder -> step 2 red; stop the server route (simulate by loading with a bad project id) -> grey, never green; sections show "Step N" prefixes and badges.
- [ ] Commit "Document step bar in CHANGELOG".

## Self-review notes

Spec coverage (slice 1): unified check shape and merge (T1), filesystem green conditions with timeout and unknown handling (T2), badges with jump-to-field and recheck (T4), renumbering and `data-step` (T3). Deferred by design: single Save/dirty counter, drawer, step-5 merge, `execution_target`, pilot marker. Names consistent across tasks: `mergeChecks`, `STEP_DEFS`, `CHECK_TABLE`, `initStepBar`, `setServer`, `jumpToField`, `register_readiness_routes`, canonical ids `bids_exists`, `bids_dataset_description`, `container_file`, `output_location`, `scratch_location`.
