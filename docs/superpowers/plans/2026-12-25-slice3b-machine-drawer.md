# Slice 3b: machine drawer and per-user server folder Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** Machine settings open as a drawer from any tab, hold each user's DataLad folder on the server with a Check button, and apply on every cluster node.

**Architecture:** New `gui/gui_machine_settings.py` owns the machine key, the value validation and the check route. `submit_bids_cohort.sh` reads the user's folder from `PRISM_REMOTE_BIN`. The settings markup moves into a Bootstrap offcanvas; its JS moves to `static/js/machine_settings.js`.

**Tech Stack:** Flask, bash, classic `<script src>` JS, Bootstrap 5.3 (already loaded), pytest, Vitest + jsdom.

**Spec:** `docs/superpowers/specs/2026-12-25-slice3b-machine-drawer-design.md`

## Global Constraints

- TDD; ponytail (smallest working change); no new dependencies.
- The app never installs, creates or changes anything on the server.
- Setting key `server_datalad_bin`; accepted values: empty, or match `^/[A-Za-z0-9._/-]*$`.
- Precedence: study config `datalad.remote_bin`, then `PRISM_REMOTE_BIN`, then `cluster.json`.
- No study ids or personal paths in code, tests or UI text.
- Never run tests on the login node:
  - Python: `srun --partition=hpc --time=00:15:00 --mem=4G $HOME/.local/bin/uv run --no-project --with pytest --with pytest-cov --with flask --with waitress --with requests python -m pytest <files>` (add `--no-cov` for single files)
  - JS: `srun --partition=hpc --time=00:10:00 --mem=4G bash -c 'export PATH="$PWD/.node-runtime/bin:$PATH"; npx vitest run <files>'`
- Two `test_removal_script_*` failures in `tests/test_check_derivatives_conflicts.py` predate this work.
- Before editing `scripts/submit_bids_cohort.sh`, run `squeue -u "$USER"`; running jobs execute it from the repo. It also has uncommitted changes that are not part of this work: keep them out of every commit (work in a worktree from `HEAD`, and check before merging).

## Review Focus

1. A wrong folder must fail the check even though the server has its own `datalad` (Task 2).
2. An unreachable server or a password prompt must end with a message, not hang (Task 3).
3. A value with a quote, space or `;` must be refused, also when it was typed into the settings file by hand (Task 1).
4. Settings saved under a login-node name must show on a compute node, and keys the form does not send (`remote_container_path`) must survive the next save (Task 1).
5. The folder browser and status messages must appear above the open drawer (Task 4).

---

### Task 1: One settings key per cluster, and the new setting

**Files:**
- Create: `gui/gui_machine_settings.py`
- Modify: `prism_app_runner.py` (`_current_machine_id`, `_sanitize_machine_settings`, `_get_effective_machine_settings`, `_default_machine_settings`), `gui/gui_system_routes.py:186-253`
- Test: `tests/test_gui_machine_settings.py`

**Interfaces (produces):**
- `machine_id(system: str, host: str, on_slurm: bool) -> str`: `"slurm"` if `on_slurm`, else today's `f"{system}:{host}"` form
- `machine_overrides(doc: dict, key: str) -> dict`: `doc["machines"][key]` if present; else, only for `"slurm"`, all `linux:*` entries merged in file order (later wins); else `{}`
- `valid_server_bin(value: str) -> bool`
- Setting `server_datalad_bin`, default `""`

**Behaviour:**
- `on_slurm` = `shutil.which("sbatch") is not None or gui_on_node()`.
- `_sanitize_machine_settings` keeps `server_datalad_bin` only when valid.
- `POST /global_settings` with an invalid value: 400, `{"error": "DataLad folder on the server must be an absolute path of letters, digits, . _ - /"}`, nothing written.
- Machine-scope save stores `{**machine_overrides(doc, key), **cleaned}`. GET `machine_override` and the effective settings use `machine_overrides`.

- [ ] **Step 1: Write the failing tests**
  - `test_slurm_hosts_share_one_key`: `machine_id("Linux", "a.example", True) == machine_id("Linux", "b.example", True) == "slurm"`; `machine_id("Linux", "A.example", False) == "linux:a.example"`.
  - `test_slurm_falls_back_to_per_host_entries`: two `linux:*` entries merge, later wins; a `darwin:x` entry is ignored; with a `slurm` entry only that one is returned; a non-slurm key that is absent gives `{}`.
  - `test_valid_server_bin`: true for `""`, `/home/u/datalad-venv/bin`; false for `rel/bin`, `~/bin`, `/a b`, `/a'b`, `/a;rm`, `/a$x`.
  - `test_save_keeps_keys_the_form_does_not_send` (Flask `client` fixture as in `test_gui_node_routes.py`; monkeypatch `GLOBAL_SETTINGS_PATH` and `GLOBAL_SETTINGS_DIR` to `tmp_path`, set `PRISM_GUI_ON_NODE=1`): file holds `linux:login` with `remote_container_path`; POST `{"server_datalad_bin": "/srv/u/bin"}`; `machines.slurm` has both.
  - `test_save_refuses_a_bad_folder`: 400 and the file unchanged.
  - `test_hand_edited_bad_folder_is_ignored`: file holds `/a;b`; GET `effective.server_datalad_bin == ""`.
- [ ] **Step 2: Run** the new file. Expected: FAIL, module not found.
- [ ] **Step 3: Implement** the three functions and wire them in.
- [ ] **Step 4: Run** the new file plus `tests/test_gui_projects.py tests/test_gui_node_routes.py tests/test_gui_auth.py`. Expected: PASS.
- [ ] **Step 5: Commit** `fix: one machine-settings entry per cluster, plus a server DataLad folder`

---

### Task 2: Setup uses the user's folder; the precheck tests it

**Files:**
- Modify: `scripts/setup_precheck_remote.sh`, `scripts/submit_bids_cohort.sh` (the `REMOTE_BIN` lines), `gui/gui_cohort_routes.py` (`register_cohort_routes`, `_run_cohort_async`), `prism_app_runner.py` (the registration)
- Test: `tests/test_setup_precheck.py`, `tests/test_cohort_setup_registration.py`

**Interfaces:**
- Consumes: `server_datalad_bin` from `_get_effective_machine_settings()`
- Produces: `register_cohort_routes(..., server_datalad_bin: Callable[[], str] = lambda: "")`; `_run_cohort_async(job_id, cmd, log_file, extra_env: dict[str, str] | None = None)`; env variable `PRISM_REMOTE_BIN`

**Behaviour:**
- Precheck: when `$2` is non-empty and `$2/datalad` is not an executable file, report `PRECHECK: no datalad in <dir>. Fix: give the bin folder of a DataLad install, or leave it empty` and skip the create probe. Exit 1.
- Script: add `[[ -n "$REMOTE_BIN" ]] || REMOTE_BIN="${PRISM_REMOTE_BIN:-}"` between the study-config line and the cluster fallback.
- GUI: `PRISM_REMOTE_BIN` is set for cohort jobs only when the setting is non-empty.

- [ ] **Step 1: Write the failing tests**
  - `test_refuses_a_folder_without_datalad`: `precheck(study.path, tmp_path / "empty")` → 1, `"no datalad in"` in stderr, although a working `datalad` is on PATH.
  - `test_remote_bin_precedence` (parametrized): take the script lines from the `REMOTE_BIN="$(jq` line through the `cluster_cfg '.datalad.remote_bin'` line, run them in bash with temporary study and cluster JSON files. Study `/s` + env `/e` + cluster `/c` → `/s`; env and cluster → `/e`; cluster only → `/c`; none → empty.
  - `test_setup_gets_the_users_folder`: call `_run_cohort_async` with `extra_env={"PRISM_REMOTE_BIN": "/u/bin"}` and `cmd=["bash", "-c", "echo $PRISM_REMOTE_BIN"]`; the log holds `/u/bin`. And a `/cohort/run` `setup` dry run with a patched `_run_cohort_async` receives that `extra_env`.
- [ ] **Step 2: Run** both files. Expected: the new tests FAIL.
- [ ] **Step 3: Implement.** Keep the existing `test_remote_bin_is_read_from_config_and_defaults_to_empty` line intact.
- [ ] **Step 4: Run** both files and `tests/test_study_agnostic.py`. Expected: PASS.
- [ ] **Step 5: Commit** `feat: cohort setup uses the user's DataLad folder on the server`

---

### Task 3: Check route

**Files:**
- Modify: `gui/gui_machine_settings.py`, `prism_app_runner.py` (register it)
- Test: `tests/test_gui_machine_settings.py`

**Interfaces:**
- Consumes: `valid_server_bin`, `scripts/setup_precheck_remote.sh`, `SITE`, `gui.site_config.remote_configured`, `login_node_hygiene.compute_node_cmd`
- Produces: `register_machine_settings_routes(app, *, base_dir: Path, site: Mapping[str, str])` adding `POST /server_datalad/check`, body `{"folder": str}`, reply `{"ok": bool, "folder": str, "source": "yours"|"cluster.json"|"server", "host": str, "message": str}`

**Behaviour:**
- Invalid folder: 400 with Task 1's error text. No server configured: 200, `ok: false`, message names `PRISM_REMOTE_SSH_HOST` and `PRISM_REMOTE_BASE_PATH`.
- Empty folder: use `datalad.remote_bin` from `base_dir/configs/cluster.json` (`source: "cluster.json"`), else `""` (`"server"`).
- Command: `compute_node_cmd(["ssh", "-o", "BatchMode=yes", "-o", "ConnectTimeout=15", host, "bash", "-s", "--", "/nonexistent", folder], time="00:05:00", mem="1G")`, the script as stdin, `timeout=330`. Omit the last argument when the folder is empty.
- Exit 0 → `ok`. Exit 255 → message `Could not reach <host>: <last stderr line>`. Exit 1 → the `PRECHECK:` lines without that prefix. Timeout → `No answer from <host>`.

- [ ] **Step 1: Write the failing tests** (patch `subprocess.run` in the module, capture the command): `test_check_ok`, `test_check_reports_precheck_lines`, `test_check_unreachable` (255), `test_check_timeout` (`TimeoutExpired`), `test_check_empty_uses_cluster_json`, `test_check_refuses_bad_folder_without_running`, `test_check_without_server`. Assert `"BatchMode=yes"` in the command and that the study argument is `/nonexistent`.
- [ ] **Step 2: Run.** Expected: FAIL with 404.
- [ ] **Step 3: Implement.**
- [ ] **Step 4: Run.** Expected: PASS.
- [ ] **Step 5: Commit** `feat: check the DataLad folder on the server`

---

### Task 4: The drawer

**Files:**
- Modify: `templates/index.html` (`navbar_right`, the block at lines 350-475, `#browseModal` z-index, the Save/status container, remove `toggleMachineSettingsBlock`), `static/js/save_state.js` (`refresh`)
- Test: `tests_js/machine_drawer.test.js`, `tests_js/save_state.test.js`

**Interfaces (produces):** `#machineDrawer`, `#machineDrawerBtn`, `#drawerSaveBtn`

**Behaviour:**
- Header button "This machine": `data-bs-toggle="offcanvas" data-bs-target="#machineDrawer"`.
- `<div class="offcanvas offcanvas-end" id="machineDrawer" data-bs-scroll="true" data-bs-backdrop="false">`, outside every tab panel, width about 36rem. Scroll on and backdrop off keep Bootstrap's focus trap off, so the folder browser stays usable.
- All existing `machine_settings_*` ids, Apply to Runner Form, Reload and the status line move unchanged; columns become full width. "Current Machine ID" is relabelled "Settings apply to".
- `#drawerSaveBtn` calls `saveAll()` and always matches `#saveBtn` (text and disabled).
- `#browseModal` z-index 1060; the status/Save container z-index 1050.

- [ ] **Step 1: Write the failing tests**
  - `machine_drawer.test.js`, reading `templates/index.html` into a `DOMParser`: every `machine_settings_*` id is inside `#machineDrawer`; `#machineDrawer` is inside no `.tab-panel` and has both data attributes; `#machineSettingsToggleBtn` is gone; `#browseModal` z-index in the source is above 1045.
  - `save_state.test.js`, `both Save buttons show the same state`: add `#drawerSaveBtn` to the fixture; after an edit both read `Save (1)`; after undo both `Saved` and disabled.
- [ ] **Step 2: Run** both. Expected: FAIL.
- [ ] **Step 3: Implement.** Text and grep the tests for `machineSettingsBody` first; nothing else should refer to it.
- [ ] **Step 4: Run** the whole JS suite. Expected: PASS.
- [ ] **Step 5: Commit** `feat: machine settings in a drawer`

---

### Task 5: Folder field and Check button

**Files:**
- Create: `static/js/machine_settings.js`
- Modify: `templates/index.html` (field, script tag; move `updateMachineSettingsStatus` and `populateMachineSettingsForm` out), `static/js/save_actions.js` (`getMachineSettingsPayloadFromForm`)
- Test: `tests_js/machine_settings.test.js`, `tests_js/save_actions.test.js`

**Interfaces:**
- Consumes: `POST /server_datalad/check` (Task 3), drawer (Task 4)
- Produces: `#machine_settings_server_datalad_bin`, `#serverDataladCheckBtn`, `#serverDataladResult`; global `checkServerDatalad()`; the payload gains `server_datalad_bin` (trimmed)

**Behaviour:**
- Label "DataLad folder on the server"; placeholder `/home/you/datalad-venv/bin`.
- While checking: button disabled, result reads `Checking…`.
- Success: `Works: <folder or "the server's own DataLad"> on <host> (<source>)`.
- Failure: the message, then this block as text, host filled in:

```
ssh <host>
python3 -m venv ~/datalad-venv
~/datalad-venv/bin/pip install datalad git-annex
echo "$HOME/datalad-venv/bin"   # put this line's output in the field
```

  No block when `host` is empty. All server text is set with `textContent`.
- Editing the field clears the result. A reply for a value no longer in the field is dropped.

- [ ] **Step 1: Write the failing tests**: success text; failure shows message and the block; a fetch error shows `Check failed: <error>` and re-enables the button; markup in `message` is shown as text; a stale reply is dropped; the payload and `populateMachineSettingsForm` carry the field; a typed value counts as unsaved.
- [ ] **Step 2: Run.** Expected: FAIL.
- [ ] **Step 3: Implement.** Load `machine_settings.js` before the inline script.
- [ ] **Step 4: Run** the whole JS and Python suites. Expected: PASS apart from the two known failures.
- [ ] **Step 5: Commit** `feat: set and check the server DataLad folder in the drawer`
