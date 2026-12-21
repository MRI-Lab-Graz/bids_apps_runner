"""Slice 2b backend: execution target reported, single-job HPC routes removed."""

import shutil

import pytest

from test_cohort_storage_sync import client  # noqa: F401  (fixture)


@pytest.mark.parametrize("sbatch,target", [("/usr/bin/sbatch", "slurm"), (None, "local")])
def test_execution_target(client, monkeypatch, sbatch, target):
    monkeypatch.setattr(shutil, "which", lambda name, *a, **k: sbatch if name == "sbatch" else None)
    monkeypatch.setattr("gui.gui_system_routes.gui_on_node", lambda: False)
    assert client.get("/global_settings").get_json()["execution_target"] == target


def test_execution_target_on_gui_node_without_sbatch(client, monkeypatch):
    monkeypatch.setattr(shutil, "which", lambda name, *a, **k: None)
    monkeypatch.setattr("gui.gui_system_routes.gui_on_node", lambda: True)
    assert client.get("/global_settings").get_json()["execution_target"] == "slurm"


@pytest.mark.parametrize("path", ["/generate_hpc_script", "/submit_hpc_job",
                                  "/get_hpc_job_status", "/get_hpc_job_log"])
def test_single_job_routes_gone(client, path):
    assert client.post(path, json={}).status_code == 404
