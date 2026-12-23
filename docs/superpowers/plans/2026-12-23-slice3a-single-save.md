# Slice 3a: one Save button Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** One always-visible Save button that shows the number of unsaved fields and saves project (including SLURM settings) and machine settings.

**Architecture:** `static/js/save_state.js` compares each field with its value at load or last save and drives today's `projectDirty`. `static/js/save_actions.js` holds the one save path (moved out of `templates/index.html`). No backend change.

**Tech Stack:** Classic `<script src>` JS, Vitest + jsdom.

**Spec:** `docs/superpowers/specs/2026-12-23-slice3a-single-save-design.md`

## Global Constraints

- TDD; ponytail (smallest working change); no new dependencies; no backend change.
- Never run tests on the login node: `srun --partition=hpc --time=00:20:00 --mem=4G bash -c 'export PATH="$PWD/.node-runtime/bin:$PATH"; npx vitest run'`.
- Nothing is shown as saved unless it was written.
- Button text: `Save (N)` when N > 0, `Saved` and disabled at 0. With no project loaded it is never disabled and reads `Save` at 0.
- "This run" fields never count: `.runner-opt`, `#limit_pipeline_usage`, `#max_usage_percent`, `#autoScroll`, everything with id `pilot_*`, `#pilotGatePanel` contents, `#cohortDryRun`, `#cohortResume`, `#cohortStorageForceUnverified`.
- Pickers never count: `#active_pipeline_select`, `#container_app_select`, `#remote_dataset_study`, `#remote_dataset_clone_dir`, `#config_name`, `#config_folder`, `#loadProjectPath`, `#createProjectForm`, `#browserModal`, `#configModal`, and the display-only `#cohortDatasetIdDisplay`, `#machine_settings_machine_id`, `#machine_settings_resolved_engine` (`readonly` alone does not exclude: `#bids_folder` and `#output_folder` are persisted).
- Removed buttons: Save Loaded Project, Save for This Machine, Save Only, Save Settings to Project, step 2 Apply. Kept: Load Config, Discard Changes (SLURM), Apply to Runner Form, Save & Start Runner.

## Review Focus

1. Loading app options after a project load must not raise the count: a dynamic option at its unset value equals an absent one (Task 1).
2. An edit made while a save is in flight stays counted (Task 1).
3. A project whose SLURM settings were never saved shows them as unsaved on a SLURM host, and Save writes them (Tasks 1 and 3); otherwise cohort submit stays blocked with nothing to save.
4. Creating, renaming, deleting or switching a preset counts although no field differs (Task 1).
5. Switching project while a save is in flight must not mark the new project's form as saved (Task 3).

---

### Task 1: Counting module

**Files:**
- Create: `static/js/save_state.js`
- Test: `tests_js/save_state.test.js`

**Interfaces (produces, all on `window.saveState`):**
- `init({hasProject: () => bool, hpcPending: () => bool, onProjectDirty: (bool) => void})`
- `read(scope) -> Map<string,string>`; `scope` is `'project'` or `'machine'`
- `commit(scope, values, {keep} = {})`: `values` becomes the snapshot; keys for which `keep(key)` is true retain their old snapshot value. Committing `'project'` clears the marks. Calls `refresh()`.
- `commitUnlessStale(isStale) -> bool`: `commit('project', read('project'))` without clearing marks, unless `isStale()`
- `clear()`: drop project snapshot and marks. `suspend()`: drop project snapshot, keep marks. Without a snapshot only marks count.
- `markChanged(name)`; `changed(scope) -> Set<string>` (marks included in `'project'`)
- `count() -> number`: both scopes, plus 1 if `hpcPending()` and no SLURM key is in `changed('project')`
- `projectDirty() -> bool`: `changed('project').size > 0 || hpcPending()`
- `isHpcKey(key) -> bool`: `/^hpc_|^cohort_(max_concurrent|batch_size)$/`
- `withSaveCheck(result)`: same shapes as today's `stepApply.withApplyCheck` in `step_apply.js`
- `refresh()`: update `#saveBtn`, call `onProjectDirty(projectDirty())`, `window.stepBar?.refreshClient()`

**Behaviour:**
- Project roots: `#runnerForm`, `#sharedRunSection`, `#hpcRunPanel`, `#checkTab`, `#runnerPipelineSection`. Machine: ids `machine_settings_*`.
- Key: element id; else `data-flag`, plus `=value` for `.dynamic-opt-multi`. Elements with neither are ignored.
- Value: `'1'`/`'0'` for checkbox and radio, else `el.value`.
- Dynamic fields (no id) at their unset value are left out of `read`: `''`, `'0'`, and for `.dynamic-opt-bool` `'enabled'` if `data-negated="true"` else `'disabled'`.
- Step 2 ids (from `step_apply.js`): `container_folder`, `container_engine`, `container_select`, `container_docker_repo`, `container_docker_tag`, `fs_license_file`. The check is `{id: 'step2_applied', label: 'Container & tools saved', ok: false, blocking: true, failNote: 'Unsaved changes: click Save'}` when any of them is in `changed('project')`.

- [ ] **Step 1: Write the failing tests** in `tests_js/save_state.test.js`. Fixture: `#saveBtn`, a `#runnerForm` with `#jobs`, `.runner-opt#dry`, `#pilot_subject` and `#optionsContainer`, `#sharedRunSection` with `#container_select`, `#hpcRunPanel` with `#hpc_mem`, `#machine_settings_docker_repo`. `beforeEach` calls `saveState.clear()`, `init` with `hasProject: () => true`, and commits both scopes. Cases and assertions:
  - `counts an edit and uncounts an undo`: change `#jobs` → `count() === 1`, button `Save (1)`, enabled; restore → `0`, `Saved`, disabled.
  - `ignores this-run fields`: change `#dry`, `#pilot_subject` → `0`.
  - `options loaded at their unset value do not count`: add `<select class="dynamic-opt" data-flag="--a"><option value="">`, a negated `.dynamic-opt-bool` at `enabled`, an unchecked `.dynamic-opt-multi` → `0`. Set the select to `x` → `1`; check the multi box → `2`.
  - `a removed option that was set counts`: commit with `--a = x`, empty `#optionsContainer` → `1`.
  - `an edit after read stays counted`: `const v = read('project')`; change `#jobs`; `commit('project', v)` → `1`.
  - `keep retains old values`: change `#jobs` and `#hpc_mem`; `commit('project', read('project'), {keep: isHpcKey})` → `changed('project')` is exactly `{'hpc_mem'}`.
  - `marks count and survive suspend and commitUnlessStale`: `markChanged('preset'); suspend()` → `1`; `commitUnlessStale(() => false)` → `1`; `commit('project', read('project'))` → `0`.
  - `stale restore takes no snapshot`: `clear(); commitUnlessStale(() => true)`; change `#jobs` → `0`.
  - `pending SLURM settings count once`: `hpcPending: () => true` → `count() === 1` and `projectDirty()`; change `#hpc_mem` → still `1`.
  - `machine edits count but do not make the project dirty`: change the repo field → `count() === 1`, `onProjectDirty` last called with `false`.
  - `no project keeps the button usable`: `hasProject: () => false` → `Save`, enabled at 0.
  - `step 2 check only while a step 2 field is unsaved`: `withSaveCheck([])` is `[]`; change `#container_select` → one check with id `step2_applied`; also the `{checks: []}` shape.
- [ ] **Step 2: Run** `npx vitest run tests_js/save_state.test.js` (under `srun`). Expected: FAIL, script not found.
- [ ] **Step 3: Implement** `static/js/save_state.js` as an IIFE like `step_apply.js`. Comment the ceiling: `// ponytail: edits made while a project is still restoring are absorbed into the snapshot`.
- [ ] **Step 4: Run** the same command. Expected: PASS.
- [ ] **Step 5: Commit** `feat: count unsaved fields`

---

### Task 2: Wire the count into the page

**Files:**
- Modify: `templates/index.html` (`initializeProjectDirtyTracking` ~2666, `loadGlobalSettings` ~2345, `updateHpcConfigDetails` ~5367, `resetHPCSettings`, `getClientRunner` ~4799, `handleSaveAndRun` success path ~3233, script tags ~1817, step 2 Apply button ~583, `loadExistingConfig`)
- Modify: `static/js/project_loader.js` (~225, ~348, ~450, end of `applyMachineSettingsToRunnerForm`, ~1167, ~1402, ~1437)
- Modify: `static/js/step_status.js:47` (`fieldId: 'saveBtn'`)
- Delete: `static/js/step_apply.js`, `tests_js/step_apply.test.js`
- Test: `tests_js/step_markup.test.js`, `tests_js/step_apply_integration.test.js` (rename to `save_state_stepbar.test.js`)

**Interfaces:** consumes Task 1. Produces `#saveBtn` (`onclick="saveAll()"`, `saveAll` arrives in Task 3; until then wire it to `handleSaveAndRun(false)`).

**Changes:**
- Button: `<button type="button" id="saveBtn" class="btn btn-accent shadow">` in a `position:fixed; right:1rem; bottom:5rem; z-index:1030` wrapper outside the tab panels, so it shows on every tab and clears `.runner-action-bar`.
- `initializeProjectDirtyTracking`: call `saveState.init` (`hasProject: () => !!lastProjectId`, `hpcPending: () => !!lastProjectId && !isLocalTarget() && _isHpcDirty()`, `onProjectDirty: (d) => setProjectDirty(!!lastProjectId && d)`), call `saveState.refresh()` on `input`/`change` unless `suppressProjectDirtyTracking`; `beforeunload` warns on `hasUnsavedProjectChanges() || saveState.changed('machine').size`.
- Loader: `stepApply.clear()` → `saveState.suspend()` in `applyPipelineEntryToRunnerForm`, `saveState.clear()` in `applyProjectData` and project delete; `markAppliedUnlessStale` → `commitUnlessStale`; both `setProjectDirty(true)` → `saveState.markChanged('preset')`.
- `loadGlobalSettings`: after `populateMachineSettingsForm`, `commit('machine', read('machine'))`; at its end, `if (!lastProjectId) commit('project', read('project'))`. The same standalone commit after a project delete.
- `saveState.refresh()` at the end of `updateHpcConfigDetails`, `resetHPCSettings`, `applyMachineSettingsToRunnerForm`, `loadExistingConfig`.
- `handleSaveAndRun` success: replace `stepApply.markApplied()` with `saveState.commit('project', values)`, where `values = saveState.read('project')` is taken before the `fetch`.

- [ ] **Step 1: Update tests.** In `step_markup.test.js`: replace the `step2ApplyBtn` case with "one `#saveBtn`, `js/save_state.js` after `js/step_bar.js`, no `step2ApplyBtn` or `step_apply.js`"; replace the `markApplied` case with `expect(body).toMatch(/saveState\.read\('project'\)[\s\S]*fetch\('\/save_config'[\s\S]*saveState\.commit\('project'/)`. Add: `project_loader.js` contains no `stepApply` and no `setProjectDirty(true)`. In the renamed step bar test: `saveState.commit` → step 2 green; edit `#container_select` + `refresh()` → `step-red` and `.step-goto[data-field="saveBtn"]`; commit again → green.
- [ ] **Step 2: Run** `npx vitest run`. Expected: the new cases FAIL.
- [ ] **Step 3: Make the changes above.**
- [ ] **Step 4: Run** `npx vitest run`. Expected: all PASS (`undefined_schedule_calls.test.js` included).
- [ ] **Step 5: Commit** `feat: show the unsaved count on one Save button`

---

### Task 3: One save path, old buttons gone, scope tags

**Files:**
- Create: `static/js/save_actions.js`, `tests_js/save_actions.test.js`
- Modify: `templates/index.html` (move `handleSaveAndRun`, `saveMachineSettings` out; delete `saveHPCSettings`, `setHpcSaveButtonBusy`, `hpcSaveInProgress`, the `hpcSaveBtn` block ~5077; remove the five buttons; messages ~3344, ~5084, ~5633)
- Modify: `static/js/project_loader.js` (delete `saveCurrentProjectFromProjectsTab`), `static/js/hpc_settings.js` (`options.onError(message)` on every refusal)
- Test: `tests_js/step_markup.test.js`, `tests_js/hpc_settings.test.js`

**Interfaces:**
- Consumes: Task 1 and `getHpcSettingsFromForm({silent, onError})`, `_parseHpcEnvironmentInput(text) -> {ok, error}`.
- Produces: `handleSaveAndRun(shouldRun) -> Promise<bool>` (unchanged name), `saveMachineSettings() -> Promise<bool>`, `saveAll() -> Promise<void>`.

**Behaviour:**
- `saveAll`: ignore a second click while running. Run the project save if `saveState.projectDirty()`, or if no project is loaded and `changed('machine')` is empty. Then `saveMachineSettings()` if `changed('machine').size`. A failed project save does not stop the machine save.
- `handleSaveAndRun`:
  - `missingRequired` / `missingReconSpec` refuse only when `shouldRun`.
  - `slurmTouched` = a project is loaded and (some `changed('project')` key passes `isHpcKey`, or SLURM settings are pending: `saveState.projectDirty` inputs from Task 2's `hpcPending`, i.e. `!isLocalTarget() && _isHpcDirty()`).
  - If `slurmTouched` and the environment JSON does not parse: show its error, post nothing, return `false`.
  - If `slurmTouched`, read `getHpcSettingsFromForm({silent: true, onError})`. When valid: before `syncActivePipelineFromForm()`, apply the preset to the adapter checkboxes (`fastsurfer_bids`/`fastsurfer` → `#fastsurfer_longitudinal` checked/unchecked, `freesurfer_bids`/`freesurfer` → `#freesurfer_bids_longitudinal`), and send it as `config.hpc`. Otherwise send the saved `hpc`, commit with `{keep: saveState.isHpcKey}`, and end with `showStatus('Saved, except the SLURM settings: <reason>', true)`; still return `true`.
  - Take `activeProjectLoadToken` before the `fetch`; if it changed when the response arrives, report the save and leave the form state and snapshot alone.
- `saveMachineSettings`: on success reload as today (`loadGlobalSettings` commits) and return `true`; on failure `false`, no commit.
- Markup: remove the buttons; `#saveBtn` calls `saveAll()`. Messages that name "Save Only" or "Save HPC settings" say "Save". `#hpcDiscardBtn` stays.
- Scope tags: `<span class="badge text-bg-light scope-tag">machine|project|this run</span>` on the machine settings card (`machine`), the pipeline preset, Step 2 and SLURM settings headings (`project`), and the run options, pilot and cohort dry-run/resume groups (`this run`).

- [ ] **Step 1: Write the failing tests** in `tests_js/save_actions.test.js`: load `save_state.js`, `hpc_settings.js`, `pipeline_form_sync.js` helpers only as needed, then `save_actions.js`; stub `syncActivePipelineFromForm`, `showStatus`, `fetch`, `isLocalTarget`, `_isHpcDirty`, `loadGlobalSettings` and the page globals on `window` (use `executionParamsFixtureHtml()` from `helpers/domFixture.js` for field ids). Cases:
  - `edited SLURM settings are posted`: set `#hpc_mem` to `64G`, `saveAll()` → `/save_config` body has `config.hpc.mem === '64G'`, count `0`.
  - `pending unsaved SLURM settings are posted without an edit`: `_isHpcDirty` true → body `config.hpc` equals the form settings.
  - `untouched SLURM keeps the saved values`: saved `{mem: '8G'}`, edit `#jobs` only → `config.hpc.mem === '8G'`.
  - `malformed SLURM saves the rest and stays counted`: `#hpc_mem` = `32x`, edit `#jobs` → posted with saved `hpc`, `count() === 1`, status mentions `Memory`.
  - `broken environment JSON saves nothing`: → `fetch` not called with `/save_config`, count unchanged.
  - `missing required options do not block Save but block Start`: stub returns `missingRequired: ['--x']` → `saveAll` posts; `handleSaveAndRun(true)` returns `false`.
  - `machine settings only when changed`: edit `#jobs` → no `/global_settings` POST; edit `#machine_settings_docker_repo` only → one POST, no `/save_config`.
  - `failed part stays counted`: `/save_config` answers `{error: 'no'}`, both scopes edited → machine saved, count `1`.
  - `response for a project left behind commits nothing`: change `activeProjectLoadToken` inside the `fetch` stub → count unchanged.
  - `FreeSurfer preset sets the adapter before the sync`: `#hpc_preset` = `freesurfer_bids` → the sync stub sees `#freesurfer_bids_longitudinal` checked.
  - In `step_markup.test.js`: none of `saveCurrentProjectFromProjectsTab`, `saveHPCSettings`, `hpcSaveBtn`, `>Save Only<`, `Save for This Machine`, `onclick="saveMachineSettings` appears; `onclick="saveAll()"` and `onclick="handleSaveAndRun(true)"` each once; `scope-tag` appears with all three texts. Drop `hpcSaveBtn` from the SLURM ids case.
  - In `hpc_settings.test.js`: empty partition calls `onError` with `'Partition is required.'`.
- [ ] **Step 2: Run** `npx vitest run`. Expected: the new cases FAIL.
- [ ] **Step 3: Implement.** Move the two functions unchanged first, then apply the behaviour above.
- [ ] **Step 4: Run** `npx vitest run`, then `python3 -m pytest tests/` (both under `srun`, pytest with the `uv run` line used in this repo: `~/.local/bin/uv run --no-project --with pytest --with pytest-cov --with flask --with waitress --with requests python -m pytest tests/`). Expected: Vitest all PASS; pytest only the two known `test_removal_script_*` failures.
- [ ] **Step 5: Commit** `feat: save everything with one button`
