# GUI node launcher (design)

Date: 2026-12-17. Size: small change. Separate from the GUI workflow redesign
(own design, later).

## Intent and why

The GUI must not run on the login node (CLAUDE.md: login node is for
`sbatch`/`squeue`/`sacct` only; a 62-day-old GUI daemon was already one
incident). Today `start_gui.sh` starts it on whatever host it is called from,
bound to 127.0.0.1, and only a 30-minute idle exit protects the login node.
Users need a one-command way to run the GUI on a compute node, usable from
VS Code Remote (the main case) and from a plain terminal.

## Goals

- `scripts/start_gui_on_node.sh`: foreground `srun --pty` allocation that runs
  the GUI on a compute node. Closing the terminal or hitting `--time` ends it
  (the lifetime bound; no watchdog needed).
- Prints the tunnel recipe: the `ssh -L PORT:NODE:PORT <login-host>` line, the
  `NODE:PORT` entry for VS Code's PORTS panel, and the final browser URL
  (`http://localhost:PORT/?token=...`).
- Inside such an allocation the GUI refuses "Local" execution (UI and
  `/run_app`, `/run_pilot_estimator`), pointing to HPC / SLURM.
- `start_gui.sh` on a bare login node prints a hint to use the node launcher.
  Behaviour otherwise unchanged (idle exit stays as backstop).

## Non-goals / anti-goals

- No `sbatch` GUI variant, no URL file, no persistence across a closed
  laptop. Add only if someone needs it.
- No browser auto-open on the node.
- Must not open a loophole: a GUI allocation sets `SLURM_JOB_ID`, which
  satisfies the `execute_local()` login-node guard, so without the refusal
  above one click could run a full container in a 4 GB allocation.
- No change to auth: token stays mandatory, the Host-header allowlist stays on.

## Constraints

- All paths/config from `site.env` and env vars; partition from
  `PRISM_COMPUTE_PARTITION` (else cluster default), reusing the lookup in
  `scripts/login_node_hygiene.py` rather than a second one.
- The app binds via `PRISM_GUI_HOST` (existing). On the node set it to the
  node's hostname/address so the login node can reach it. The browser reaches
  it through the tunnel with Host `localhost:PORT`, already allowed by
  `host_is_allowed()`. Port picking reuses `_find_available_port`.
- Anyone on the cluster network can reach the node port; the per-run token is
  the gate (as today on 127.0.0.1 with shared users).
- Not for use while jobs run from the GUI: the GUI only submits via
  `sbatch`/`srun` wrappers, so its own allocation stays small.
- Repo rules: TDD, new logic in `scripts/*.py` / `gui/gui_*_routes.py`, not
  in `prism_app_runner.py`; tests under `tests/`.

## Approaches considered

1. **Foreground `srun --pty` (chosen).** Self-cleaning, one command, same
   feel as the current VS Code workflow. Costs: dies with the terminal; needs
   a tunnel step.
2. `sbatch` GUI job + URL file. Survives a closed laptop but can outlive
   attention (the 62-day problem on a compute node), plus job-id and URL
   bookkeeping. Rejected for now.
3. Just tell users to `salloc` and run `start_gui.sh`. No code, but no tunnel
   help, no env marker, so the Local-mode loophole stays open. Rejected.

## Design

- Env marker `PRISM_GUI_ON_NODE=1`, exported by the launcher into the node
  shell. A small helper (in `scripts/login_node_hygiene.py`, next to the other
  login-node helpers) answers `gui_on_node()`; the run routes call it and
  return a refusal for `--local`/Local mode, `--dry-run` stays allowed.
- The GUI also exposes the flag to the frontend (existing config/status
  endpoint) so the Local toggle is disabled with the explanation. The
  redesign later owns the final look; here it is a disabled button + message.
- Launcher flow: resolve partition -> print what it will do -> `srun --pty
  --partition=P --cpus-per-task=2 --mem=4G --time=${PRISM_GUI_TIME:-08:00:00}
  bash -c '<export marker, PRISM_GUI_HOST=$(hostname), print tunnel recipe,
  exec start_gui.sh>'`. Defaults overridable via env.
- Tunnel recipe printing is a pure function (node, port, token, login host) so
  it is unit-testable; the login host comes from `PRISM_LOGIN_HOST` or
  `hostname` of the submitting shell.

## Tests (write first)

- `gui_on_node()` truth table; run routes refuse Local when set, allow
  `--dry-run`, behave as before when unset.
- Tunnel recipe function output.
- Launcher argument assembly (partition, time, mem) with `srun` stubbed.
- `start_gui.sh` hint on bare login node (existing login-node detection).

## Open for the builder (my calls, flag if wrong)

- Defaults 2 CPU / 4 GB / 8 h.
- Whether VS Code's PORTS panel accepts `NODE:PORT` in the user's version:
  verify manually once; if not, the recipe falls back to `ssh -L` only.
- Not yet verified: that the compute nodes are reachable from the login node
  on arbitrary high ports (firewall). Check with the first real launch.
- `PRISM_GUI_HOST=$(hostname)` assumes the node name resolves to a routable
  address; if /etc/hosts maps it to 127.0.1.1 the GUI binds loopback only and
  the tunnel fails. Verify on the first real launch, together with: a cohort
  setup/submit started from the node-hosted GUI must spawn its OWN srun
  allocation (check `squeue`), since `env -u SLURM_JOB_ID -u SLURM_JOBID srun`
  is unverified on the real scheduler.
