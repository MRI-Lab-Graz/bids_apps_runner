# Slice 2b: Step 5 Layout Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** On a SLURM host the Run App page reads top to bottom: Step 4 resources, then Step 5 Setup → Pilot → Submit → Status, with the single-job path removed.

**Architecture:** `/global_settings` reports `execution_target`; a small module applies it to the page. The four single-job routes and their UI are deleted. A pure `substepStates` function plus a thin controller drive four badges in the existing cohort card. Existing element ids stay so existing JS keeps working.

**Tech Stack:** Flask, classic `<script>` JS (no modules), Bootstrap, pytest, Vitest + jsdom.

**Spec:** `docs/superpowers/specs/2026-12-17-slice2b-step5-layout-design.md`

## Global Constraints

- TDD: failing test first. Use the `ponytail` and `superpowers` skills.
- Nothing heavy on the login node. Run from the worktree root:
  - Python: `srun --partition=hpc --time=00:20:00 --mem=4G ~/.local/bin/uv run --no-project --with pytest --with pytest-cov --with flask --with waitress --with requests python -m pytest tests/`
  - JS: `srun --partition=hpc --time=00:10:00 --mem=4G bash -c 'export PATH="$PWD/.node-runtime/bin:$PATH"; npx vitest run'` (symlink `node_modules` and `.node-runtime` from the main checkout into the worktree if missing).
- Coverage gate 80%. New JS goes in `static/js/*.js` with `tests_js/*.test.js`; do not grow the inline script beyond wiring lines.
- A login-node hook refuses Bash text containing certain tool names; search and edit such content with Read/Edit/Write. Never run git on `/cl_tmp` paths.
- `prism_hpc.py`, the CLI, `/check_hpc_environment`, the 409 refusal and the `execute_local()` guard stay.
- Runner Overrides and Resource Controls stay in the Local panel.
- Commit trailer: `Co-Authored-By: Claude Sonnet 5.5 <noreply@anthropic.com>`.

## Review Focus

- Switching project or pipeline: the Setup/Status badges must not show the previous project's job (Task 5).
- A dry-run Setup must not turn Setup green (Task 5).
- Cancelling a Setup job (reported as command `cancel`) must not leave Setup stuck on "running" (Task 5).
- `/global_settings` failing or lacking `execution_target`: the page keeps both modes usable (Task 3).
- A stored `runMode` that contradicts the host (`local` on SLURM, `hpc` without) is overridden, also when the page's run-mode restore runs afterwards (Task 3).

---

### Task 1: Backend: execution target, delete single-job routes

**Files:**
- Modify: `gui/gui_system_routes.py` (`get_global_settings`)
- Modify: `gui/gui_run_routes.py` (delete `generate_hpc_script`, `submit_hpc_job`, `get_hpc_job_status`, `get_hpc_job_log`: from line ~967 to the end of the last one, plus any import or helper only they used)
- Test: `tests/test_slice2b_backend.py` (copy the `client` fixture from `tests/test_gui_node_routes.py`)

**Interfaces:**
- Produces: `GET /global_settings` → `"execution_target": "slurm" | "local"` ("slurm" iff `shutil.which("sbatch")`).

- [ ] **Step 1: Write failing tests**

```python
@pytest.mark.parametrize("sbatch,target", [("/usr/bin/sbatch", "slurm"), (None, "local")])
def test_execution_target(client, monkeypatch, sbatch, target):
    monkeypatch.setattr(shutil, "which", lambda name, *a, **k: sbatch if name == "sbatch" else None)
    assert client.get("/global_settings").get_json()["execution_target"] == target

@pytest.mark.parametrize("path", ["/generate_hpc_script", "/submit_hpc_job",
                                  "/get_hpc_job_status", "/get_hpc_job_log"])
def test_single_job_routes_gone(client, path):
    assert client.post(path, json={}).status_code == 404
```

- [ ] **Step 2: Run** `... pytest tests/test_slice2b_backend.py --no-cov` → all 6 fail.
- [ ] **Step 3: Implement** the field and delete the routes.
- [ ] **Step 4: Run the full Python suite** → pass, coverage ≥ 80%.
- [ ] **Step 5: Commit** `feat: report execution_target, remove single-job HPC routes`

### Task 2: Remove the single-job UI

**Files:**
- Modify: `templates/index.html`
  - Markup: from the header `Step 5 · Preview &amp; Submit` through the end of `#hpcJobLogPanel` (keep the enclosing card's closing tags and "Console Output").
  - JS: `_generateHpcScript`, `toggleHPCPreview`, `submitHPCJob`, `_hpcSubmitInProgress`, `_pollHpcJobStatus`, `_hpcCurrentJobId`, `_hpcCurrentLogPattern`, `fetchHpcJobLog`, `refreshHpcJobLog`, the `hpcPreviewBtn` block in `updateHpcPreflightPanel`, and `hpcCurrentScript` / `hpcCurrentJobId` / `hpcTrackedJobs` if nothing else reads them. Keep `_requireSavedProjectForHpc`, `logHPC`, `clearHPCLog`.
- Modify: `docs/HPC_GUI_TECHNICAL.md`, `docs/GUI_HPC_INTEGRATION.md` (one line under the title: "**Retired (2026-12):** the single-job routes and UI described here were removed; use the BIDS App Cohort panel.")
- Test: `tests_js/step_markup.test.js`

- [ ] **Step 1: Write failing test** in `step_markup.test.js`; also remove `'Preview & Submit'` from `MAP` and change the header count 10 → 9.

```js
it('has no single-job submit path left', () => {
    for (const s of ['hpcSubmitBtn', 'hpcPreviewBtn', 'hpcJobLogPanel', 'submitHPCJob', 'toggleHPCPreview',
        'generate_hpc_script', 'submit_hpc_job', 'get_hpc_job_status', 'get_hpc_job_log']) {
        expect(html, s).not.toContain(s);
    }
});
```

- [ ] **Step 2: Run** vitest → fails.
- [ ] **Step 3: Delete** the markup and JS, add the doc notes.
- [ ] **Step 4: Run** the full JS suite → pass. Also search `gui/`, `scripts/`, `static/` and `prism_app_runner.py` for the four route names → no hits.
- [ ] **Step 5: Commit** `feat: remove single-job Preview & Submit UI`

### Task 3: Apply the execution target

**Files:**
- Create: `static/js/execution_target.js`, `tests_js/execution_target.test.js`
- Modify: `templates/index.html`: wrap the intro `<p>` under "Step 5 · Execution" and `.run-mode-toggle-bar` in `<div id="runModeChooser">`; add the script tag after `gui_node_mode.js`; in `loadGlobalSettings` call `applyExecutionTarget(data.execution_target)` after `applyGuiNodeMode`.

**Interfaces:**
- Consumes: Task 1's `execution_target`; inline `switchRunMode('local'|'hpc')` (already shows/hides the two panels and stores the mode).
- Produces: `window.applyExecutionTarget(target)`.

- [ ] **Step 1: Write failing tests** (stub `window.switchRunMode` with `vi.fn()`; fixture is `<div id="runModeChooser"></div>`)

```js
it.each([['slurm', 'hpc'], ['local', 'local']])('%s forces %s and hides the chooser', (target, mode) => {
    applyExecutionTarget(target);
    expect(window.switchRunMode).toHaveBeenCalledWith(mode);
    expect(document.getElementById('runModeChooser').classList.contains('d-none')).toBe(true);
});
it.each([undefined, '', 'other'])('%s leaves the page alone', (target) => {
    applyExecutionTarget(target);
    expect(window.switchRunMode).not.toHaveBeenCalled();
    expect(document.getElementById('runModeChooser').classList.contains('d-none')).toBe(false);
});
it('does not throw without the chooser or switchRunMode', () => {
    document.body.innerHTML = ''; delete window.switchRunMode;
    expect(() => applyExecutionTarget('slurm')).not.toThrow();
});
```

- [ ] **Step 2: Run** → fails (no such file).
- [ ] **Step 3: Implement** `applyExecutionTarget(target)`. The override survives the later restore because `switchRunMode` sets `_currentRunMode`; keep it that way.
- [ ] **Step 4: Run** full JS suite → pass.
- [ ] **Step 5: Commit** `feat: show only the execution mode the host supports`

### Task 4: Page order and cohort card

**Files:**
- Modify: `templates/index.html`, `tests_js/step_markup.test.js`

**Interfaces:**
- Produces, for Task 5: `<span class="badge" data-substep="setup|pilot|submit|status">` and `<div id="step5Recap" class="small text-muted mb-2"></div>`.

Target layout:
1. Remove the header "Step 5 · Execution" from `#runnerCardBody` (on SLURM it would fold everything below it). Put the same header as the first child of `#localRunPanel`.
2. In `#hpcRunPanel`, after the preflight/environment/no-project blocks: header `<div class="section-header" data-step="4">Step 4 · Resources (SLURM)</div>`, then `#hpcConfigEditor` (moved up, unchanged inside).
3. Then header `<div class="section-header" data-step="5">Step 5 · Cohort run</div>`, `#step5Recap`, and the cohort card. Do not call `buildSectionAccordion` on `#hpcRunPanel`.
4. Cohort card expanded: `#cohortPanelBody` without `display:none`, `#cohortPanelIcon` rotated 180deg.
5. Card body in four blocks, each with a small heading and its badge:
   - **Setup:** dataset, max concurrent, batch size, dry run, resume, preview config, `#cohortReadinessPanel`, `#cohortSetupBtn`.
   - **Pilot:** `#pilotGatePanel`.
   - **Submit:** `#cohortSubmitBtn`, `#cohortSubmitSubregionsBtn` and its status text.
   - **Status:** `#cohortStatusBtn`, `#cohortCancelBtn`, `#cohortStatusBadge`, a new button "Check local storage" (`onclick="checkCohortStorageSync()"`), `#cohortStoragePanel`.
6. Button labels lose "1." "2." "3.". The card's intro text no longer mentions single-job execution.

The storage check used to run when the card was opened. Do **not** run it automatically now: it dispatches repository checks to a compute node, which can hang on some datasets. The button replaces that.

- [ ] **Step 1: Write failing tests**; in `MAP` add `'Resources (SLURM)': 4` and `'Cohort run': 5`, header count 9 → 11.

```js
const precedes = (a, b) => !!(a.compareDocumentPosition(b) & 4);
const q = (s) => doc.querySelector(s);
it('orders resources, then setup, pilot, submit, status', () => {
    const order = ['#hpcConfigEditor', '#step5Recap', '[data-substep="setup"]', '#cohortSetupBtn',
        '[data-substep="pilot"]', '#pilotGatePanel', '[data-substep="submit"]', '#cohortSubmitBtn',
        '[data-substep="status"]', '#cohortStatusBtn'].map(q);
    order.slice(1).forEach((el, i) => expect(precedes(order[i], el), el.outerHTML).toBe(true));
});
it('keeps the SLURM settings ids and opens the cohort card', () => {
    for (const id of ['hpc_partition', 'hpc_time', 'hpc_mem', 'hpc_cpus', 'hpcSaveBtn']) expect(q('#' + id)).not.toBeNull();
    expect(q('#cohortPanelBody').getAttribute('style') || '').not.toContain('display:none');
});
it('has no section header that can fold the HPC flow', () => {
    expect(doc.querySelectorAll('#runnerCardBody > .section-header')).toHaveLength(0);
});
```

- [ ] **Step 2: Run** → fails.
- [ ] **Step 3: Move the markup.** Check tag balance: `#hpcRunPanel` and `#localRunPanel` must still be siblings.
- [ ] **Step 4: Run** full JS suite → pass.
- [ ] **Step 5: Commit** `feat: resources before a four-substep cohort card`

### Task 5: Substep badges and recap

**Files:**
- Create: `static/js/step5_flow.js`, `tests_js/step5_flow.test.js`
- Modify: `static/js/cohort_panel.js` (`_cohortSetBusy` when busy → `window.step5Flow?.jobStarted(command, {dryRun})`, `dryRun` from `#cohortDryRun`; `_cohortSetDone` → `window.step5Flow?.jobDone(status)`)
- Modify: `templates/index.html`: script tag before `pilot_panel.js`; create `window.step5Flow` before the pilot panel; pilot `onState` → `setPilot`; `cohortReadiness` `onData(d, p)` → `setReadiness(d, p)`, `onError(p)` → `setReadiness(null, p)`; `updateHpcPreflightPanel` calls `window.step5Flow?.refresh()`.

**Interfaces:**
- Consumes: Task 4's `data-substep` spans and `#step5Recap`; pilot state `{state, detail}` or `null`; readiness `{ready, checks:[{label, ok, blocking}]}`.
- Produces:
  - `substepStates({pilot, submitGate, setupJob, statusJob}) -> [{id, state: 'green'|'red'|'grey', note}]`, ids in order `setup, pilot, submit, status`; `submitGate` is `{allowed, reason}|null`; a job is `{command, status}|null`.
  - `initStep5Flow({getParams}) -> {setPilot(s), setReadiness(data, params), jobStarted(command, {dryRun}), jobDone(status), refresh()}`; `getParams() -> {project_id, pipeline_id}`.

State table:

| substep | input | state | note |
|---|---|---|---|
| setup | null | grey | not run this session |
| setup | running / cancelled | grey | running / cancelled |
| setup | completed | green | done |
| setup | failed | red | failed |
| pilot | null | grey | unknown |
| pilot | done, waived | green | state name |
| pilot | failed, stale | red | state name |
| pilot | any other | grey | state name |
| submit | null | grey | unknown |
| submit | allowed / not | green / red | ready / reason |
| status | null | grey | idle |
| status | running / cancelled | grey | `<command> <status>` |
| status | completed / failed | green / red | `<command> <status>` |

Controller rules:
- Jobs are stored per `project_id|pipeline_id`, captured at `jobStarted`; `jobDone` applies to that job even if the user has switched since, and ignores the done command name.
- Setup job = last `setup` job that was not a dry run. Status job = last job of any kind.
- `submitGate` is null unless both pilot and readiness (for the current key) are known. Allowed = `readiness.ready` and (pilot is `done`/`waived`, or `#cohortDryRun` is checked). Reason = first blocking failed readiness label, else `pilot.detail`, else `Pilot gate: <state>`.
- Render: badge class `badge bg-success|bg-danger|bg-secondary`, text = note (`textContent`, never `innerHTML`). Recap: `partition X · time Y · mem Z · CPUs N` from `#hpc_partition`, `#hpc_time`, `#hpc_mem`, `#hpc_cpus`, `–` when empty; also re-rendered on `input` of those fields and `change` of `#cohortDryRun`.

- [ ] **Step 1: Write failing tests.** A table test over `substepStates` covering every row above, and controller tests with this fixture: four `data-substep` spans, `#step5Recap`, the four hpc inputs, `#cohortDryRun`; `let params = {project_id: 'a', pipeline_id: 'p'}`; `badge = (id) => document.querySelector(`[data-substep="${id}"]`)`.

```js
it('keeps jobs per project', () => {
    flow.jobStarted('setup', {}); flow.jobDone('completed');
    expect(badge('setup').textContent).toBe('done');
    params = { project_id: 'b', pipeline_id: 'p' }; flow.refresh();
    expect(badge('setup').textContent).toBe('not run this session');
    expect(badge('status').textContent).toBe('idle');
});
it('ignores a dry-run setup for the Setup badge', () => {
    flow.jobStarted('setup', { dryRun: true }); flow.jobDone('completed');
    expect(badge('setup').textContent).toBe('not run this session');
    expect(badge('status').textContent).toBe('setup completed');
});
it('resolves a cancelled setup', () => {
    flow.jobStarted('setup', {}); flow.jobDone('cancelled');
    expect(badge('setup').textContent).toBe('cancelled');
});
it('drops readiness that belongs to another project', () => {
    flow.setPilot({ state: 'done' });
    flow.setReadiness({ ready: true, checks: [] }, { project_id: 'zzz', pipeline_id: 'p' });
    expect(badge('submit').textContent).toBe('unknown');
});
it('shows the blocking readiness reason', () => {
    flow.setPilot({ state: 'done' });
    flow.setReadiness({ ready: false, checks: [{ label: 'HPC partition', ok: false, blocking: true }] }, params);
    expect(badge('submit').textContent).toBe('HPC partition');
    expect(badge('submit').className).toContain('bg-danger');
});
it('recaps resources', () => {
    document.getElementById('hpc_partition').value = 'hpc'; flow.refresh();
    expect(document.getElementById('step5Recap').textContent).toBe('partition hpc · time – · mem – · CPUs –');
});
```

Add to `tests_js/cohort_panel.test.js`: `cohortTrackJob('1', 'setup')` calls `window.step5Flow.jobStarted('setup', {dryRun: false})`, and `_cohortSetDone('failed', 'setup')` calls `jobDone('failed')` (spy object; fake timers).

- [ ] **Step 2: Run** → fails.
- [ ] **Step 3: Implement** and wire.
- [ ] **Step 4: Run** both full suites → pass, coverage ≥ 80%.
- [ ] **Step 5: Commit** `feat: substep status badges and resource recap in step 5`

---

## Manual check (user, on the cluster GUI)

Load a project; the order is Resources → Setup → Pilot → Submit → Status with no Local/HPC toggle. Save SLURM settings and see the recap follow. Run Setup and watch its badge. Click "Check local storage".
