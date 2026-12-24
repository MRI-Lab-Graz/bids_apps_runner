# Working conventions for this repo

## Skills and TDD — use for every session in this repo

- Use the `ponytail` and `superpowers` skills for all work in this repo,
  not just when a task happens to mention them by name.
- Use test-driven development (write the failing test first, then the
  implementation) for all feature and bugfix work here — see the
  "Testing" section below for how tests are run.

## ⚠️ Data storage — bulk data goes under /cl_tmp/mrilabgraz, never /usr/people

**All BIDS input data, derivatives, per-run scratch, logs, and subject
lists must live under `/cl_tmp/mrilabgraz`** (a large shared scratch
filesystem). `/usr/people/mrilabgraz` (the home/user-folder filesystem)
does **not** have the quota for this — do not point `shared_input_base`,
`shared_output_base`, `scratch_dir`, `log_dir`, or `subject_lists_dir` at
anything under `/usr/people` in any HPC cohort config
(`configs/*.json`, `scripts/submit_bids_cohort.sh` /
`scripts/hpc_datalad_runner.py` inputs).

Container images (`.sif`) and small shared files like the FreeSurfer
license (e.g. `/usr/people/mrilabgraz/container/...`) are the one
exception — they're small, shared infrastructure, not per-run data, and
that's where the existing containers already live on disk.

When generating or editing any config that sets these path keys, default
to `/cl_tmp/mrilabgraz/<something>` — never invent a new path under
`/usr/people/mrilabgraz` for bulk data, even as a placeholder.

## ⚠️ HPC login node policy — never run real compute there

The admin's instruction is explicit: **do not use the login node** for
anything beyond submitting jobs and checking status. Violating this risks
losing cluster access entirely.

Real incident (2026-07-29): a `datalad push` for a FreeSurfer longitudinal
cohort (study 129) was run interactively on `IT010128` -- confirmed via
`sinfo -N` not listing it as a cluster member at all (every real compute
node, `IT010130` upward, was in the pool). The push itself was arguably
low-risk network I/O, but it was one step away from someone instead
clicking "Run" in the GUI and launching a full FreeSurfer/fMRIPrep
container directly on shared login-node hardware -- which is exactly what
"local/cluster execution mode" (`--local`, used by the GUI's `/run_app` and
`/run_pilot_estimator` routes, and any direct CLI use of
`run_bids_apps.py --local`) does: it runs the real container and
`datalad get`/`push` calls **synchronously in the calling process, on
whatever host that process happens to be running on.**

**This is now enforced in code, not just policy**: `execute_local()` in
`scripts/prism_local.py` refuses to proceed (raises
`LoginNodeExecutionError`, loud multi-line message) whenever it detects
`sbatch` on PATH (a SLURM cluster) with no active allocation
(`SLURM_JOB_ID`/`SLURM_JOBID` unset) -- i.e. a bare login node. This is a
single chokepoint, so it covers the GUI's "Run" button, the pilot resource
estimator, and direct CLI invocations alike. `--dry-run` is exempt (it
never touches a container or the network, so it's safe and useful for
config validation on the login node). See
`tests/test_prism_local_login_node_guard.py` for the exact conditions.

**If you hit this refusal, the correct paths are:**
- Full cohort: `scripts/submit_bids_cohort.sh submit -c <config>` (submits
  via `sbatch`, chains a `datalad slurm-finish` + push job).
- Single ad-hoc subject: `scripts/hpc_datalad_runner.py -c <config>
  -s <subject> -o <script.sh> --submit`.
- Interactive testing that genuinely needs `--local`: get a real
  allocation first (`salloc`/`srun`), which sets `SLURM_JOB_ID`
  automatically -- don't just run it bare on the login node. Example:
  `salloc --partition=<partition> --time=02:00:00 --mem=8G --cpus-per-task=4`
  drops you into a shell on an actual compute node for the duration; work
  there, then `exit` (or let `--time` expire) to release it rather than
  leaving it idle.

**GUI routes** that shell out to real work (container runs, `datalad`,
`git annex`, `check_app_output.py` walks, the cohort setup/submit script)
wrap the command in `login_node_hygiene.compute_node_cmd(cmd, time=...,
mem=...)`: on a bare login node it becomes `srun ... cmd` (stdout, stderr
and exit code pass through, so callers don't change); elsewhere it is a
no-op. Partition: `PRISM_COMPUTE_PARTITION`, else the cluster default.
Pinned by `tests/test_gui_compute_dispatch.py`.

If you're adding a *new* code path that shells out to a container engine
(`apptainer`/`singularity`/`docker`) or does real data movement
(`datalad get`/`push`, `git annex get`/`copy`) outside of an already
`sbatch`-dispatched script, it needs to go through this same guard (or an
equivalent one) -- don't reintroduce a login-node execution path by adding
a new entry point that bypasses `execute_local()`.

### ⚠️ A guard only protects processes started *after* it landed

Second incident (2026-09-22, another admin warning). A
`prism_app_runner.py` GUI daemon was found still running on `IT010128`
after **62 days**. It had started 2026-07-22; the login-node guard above
landed 2026-07-29 in `c5edee6`. A running Python process keeps the code it
loaded at startup, so **that daemon never had the guard at all** -- for its
whole life its "Run" button would have executed containers straight onto
the login node. The policy was fixed in git and still violated in memory.

Alongside it: orphaned `tail -f`/`grep` watchers from Claude Code sessions
that had exited 48 days earlier, and VS Code server stacks 41 and 91 days
old. None of this is *compute*, so none of it was the sort of thing
`execute_local()` looks for.

Two rules follow, and both are enforced in code:

- **Long-lived processes get a bounded lifetime.** The GUI now shuts
  itself down after 30 min idle on a bare login node
  (`_should_shut_down_now()` in `prism_app_runner.py`, decided by
  `login_node_hygiene.should_exit_idle()`). In-flight `datalad clone`s and
  container pulls always win -- see `_job_registries()`. Timer-driven
  status polls deliberately do **not** count as activity, or a forgotten
  browser tab would keep it alive forever. The cap is inert off a login
  node, so `install_macos.sh` collaborators are unaffected.
- **Residue gets reaped, not just reported.** `scripts/login_node_hygiene.py`
  runs hourly from cron. It only ever touches this user's own UID, and
  `is_protected()` vetoes anything with living children, a `SLURM_JOB_ID`,
  or in the reaper's own lineage. Age alone is never sufficient: in the
  real incident one 20-day-old VS Code stack was the live session and two
  older ones were abandoned, and only the child check told them apart.

When you add a new daemon, background thread, or watcher that can outlive
a single request, give it a lifetime bound or a reap rule. "It's only
running while someone's using it" is exactly what was believed about the
62-day GUI.

**Before debugging a guard that "should" have fired, check how long the
process has been up** (`ps -o lstart= -p <pid>`) against when the guard
landed (`git log -S <symbol>`). A stale process is not a broken guard.

### ⚠️ "Read-only" git/git-annex checks are not exempt either -- there is no guard for this yet

Third incident (2026-09-22), same day as the one above, different cause: an
interactive investigation (Claude, diagnosing the study-134 subregion-
segmentation data-loss incident) ran plain `git status`, `git diff-tree`, and
`find` directly on `IT010128` against
`/cl_tmp/mrilab/134/derivatives/freesurfer` -- a git-annex dataset with
~300k files -- to check whether specific commits actually changed any
content. These are read-only and touch no container and no network, so they
are **not** the kind of thing `execute_local()` or
`incremental_datalad_save.sh`'s own login-node guard look for (both only
gate container runs and `datalad`/`git annex` get/push/hashing). Nothing in
code stopped this.

Result: `git status` alone ran at ~17% CPU for 5+ minutes before being
killed, and spawned several `git-annex cat-file --batch` / `diff` helper
subprocesses that **outlived the killed parent** and had to be killed
individually by PID -- the same orphaned-process pattern as the 62-day-GUI
incident above, just produced by an interactive investigation instead of a
stale daemon. Separately, `incremental_datalad_save.sh --dry-run` -- which
is explicitly exempted from that script's own guard on the theory that a
dry run is cheap -- still timed out after 100s across only 112 subjects on
this filesystem. "Read-only" and "explicitly marked cheap" both turned out
not to mean "actually cheap" here.

**The reason is already documented, and it is not slowness -- it is a
hang.** `docs/superpowers/specs/2026-09-09-annex-slurm-design.md` explains
that dataset `134` carries git-annex **keys-DB reconciliation drift**
(accumulated from weeks of interrupted write operations), and that *every
command needing to COMPARE something* hangs on it, "regardless of scope":
`git status`, `git diff`, `git add`, `git fsck`, `git read-tree HEAD`,
`datalad unlock`/`status`/`save`, `git annex copy`, and -- confirmed
2026-09-23, 43 minutes at **0% CPU with unreaped zombie children** --
`git annex lock`. Commands that only read or write *already-known* state
stay fast at any repo size: `git ls-tree`, `write-tree`, `commit-tree`,
`update-ref`, `git annex calckey`/`setkey`/`fromkey`/`contentlocation`/
`setpresentkey`, ref-level `git push`, `rsync`. That table is the whole
reason `annex-slurm` exists.

**So the rule is about which column a command sits in, not how "heavy" it
looks.** Do not reach for `git status`/`diff`/`add` on `134` at all -- not
scoped, not in a job, not "just to check": they do not finish. Use the
object-graph and known-state commands instead (`git ls-tree`,
`git diff-tree`, `git diff-index --cached`, `git ls-files`), which return
in seconds -- `scripts/audit_subregion_commits.sh` and
`scripts/commit_staged_subregions.sh` are both built only from those.
Anything that does real compute or data movement still goes through
`sbatch`/`salloc`, never the login node.

This is now **enforced**, not just documented:
`scripts/hooks/block_unscheduled_heavy_cmds.sh` (wired as a `PreToolUse`
Bash hook in `.claude/settings.json`, tested by
`scripts/hooks/test_block_unscheduled_heavy_cmds.sh`) hard-refuses the
comparison and data-movement commands against `/cl_tmp` or `/datalad`
unless they are wrapped in `srun`/`sbatch`/`salloc`, while deliberately
leaving the fast object-graph reads and SLURM status commands alone. It
inspects only the command string, so it is a guardrail, not a sandbox.

### ⚠️ This node is for `sbatch`/`squeue`/`sacct` only -- the hook does not cover everything

The general rule, stated plainly since the hook above is a pattern-matched
guardrail and *will* miss things: **this login node exists to submit jobs
and check status, full stop.** Anything that spends real CPU or RAM --
not just the `git`/`datalad`/`find` cases the hook happens to pattern-match
-- must run via `srun`/`sbatch`, not directly in this shell.

Confirmed gap (2026-09-28): `scripts/check_fmriprep_complete.py --with
nibabel` was run directly on the login node several times in one session
to validate real BOLD output across many subjects -- nibabel loading and
inspecting real `.nii.gz` volumes, exactly the kind of work this policy
exists to keep off the login node. The hook let it through because it only
pattern-matches `git`/`datalad`/`find`-family commands over `/cl_tmp` or
`/datalad`; it has no idea `uv run --with nibabel <script>` is doing real
numeric work over real files. This generalizes: any Python invocation that
touches real data volume -- nibabel, numpy/pandas over actual files,
anything that isn't trivial metadata -- needs `srun`, whether or not the
hook happens to catch it. When in doubt, wrap it:
`srun --partition=hpc --time=00:10:00 --mem=2G <cmd>` for a short check,
`sbatch <script>` for anything that might run longer or need more memory.

If you find yourself running several such commands back-to-back and
wrapping each individually gets tedious, `salloc` a dedicated interactive
node instead of reaching for one-off `srun` wraps or working bare on the
login node -- see the `salloc` example above. It sets `SLURM_JOB_ID`, which
is what `execute_local()`'s guard and the heavy-command hook both check
for, so everything (container runs, `datalad`/`git annex` work, nibabel
checks) is fair game there for the life of the allocation.

## Cohort schedule/finish runs on annex-slurm (2026-10-06), not datalad-slurm

`submit_bids_cohort.sh` unlocks a batch's *existing* output with
`annex_schedule_batch` (`scripts/lib_annex_paths.sh`: explicit paths, never
the whole tree) and commits through the dependent finish job's
`scripts/annex_cohort_finish.sh` (per subject: `find` the not-yet-annexed
files -> `annex-slurm-finish` in chunks -> re-scan). **Never put
`slurm-schedule`, `slurm-finish`, `datalad save`/`status` or `git status` in a
finish template or GUI route** -- they compare index against worktree and hang
on repos with keys-DB drift; `tests/test_submit_bids_cohort_finish_templates.py`
pins this. The completion contract is the re-scan (exit 0 only if no regular,
unannexed file is left under any listed subject), not a tool's exit code.
The GUI has no "open jobs" panel any more: annex-slurm has no bookkeeping DB,
`squeue`/`sacct` is the only job state. Real-scheduler test:
`sbatch annex-slurm/test/cohort_flow_e2e.sh` (see its header). Not yet run on
a production cohort -- pilot one subject (`submit --pilot`) first.

## Nightly job check: report, retry up to three times

Submit scripts (here and in `connectoflow-slurm`, via its `job_record_bin`
config key) snapshot every array/finish pair with `scripts/job_record.py` into
`/cl_tmp/mrilabgraz/job_records/<array id>/`. `scripts/nightly_job_check.py`
(cron, `--dry-run` to preview) resubmits failed array tasks, or a failed finish
job, up to `MAX_RETRIES` (3) times, one attempt per night, and sends one `ntfy`
summary. It never submits new subjects or batches: the finish script's
`# >>> continue >>>` block is cut from the record, so keep anything that starts
new work inside those markers. Subregion jobs are records of kind
`subregions` (with their concat script).

## Study-agnostic by design: learn from a dataset, do not tailor to it

Every function must work for any study. When one dataset breaks something,
fix the *class* of problem: detect the condition (or make it a machine/cluster
setting) and test it, never encode a study id, its paths, its sizes or its
damage into general code. A per-study config holds study facts only (paths,
app, options), not workarounds. A one-off repair script is deleted once used.

Study 134 (a damaged git-annex repo: keys-DB drift, ~95k unlocked files)
shaped much of the tooling. Healthy repos pay for that. To revisit:

- **Annexing is bulk by default** (2026-12-21; per-file cost 0.82 s/file
  against 0.026, study 144). A damaged repo takes the per-file path: mark it
  `.annex-slurm-managed`, or set `datalad.bulk_add: false`. Study 134 needs
  one of the two. Still manual -- detecting damage is the open part.
- **"Never `git status`/`add`/`diff`"** (this file, the Bash hook, finish
  templates, `lib_clone_check.sh`): right for a drifted or heavily unlocked
  repo, applied to all. Define one repo-health check and branch on it. The
  login-node rule itself stays.
- **One-off 134 scripts** with hardcoded paths: `recover_subregions_134.sh`,
  `push_subregion_recovery.sh`, `commit_staged_subregions.sh`,
  `audit_subregion_commits.sh`, `relock_unlocked_annex.sh`. Delete once 134
  is confirmed repaired, or generalise.
- **Walltime defaults** (`app_profiles.py`, 60 h for FreeSurfer) come from
  134's 2-session subjects. Scale with the number of sessions.
- **Is 134 itself still damaged?** A fresh clone of its derivatives would
  remove the reason for most of the above.

Same pattern, seen on study 144 and still to generalise:

- Cluster facts (`datalad.remote_bin`, `hpc.exclude_nodes`) live in the
  gitignored `configs/cluster.json`; a study config only overrides them.
- The generator adds the app's validator-skip flag (`skip_validation_flag`
  in `app_profiles.py`) whenever the output dataset is inside the BIDS root.
- Setup steps must fail closed: a failed create once let later steps write
  into the shared study repo.

## Housekeeping: get in, get out, nobody gets hurt

The HPC is for analysis, not storage. `/cl_tmp` is shared and was 94% full on
2026-12-22 (415 of 444 TB). Once a result is on the datalad server and
verified there, delete our copy here; the server is the home of the data.

- **Per-task scratch** (`WORK_DIR`) is removed at the end of every task,
  including on failure (the error trap does it too). Keep it that way.
- **Order matters:** delete only after the content-verified push (the finish
  job's `OK: ... content-verified on origin` line), never before.
- **Temp files go first**: work dirs, `.slurm_logs` once committed, quarantine
  or `.mriqc-bak`-style leftovers, one-off rerun scripts. Raw input clones
  and derivative clones follow once the study is done and pushed.
- **Never leave a copy "just in case"** on scratch. If the push is verified,
  the copy is a liability, not a backup.
- Not yet automated: removal of the output clone and the raw-input clone
  after a verified finish, and a free-space check before submitting a big
  array (refuse loudly when scratch is nearly full). Do these when touched.

## Chip away at the monoliths

`templates/index.html` (~7100 lines, most of it one inline `<script>` block)
and `prism_app_runner.py` are legacy monoliths. Whenever a fix or feature
touches logic that lives in either of them, prefer extracting that logic into
its own module rather than adding more code to the monolith:

- **Frontend**: new or modified JS functions belong in `static/js/*.js`
  (see `project_loader.js`, `readiness_panel.js` for the existing pattern),
  not appended to the inline `<script>` block in `templates/index.html`.
  If a function you need to touch is still inline there, moving just that
  function out to a module is preferred over editing it in place.
- **Backend**: new or modified routes/logic belong in `gui/gui_*_routes.py`
  (already split by concern: run, project, cohort, utility, misc, system,
  auth) or `scripts/*.py`, not added to `prism_app_runner.py` itself.

This is opportunistic, scoped to whatever you're already touching for the
issue at hand -- not a mandate to refactor unrelated code nearby just
because it's in the same file.

## Testing

- **Backend**: `pytest` (`tests/*.py`). Run with `python3 -m pytest tests/`.
  A coverage gate (`pytest.ini`, currently 80%) fails the run if new
  untested code drags the total below it -- add tests alongside new
  `scripts/*.py`/`gui/*.py` code, not just the happy path.
- **Frontend**: `static/js/*.js` modules extracted per the rule above get
  tests under `tests_js/*.test.js` (Vitest + jsdom). These are plain
  classic `<script src>` files, not ES modules, so tests load them via
  `tests_js/helpers/loadScript.js` (`window.eval()`, same effective
  semantics as the browser). See `tests_js/README.md` for one-time setup
  (this machine has no system Node.js/sudo, so a portable build is
  downloaded into gitignored `.node-runtime/`) and the pattern for stubbing
  the handful of helpers that still live inline in `templates/index.html`
  vs. loading real `static/js/*.js` dependencies. Run with:
  ```
  export PATH="$(pwd)/.node-runtime/bin:$PATH"
  npm test
  ```
  When extracting a function out of the inline `<script>` per the rule
  above, add a `tests_js/*.test.js` case for it in the same change --
  that's the point of extracting it.

## Pipeline stage handoffs are contracts, not directory checks

This megastudy is a multi-stage pipeline (raw BIDS → MRIQC → fmriprep →
QA subject-list filtering → connectoflow's fmridenoiser → connectomix),
split across this repo and `connectoflow-slurm`. Every stage boundary must
declare, in one place both producer and consumer read, the exact
artifact(s) that mean "done" -- not exit code 0, not a report file, not a
directory existing -- and the exact precondition the next stage requires
before it starts. A consumer must verify its precondition *before*
submitting work and refuse loudly if it fails (matching the
`LoginNodeExecutionError` pattern above), rather than submit N array tasks
that all fail identically. `-d "$dir"` / `.exists()` on a scaffold path
(e.g. a project's `.datalad` directory, an output clone's presence) is
*not* a contract check -- it proves the scaffold was created, not that the
step that populates it ever ran or succeeded.

Two real incidents this pattern would have caught, in this repo alone:
- `check_fmriprep_complete.py` (fixed 2026-09-25, `c197ae2`) checked every
  raw candidate resting-state run had output, when the 2026-09-21
  cross-sectional-design change (`3c7d25a`) meant only the QA-*selected*
  run ever would -- the checker's contract had silently drifted from what
  fmriprep's own selection logic actually promised.
- `build_qa_subject_list.py`'s `--bids-filters-out` (2026-09-21) pinned a
  subject's selected BOLD run to one session without also telling fmriprep
  which session to use for anat, and without disabling fmriprep's own
  session auto-discovery (`--no-track-sessions`) -- the two ends of that
  handoff each had a different idea of what "this subject's session" meant.

Same principle, mirrored in `connectoflow-slurm`'s own CLAUDE.md: see that
repo's `cmd_setup`/`cmd_submit` fix (2026-09-28) for the canonical example
of a `.datalad`-exists check standing in for "inputs were actually
registered," and the real-execution (no mocking) integration test pattern
used to pin the fix -- `tests/integration/test_setup_resume_self_heals_inputs.py`
and `tests/integration/test_submit_refuses_missing_inputs.py` there.
