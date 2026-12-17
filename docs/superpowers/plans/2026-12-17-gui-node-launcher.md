# GUI Node Launcher Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** One command (`scripts/start_gui_on_node.sh`) runs the GUI on a compute node via foreground `srun --pty`, prints the tunnel recipe, and the GUI refuses "Local" execution while hosted there.

**Architecture:** A new small module `scripts/gui_node.py` holds the marker check, the refusal message and the tunnel-recipe formatter (pure, testable). The two Local routes call the check; `/global_settings` exposes the flag; a new `static/js/gui_node_mode.js` disables the Local toggle. The launcher is a thin bash script around `srun`.

**Tech Stack:** Python 3 / Flask / pytest, bash, Vitest + jsdom for the JS module.

**Spec:** `docs/superpowers/specs/2026-12-17-gui-node-launcher-design.md`

## Global Constraints

- Never run real compute on the login node. Tests here must not call real `srun`/`sbatch`; stub them on `PATH`. Run pytest/vitest via `srun --partition=hpc --time=00:20:00 --mem=4G ...` (CLAUDE.md).
- Marker env var: `PRISM_GUI_ON_NODE=1`. Defaults: 2 CPU / 4G / `PRISM_GUI_TIME` else `08:00:00`. Partition from `PRISM_COMPUTE_PARTITION`; unset means no `--partition` flag.
- The marker is checked ONLY in the GUI routes. It must never be read in `execute_local()` / `prism_local.py`: `sbatch` exports the submitter's environment, so jobs the GUI submits inherit the marker and must still run Local-mode code on their own compute nodes.
- `--dry-run` stays allowed everywhere. Token stays mandatory; Host-header allowlist unchanged.
- New logic goes in `scripts/*.py`, `gui/*`, `static/js/*.js` - not into `prism_app_runner.py` / inline `<script>` beyond one-line hooks. Extracted JS gets a `tests_js/*.test.js`.
- Coverage gate 80% (`pytest.ini`): every new Python function is tested.

## Review Focus

- `PRISM_GUI_ON_NODE` set to `0`, empty or whitespace must count as NOT on node (Task 1).
- A Local run request carrying `--dry-run` in `runner_args` must still be allowed on the node (Task 2).
- Unset `PRISM_COMPUTE_PARTITION` must not yield an empty `--partition=` flag (Task 3).
- `srun` missing from `PATH` must give a clear error and non-zero exit, not a bash "command not found" trace (Task 3).
- Launcher invoked inside an existing allocation (`SLURM_JOB_ID` set) must not nest a second `srun` (Task 3).
- Node name or login host containing a dot/FQDN must appear verbatim in the recipe (Task 1).

---

### Task 1: `scripts/gui_node.py`

**Files:**
- Create: `scripts/gui_node.py`
- Test: `tests/test_gui_node.py`

**Interfaces:**
- Produces:
  - `gui_on_node(env=None) -> bool` - True iff `PRISM_GUI_ON_NODE` stripped is non-empty and not `"0"`. `env` defaults to `os.environ`.
  - `LOCAL_REFUSAL: str` - one-paragraph message: Local execution is disabled while the GUI runs in its own small compute-node allocation; use HPC / SLURM (cohort submit) instead; `--dry-run` is still allowed.
  - `local_run_refused(runner_args, env=None) -> str | None` - returns `LOCAL_REFUSAL` when `gui_on_node(env)` and `"--dry-run"` not in `runner_args`; else `None`.
  - `format_tunnel_recipe(node: str, port: int, token: str, login_host: str) -> str` - multi-line text with three parts: `ssh -L {port}:{node}:{port} {login_host}`, the VS Code PORTS entry `{node}:{port}`, and the URL `http://localhost:{port}/?token={token}`.

- [ ] **Step 1: Write failing tests** in `tests/test_gui_node.py` (add `sys.path.insert(0, <repo>/scripts)` like `tests/test_login_node_hygiene.py`):
  - `test_gui_on_node_truth_table`: `{}`->False, `"0"`->False, `""`->False, `"  "`->False, `"1"`->True.
  - `test_local_run_refused_blocks_local_but_not_dry_run`: with marker `"1"`: `local_run_refused([]) == LOCAL_REFUSAL`, `local_run_refused(["--dry-run"]) is None`; without marker: `None`.
  - `test_recipe_contains_three_parts_verbatim`: node `it010131.cluster.example`, port 5003, token `abc`, login `login.example` -> output contains `ssh -L 5003:it010131.cluster.example:5003 login.example`, `it010131.cluster.example:5003`, `http://localhost:5003/?token=abc`.
- [ ] **Step 2: Run, expect FAIL** (`ModuleNotFoundError: gui_node`): `srun --partition=hpc --time=00:10:00 --mem=2G python3 -m pytest tests/test_gui_node.py -q --no-cov`
- [ ] **Step 3: Implement** the four names above in `scripts/gui_node.py`. Stdlib only.
- [ ] **Step 4: Run, expect PASS.**
- [ ] **Step 5: Commit** `tests/test_gui_node.py scripts/gui_node.py` - "Add gui_node helpers: node marker, Local refusal, tunnel recipe".

### Task 2: Routes refuse Local; frontend disables the toggle

**Files:**
- Modify: `gui/gui_run_routes.py` (`run_app` at ~271, `run_pilot_estimator` at ~596: first statement after parsing the request), `gui/gui_system_routes.py` (`get_global_settings` ~184: add `"gui_on_node": gui_on_node()` to the JSON), `templates/index.html` (add `<script src="/static/js/gui_node_mode.js">` next to the other module scripts, and one call in the inline `loadGlobalSettings` success path: `applyGuiNodeMode(data.gui_on_node)`).
- Create: `static/js/gui_node_mode.js`
- Test: `tests/test_gui_node_routes.py`, `tests_js/gui_node_mode.test.js`

**Interfaces:**
- Consumes: `gui_node.local_run_refused(runner_args, env=None)`.
- Produces: `/run_app` and `/run_pilot_estimator` return `jsonify({"error": LOCAL_REFUSAL}), 409` when refused. `/global_settings` JSON gains boolean `gui_on_node`. JS: `window.applyGuiNodeMode(onNode: boolean)`: when true, disables `#modeLocalBtn` (adds `disabled`, sets `title` to the refusal sentence) and calls `switchRunMode('hpc')` if that function exists; when false, does nothing.

- [ ] **Step 1: Write failing tests.** Python (reuse the `client`/`disposable_project` fixtures imported as in `tests/test_gui_compute_dispatch.py`):
  - `test_run_app_refused_on_gui_node` - `monkeypatch.setenv("PRISM_GUI_ON_NODE","1")`, POST `/run_app` with `config_path` set to a saved project config -> 409, body error equals `LOCAL_REFUSAL`; `subprocess.Popen` monkeypatched to fail the test if called.
  - `test_run_app_dry_run_not_refused_on_gui_node` - same but `runner_args: ["--dry-run"]` -> status is not 409.
  - `test_pilot_estimator_refused_on_gui_node` - POST `/run_pilot_estimator` -> 409.
  - `test_run_app_unaffected_without_marker` - marker unset -> not 409.
  - `test_global_settings_reports_gui_on_node` - GET with marker -> `gui_on_node is True`; without -> `False`.
  JS: `applyGuiNodeMode(true)` disables the button and calls a stubbed `switchRunMode('hpc')`; `applyGuiNodeMode(false)` leaves the button enabled and does not call it; missing `switchRunMode` does not throw. Load via `tests_js/helpers/loadScript.js`.
- [ ] **Step 2: Run both, expect FAIL.** JS: `export PATH="$(pwd)/.node-runtime/bin:$PATH"; srun --partition=hpc --time=00:10:00 --mem=2G npm test -- gui_node_mode`
- [ ] **Step 3: Implement.** In each route: `msg = local_run_refused(runner_args)` (pilot estimator: pass `[]`) then early-return. Import from `gui_node` the same way the routes already import `login_node_hygiene`.
- [ ] **Step 4: Run all new tests plus `tests/test_gui_compute_dispatch.py`, expect PASS.**
- [ ] **Step 5: Commit** - "Refuse Local runs when the GUI is hosted in its own node allocation".

### Task 3: `scripts/start_gui_on_node.sh`

**Files:**
- Create: `scripts/start_gui_on_node.sh` (executable)
- Modify: `scripts/login_node_hygiene.py` (extract `compute_partition() -> str` returning stripped `PRISM_COMPUTE_PARTITION` or `""`; `compute_node_cmd` uses it - behaviour unchanged)
- Test: `tests/test_start_gui_on_node.py`

**Interfaces:**
- Produces: the script. Behaviour:
  - `srun` not on `PATH` -> stderr message "srun not found: run this on the cluster", exit 2.
  - `SLURM_JOB_ID` already set -> no nested `srun`: `export PRISM_GUI_ON_NODE=1 PRISM_GUI_HOST="$(hostname)"` and `exec start_gui.sh`.
  - else `exec srun --pty [--partition=P] --cpus-per-task=2 --mem=4G --time=${PRISM_GUI_TIME:-08:00:00} --export=ALL,PRISM_GUI_ON_NODE=1,PRISM_LOGIN_HOST=${PRISM_LOGIN_HOST:-$(hostname)} bash -c 'export PRISM_GUI_HOST=$(hostname); exec "$0"' <repo>/start_gui.sh`.
  - Partition read via `python3 -c` calling `compute_partition()` is overkill: the script reads `PRISM_COMPUTE_PARTITION` directly and omits the flag when empty (Python helper exists only so the Python callers share one lookup; skip the extraction if it adds nothing to a test).

- [ ] **Step 1: Write failing tests.** Create a fake `srun` shell script in `tmp_path` that writes its argv (one per line) to a file and exits 0; prepend to `PATH`; run the launcher with `subprocess.run` and `env` without `SLURM_JOB_ID`:
  - `test_builds_srun_command_with_defaults` - argv contains `--pty`, `--cpus-per-task=2`, `--mem=4G`, `--time=08:00:00`, `--export=ALL,PRISM_GUI_ON_NODE=1,PRISM_LOGIN_HOST=` prefix, and the path ending `start_gui.sh`.
  - `test_partition_and_time_overrides` - `PRISM_COMPUTE_PARTITION=short`, `PRISM_GUI_TIME=01:00:00` -> `--partition=short`, `--time=01:00:00`.
  - `test_no_partition_flag_when_unset` - no argv line starts with `--partition`.
  - `test_missing_srun_exits_2_with_message` - `PATH` limited to a dir with only `bash`/`hostname` symlinks -> returncode 2, stderr contains `srun not found`.
  - `test_inside_allocation_does_not_nest_srun` - `SLURM_JOB_ID=1` and a fake `start_gui.sh` is not possible (path is fixed), so assert the fake `srun` was never called and the script reached the venv check (returncode 1 from `start_gui.sh`'s "Virtual environment not found" in a copied-repo tmp dir: copy both scripts into `tmp_path/scripts` and `tmp_path/start_gui.sh`).
- [ ] **Step 2: Run, expect FAIL** (script missing).
- [ ] **Step 3: Implement** the script per the behaviour list; `set -euo pipefail`; resolve repo root from `BASH_SOURCE`.
- [ ] **Step 4: Run, expect PASS.**
- [ ] **Step 5: Commit** - "Add start_gui_on_node.sh: run the GUI on a compute node via srun".

### Task 4: Print the recipe at GUI startup; hint on login node

**Files:**
- Modify: `prism_app_runner.py` (`__main__` block ~1780-1817: after the existing prints, `if gui_on_node(): print(format_tunnel_recipe(socket.gethostname(), port, GUI_AUTH_TOKEN, os.environ.get("PRISM_LOGIN_HOST") or "<login-host>"), flush=True)`; one import line), `start_gui.sh` (top, before the venv check: when `command -v sbatch` succeeds and `SLURM_JOB_ID`/`SLURM_JOBID` are unset and `PRISM_GUI_ON_NODE` is unset, print to stderr `Hint: this looks like a login node. Prefer scripts/start_gui_on_node.sh (GUI on a compute node).` and continue)
- Test: `tests/test_start_gui_hint.py`

**Interfaces:**
- Consumes: `format_tunnel_recipe`, `gui_on_node` (Task 1).

- [ ] **Step 1: Write failing tests.** Copy `start_gui.sh` into `tmp_path` (no venv there, so it exits 1 after the hint) and run with a fake `sbatch` on `PATH`:
  - `test_hint_shown_on_bare_login_node` - no `SLURM_JOB_ID` -> stderr contains `start_gui_on_node.sh`.
  - `test_no_hint_inside_allocation` - `SLURM_JOB_ID=1` -> no hint.
  - `test_no_hint_without_sbatch` - no `sbatch` on `PATH` (macOS collaborators) -> no hint.
- [ ] **Step 2: Run, expect FAIL.**
- [ ] **Step 3: Implement** both edits. The `__main__` block is not unit-tested (existing practice); Task 1 covers the recipe text.
- [ ] **Step 4: Run new tests, then full suite via sbatch:** `sbatch --partition=hpc --time=00:30:00 --mem=8G --wrap "python3 -m pytest tests/ -q"`; expect PASS with coverage >= 80%.
- [ ] **Step 5: Commit** - "Print tunnel recipe on node-hosted GUI; hint on login node".

### Task 5: Manual verification and docs (no code)

- [ ] On the cluster, from a VS Code terminal: `scripts/start_gui_on_node.sh`. Confirm: allocation starts, recipe printed, `ssh -L ...` from a second terminal opens the GUI at the printed URL, Local toggle is disabled with the explanation, HPC submit still works, closing the terminal ends the job (`squeue -u $USER`).
- [ ] Record two facts in `docs/superpowers/specs/2026-12-17-gui-node-launcher-design.md` under "Open for the builder": whether VS Code PORTS accepts `NODE:PORT`, and whether the login node reaches the compute-node port. If either fails, adjust the recipe text in `format_tunnel_recipe` and its test.
- [ ] Add a short "Running the GUI" paragraph to `README.md` pointing to the launcher. Commit.

## Self-review notes

Spec coverage: launcher (T3), recipe (T1, T4), Local refusal in UI and routes (T2), `--dry-run` allowed (T1, T2), `start_gui.sh` hint (T4), auth unchanged (no task touches it), no sbatch variant (none). Open items from the spec land in T5. Names consistent: `gui_on_node`, `local_run_refused`, `LOCAL_REFUSAL`, `format_tunnel_recipe`, `applyGuiNodeMode`.
