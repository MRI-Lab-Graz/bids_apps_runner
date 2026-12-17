# Slice 2a Pilot Gate Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** A non-dry-run cohort Submit is refused (UI and server) until a pilot on one user-chosen subject is done and not stale, and `pilot_done` shows as a step 5 check.

**Architecture:** A pure module `scripts/pilot_marker.py` owns the settings hash, the marker file and the state machine; every external fact (sacct, `git ls-tree`, output check, job records) is an injectable callable so it is unit-testable. `gui/gui_cohort_routes.py` wires the real callables and four routes. `submit_bids_cohort.sh` gains `--pilot-subject`. A small `static/js/pilot_panel.js` renders the state and gates the Submit button.

**Tech Stack:** Python 3 (Flask routes, pytest), bash, vanilla JS (Vitest + jsdom).

**Spec:** `docs/superpowers/specs/2026-12-17-slice2a-pilot-gate-design.md` (parent: `2026-12-17-gui-workflow-redesign-design.md`)

## Global Constraints

- Pilot done = the pilot's **finish job** is `COMPLETED` in `sacct` AND the subject's output is in the output dataset's `HEAD` (`git -C <output_dir> ls-tree --name-only HEAD <subject>/` is non-empty; ref-level only, never `git status`/`diff`/`add`) AND the output check passes for that subject. Stale when the steps 2-4 settings hash changes. A waiver is a marker with `waived: true` that goes stale the same way.
- Nothing heavy on the login node: the output check goes through `login_node_hygiene.compute_node_cmd` (already inside `_pipeline_completeness_status`); `sacct` and `git ls-tree` are the allowed status/ref-level reads. No new shell-out may contain `git status`.
- Markers live in `<job_record.records_root().parent>/pilot_markers/<project_id>/<pipeline_id>.json` (default `/cl_tmp/mrilabgraz/pilot_markers/`), written atomically (tmp + replace, like `job_record.save_json`). Never under `/usr/people`.
- A new polled endpoint must be added to `POLLED_ENDPOINTS` in `prism_app_runner.py` (slice 1 lesson: polls must not reset the idle shutdown).
- New JS in `static/js/`, tests in `tests_js/`; backend logic in `scripts/` and `gui/gui_cohort_routes.py`, not `prism_app_runner.py`.
- Run Python tests with `srun`/`sbatch` via `~/.local/bin/uv run --no-project --with pytest --with pytest-cov --with flask --with waitress --with requests python -m pytest ...`; JS via `srun` with `.node-runtime/bin` on PATH (`node_modules` symlinked in a worktree). Shell text must not contain "datalad" or "git status" (hook).
- Real order in step 5 is Setup, Pilot, Submit, Status (the script refuses submit until the input is cloned).

## Review Focus

- Settings change after the pilot (partition, an app option, container) makes the marker `stale`; a change only to `option_help_cache` does not.
- Finish job `COMPLETED` but the subject is not in `HEAD` is `failed` with a detail saying so, never `done`.
- `--pilot-subject` not in the input-filtered list: the dataset is skipped with a warning, so no job record appears; the marker must become `failed` (launch job failed, or no record after one hour), not stay `running` forever.
- A re-pilot after an earlier pilot: records older than the new marker's `started_at` never match.
- Missing project, missing marker, or a `sacct` that returns nothing: `not_run`/`running` with a detail, never an exception.
- Server refuses `submit` even if the UI button was enabled a moment earlier (race); dry-run submit and pilot submit are never refused.

---

### Task 1: Marker, hash and candidates (`scripts/pilot_marker.py`, part 1)

**Files:**
- Create: `scripts/pilot_marker.py`
- Test: `tests/test_pilot_marker.py`

**Interfaces:**
- Produces:
  - `VOLATILE_KEYS: frozenset[str]` (at least `option_help_cache`; builder adds any other cache/timestamp keys found under `common`/`app`/`hpc` of a saved project).
  - `settings_hash(runtime_cfg: dict) -> str`: sha256 hex of canonical JSON (`sort_keys`, compact separators) of `{"common","app","hpc"}` taken from `runtime_cfg`, with `VOLATILE_KEYS` removed recursively.
  - `marker_path(project_id: str, pipeline_id: str, root: Path | None = None) -> Path`.
  - `read_marker(project_id, pipeline_id, root=None) -> dict | None` (None when missing or unparsable).
  - `write_marker(project_id, pipeline_id, data: dict, root=None) -> Path` (atomic; creates the directory).
  - `list_pilot_candidates(input_dir: str, pilot_list_file: str | None = None) -> dict`: `{"subjects": [{"id": "sub-01", "sessions": 2}, ...], "single_session": ["sub-03"], "existing_pilot": "sub-07" | None}`; subjects from `sub-*` directories (sorted), sessions = count of `ses-*` directories one level down; `existing_pilot` is the stripped first line of `pilot_list_file` when it exists. Uses `os.scandir`, depth 2 only; missing `input_dir` returns empty lists, not an error.

- [ ] **Step 1: Write the failing tests** in `tests/test_pilot_marker.py`: hash equal for equal config; hash changes when `hpc.partition`, an `app.options` entry, or `common.container` changes; hash unchanged when `app.option_help_cache` changes (also nested); hash unchanged by key order; `write_marker`/`read_marker` round-trip, atomic (no `.tmp` left), directory created, corrupt file reads as `None`; `list_pilot_candidates` on a tmp BIDS tree (sub-01 with ses-1+ses-2, sub-02 with none, a stray file, a non-`sub-` dir) returns the exact dict, flags sub-02 as single-session, reads `existing_pilot` from a list file and `None` when absent; missing `input_dir` returns empty.
- [ ] **Step 2: Run** `pytest tests/test_pilot_marker.py -q` — expect FAIL (module missing).
- [ ] **Step 3: Implement** the functions above (`records_root()` from `job_record.py` supplies the default root's parent).
- [ ] **Step 4: Run** the same command — expect PASS.
- [ ] **Step 5: Commit** `scripts/pilot_marker.py tests/test_pilot_marker.py`.

### Task 2: State machine (`scripts/pilot_marker.py`, part 2)

**Files:**
- Modify: `scripts/pilot_marker.py`
- Test: `tests/test_pilot_marker.py`

**Interfaces:**
- Consumes: Task 1 functions.
- Produces:
  - `PilotFacts` (dataclass or plain callables bundle) with injectable fields: `find_record(subject: str, started_at: str) -> dict | None` (the newest job record whose `subjects.txt` content is exactly `[subject]` and whose `submitted` is at or after `started_at`; real implementation scans `job_record.records_root()/*/record.json`), `sacct_state(job_id: str) -> str` (first token of `sacct -j <id> -X -n -P -o State`, `""` when none), `in_head(output_dir: str, subject: str) -> bool` (the `git ls-tree` check), `launch_status() -> str | None` (`"failed"`, `"running"`, or `None` when unknown, from the GUI's in-memory cohort job), and `now() -> datetime`.
  - `pilot_state(marker: dict | None, current_hash: str, output_dir: str, facts) -> dict` returning `{"state": ..., "subject": str|None, "detail": str}` with `state` in `not_run | running | failed | needs_verify | done | stale | waived`. Rules, in this order: no marker → `not_run`; marker hash != `current_hash` → `stale` (detail "Settings changed since the pilot"; applies to waived markers too); `waived` → `waived`; `facts.launch_status()=="failed"` → `failed`; no record: `running` ("submitting") if the marker is under one hour old else `failed` ("no job record found"); finish state in `PENDING|RUNNING|CONFIGURING|COMPLETING|REQUEUED|RESIZING|SUSPENDED` or `""` → `running`; any other non-`COMPLETED` state → `failed` (detail names the state); `COMPLETED` but `in_head` false → `failed` ("finish job completed but <subject> is not in the dataset HEAD"); marker `verified.ok is True` → `done`; `verified.ok is False` → `failed` (detail from `verified.detail`); no `verified` → `needs_verify`.
  - `record_verification(project_id, pipeline_id, ok: bool, detail: str, root=None) -> None` sets `marker["verified"] = {"ok", "detail", "at"}`.
  - `new_pilot_marker(subject: str, current_hash: str, launch_job_id: str, now: datetime) -> dict` and `waiver_marker(current_hash: str, now: datetime) -> dict` (`{"waived": True, ...}`).

- [ ] **Step 1: Write the failing tests**: one test per rule above with fake facts (including the exact `detail` strings for the HEAD case and the stale case); waived marker with a changed hash is `stale`; re-pilot ignores older records (assert `find_record` receives the new `started_at`); `sacct` returning `""` is `running`, not an exception; `record_verification` persists and flips `needs_verify` to `done`/`failed`; a marker without a project (None) is `not_run`.
- [ ] **Step 2: Run** `pytest tests/test_pilot_marker.py -q` — expect the new tests to FAIL.
- [ ] **Step 3: Implement** `pilot_state`, the helpers and the real fact implementations (`real_find_record`, `real_sacct_state`, `real_in_head`) as module functions; `real_in_head` runs `git -C <output_dir> ls-tree --name-only HEAD <subject>/` with a 10 s timeout and treats any error or non-zero exit as `False`.
- [ ] **Step 4: Run** the same command — expect PASS; then add a test running `real_in_head` against a throwaway `git init` repo with one committed `sub-01/f.txt` (true for `sub-01`, false for `sub-02`).
- [ ] **Step 5: Commit** `scripts/pilot_marker.py tests/test_pilot_marker.py`.

### Task 3: `--pilot-subject` in the cohort script

**Files:**
- Modify: `scripts/submit_bids_cohort.sh` (option parsing near line 170; the pilot pick near line 1378; usage text near line 69)
- Test: `tests/test_submit_pilot_subject.py`

**Interfaces:**
- Produces: `submit_bids_cohort.sh submit --pilot-subject <sub-id>` implies `PILOT=true`. After the subject list is built and input-filtered, the pilot list contains exactly that subject if it is in the list; otherwise the dataset is skipped with `warn "[$DS] Pilot subject '<id>' is not in the input-filtered subject list -- skipping"` and counted as failed. Without the flag the existing `shuf -n 1` behaviour is unchanged. The id must match `^sub-[A-Za-z0-9]+$`; anything else dies with a usage error before any work.

- [ ] **Step 1: Write the failing tests** following the harness pattern in `tests/test_cohort_stale_script_and_missing_output.py` (extract the pilot-pick block and option parser from the script text, run in `bash -c`): valid subject present in the list gives a one-line list equal to it; subject absent skips and returns failure with the warning text; invalid id (`../x`, `sub-01; rm`) dies; no flag still calls `shuf`.
- [ ] **Step 2: Run** `pytest tests/test_submit_pilot_subject.py -q` — expect FAIL.
- [ ] **Step 3: Implement** the flag, the validation and the subject selection (a `grep -Fxq` membership test plus `printf` of the subject into the list file replaces `shuf` only when the flag is set).
- [ ] **Step 4: Run** the new test file plus `tests/test_submit_bids_cohort_finish_templates.py` and `tests/test_cohort_stale_script_and_missing_output.py` — expect PASS.
- [ ] **Step 5: Commit** the script and test.

### Task 4: Routes

**Files:**
- Modify: `gui/gui_cohort_routes.py` (new routes inside `register_cohort_routes`; `cohort_run` at ~line 589; `_cohort_readiness_checks` at ~line 251), `prism_app_runner.py` (`POLLED_ENDPOINTS` entry), `static/js/step_status.js` (`CHECK_TABLE.pilot_done = { step: 5, fieldId: 'pilotRunBtn' }`)
- Test: `tests/test_gui_cohort_pilot_routes.py`, `tests_js/step_status.test.js`, `tests/test_gui_idle_exit.py`

**Interfaces:**
- Consumes: Tasks 1-2 (`settings_hash`, `read_marker`, `write_marker`, `pilot_state`, `new_pilot_marker`, `waiver_marker`, `record_verification`, `list_pilot_candidates`, real facts). `real_find_record(subject, started_at, dataset=None)` takes an optional dataset id (Task 2 fix round); the route binds `dataset` = `cohort_cfg["datasets"][0]` so another job's single-subject record can never be taken as the pilot's. The existing `_pipeline_completeness_status(cohort_cfg, base_dir)`, `_cohort_jobs`, `extract_runtime_config`, `load_project`.
- Produces (all take `project_id`, `pipeline_id`):
  - `GET /cohort/pilot_state` → `{state, subject, detail, waived: bool}`; never 500s (unknown project → `not_run`). **Polled**, so added to `POLLED_ENDPOINTS`.
  - `GET /cohort/pilot_candidates` → the `list_pilot_candidates` dict for the project's `paths.input_dir`, with the pilot list file `<subject_lists_dir>/<dataset>_pilot.txt` (builder confirms the exact filename the script writes under `subj_list_suffix="_pilot"` and pins it in a test).
  - `POST /cohort/pilot_verify` runs the output check once for the marker's subject through `_pipeline_completeness_status`, passes iff no `missing_items` entry mentions the subject id (match `sub-xx` not followed by an alphanumeric), calls `record_verification`, returns the new state. Refuses (409) unless the current state is `needs_verify`.
  - `POST /cohort/pilot_waive` writes `waiver_marker`; returns the new state.
  - `cohort_run`: accepts `pilot_subject`; a `submit` with `pilot` true writes `new_pilot_marker` (hash of the current runtime config, `launch_job_id` = the new job id) before launching and passes `--pilot-subject` when given; a `submit` that is neither `pilot` nor `dry_run` returns `409 {"error": <detail>, "pilot_state": <state>}` unless the state is `done` or `waived`.
  - `_cohort_readiness_checks` appends `{"id": "pilot_done", "label": "Pilot done for this config", "ok": state in (done, waived), "blocking": True, "detail": ..., "failNote": ...}`.

- [ ] **Step 1: Write the failing tests** (reuse the `client`, `disposable_project`, `_save` fixtures from `tests/test_cohort_readiness.py`, monkeypatching the real facts and the completeness check): state endpoint for each of `not_run`, `stale` (change `hpc.partition` after the marker), `waived`; candidates endpoint output; verify passes/fails by missing-item text and refuses outside `needs_verify`; waive then state is `waived`, then a settings change makes it `stale`; `cohort_run` submit returns 409 with the state when not done, succeeds when `done` or `waived`, never refuses `dry_run` or `pilot`; a pilot run writes the marker (hash, subject, launch job id) and passes `--pilot-subject` to the command; readiness contains `pilot_done`; `/cohort/pilot_state` is in `POLLED_ENDPOINTS` (extend `tests/test_gui_idle_exit.py`); JS: `mergeChecks` places `pilot_done` in step 5.
- [ ] **Step 2: Run** the new Python tests and `npx vitest run tests_js/step_status.test.js` — expect FAIL.
- [ ] **Step 3: Implement** the routes and wiring; the `launch_status` fact reads `_cohort_jobs[marker["launch_job_id"]]["status"]` (`failed` when the stored status/returncode indicates failure, `None` if the job is not in the registry).
- [ ] **Step 4: Run** `pytest tests/test_gui_cohort_pilot_routes.py tests/test_cohort_readiness.py tests/test_gui_cohort_app_name_check.py tests/test_gui_idle_exit.py -q` and the vitest file — expect PASS; then the full Python and JS suites via `sbatch`/`srun` — expect no failures (a readiness fixture that now sees `pilot_done` red may need the test to stub the state; fix such fixtures, do not weaken the check).
- [ ] **Step 5: Commit** all changed files and add a `CHANGELOG.md` `## Unreleased` line.

### Task 5: Pilot panel (frontend)

**Files:**
- Create: `static/js/pilot_panel.js`
- Modify: `templates/index.html` (script tag after `cohort_panel.js`; a `<div id="pilotGatePanel">` in the cohort panel body above the action buttons; remove the `cohortPilot` checkbox row), `static/js/cohort_panel.js` (drop the `cohortPilot` read; Submit gating hook)
- Test: `tests_js/pilot_panel.test.js`, update `tests_js/cohort_panel.test.js`

**Interfaces:**
- Consumes: Task 4 routes; globals `lastProjectId`, `currentPipelineId`, `escapeHtml`.
- Produces: `initPilotPanel({ containerId, getParams, fetchJson, onState })` returning `{ refresh(), renderState(stateObj), loadCandidates(), submitAllowed(stateObj) }`. Renders: subject input with a `<datalist>` of candidate ids and session counts, a single-session note (informational), an overwrite warning naming `existing_pilot` before "Run pilot" proceeds (a `confirm` call), `#pilotRunBtn` ("Run pilot", posts `/cohort/run` with `command: "submit", pilot: true, pilot_subject`), the state line (`not_run | running | failed | needs_verify | done | stale | waived` with `detail`), "Verify now" shown only for `needs_verify` (posts `/cohort/pilot_verify`), "Pilot not needed for this config" (confirm, posts `/cohort/pilot_waive`). `submitAllowed(s)` is true for `done`/`waived`. While not allowed, `#cohortSubmitBtn` is disabled with `title` = the reason, unless `#cohortDryRun` is checked. Polls `/cohort/pilot_state` every 20 s and calls `window.stepBar.refresh()` after any state change.

- [ ] **Step 1: Write the failing tests** (jsdom, fake `fetchJson`): each state renders its label and detail (escaped); "Verify now" only in `needs_verify`; Run pilot sends the subject and, when `existing_pilot` is set, asks for confirmation first and sends nothing if declined; Submit disabled with the reason title for every state except `done`/`waived`, enabled by dry-run checked; waive asks confirmation; candidates fill the datalist and flag single-session subjects; a failed fetch shows an error line and leaves Submit disabled.
- [ ] **Step 2: Run** `npx vitest run tests_js/pilot_panel.test.js` — expect FAIL.
- [ ] **Step 3: Implement** the module and the template and `cohort_panel.js` edits.
- [ ] **Step 4: Run** the new test file, `tests_js/cohort_panel.test.js` and `tests_js/step_markup.test.js`, then the full JS suite — expect PASS.
- [ ] **Step 5: Commit** all changed files.

### Manual check (user, real scheduler, one subject)

Setup a cohort, choose a pilot subject, Run pilot: state goes running, then needs_verify after the finish job completes, Verify now gives done and Submit enables. Change the partition: stale and Submit disables. Waive on an old cohort (129/134 style): Submit enables until a settings change.
