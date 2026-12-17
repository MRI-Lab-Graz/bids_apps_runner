"""On a node-hosted GUI (PRISM_GUI_ON_NODE) Local runs are refused up front."""

import subprocess

from gui_node import LOCAL_REFUSAL
from test_cohort_storage_sync import (  # noqa: F401  (fixtures)
    _save_runnable_project,
    client,
    disposable_project,
)


class _Spawned:
    called = False


def _no_popen(monkeypatch):
    """Stub Popen; tests assert `_Spawned.called` (an in-route raise could be swallowed)."""
    _Spawned.called = False

    def stub(*a, **k):
        _Spawned.called = True
        raise OSError("stubbed Popen")

    monkeypatch.setattr(subprocess, "Popen", stub)


def _post(client, project, tmp_path, **extra):
    _save_runnable_project(project, tmp_path, tmp_path / "out")
    body = {"project_id": project, "config_path": f"{project}.json", **extra}
    return client.post("/run_app", json=body)


def test_run_app_refused_on_gui_node(client, disposable_project, tmp_path, monkeypatch):
    monkeypatch.setenv("PRISM_GUI_ON_NODE", "1")
    _no_popen(monkeypatch)
    resp = _post(client, disposable_project, tmp_path)
    assert resp.status_code == 409
    assert resp.get_json()["error"] == LOCAL_REFUSAL
    assert not _Spawned.called


def test_run_app_dry_run_not_refused_on_gui_node(client, disposable_project, tmp_path, monkeypatch):
    monkeypatch.setenv("PRISM_GUI_ON_NODE", "1")
    _no_popen(monkeypatch)
    resp = _post(client, disposable_project, tmp_path, runner_args=["--dry-run"])
    assert resp.status_code != 409


def test_pilot_estimator_refused_on_gui_node(client, disposable_project, monkeypatch):
    monkeypatch.setenv("PRISM_GUI_ON_NODE", "1")
    _no_popen(monkeypatch)
    resp = client.post("/run_pilot_estimator", json={"project_id": disposable_project})
    assert resp.status_code == 409
    assert resp.get_json()["error"] == LOCAL_REFUSAL
    assert not _Spawned.called


def test_run_app_unaffected_without_marker(client, disposable_project, tmp_path, monkeypatch):
    monkeypatch.delenv("PRISM_GUI_ON_NODE", raising=False)
    _no_popen(monkeypatch)
    resp = _post(client, disposable_project, tmp_path, runner_args=["--dry-run"])
    assert resp.status_code != 409


def test_global_settings_reports_gui_on_node(client, monkeypatch):
    monkeypatch.setenv("PRISM_GUI_ON_NODE", "1")
    assert client.get("/global_settings").get_json()["gui_on_node"] is True
    monkeypatch.delenv("PRISM_GUI_ON_NODE")
    assert client.get("/global_settings").get_json()["gui_on_node"] is False
