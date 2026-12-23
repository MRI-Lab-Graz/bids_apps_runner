# Slice 2c: Setup Checks Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** Cohort Setup fails loudly, checks the server before writing to it, and leaves a marker the page reads tomorrow.

**Architecture:** All checking lives in the shell path (`submit_bids_cohort.sh setup`), so command line and GUI share it; the server check is one standalone script piped over SSH. `/cohort/readiness` reads the marker and the existing step-5 badge shows it.

**Tech Stack:** bash, pytest (real git, stand-in `ssh`/`datalad`), Flask, classic `<script>` JS, Vitest.

**Spec:** `docs/superpowers/specs/2026-12-23-slice2c-setup-checks-design.md`

## Global Constraints

- TDD. Study-agnostic: no study ids, paths or sizes in code.
- Login node: run nothing heavy. From the worktree root:
  - Python: `srun --partition=hpc --time=00:20:00 --mem=4G ~/.local/bin/uv run --no-project --with pytest --with pytest-cov --with flask --with waitress --with requests python -m pytest tests/`
  - JS: `srun --partition=hpc --time=00:10:00 --mem=4G bash -c 'export PATH="$PWD/.node-runtime/bin:$PATH"; npx vitest run'` (symlink `node_modules`, `.node-runtime` from the main checkout; never commit them).
  - `/tmp` is node-local: keep worktrees under the home filesystem.
- Coverage gate 80%. Two `test_removal_script_*` failures in `test_check_derivatives_conflicts.py` pre-exist.
- A hook refuses Bash text containing some tool names; search and edit such content with Read/Edit/Write.
- On the server: only ref/index commands on the study repo (`symbolic-ref`, `diff-index --cached`), never `git status`. Install nothing.
- Marker: `<output clone>/.git/prism_setup_done`, line 1 ISO date, line 2 output URL.
- Commit trailer: `Co-Authored-By: Claude Sonnet 5.6 <noreply@anthropic.com>`.

## Review Focus

- One of several datasets fails: the others still set up, and the exit status is non-zero (Task 1).
- A re-run that fails after an earlier success must not leave the old marker (Task 1).
- Dry run: no SSH, no marker written or removed (Task 1).
- Study path that is not a git repo (first-ever setup, unusual layout): warn, do not block (Task 2).
- Output URL changed after Setup: the badge must not stay green (Task 3).

---

### Task 1: Truthful exit status and the marker

**Files:**
- Modify: `scripts/submit_bids_cohort.sh` (`cmd_setup`)
- Test: `tests/test_cohort_setup_run.py` (new)

**Interfaces:**
- Produces: `setup` exits 1 if any dataset failed; marker as in Global Constraints. Test fixture `run_setup(datasets, *args, env=None) -> CompletedProcess`, reused by Task 2.

The test runs the real script: copy `scripts/` to `tmp_path` (the script prepends a repo venv to `PATH` when present), put stand-ins on `PATH`, set `CLUSTER_CONFIG` to a missing file.
- `ssh <host> <cmd…>`: `exec bash -c "$*"` (stdin passes through), appending `<host> $*` to a log.
- `datalad clone <url> <dir>`: fail if `<url>` contains `BROKEN`; else `git init` + `mkdir <dir>/.datalad` + one commit. `datalad create <dir>`: same without the URL check. `datalad --version`: print `datalad 0.0`.
- Config: `output_url_template` = `ssh://fakehost<tmp>/server/{dataset_id}/derivatives/app`; input template a local path with `{dataset_id}`; the study repo `<tmp>/server/<ds>` is a real git repo on `master` with one commit.

- [ ] **Step 1: Write failing tests**

```python
def test_success_writes_marker(run_setup, marker, url):
    assert run_setup(["a"]).returncode == 0
    assert marker("a").read_text().splitlines()[1] == url("a")

def test_one_failure_exits_nonzero_and_others_complete(run_setup, marker):
    assert run_setup(["BROKEN", "b"]).returncode == 1
    assert marker("b").exists() and not marker("BROKEN").exists()

def test_failed_rerun_removes_the_old_marker(run_setup, marker, break_server):
    run_setup(["a"])
    break_server("a")          # make the server-side create fail
    assert run_setup(["a"]).returncode == 1
    assert not marker("a").exists()

def test_dry_run_touches_nothing(run_setup, marker, ssh_log):
    run_setup(["a"]); before = marker("a").read_text(); n = len(ssh_log())
    run_setup(["a"], "--dry-run")
    assert marker("a").read_text() == before and len(ssh_log()) == n
```

`break_server` removes `.datalad` from the server output dataset and makes `datalad create` fail (env flag read by the stand-in).

- [ ] **Step 2: Run** `... pytest tests/test_cohort_setup_run.py --no-cov` → fails (exit 0 on failure, no marker).
- [ ] **Step 3: Implement** in `cmd_setup`: `run rm -f` the marker as soon as `output_clone` is resolved; write it just before "Setup complete" unless `$DRY_RUN`; end with `return 1` when `failed > 0`.
- [ ] **Step 4: Run** the full Python suite → pass apart from the two known failures.
- [ ] **Step 5: Commit** `fix: cohort setup exits non-zero on failure and records success`

### Task 2: Server precheck

**Files:**
- Create: `scripts/setup_precheck_remote.sh`
- Modify: `scripts/submit_bids_cohort.sh` (`cmd_setup`)
- Test: `tests/test_setup_precheck.py`, `tests/test_cohort_setup_run.py`

**Interfaces:**
- Consumes: Task 1's `run_setup` fixture.
- Produces: `bash setup_precheck_remote.sh <study_path> [remote_bin]`; exit 0 = go; exit 1 with one `PRECHECK: <problem>. Fix: <action>` line per problem on stderr. `remote_bin` is last because SSH drops empty arguments.

Behaviour:
- `datalad create` in a `mktemp -d`; the directory is removed on exit (`trap`; `chmod -R u+w` first).
- If `<study_path>` is a git work tree: refuse when HEAD is detached, HEAD is `derivatives`, `git diff-index --cached --quiet HEAD` fails, or `.git/index.lock` exists. If it is not, print a note and continue.
- Changes nothing in `<study_path>`.

- [ ] **Step 1: Write failing tests** in `test_setup_precheck.py`, running the script on real temporary repos:

```python
@pytest.mark.parametrize("state,needle", [
    ("derivatives_branch", "derivatives"), ("detached", "detached"),
    ("staged", "staged"), ("index_lock", "index.lock")])
def test_refuses_bad_study_repo(study, precheck, state, needle):
    study.make(state); r = precheck(study.path)
    assert r.returncode == 1 and needle in r.stderr and "Fix:" in r.stderr

def test_clean_repo_passes_and_leaves_no_temp_dir(study, precheck, tmpdir_env):
    assert precheck(study.path).returncode == 0
    assert list(tmpdir_env.iterdir()) == []

def test_unstaged_edit_does_not_block(study, precheck): ...   # returncode == 0
def test_path_that_is_not_a_repo_warns_only(tmp_path, precheck): ...  # returncode == 0
def test_broken_datalad_is_reported(study, precheck, failing_datalad): ...  # 1, "datalad" in stderr
def test_remote_bin_is_used(study, precheck, tmp_path): ...  # a datalad only in <dir> is found when passed as $2
```

In `test_cohort_setup_run.py`: with the study repo of `a` holding a staged file, `run_setup(["a","b"])` exits 1, the server output dataset of `a` was never created, `b` has its marker, and the study repo of `a` is still on `master` with the file staged.

- [ ] **Step 2: Run** → fails (script missing).
- [ ] **Step 3: Implement.** In `cmd_setup`, move the `reg_host`/`reg_path` block above the create step, then `run ssh "$reg_host" bash -s -- "$reg_path" "$REMOTE_BIN" < "${SCRIPT_DIR}/setup_precheck_remote.sh"`; also run it on `$ssh_host` when that differs from `$reg_host`. Failure: `warn`, count, `continue`.
- [ ] **Step 4: Run** the full Python suite → pass.
- [ ] **Step 5: Commit** `feat: check the server before cohort setup writes to it`

### Task 3: Lasting Setup badge

**Files:**
- Modify: `gui/gui_cohort_routes.py` (`_cohort_readiness_checks`), `static/js/step5_flow.js`, `static/js/step_status.js` (`CHECK_TABLE`)
- Test: `tests/test_cohort_readiness.py`, `tests_js/step5_flow.test.js`, `tests_js/step_status.test.js`

**Interfaces:**
- Consumes: the marker.
- Produces: readiness check `{id: "setup_done", label: "Cohort setup done", ok, blocking: False, detail}`, added wherever `cohort_cfg` is derived; `ok` iff the marker in `cohort_cfg["paths"]["output_dir"]/.git` exists and its line 2 equals `cohort_cfg["datalad"]["output_url_template"]` with `{dataset_id}` replaced by `cohort_cfg["datasets"][0]` (the id string, or its `"id"`). An unreadable marker is `ok: False`, never an error. `detail`: `Set up <date>.` or `Run Setup.`
- `substepStates` takes `setupMarker: true | false | undefined`; `CHECK_TABLE.setup_done = { step: 5, fieldId: 'cohortSetupBtn' }`.

Setup badge order: a job `running`/`failed`/`cancelled` in this session → as today; else marker `true` → green `done`; else a `completed` job → green `done`; else marker `false` → grey `not done`; else grey `not run this session`.

- [ ] **Step 1: Write failing tests.** Python (reuse the passing-project setup in `test_cohort_readiness.py`): no marker → `ok is False`; matching marker → `True`; marker with another URL → `False`; the check is not blocking. JS:

```js
it.each([
    [null, true, 'green', 'done'],
    [null, false, 'grey', 'not done'],
    [null, undefined, 'grey', 'not run this session'],
    [{ command: 'setup', status: 'failed' }, true, 'red', 'failed'],
    [{ command: 'setup', status: 'running' }, true, 'grey', 'running'],
])('setup badge %#', (setupJob, setupMarker, state, note) => {
    expect(substepStates({ setupJob, setupMarker })[0]).toEqual({ id: 'setup', state, note });
});
it('reads the marker from readiness, per project', () => {
    flow.setReadiness({ ready: false, checks: [{ id: 'setup_done', ok: true, blocking: false }] }, params);
    expect(badge('setup').textContent).toBe('done');
    params = { project_id: 'b', pipeline_id: 'p' }; flow.refresh();
    expect(badge('setup').textContent).toBe('not run this session');
});
```

`step_status.test.js`: a failing `setup_done` from `serverCohort` lands in step 5 and does not make it red.

- [ ] **Step 2: Run** → fails.
- [ ] **Step 3: Implement.**
- [ ] **Step 4: Run** both suites → pass, coverage ≥ 80%.
- [ ] **Step 5: Commit** `feat: keep the Setup badge after a restart`

---

## Manual check (user)

Run Setup on a study that is already set up (it is idempotent): the badge turns green and stays after a GUI restart. Nothing has run this against the real server.
