import json
import logging
import os
import re
import subprocess
import sys
import threading
import time
import uuid
from datetime import datetime
from pathlib import Path
from typing import Any, Callable

from flask import jsonify, request

import login_node_hygiene
import pilot_marker

_cohort_jobs: dict[str, Any] = {}
_cohort_jobs_lock = threading.Lock()


def _datalad_subprocess_env() -> dict:
    env = os.environ.copy()
    # Ensure ~/.local/bin is on PATH so datalad-slurm extension is visible
    local_bin = str(Path.home() / ".local" / "bin")
    if local_bin not in env.get("PATH", ""):
        env["PATH"] = local_bin + ":" + env.get("PATH", "")
    return env


# Known-state commands only -- never `git status`/`diff`: those compare
# index vs. worktree and hang on repos with git-annex keys-DB drift (134,
# see CLAUDE.md). `ls-files --others` lists untracked paths without running
# any annex filter; rev-list only walks the object graph. One script, so
# one srun on a login node.
_GIT_SYNC_SCRIPT = r"""
set -o pipefail
cd "$1" || exit 1
branch=$(git symbolic-ref --short -q HEAD)
# The .annex-slurm-managed marker is untracked by design (134 carries one).
untracked=$(git ls-files --others --exclude-standard -- . ':!.annex-slurm-managed' | wc -l) || exit 1
unpushed=0
if [ -n "$branch" ] && git rev-parse --verify -q "refs/remotes/origin/$branch" >/dev/null; then
    unpushed=$(git rev-list --count "origin/$branch..HEAD") || exit 1
fi
printf '%s\t%s\t%s\n' "$branch" "$untracked" "$unpushed"
"""


def _git_sync_status(path: str) -> dict[str, Any]:
    """Whether a git-annex/datalad clone at `path` is fully synced to its
    origin remote: no untracked output left behind, nothing committed
    locally that hasn't made it to `refs/remotes/origin/<branch>`.
    Deliberately does no network I/O (no `git fetch`) -- it only compares
    against the remote-tracking ref left behind by the last successful
    push, the same no-network property scripts/check_output_sync.sh relies on.

    "uncommitted" counts untracked paths only: edits to already-tracked
    unlocked files can't be seen without a worktree comparison, which is
    exactly what hangs. annex-slurm-finish commits explicit paths, and the
    drop this gates refuses on its own to drop content with no verified
    remote copy. Runs via srun on a bare login node. Returns
    {ok, branch, uncommitted, unpushed, error}.
    """
    result: dict[str, Any] = {
        "ok": False,
        "branch": None,
        "uncommitted": 0,
        "unpushed": 0,
        "error": None,
    }
    if not (Path(path) / ".git").is_dir():
        result["error"] = "Not a git repository."
        return result

    cmd = login_node_hygiene.compute_node_cmd(
        ["bash", "-c", _GIT_SYNC_SCRIPT, "git-sync", path], time="00:15:00", mem="2G"
    )
    try:
        proc = subprocess.run(cmd, capture_output=True, text=True, timeout=900)
    except subprocess.TimeoutExpired:
        result["error"] = "Timed out checking git status."
        return result
    if proc.returncode != 0:
        error_text = (proc.stderr or proc.stdout).strip().splitlines()
        result["error"] = (
            f"broken or unreadable git repository: {error_text[0] if error_text else ''}"
        )
        return result

    branch, untracked, unpushed = (proc.stdout.rstrip("\n").split("\t") + ["", "0", "0"])[:3]
    result["branch"] = branch or None
    result["uncommitted"] = int(untracked or 0)
    result["unpushed"] = int(unpushed or 0)
    result["ok"] = result["uncommitted"] == 0 and result["unpushed"] == 0
    return result


def _pipeline_completeness_status(cohort_cfg: dict[str, Any], base_dir: Path) -> dict[str, Any]:
    """Whether the BIDS App that actually ran for this cohort produced its
    full expected output set, per scripts/check_app_output.py's per-pipeline
    checkers (the same ones behind the "Verify Output" panel). A clean/
    pushed git clone (_git_sync_status) only proves whatever got committed
    made it to the remote -- it says nothing about whether the run itself
    was complete, and different BIDS Apps expect entirely different file
    sets, so that has to be checked per pipeline, not inferred from git
    state. Returns {ok, supported, pipeline, missing_items, stats, error}.
    `supported=False` means no checker is registered for this project's
    pipeline_app_name at all (e.g. a custom/unlisted BIDS App) -- callers
    must not treat that the same as `ok=True`.
    """
    bids_dir = cohort_cfg["paths"]["input_dir"]
    derivatives_dir = cohort_cfg["paths"]["output_dir"]
    app_name = cohort_cfg["bids_app"]["app_name"]
    expected_sessions = cohort_cfg["bids_app"].get("expected_sessions") or []

    script_path = base_dir / "scripts" / "check_app_output.py"
    base_name, _, variant = app_name.partition("@")
    out_path = Path(derivatives_dir)
    if base_name.lower() == "qsirecon" and not variant:
        name_ok = True  # output_dir is the derivatives dir itself
    elif variant:
        name_ok = (out_path.name.lower() == variant.lower()
                   and out_path.parent.name.lower() == base_name.lower())
    else:
        name_ok = out_path.name.lower() == base_name.lower()
    if not name_ok:
        return {
            "ok": False, "supported": True, "pipeline": app_name,
            "missing_items": [], "stats": None,
            "error": (f"Output folder name '{out_path.name}' does not match app "
                      f"'{app_name}'; the output check needs <derivatives>/{app_name}."),
        }
    # check_app_output.py resolves <derivatives_dir>/<app_name>[/<variant>];
    # cohort output_dir already IS that pipeline folder, so hand it the parent
    # (qsirecon without a variant is resolved as derivatives_dir itself).
    if base_name.lower() == "qsirecon" and not variant:
        checker_deriv = out_path
    elif variant:
        checker_deriv = out_path.parent.parent
    else:
        checker_deriv = out_path.parent
    cmd = [
        sys.executable, str(script_path),
        bids_dir, str(checker_deriv),
        "-p", app_name,
        "--json", "--quiet",
    ]
    if expected_sessions:
        cmd.extend(["--sessions", ",".join(expected_sessions)])
    try:
        proc = subprocess.run(
            login_node_hygiene.compute_node_cmd(cmd, time="00:15:00", mem="4G"),
            capture_output=True, text=True, timeout=900, cwd=str(base_dir),
        )
    except subprocess.TimeoutExpired:
        return {
            "ok": False, "supported": True, "pipeline": app_name,
            "missing_items": [], "stats": None,
            "error": "Timed out running output completeness check.",
        }

    try:
        parsed = json.loads(proc.stdout)
    except (json.JSONDecodeError, TypeError):
        parsed = None

    if parsed is None:
        # Either the checker crashed, or the pipeline isn't one it knows
        # about -- check_app_output.py's main() prints "Error: Unknown
        # pipeline: ..." to stderr and exits non-zero without emitting JSON
        # in that case (BIDSOutputValidator.PIPELINE_CHECKERS lookup).
        return {
            "ok": False, "supported": False, "pipeline": app_name,
            "missing_items": [], "stats": None,
            "error": (
                (proc.stderr or "").strip()[-500:]
                or f"No automated output-completeness checker is available for pipeline '{app_name}'."
            ),
        }

    pipeline_result = (parsed.get("pipelines") or {}).get(app_name) or {}
    missing_items = pipeline_result.get("missing_items") or []
    return {
        "ok": not missing_items,
        "supported": True,
        "pipeline": app_name,
        "missing_items": missing_items,
        "stats": pipeline_result.get("stats"),
        "error": None,
    }


def _setup_marker(cohort_cfg: dict[str, Any]) -> tuple[bool, str]:
    """(ok, detail) from the marker `submit_bids_cohort.sh setup` leaves in
    the output clone: line 1 date, line 2 the output URL it was set up for."""
    entry = cohort_cfg["datasets"][0]
    dataset = entry["id"] if isinstance(entry, dict) else entry
    url = cohort_cfg["datalad"]["output_url_template"].replace("{dataset_id}", dataset, 1)
    marker = Path(cohort_cfg["paths"]["output_dir"]) / ".git" / "prism_setup_done"
    try:
        lines = marker.read_text(encoding="utf-8").splitlines()
    except (OSError, UnicodeDecodeError):
        lines = []
    if lines[1:2] != [url]:
        return False, "Run Setup."
    return True, f"Set up {lines[0]}."


def _run_cohort_async(
    job_id: str,
    cmd: list[str],
    log_file: Path,
    extra_env: dict[str, str] | None = None,
) -> None:
    log_file.parent.mkdir(parents=True, exist_ok=True)
    with _cohort_jobs_lock:
        _cohort_jobs[job_id]["status"] = "running"

    try:
        import os as _os
        env = _os.environ.copy()
        # Ensure ~/.local/bin is on PATH so datalad-slurm extension is visible
        local_bin = str(Path.home() / ".local" / "bin")
        if local_bin not in env.get("PATH", ""):
            env["PATH"] = local_bin + ":" + env.get("PATH", "")
        env.update(extra_env or {})
        with open(log_file, "w") as lf:
            process = subprocess.Popen(
                cmd,
                stdout=lf,
                stderr=subprocess.STDOUT,
                text=True,
                env=env,
            )
        with _cohort_jobs_lock:
            _cohort_jobs[job_id]["pid"] = process.pid

        returncode = process.wait()
        with _cohort_jobs_lock:
            _cohort_jobs[job_id]["returncode"] = returncode
            _cohort_jobs[job_id]["status"] = (
                "completed" if returncode == 0 else "failed"
            )
            _cohort_jobs[job_id]["finished_at"] = time.time()
    except Exception as exc:
        logging.exception("Cohort job %s crashed", job_id)
        with _cohort_jobs_lock:
            _cohort_jobs[job_id]["status"] = "failed"
            _cohort_jobs[job_id]["error"] = str(exc)
            _cohort_jobs[job_id]["finished_at"] = time.time()


def register_cohort_routes(
    app,
    *,
    base_dir: Path,
    log_dir: Path,
    ensure_logs_dir: Callable[[], None],
    resolve_project_dir: Callable[[str], Path],
    load_project: Callable[[str], dict[str, Any] | None],
    extract_runtime_config: Callable[[dict[str, Any], str | None], dict[str, Any]],
    derive_cohort_config: Callable[..., dict[str, Any]],
    server_datalad_bin: Callable[[], str] = lambda: "",
) -> None:
    cohort_script = base_dir / "scripts" / "submit_bids_cohort.sh"

    def _build_cohort_config(project_id, pipeline_id, max_concurrent, batch_size=None):
        """Load the project, derive its cohort config, and validate it's
        actually runnable. Returns (cohort_cfg, error_response_or_None)."""
        if not project_id:
            return None, (jsonify({"error": "project_id is required"}), 400)

        project_json = load_project(project_id)
        if project_json is None:
            return None, (jsonify({"error": f"Project not found: {project_id}"}), 404)

        runtime_cfg = extract_runtime_config(project_json, pipeline_id or None)
        project_dir = resolve_project_dir(project_id)

        try:
            cohort_cfg = derive_cohort_config(
                runtime_cfg,
                project_dir=project_dir,
                max_concurrent=max_concurrent,
                batch_size=batch_size,
            )
        except ValueError as exc:
            return None, (jsonify({"error": str(exc)}), 400)

        container = cohort_cfg["paths"]["container"]
        if not container or not os.path.exists(container):
            return None, (
                jsonify({"error": f"Container Image not found: {container}"}),
                400,
            )

        return cohort_cfg, None

    def _cohort_readiness_checks(project_id, pipeline_id, max_concurrent, batch_size=None):
        """Load the project fresh and run every cohort-run precondition as a
        full checklist (not stop-at-first-error), mirroring
        gui_run_routes.py::_local_run_checks for the Quick Test path so both
        entry points' step-tracker UI can render the same shape. Returns
        (cohort_cfg_or_None, checks) where each check is
        {id, label, ok, blocking, detail}.
        """
        checks = []

        def add(check_id, label, ok, blocking=True, detail=""):
            checks.append(
                {"id": check_id, "label": label, "ok": ok, "blocking": blocking, "detail": detail}
            )

        if not project_id:
            add("project", "Project selected", False, detail="No project_id provided.")
            return None, checks

        project_json = load_project(project_id)
        if project_json is None:
            add("project", "Project selected", False, detail=f"Project not found: {project_id}")
            return None, checks
        add("project", "Project selected", True)

        runtime_cfg = extract_runtime_config(project_json, pipeline_id or None)
        common = runtime_cfg.get("common", {})
        hpc = runtime_cfg.get("hpc", {})

        bids_folder = common.get("bids_folder")
        add(
            "bids_folder", "BIDS Dataset Folder", bool(bids_folder),
            detail="Set." if bids_folder else "Not set.",
        )

        output_folder = common.get("output_folder")
        add(
            "output_folder", "Output Folder", bool(output_folder),
            detail="Set." if output_folder else "Not set.",
        )

        engine = common.get("container_engine", "apptainer")
        add(
            "container_engine",
            "Container engine is Apptainer/Singularity",
            engine != "docker",
            detail=(
                "OK." if engine != "docker"
                else "SLURM array execution only supports Apptainer/Singularity, not Docker."
            ),
        )

        for field, label in (
            ("partition", "SLURM Partition"),
            ("time", "SLURM Time"),
            ("mem", "SLURM Memory"),
            ("cpus", "SLURM CPUs"),
        ):
            value = hpc.get(field)
            add(
                f"hpc_{field}", label, bool(value),
                detail="Set." if value else "Not set -- fill in Advanced: SLURM Settings.",
            )

        import compute_node_check  # lazy -- scripts/ is on sys.path at runtime

        dl_ok, dl_detail = compute_node_check.datalad_works_on_compute_node_cached()
        add(
            "datalad_compute",
            "DataLad runs on a compute node",
            dl_ok is True,
            blocking=dl_ok is not None,  # unknown (timeout) warns, never blocks
            detail=dl_detail if dl_ok is not True else "OK.",
        )

        # Only attempt to derive the full cohort config (and the checks that
        # depend on it -- container existence, GPU feasibility) once the
        # basics above are in place; derive_cohort_config would just raise
        # on the same missing fields anyway.
        cohort_cfg = None
        if all(c["ok"] for c in checks if c["blocking"]):
            project_dir = resolve_project_dir(project_id)
            try:
                cohort_cfg = derive_cohort_config(
                    runtime_cfg,
                    project_dir=project_dir,
                    max_concurrent=max_concurrent,
                    batch_size=batch_size,
                )
            except ValueError as exc:
                add("cohort_config", "Cohort config derivable", False, detail=str(exc))
                return None, checks

            container = cohort_cfg["paths"]["container"]
            add(
                "container",
                "Container Image",
                bool(container) and os.path.exists(container),
                detail=(
                    "Found." if container and os.path.exists(container)
                    else f"Path does not exist: {container}"
                ),
            )

            # Compare what the scripts compare: the effective app_name vs
            # output_dir_name from derive_cohort_config. The output path is
            # rstripped of "/" before taking its basename, so a trailing "/"
            # does not hide a mismatch.
            bids_app_cfg = cohort_cfg.get("bids_app", {})
            app_name = bids_app_cfg.get("app_name")
            out_name = bids_app_cfg.get("output_dir_name")
            if app_name and out_name:
                same = app_name == out_name
                detail = "OK."
                if not same:
                    detail = f"App name '{app_name}' differs from output folder '{out_name}'."
                    if not common.get("pipeline_app_name"):
                        detail += " pipeline_app_name is not set, so app_name defaults to 'bids_app'."
                add(
                    "app_name_matches_output",
                    "App name matches output folder name",
                    same,
                    detail=detail,
                )

            import app_profiles  # lazy -- scripts/ is on sys.path at runtime

            gpu_warning = app_profiles.check_gpu_request_feasible(cohort_cfg.get("hpc", {}))
            add(
                "gpu_feasibility",
                "GPU partition feasibility",
                not gpu_warning,
                detail=gpu_warning or "OK.",
            )

            resolution = app_profiles.describe_execution_adapter_resolution(
                common, runtime_cfg.get("app", {})
            )
            if resolution:
                add(
                    "execution_adapter",
                    "Execution mode",
                    True,
                    blocking=False,
                    detail=(
                        f"Will use '{resolution['resolved_adapter']}' ({resolution['source']}). "
                        "Confirm this matches your intent."
                    ),
                )

        if cohort_cfg is not None:
            done, detail = _setup_marker(cohort_cfg)
            add("setup_done", "Cohort setup done", done, blocking=False, detail=detail)

        st = _pilot_state_for(project_id, pipeline_id, cohort_cfg)
        passed = st["state"] in ("done", "waived")
        checks.append({
            "id": "pilot_done", "label": "Pilot done for this config",
            "ok": passed, "blocking": True,
            "detail": "OK." if passed else _pilot_refusal_detail(st),
            "failNote": "OK." if passed else _pilot_refusal_detail(st),
        })
        return cohort_cfg, checks

    def _launch_status(job_id):
        """running | completed | failed, or None when the GUI has no record."""
        with _cohort_jobs_lock:
            job = _cohort_jobs.get(job_id)
            job = dict(job) if job else None
        if not job:
            return None
        if job.get("status") in ("failed", "cancelled") or job.get("returncode") not in (None, 0):
            return "failed"
        return "completed" if job.get("status") == "completed" else "running"

    def _current_hash(project_id, pipeline_id):
        pj = load_project(project_id)
        return pilot_marker.settings_hash(extract_runtime_config(pj, pipeline_id or None))

    def _pilot_state_for(project_id, pipeline_id, cohort_cfg=None):
        """Pilot-gate state for a project; never raises (unknown -> not_run)."""
        base = {"state": "not_run", "subject": None, "detail": "", "waived": False}
        try:
            if not project_id or load_project(project_id) is None:
                return base
            marker = pilot_marker.read_marker(project_id, pipeline_id or "default")
            if cohort_cfg is None:
                try:
                    cohort_cfg = derive_cohort_config(
                        extract_runtime_config(load_project(project_id), pipeline_id or None),
                        project_dir=resolve_project_dir(project_id),
                        max_concurrent=None, batch_size=None)
                except ValueError:
                    cohort_cfg = None
            dataset = cohort_cfg["datasets"][0] if cohort_cfg else None
            output_dir = cohort_cfg["paths"]["output_dir"] if cohort_cfg else ""
            launch_id = (marker or {}).get("launch_job_id")
            facts = pilot_marker.PilotFacts(
                find_record=lambda sub, started: pilot_marker.real_find_record(
                    sub, started, dataset=dataset, output_path=output_dir or None),
                sacct_state=lambda j: pilot_marker.real_sacct_state(j),
                in_head=lambda o, sub: pilot_marker.real_in_head(o, sub),
                launch_status=lambda: _launch_status(launch_id),
                now=datetime.now,
            )
            res = pilot_marker.pilot_state(
                marker, _current_hash(project_id, pipeline_id), output_dir, facts)
            res["waived"] = res["state"] == "waived"
            return res
        except Exception as exc:  # polled endpoint: degrade, never 500
            logging.exception("pilot state failed")
            return {**base, "detail": f"pilot state unavailable: {exc}"}

    def _pilot_refusal_detail(st):
        return {
            "not_run": "Run the pilot on one subject (or waive it) before submitting.",
            "stale": "Settings changed since the pilot; re-run or waive it.",
            "running": "The pilot is still running.",
            "needs_verify": "The pilot finished; verify its output first.",
            "failed": "The pilot failed" + (f": {st['detail']}" if st.get("detail") else "."),
        }.get(st["state"], "Pilot not done.")

    def _pilot_args():
        data = request.get_json(silent=True) or {}
        return (data.get("project_id") or "").strip(), (data.get("pipeline_id") or "").strip()

    @app.route("/cohort/pilot_state", methods=["GET"])
    def cohort_pilot_state():
        return jsonify(_pilot_state_for(
            (request.args.get("project_id") or "").strip(),
            (request.args.get("pipeline_id") or "").strip()))

    @app.route("/cohort/pilot_candidates", methods=["GET"])
    def cohort_pilot_candidates():
        project_id = (request.args.get("project_id") or "").strip()
        pipeline_id = (request.args.get("pipeline_id") or "").strip()
        cohort_cfg, err = _build_cohort_config(project_id, pipeline_id, None, None)
        if err:
            return err
        # submit_bids_cohort.sh: ${SUBJ_LISTS_DIR}/${DS}_subjects_pilot.txt
        pilot_list = (Path(cohort_cfg["paths"]["subject_lists_dir"])
                      / f"{cohort_cfg['datasets'][0]}_subjects_pilot.txt")
        return jsonify(pilot_marker.list_pilot_candidates(
            cohort_cfg["paths"]["input_dir"], str(pilot_list)))

    @app.route("/cohort/pilot_verify", methods=["POST"])
    def cohort_pilot_verify():
        project_id, pipeline_id = _pilot_args()
        cohort_cfg, err = _build_cohort_config(project_id, pipeline_id, None, None)
        if err:
            return err
        st = _pilot_state_for(project_id, pipeline_id, cohort_cfg)
        if st["state"] != "needs_verify":
            return jsonify({"error": "Pilot output is not awaiting verification.",
                            "pilot_state": st["state"]}), 409
        subject = st["subject"]
        res = _pipeline_completeness_status(cohort_cfg, base_dir)
        if not res.get("supported", True):
            return jsonify({"error": "No output checker exists for this pipeline; "
                                     "waive the pilot instead."}), 502
        if res.get("error"):
            return jsonify({"error": res["error"]}), 502
        items = [str(m) for m in res.get("missing_items") or []]
        pat = re.compile(r"(?<![A-Za-z0-9])" + re.escape(subject) + r"(?![A-Za-z0-9])")
        # Fail closed: a "not found" item that is not about the pilot subject
        # (e.g. "Pipeline directory not found") or any subject-less item that
        # is not a [WARNING] means the checker did not really inspect the output.
        for m in items:
            if "not found" in m.lower() and not pat.search(m):
                return jsonify({"error": m}), 502
            if "sub-" not in m and not m.startswith("[WARNING]"):
                return jsonify({"error": m}), 502
        hits = [m for m in items if pat.search(m)]
        ok = not hits
        detail = "Output complete." if ok else f"{len(hits)} missing: {'; '.join(hits[:5])}"
        pilot_marker.record_verification(project_id, pipeline_id or "default", ok, detail)
        return jsonify(_pilot_state_for(project_id, pipeline_id, cohort_cfg))

    @app.route("/cohort/pilot_waive", methods=["POST"])
    def cohort_pilot_waive():
        project_id, pipeline_id = _pilot_args()
        if not project_id or load_project(project_id) is None:
            return jsonify({"error": f"Project not found: {project_id}"}), 404
        pilot_marker.write_marker(
            project_id, pipeline_id or "default",
            pilot_marker.waiver_marker(_current_hash(project_id, pipeline_id), datetime.now()))
        return jsonify(_pilot_state_for(project_id, pipeline_id))

    @app.route("/cohort/readiness", methods=["GET"])
    def cohort_readiness():
        """Read-only readiness report for the Full Cohort Run (DataLad SLURM
        array) path -- lets the GUI show everything that needs fixing before
        Setup/Submit, instead of one error per click. Mirrors
        /local_run_readiness's shape for the Quick Test path."""
        project_id = (request.args.get("project_id") or "").strip()
        pipeline_id = (request.args.get("pipeline_id") or "").strip()
        max_concurrent = request.args.get("max_concurrent")
        batch_size = request.args.get("batch_size")

        _cohort_cfg, checks = _cohort_readiness_checks(
            project_id, pipeline_id, max_concurrent, batch_size
        )
        ready = all(c["ok"] for c in checks if c["blocking"])
        return jsonify({"ready": ready, "checks": checks})

    @app.route("/cohort/preview_config", methods=["GET"])
    def cohort_preview_config():
        """Return the cohort config that would be generated for a project,
        without running anything -- lets the GUI show "what will actually
        run" before Setup/Submit, since the config is no longer hand-edited.
        """
        project_id = (request.args.get("project_id") or "").strip()
        pipeline_id = (request.args.get("pipeline_id") or "").strip()
        max_concurrent = request.args.get("max_concurrent")
        batch_size = request.args.get("batch_size")

        cohort_cfg, error_response = _build_cohort_config(
            project_id, pipeline_id, max_concurrent, batch_size
        )
        if error_response:
            return error_response

        import app_profiles  # lazy -- scripts/ is on sys.path at runtime

        gpu_warning = app_profiles.check_gpu_request_feasible(cohort_cfg.get("hpc", {}))
        return jsonify({"config": cohort_cfg, "gpu_warning": gpu_warning})

    @app.route("/cohort/check_storage_sync", methods=["GET"])
    def cohort_check_storage_sync():
        """Read-only: reports whether this project's output clone is fully
        synced to the datalad server -- the precondition for reclaiming
        local HPC disk via /cohort/cleanup_local_storage. The input clone
        is a read-only mirror of the datalad server (nothing local-only can
        ever be lost there), so only the output clone's sync state gates
        reclaiming.
        """
        project_id = (request.args.get("project_id") or "").strip()
        pipeline_id = (request.args.get("pipeline_id") or "").strip()
        max_concurrent = request.args.get("max_concurrent")

        cohort_cfg, error_response = _build_cohort_config(
            project_id, pipeline_id, max_concurrent
        )
        if error_response:
            return error_response

        input_dir = cohort_cfg["paths"]["input_dir"]
        output_dir = cohort_cfg["paths"]["output_dir"]
        output_sync = _git_sync_status(output_dir)

        # Only run the (potentially slow -- walks every subject/session)
        # content-completeness check once git sync already passes; no point
        # deep-scanning a clone that isn't even pushed yet.
        completeness = None
        can_reclaim = output_sync["ok"]
        if output_sync["ok"]:
            completeness = _pipeline_completeness_status(cohort_cfg, base_dir)
            can_reclaim = completeness["ok"]

        return jsonify(
            {
                "dataset": cohort_cfg["datasets"][0],
                "input_dir": input_dir,
                "output_dir": output_dir,
                "input_cloned": (Path(input_dir) / ".git").is_dir(),
                "output_cloned": (Path(output_dir) / ".git").is_dir(),
                "output_sync": output_sync,
                "completeness": completeness,
                "can_reclaim": can_reclaim,
            }
        )

    @app.route("/cohort/cleanup_local_storage", methods=["POST"])
    def cohort_cleanup_local_storage():
        """Manually-triggered only: reclaims local HPC disk for both the
        input and output clones via `datalad drop` -- git-annex's own safe
        drop, which refuses to remove content it can't confirm still
        exists elsewhere (never a raw delete). The dataset's .git/.datalad
        structure stays intact, so a later run can `datalad get` again
        without a full re-clone. Gated on the output clone being fully
        synced, re-verified here server-side rather than trusting an
        earlier GET check -- this is destructive if wrong.
        """
        data = request.get_json(silent=True) or {}
        project_id = (data.get("project_id") or "").strip()
        pipeline_id = (data.get("pipeline_id") or "").strip()
        max_concurrent = data.get("max_concurrent")
        force_unverified = bool(data.get("force_unverified"))
        force_incomplete_output = bool(data.get("force_incomplete_output"))

        cohort_cfg, error_response = _build_cohort_config(
            project_id, pipeline_id, max_concurrent
        )
        if error_response:
            return error_response

        input_dir = cohort_cfg["paths"]["input_dir"]
        output_dir = cohort_cfg["paths"]["output_dir"]

        if (Path(output_dir) / ".git").is_dir():
            # Not overridable, unlike the completeness check below -- there's
            # no "I know why this is expected" story for local-only content
            # that never reached the datalad server, so no force flag can
            # bypass this.
            sync = _git_sync_status(output_dir)
            if not sync["ok"]:
                return (
                    jsonify(
                        {
                            "ok": False,
                            "error": "Output clone is not fully synced -- refusing to drop local content.",
                            "output_sync": sync,
                        }
                    ),
                    409,
                )

            completeness = _pipeline_completeness_status(cohort_cfg, base_dir)
            if not completeness["ok"]:
                if completeness["supported"]:
                    if not force_incomplete_output:
                        error = (
                            f"Output is incomplete for pipeline '{completeness['pipeline']}' -- "
                            f"{len(completeness['missing_items'])} missing item(s). "
                            "Resend with force_incomplete_output=true after confirming this is "
                            "expected (e.g. known-bad subjects) -- this only affects the LOCAL "
                            "HPC copy; the datalad server copy already has everything that was "
                            "pushed and is not touched by this action."
                        )
                    else:
                        error = None
                elif not force_unverified:
                    error = (
                        completeness["error"]
                        + " Content completeness cannot be automatically verified for this "
                        "pipeline -- resend with force_unverified=true after manually "
                        "confirming the output is complete."
                    )
                else:
                    error = None

                if error:
                    return (
                        jsonify(
                            {"ok": False, "error": error, "completeness": completeness}
                        ),
                        409,
                    )

        results: dict[str, Any] = {}
        for label, path in (("input", input_dir), ("output", output_dir)):
            if not (Path(path) / ".git").is_dir():
                results[label] = {"ok": True, "skipped": "not cloned"}
                continue
            try:
                proc = subprocess.run(
                    login_node_hygiene.compute_node_cmd(
                        ["datalad", "drop", "-d", path, "-r", "."], time="00:30:00", mem="4G"
                    ),
                    cwd=path,
                    capture_output=True,
                    text=True,
                    timeout=2400,  # 30 min srun limit + scheduling latency
                    env=_datalad_subprocess_env(),
                )
                results[label] = {
                    "ok": proc.returncode == 0,
                    "output": (proc.stdout or "") + (proc.stderr or ""),
                }
            except subprocess.TimeoutExpired:
                results[label] = {"ok": False, "error": "Timed out running datalad drop."}

        return jsonify({"ok": all(r["ok"] for r in results.values()), "results": results})

    @app.route("/cohort/run", methods=["POST"])
    def cohort_run():
        data = request.get_json(silent=True) or {}
        command = (data.get("command") or "").strip()
        if command not in {"setup", "submit", "submit-subregions", "status"}:
            return jsonify({"error": f"Invalid command: {command}"}), 400

        project_id = (data.get("project_id") or "").strip()
        pipeline_id = (data.get("pipeline_id") or "").strip()
        dry_run = bool(data.get("dry_run", False))
        resume = bool(data.get("resume", False))
        pilot = bool(data.get("pilot", False))
        pilot_subject = (data.get("pilot_subject") or "").strip()
        if pilot_subject and not re.fullmatch(r"sub-[A-Za-z0-9]+", pilot_subject):
            return jsonify({"error": f"Invalid pilot_subject: {pilot_subject}"}), 400
        max_concurrent = data.get("max_concurrent")
        batch_size = data.get("batch_size")

        cohort_cfg, error_response = _build_cohort_config(
            project_id, pipeline_id, max_concurrent, batch_size
        )
        if error_response:
            return error_response

        if command == "submit":
            import app_profiles  # lazy -- scripts/ is on sys.path at runtime

            gpu_error = app_profiles.check_gpu_request_feasible(cohort_cfg.get("hpc", {}))
            if gpu_error:
                return jsonify({"error": gpu_error}), 400
            if not dry_run and not pilot:
                st = _pilot_state_for(project_id, pipeline_id, cohort_cfg)
                if st["state"] not in ("done", "waived"):
                    return jsonify({"error": _pilot_refusal_detail(st),
                                    "pilot_state": st["state"]}), 409

        project_dir = resolve_project_dir(project_id)
        cohort_dir = project_dir / "logs" / "cohort"
        cohort_dir.mkdir(parents=True, exist_ok=True)
        timestamp = datetime.now().strftime("%Y%m%d_%H%M%S")
        generated_config_path = cohort_dir / f"cohort_config_{timestamp}.json"
        generated_config_path.write_text(
            json.dumps(cohort_cfg, indent=2) + "\n", encoding="utf-8"
        )

        ensure_logs_dir()
        job_id = (
            f"cohort_{datetime.now().strftime('%Y%m%d_%H%M%S')}_{uuid.uuid4().hex[:6]}"
        )
        log_file = log_dir / f"{job_id}.log"

        cmd = ["bash", str(cohort_script), command, "--config", str(generated_config_path)]
        if dry_run:
            cmd.append("--dry-run")
        if resume:
            cmd.append("--resume")
        if pilot:
            cmd.append("--pilot")
            if pilot_subject:
                cmd.extend(["--pilot-subject", pilot_subject])
        # setup/submit clone, save, prefetch and slurm-schedule: real work.
        # In the allocation run_prefetch sees SLURM_JOB_ID and runs inline.
        # `status` is sacct only and a dry run only prints -- both stay here.
        if command != "status" and not dry_run:
            cmd = login_node_hygiene.compute_node_cmd(
                cmd, time="2-00:00:00", mem="8G", cpus=2
            )

        write_pilot = command == "submit" and pilot and bool(pilot_subject) and not dry_run
        if write_pilot:
            try:
                pilot_marker.write_marker(
                    project_id, pipeline_id or "default",
                    pilot_marker.new_pilot_marker(
                        pilot_subject, _current_hash(project_id, pipeline_id),
                        job_id, datetime.now()))
            except ValueError as exc:
                return jsonify({"error": f"Invalid project or pipeline id: {exc}"}), 400
            except OSError as exc:
                return jsonify({"error": f"Could not write pilot marker: {exc}"}), 500

        with _cohort_jobs_lock:
            _cohort_jobs[job_id] = {
                "id": job_id,
                "command": command,
                "status": "starting",
                "log_file": str(log_file),
                "config_path": str(generated_config_path),
                "pid": None,
                "returncode": None,
                "error": None,
                "started_at": time.time(),
                "finished_at": None,
            }

        server_bin = server_datalad_bin()
        extra_env = {"PRISM_REMOTE_BIN": server_bin} if server_bin else None
        threading.Thread(
            target=_run_cohort_async,
            args=(job_id, cmd, log_file, extra_env),
            daemon=True,
        ).start()

        resp = {
            "job_id": job_id,
            "status": "starting",
            "log_file": str(log_file),
            "config_path": str(generated_config_path),
        }
        if command == "submit" and pilot and not dry_run:
            resp["pilot_marker"] = write_pilot
            if not write_pilot:
                resp["warning"] = ("Pilot launched without a chosen subject; it cannot "
                                   "satisfy the pilot gate. Choose a pilot subject.")
        return jsonify(resp)

    @app.route("/cohort/job_status", methods=["GET"])
    def cohort_job_status():
        job_id = (request.args.get("job_id") or "").strip()
        if not job_id:
            return jsonify({"error": "job_id required"}), 400

        with _cohort_jobs_lock:
            state = _cohort_jobs.get(job_id)
        if not state:
            return jsonify({"error": "job not found"}), 404

        log_file = state.get("log_file", "")
        log_tail = ""
        if log_file and Path(log_file).exists():
            try:
                with open(log_file, "r", errors="replace") as f:
                    log_tail = f.read()
            except OSError:
                pass

        return jsonify(
            {
                "job_id": job_id,
                "command": state.get("command"),
                "status": state.get("status"),
                "returncode": state.get("returncode"),
                "error": state.get("error"),
                "log_tail": log_tail,
            }
        )

    @app.route("/cohort/cancel", methods=["POST"])
    def cohort_cancel():
        data = request.get_json(silent=True) or {}
        job_id = (data.get("job_id") or "").strip()
        if not job_id:
            return jsonify({"error": "job_id required"}), 400

        with _cohort_jobs_lock:
            state = _cohort_jobs.get(job_id)
        if not state:
            return jsonify({"error": "job not found"}), 404

        pid = state.get("pid")
        if pid:
            try:
                os.kill(pid, 15)
                with _cohort_jobs_lock:
                    _cohort_jobs[job_id]["status"] = "cancelled"
            except ProcessLookupError:
                pass

        return jsonify({"job_id": job_id, "status": "cancelled"})
