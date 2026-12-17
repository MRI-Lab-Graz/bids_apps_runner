"""Filesystem-based readiness checks for the Run App step bar.

Every probe runs under a timeout so a hung network filesystem yields an
"unknown" check instead of hanging the request.
"""

import os
import threading
from concurrent.futures import ThreadPoolExecutor

from flask import jsonify, request


_MAX_WORKERS = 8
_POOL = ThreadPoolExecutor(max_workers=_MAX_WORKERS, thread_name_prefix="readiness")
_INFLIGHT = {}  # (operation, path) -> Future, cleared by done-callback
_LOCK = threading.Lock()


def run_with_timeout(fn, timeout, key=None):
    """Return ("ok", value); ("unknown", None) on timeout, probe error, a
    probe for the same key already in flight, or a saturated pool.

    A hung worker thread cannot be killed. One shared bounded pool plus
    in-flight dedupe keeps a dead mount from leaking a thread per poll:
    while a probe for `key` is stuck, later calls return "unknown" at once.
    """
    with _LOCK:
        if (key is not None and key in _INFLIGHT) or len(_INFLIGHT) >= _MAX_WORKERS:
            return "unknown", None
        fut = _POOL.submit(fn)
        slot = key if key is not None else object()
        _INFLIGHT[slot] = fut
    fut.add_done_callback(lambda _f: _drop(slot))
    try:
        return "ok", fut.result(timeout=timeout)
    except Exception:  # timeout or probe failure: cannot tell
        return "unknown", None


def _drop(slot):
    with _LOCK:
        _INFLIGHT.pop(slot, None)


def bulk_location_ok(path, cl_tmp_exists):
    path = (path or "").strip()
    if not os.path.isabs(path):
        return False, "Path must be absolute."
    home = os.path.expanduser("~")
    for bad in ("/usr/people", home):
        if bad and bad != "/" and (path == bad or path.startswith(bad.rstrip("/") + "/")):
            return False, "Bulk data belongs under /cl_tmp, not a home folder."
    if cl_tmp_exists and not path.startswith("/cl_tmp/"):
        return False, "Bulk data belongs under /cl_tmp."
    return True, "OK."


def is_remote_bids(bids_folder, local_dataset_base):
    """Mirror inferBidsSourceMode (bids_source_mode.js): a folder under the
    local clone root is remote-sourced. URL-style values are also remote
    since they are not local paths."""
    bids_folder = (bids_folder or "").strip()
    if "://" in bids_folder:
        return True
    root = (local_dataset_base or "").rstrip("/")
    return bool(root) and bids_folder.startswith(root + "/")


def register_readiness_routes(
    app, *, project_manager_getter, extract_runtime_config,
    check_timeout=5.0, local_dataset_base="",
):
    @app.route("/run_readiness/fs", methods=["GET"])
    def run_readiness_fs():
        checks = []

        def add(cid, label, state, detail=""):
            checks.append({"id": cid, "label": label, "ok": state == "ok",
                           "blocking": True, "detail": detail, "state": state})

        def probe(cid, label, fn, ok_detail, fail_detail, path):
            state, val = run_with_timeout(fn, check_timeout, key=(cid, path))
            if state == "unknown":
                add(cid, label, "unknown", "Filesystem is not responding.")
            else:
                add(cid, label, "ok" if val else "fail", ok_detail if val else fail_detail)

        def done():
            return jsonify({"ready": all(c["ok"] for c in checks), "checks": checks})

        project_id = request.args.get("project_id", "")
        pipeline_id = request.args.get("pipeline_id", "")
        project_json = project_manager_getter().load_project(project_id) if project_id else None
        if project_json is None:
            add("project", "Project selected", "fail",
                f"Project not found: {project_id}" if project_id else "No project_id provided.")
            return done()

        common = extract_runtime_config(project_json, pipeline_id or None).get("common", {})

        bids = (common.get("bids_folder") or "").strip()
        if bids and not is_remote_bids(bids, local_dataset_base):
            probe("bids_exists", "BIDS folder exists", lambda: os.path.isdir(bids),
                  "Found.", f"Folder does not exist: {bids}", bids)
            probe("bids_dataset_description", "BIDS dataset_description.json",
                  lambda: os.path.isfile(os.path.join(bids, "dataset_description.json")),
                  "Found.", f"dataset_description.json missing in {bids}", bids)

        container = common.get("container")
        if common.get("container_engine", "apptainer") != "docker" and container:
            probe("container_file", "Container image file", lambda: os.path.isfile(container),
                  "Found.", f"Container file does not exist: {container}", container)

        cl_state, cl_tmp = run_with_timeout(
            lambda: os.path.isdir("/cl_tmp"), check_timeout, key=("cl_tmp", "/cl_tmp"))
        for cid, label, key in (("output_location", "Output location", "output_folder"),
                                ("scratch_location", "Scratch location", "tmp_folder")):
            val = common.get(key)
            if val and cl_state == "unknown":
                add(cid, label, "unknown", "Filesystem is not responding.")
            elif val:
                ok, detail = bulk_location_ok(val, cl_tmp)
                add(cid, label, "ok" if ok else "fail", detail)
        return done()
