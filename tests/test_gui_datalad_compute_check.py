"""GUI status must come from a compute node, not the login node (2026-12-15)."""

import compute_node_check
from test_cohort_readiness import _save, client, disposable_project  # noqa: F401

_BROKEN = (False, "ModuleNotFoundError: No module named 'datalad'")
_BARE_APP = {"analysis_level": "participant", "options": [], "mounts": []}


def _stub(monkeypatch, result):
    monkeypatch.setattr(
        compute_node_check, "datalad_works_on_compute_node_cached",
        lambda python=None: result,
    )


def test_environment_badge_is_red_when_the_tool_fails_on_a_compute_node(client, monkeypatch):
    _stub(monkeypatch, _BROKEN)
    data = client.get("/check_hpc_environment").get_json()
    assert data["datalad"] is False
    assert "No module named 'datalad'" in data["datalad_detail"]


def test_environment_badge_is_green_when_a_compute_node_runs_it(client, monkeypatch):
    _stub(monkeypatch, (True, "datalad 1.6.0"))
    assert client.get("/check_hpc_environment").get_json()["datalad"] is True


def test_cohort_readiness_blocks_when_the_tool_fails_on_a_compute_node(
    client, disposable_project, monkeypatch
):
    _stub(monkeypatch, _BROKEN)
    _save(disposable_project, {"container_engine": "apptainer"}, _BARE_APP)
    data = client.get(f"/cohort/readiness?project_id={disposable_project}").get_json()
    check = {c["id"]: c for c in data["checks"]}["datalad_compute"]
    assert check["ok"] is False and check["blocking"] is True
    assert "No module named 'datalad'" in check["detail"]
    assert data["ready"] is False


def test_cohort_readiness_unknown_result_warns_without_blocking(
    client, disposable_project, monkeypatch
):
    _stub(monkeypatch, (None, "Compute-node check timed out"))
    _save(disposable_project, {"container_engine": "apptainer"}, _BARE_APP)
    data = client.get(f"/cohort/readiness?project_id={disposable_project}").get_json()
    check = {c["id"]: c for c in data["checks"]}["datalad_compute"]
    assert check["ok"] is False and check["blocking"] is False
