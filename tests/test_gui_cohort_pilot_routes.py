import shutil
from datetime import datetime

import pytest

import prism_app_runner
import pilot_marker as pm
import gui.gui_cohort_routes as cohort


@pytest.fixture
def client():
    prism_app_runner.app.config["TESTING"] = True
    with prism_app_runner.app.test_client() as c:
        yield c


@pytest.fixture
def proj(tmp_path, monkeypatch):
    """A real project with a runnable cohort config; markers redirected to tmp."""
    monkeypatch.setenv("PRISM_JOB_RECORDS", str(tmp_path / "job_records"))
    monkeypatch.setattr(prism_app_runner, "COHORT_LOG_BASE_DIR", str(tmp_path / "cohort_logs"))
    pid, _ = prism_app_runner.ProjectManager.create_project("pytest_pilot_routes_tmp")
    bids = tmp_path / "bids"
    for s, sess in (("sub-01", 2), ("sub-02", 1)):
        for i in range(sess):
            (bids / s / f"ses-{i + 1}").mkdir(parents=True)
    sif = tmp_path / "app.sif"
    sif.write_text("x")
    common = {"bids_folder": str(bids), "output_folder": str(tmp_path / "out"),
              "container": str(sif), "container_engine": "apptainer",
              "pipeline_app_name": "derivatives"}
    app = {"analysis_level": "participant", "options": [], "mounts": []}
    hpc = {"partition": "hpc", "time": "01:00:00", "mem": "8G", "cpus": 2}
    ctx = {"id": pid, "common": common, "app": app, "hpc": hpc, "tmp": tmp_path}
    _save(ctx)
    yield ctx
    shutil.rmtree(prism_app_runner._resolve_project_dir(prism_app_runner.PROJECTS_DIR, pid),
                  ignore_errors=True)


def _save(ctx, hpc=None):
    ctx["hpc"] = hpc or ctx["hpc"]
    prism_app_runner.ProjectManager.save_project(ctx["id"], {
        "common": ctx["common"], "app": ctx["app"], "hpc": ctx["hpc"],
        "pipelines": {"default": {"name": "default", "common": ctx["common"], "app": ctx["app"]}},
        "active_pipeline": "default"})


def _q(ctx):
    return f"project_id={ctx['id']}&pipeline_id=default"


def _hash(ctx):
    pj = prism_app_runner.ProjectManager.load_project(ctx["id"])
    return pm.settings_hash(prism_app_runner._extract_runtime_config(pj, "default"))


def _marker(ctx, **kw):
    m = pm.new_pilot_marker("sub-01", _hash(ctx), "cohort_x", datetime.now())
    m.update(kw)
    pm.write_marker(ctx["id"], "default", m)
    return m


def _facts_ok(monkeypatch, record=True, sacct="COMPLETED", in_head=True):
    seen = {}

    def find(subject, started, root=None, dataset=None, output_path=None):
        seen["dataset"] = dataset
        return {"finish_id": 7} if record else None

    monkeypatch.setattr(pm, "real_find_record", find)
    monkeypatch.setattr(pm, "real_sacct_state", lambda j: sacct)
    monkeypatch.setattr(pm, "real_in_head", lambda o, s: in_head)
    return seen


def _state(client, ctx):
    return client.get(f"/cohort/pilot_state?{_q(ctx)}").get_json()


def test_state_not_run_and_unknown_project_never_500(client, proj):
    r = client.get(f"/cohort/pilot_state?{_q(proj)}")
    assert r.status_code == 200 and r.get_json()["state"] == "not_run"
    r = client.get("/cohort/pilot_state?project_id=nope_zzz&pipeline_id=default")
    assert r.status_code == 200 and r.get_json()["state"] == "not_run"
    r = client.get("/cohort/pilot_state")
    assert r.status_code == 200 and r.get_json()["state"] == "not_run"
    assert r.get_json()["waived"] is False


def test_state_binds_dataset_and_goes_stale_on_hpc_change(client, proj, monkeypatch):
    _marker(proj)
    seen = _facts_ok(monkeypatch)
    d = _state(client, proj)
    assert d["state"] == "needs_verify" and d["subject"] == "sub-01"
    assert seen["dataset"]  # bound, not None
    _save(proj, hpc={**proj["hpc"], "partition": "other"})
    assert _state(client, proj)["state"] == "stale"


def test_waive_then_stale(client, proj):
    r = client.post("/cohort/pilot_waive", json={"project_id": proj["id"], "pipeline_id": "default"})
    assert r.get_json()["state"] == "waived"
    d = _state(client, proj)
    assert d["state"] == "waived" and d["waived"] is True
    _save(proj, hpc={**proj["hpc"], "mem": "16G"})
    assert _state(client, proj)["state"] == "stale"


def test_candidates_and_pilot_list_path(client, proj):
    r = client.get(f"/cohort/pilot_candidates?{_q(proj)}").get_json()
    assert [s["id"] for s in r["subjects"]] == ["sub-01", "sub-02"]
    assert r["single_session"] == ["sub-02"] and r["existing_pilot"] is None
    cfg = cohort_cfg(client, proj)
    # exact name submit_bids_cohort.sh writes for subj_list_suffix="_pilot":
    # ${SUBJ_LISTS_DIR}/${DS}_subjects_pilot.txt
    from pathlib import Path
    lists = Path(cfg["paths"]["subject_lists_dir"])
    lists.mkdir(parents=True, exist_ok=True)
    (lists / f"{cfg['datasets'][0]}_subjects_pilot.txt").write_text("sub-02\n")
    r = client.get(f"/cohort/pilot_candidates?{_q(proj)}").get_json()
    assert r["existing_pilot"] == "sub-02"


def cohort_cfg(client, proj):
    return client.get(f"/cohort/preview_config?{_q(proj)}").get_json().get("config") or \
        client.get(f"/cohort/preview_config?{_q(proj)}").get_json()


def _completeness(monkeypatch, missing=(), supported=True, error=None):
    calls = []

    def fake(cfg, base_dir):
        calls.append(1)
        return {"ok": not missing, "supported": supported, "pipeline": "x",
                "missing_items": list(missing), "stats": None, "error": error}

    monkeypatch.setattr(cohort, "_pipeline_completeness_status", fake)
    return calls


def _verify(client, ctx):
    return client.post("/cohort/pilot_verify", json={"project_id": ctx["id"], "pipeline_id": "default"})


def test_verify_passes_when_subject_not_in_missing(client, proj, monkeypatch):
    _marker(proj)
    _facts_ok(monkeypatch)
    calls = _completeness(monkeypatch, missing=["sub-010/anat/foo", "sub-02: bar"])
    r = _verify(client, proj)
    assert r.status_code == 200 and r.get_json()["state"] == "done" and calls
    assert pm.read_marker(proj["id"], "default")["verified"]["ok"] is True


def test_verify_fails_when_subject_missing(client, proj, monkeypatch):
    _marker(proj)
    _facts_ok(monkeypatch)
    _completeness(monkeypatch, missing=["sub-01/ses-1/func/x.nii.gz"])
    d = _verify(client, proj).get_json()
    assert d["state"] == "failed"
    assert pm.read_marker(proj["id"], "default")["verified"]["ok"] is False


def test_verify_infrastructure_error_is_502_and_marker_untouched(client, proj, monkeypatch):
    _marker(proj)
    _facts_ok(monkeypatch)
    before = pm.read_marker(proj["id"], "default")
    _completeness(monkeypatch, supported=False, error="no checker for app")
    r = _verify(client, proj)
    assert r.status_code == 502 and r.get_json()["error"] == (
        "No output checker exists for this pipeline; waive the pilot instead.")
    assert pm.read_marker(proj["id"], "default") == before
    assert _state(client, proj)["state"] == "needs_verify"
    # retry succeeds
    _completeness(monkeypatch)
    r = _verify(client, proj)
    assert r.status_code == 200 and r.get_json()["state"] == "done"


def test_verify_refused_unless_needs_verify(client, proj, monkeypatch):
    calls = _completeness(monkeypatch)
    r = _verify(client, proj)
    assert r.status_code == 409 and not calls
    _marker(proj)
    _facts_ok(monkeypatch, sacct="RUNNING")
    assert _verify(client, proj).status_code == 409 and not calls


# ---- cohort_run ----
@pytest.fixture
def launched(monkeypatch):
    cmds = []
    monkeypatch.setattr(cohort, "_run_cohort_async",
                        lambda job_id, cmd, log_file, extra_env=None: cmds.append(cmd))
    return cmds


def _run(client, ctx, **kw):
    body = {"command": "submit", "project_id": ctx["id"], "pipeline_id": "default"}
    body.update(kw)
    return client.post("/cohort/run", json=body)


def test_submit_refused_without_pilot(client, proj, launched):
    r = _run(client, proj)
    assert r.status_code == 409
    d = r.get_json()
    assert d["pilot_state"] == "not_run" and d["error"] and not launched


def test_dry_run_and_pilot_never_refused(client, proj, launched):
    assert _run(client, proj, dry_run=True).status_code == 200
    assert _run(client, proj, pilot=True, pilot_subject="sub-01").status_code == 200


def test_submit_allowed_when_waived_or_done(client, proj, launched, monkeypatch):
    client.post("/cohort/pilot_waive", json={"project_id": proj["id"], "pipeline_id": "default"})
    assert _run(client, proj).status_code == 200
    _marker(proj, verified={"ok": True, "detail": "", "at": "x"})
    _facts_ok(monkeypatch)
    assert _state(client, proj)["state"] == "done"
    assert _run(client, proj).status_code == 200


def test_pilot_run_writes_marker_and_passes_flag(client, proj, launched):
    r = _run(client, proj, pilot=True, pilot_subject="sub-02")
    job_id = r.get_json()["job_id"]
    m = pm.read_marker(proj["id"], "default")
    assert m["subject"] == "sub-02" and m["launch_job_id"] == job_id
    assert m["hash"] == _hash(proj)
    cmd = launched[0]
    i = cmd.index("--pilot-subject")
    assert cmd[i + 1] == "sub-02" and "--pilot" in cmd


def test_launch_failure_makes_pilot_failed(client, proj, launched):
    job_id = _run(client, proj, pilot=True, pilot_subject="sub-01").get_json()["job_id"]
    with cohort._cohort_jobs_lock:
        cohort._cohort_jobs[job_id]["status"] = "failed"
    d = _state(client, proj)
    assert d["state"] == "failed"


def test_readiness_has_pilot_done(client, proj):
    checks = client.get(f"/cohort/readiness?{_q(proj)}").get_json()["checks"]
    c = {x["id"]: x for x in checks}["pilot_done"]
    assert c["ok"] is False and c["blocking"] is True and c["label"] == "Pilot done for this config"
    client.post("/cohort/pilot_waive", json={"project_id": proj["id"], "pipeline_id": "default"})
    checks = client.get(f"/cohort/readiness?{_q(proj)}").get_json()["checks"]
    assert {x["id"]: x for x in checks}["pilot_done"]["ok"] is True


def test_pilot_state_is_polled():
    assert "/cohort/pilot_state" in prism_app_runner.POLLED_ENDPOINTS


@pytest.mark.parametrize("setup,state", [
    (None, "not_run"), ("stale", "stale"), ("running", "running"),
    ("needs_verify", "needs_verify"), ("failed", "failed")])
def test_readiness_failnote_is_state_specific(client, proj, monkeypatch, setup, state):
    if setup == "stale":
        _marker(proj, hash="old")
    elif setup:
        _marker(proj)
        _facts_ok(monkeypatch, sacct="RUNNING" if setup == "running" else
                  "FAILED" if setup == "failed" else "COMPLETED")
    checks = client.get(f"/cohort/readiness?{_q(proj)}").get_json()["checks"]
    c = {x["id"]: x for x in checks}["pilot_done"]
    assert _state(client, proj)["state"] == state
    assert c["failNote"] == c["detail"] and c["detail"] != "OK."
    if state == "needs_verify":
        assert "verify" in c["failNote"]


def test_marker_write_failure_registers_no_job(client, proj, launched, monkeypatch):
    def boom(*a, **k):
        raise OSError("disk full")
    monkeypatch.setattr(pm, "write_marker", boom)
    before = set(cohort._cohort_jobs)
    r = _run(client, proj, pilot=True, pilot_subject="sub-01")
    assert r.status_code == 500 and "disk full" in r.get_json()["error"]
    assert set(cohort._cohort_jobs) == before and not launched


def test_pilot_response_reports_marker(client, proj, launched):
    d = _run(client, proj, pilot=True, pilot_subject="sub-01").get_json()
    assert d["pilot_marker"] is True and "warning" not in d
    d = _run(client, proj, pilot=True).get_json()
    assert d["pilot_marker"] is False
    assert d["warning"] == ("Pilot launched without a chosen subject; it cannot satisfy "
                            "the pilot gate. Choose a pilot subject.")


def test_verify_fails_closed_on_pipeline_dir_not_found(client, proj, monkeypatch):
    _marker(proj)
    _facts_ok(monkeypatch)
    before = pm.read_marker(proj["id"], "default")
    _completeness(monkeypatch, missing=["Pipeline directory not found: /x/y"])
    r = _verify(client, proj)
    assert r.status_code == 502 and "not found" in r.get_json()["error"]
    assert pm.read_marker(proj["id"], "default") == before


def test_verify_fails_closed_on_any_unnamed_item(client, proj, monkeypatch):
    _marker(proj)
    _facts_ok(monkeypatch)
    _completeness(monkeypatch, missing=["something odd", "sub-02: x"])
    assert _verify(client, proj).status_code == 502


def test_verify_other_subjects_missing_still_passes(client, proj, monkeypatch):
    _marker(proj)
    _facts_ok(monkeypatch)
    _completeness(monkeypatch, missing=["sub-02: x"])
    assert _verify(client, proj).get_json()["state"] == "done"


@pytest.mark.parametrize("job,want", [
    (None, None), ({"status": "running"}, "running"), ({"status": "starting"}, "running"),
    ({"status": "completed", "returncode": 0}, "completed"),
    ({"status": "failed", "returncode": 1}, "failed"),
    ({"status": "cancelled"}, "failed")])
def test_launch_status_fact_mapping(client, proj, launched, monkeypatch, job, want):
    seen = {}
    real = pm.pilot_state

    def spy(marker, h, out, facts):
        seen["v"] = facts.launch_status()
        return real(marker, h, out, facts)
    monkeypatch.setattr(pm, "pilot_state", spy)
    _marker(proj, launch_job_id="jobX")
    if job:
        cohort._cohort_jobs["jobX"] = job
    try:
        _state(client, proj)
    finally:
        cohort._cohort_jobs.pop("jobX", None)
    assert seen["v"] == want


def test_find_record_bound_to_dataset_and_output_path(client, proj, monkeypatch):
    _marker(proj)
    seen = {}

    def find(subject, started, root=None, dataset=None, output_path=None):
        seen.update(dataset=dataset, output_path=output_path)
        return None
    monkeypatch.setattr(pm, "real_find_record", find)
    _state(client, proj)
    assert seen["output_path"] == str(proj["tmp"] / "out") and seen["dataset"]


def test_pilot_marker_invalid_id_is_400(client, proj, launched):
    r = client.post("/cohort/run", json={"command": "submit", "project_id": proj["id"],
                                         "pipeline_id": "bad id!", "pilot": True,
                                         "pilot_subject": "sub-01"})
    assert r.status_code in (400, 404)


def test_completeness_checker_sees_real_output(tmp_path, monkeypatch):
    """Real checker, no fakes: output_dir is the pipeline folder itself."""
    from pathlib import Path
    monkeypatch.setattr(cohort.login_node_hygiene, "compute_node_cmd", lambda c, **k: c)
    bids = tmp_path / "bids"
    (bids / "sub-01" / "anat").mkdir(parents=True)
    (bids / "sub-01" / "anat" / "sub-01_T1w.nii.gz").write_text("x")
    out = tmp_path / "derivatives" / "freesurfer"
    (out / "logs").mkdir(parents=True)
    cfg = {"paths": {"input_dir": str(bids), "output_dir": str(out)},
           "bids_app": {"app_name": "freesurfer"}}
    res = cohort._pipeline_completeness_status(cfg, Path(prism_app_runner.__file__).parent)
    assert res["supported"] and res["error"] is None
    assert any("sub-01" in m for m in res["missing_items"])
    assert not any("Pipeline directory not found" in m for m in res["missing_items"])


# ---- round 3 ----
MRIQC_WARN = "[WARNING] MRIQC group reports missing (group_T1w.html, group_bold.html, etc.)"


def _verify_with(client, proj, monkeypatch, missing):
    _marker(proj)
    _facts_ok(monkeypatch)
    _completeness(monkeypatch, missing=missing)
    return _verify(client, proj)


def test_verify_ignores_subjectless_warning(client, proj, monkeypatch):
    r = _verify_with(client, proj, monkeypatch, [MRIQC_WARN])
    assert r.status_code == 200 and r.get_json()["state"] == "done"


@pytest.mark.parametrize("item", [
    "[WARNING] Pipeline directory not found: /x/y",
    "[ERROR] Pipeline directory not found: /x/y",
    "[ERROR] something subject-less",
    "something unprefixed"])
def test_verify_still_fails_closed(client, proj, monkeypatch, item):
    assert _verify_with(client, proj, monkeypatch, [MRIQC_WARN, item]).status_code == 502


def test_verify_subject_item_records_failure(client, proj, monkeypatch):
    r = _verify_with(client, proj, monkeypatch,
                     [MRIQC_WARN, "[ERROR] MRIQC HTML report missing for subject: sub-01"])
    assert r.status_code == 200 and r.get_json()["state"] == "failed"
    assert pm.read_marker(proj["id"], "default")["verified"]["ok"] is False


def _mriqc_tree(tmp_path, complete=True):
    bids = tmp_path / "bids"
    (bids / "sub-01" / "anat").mkdir(parents=True)
    (bids / "sub-01" / "anat" / "sub-01_T1w.nii.gz").write_text("x")
    out = tmp_path / "derivatives" / "mriqc"
    (out / "logs").mkdir(parents=True)
    if complete:
        (out / "sub-01_T1w.html").write_text("<html/>")
        (out / "sub-01" / "anat").mkdir(parents=True)
        (out / "sub-01" / "anat" / "sub-01_T1w.json").write_text("{}")
    return {"paths": {"input_dir": str(bids), "output_dir": str(out)},
            "bids_app": {"app_name": "mriqc"}}


def test_real_mriqc_checker_pilot_verify_would_pass(client, proj, tmp_path, monkeypatch):
    from pathlib import Path
    monkeypatch.setattr(cohort.login_node_hygiene, "compute_node_cmd", lambda c, **k: c)
    cfg = _mriqc_tree(tmp_path)
    real = cohort._pipeline_completeness_status(cfg, Path(prism_app_runner.__file__).parent)
    assert any("group reports" in m for m in real["missing_items"])  # the warning exists
    _marker(proj)
    _facts_ok(monkeypatch)
    monkeypatch.setattr(cohort, "_pipeline_completeness_status", lambda c, b: real)
    r = _verify(client, proj)
    assert r.status_code == 200 and r.get_json()["state"] == "done"


# ---- output-folder name guard ----
@pytest.fixture
def no_subprocess(monkeypatch):
    calls = []
    monkeypatch.setattr(cohort.subprocess, "run", lambda *a, **k: calls.append(a) or (_ for _ in ()).throw(AssertionError("ran")))
    return calls


def _cfg(out, app):
    return {"paths": {"input_dir": "/b", "output_dir": out}, "bids_app": {"app_name": app}}


@pytest.mark.parametrize("out,app", [
    ("/cl/141_qsiprep", "qsiprep"),
    ("/cl/derivatives/qsiprep", "fmriprep"),
    ("/cl/fmriprep/v1", "fmriprep@v2"),
    ("/cl/other/v1", "fmriprep@v1"),
])
def test_guard_mismatch_no_subprocess(out, app, no_subprocess):
    from pathlib import Path
    res = cohort._pipeline_completeness_status(_cfg(out, app), Path("."))
    assert res["ok"] is False and res["supported"] is True and res["missing_items"] == []
    assert res["stats"] is None
    name = Path(out).name
    assert res["error"] == (f"Output folder name '{name}' does not match app '{app}'; "
                            f"the output check needs <derivatives>/{app}.")
    assert not no_subprocess


def test_guard_decoy_sibling_not_inspected(tmp_path, monkeypatch):
    from pathlib import Path
    (tmp_path / "qsiprep" / "sub-01").mkdir(parents=True)  # decoy
    (tmp_path / "141_qsiprep").mkdir()
    ran = []
    monkeypatch.setattr(cohort.subprocess, "run", lambda *a, **k: ran.append(a))
    res = cohort._pipeline_completeness_status(_cfg(str(tmp_path / "141_qsiprep"), "qsiprep"), Path("."))
    assert res["error"] and not ran


def test_guard_allows_matching_cases(monkeypatch):
    from pathlib import Path
    ran = []

    class P:
        stdout = "{}"
        stderr = ""
    monkeypatch.setattr(cohort.login_node_hygiene, "compute_node_cmd", lambda c, **k: c)
    monkeypatch.setattr(cohort.subprocess, "run", lambda *a, **k: ran.append(a) or P())
    for out, app in (("/x/FreeSurfer", "freesurfer"), ("/x/fmriprep/V1", "fmriprep@v1"),
                     ("/x/anything", "qsirecon")):
        n = len(ran)
        res = cohort._pipeline_completeness_status(_cfg(out, app), Path("."))
        assert len(ran) == n + 1 and res["error"] is None, (out, app)


def test_verify_turns_guard_into_502(client, proj, monkeypatch):
    _marker(proj)
    _facts_ok(monkeypatch)
    monkeypatch.setattr(cohort, "_pipeline_completeness_status",
                        lambda c, b: {"ok": False, "supported": True, "pipeline": "x",
                                      "missing_items": [], "stats": None,
                                      "error": "Output folder name 'a' does not match app 'b'; x"})
    assert _verify(client, proj).status_code == 502
