"""One machine-settings entry per cluster, and the server DataLad folder."""

import json

import pytest

import prism_app_runner
from gui.gui_machine_settings import machine_id, machine_overrides, valid_server_bin
from test_cohort_storage_sync import client  # noqa: F401  (fixture)


@pytest.fixture
def settings_file(tmp_path, monkeypatch):
    path = tmp_path / "global_settings.json"
    monkeypatch.setattr(prism_app_runner, "GLOBAL_SETTINGS_DIR", tmp_path)
    monkeypatch.setattr(prism_app_runner, "GLOBAL_SETTINGS_PATH", path)
    monkeypatch.setenv("PRISM_GUI_ON_NODE", "1")
    return path


def test_slurm_hosts_share_one_key():
    assert (
        machine_id("Linux", "a.example", True)
        == machine_id("Linux", "b.example", True)
        == "slurm"
    )
    assert machine_id("Linux", "A.example", False) == "linux:a.example"


def test_slurm_falls_back_to_per_host_entries():
    doc = {
        "machines": {
            "linux:a": {"default_jobs": 2, "default_tmp_folder": "/a"},
            "darwin:x": {"default_docker_tag": "mac"},
            "linux:b": {"default_jobs": 3},
        }
    }
    assert machine_overrides(doc, "slurm") == {
        "default_jobs": 3,
        "default_tmp_folder": "/a",
    }
    assert machine_overrides(doc, "linux:gone") == {}
    doc["machines"]["slurm"] = {"default_jobs": 9}
    assert machine_overrides(doc, "slurm") == {"default_jobs": 9}


@pytest.mark.parametrize("value", ["", "/home/u/datalad-venv/bin"])
def test_valid_server_bin(value):
    assert valid_server_bin(value)


@pytest.mark.parametrize(
    "value", ["rel/bin", "~/bin", "/a b", "/a'b", "/a;rm", "/a$x", "/a\n"]
)
def test_invalid_server_bin(value):
    assert not valid_server_bin(value)


def test_save_keeps_keys_the_form_does_not_send(client, settings_file):
    settings_file.write_text(
        json.dumps({"machines": {"linux:login": {"remote_container_path": "u@h:/c"}}})
    )
    resp = client.post(
        "/global_settings", json={"settings": {"server_datalad_bin": "/srv/u/bin"}}
    )
    assert resp.status_code == 200
    saved = json.loads(settings_file.read_text())["machines"]["slurm"]
    assert saved["remote_container_path"] == "u@h:/c"
    assert saved["server_datalad_bin"] == "/srv/u/bin"


def test_save_refuses_a_bad_folder(client, settings_file):
    settings_file.write_text("{}")
    resp = client.post(
        "/global_settings", json={"settings": {"server_datalad_bin": "/a;b"}}
    )
    assert resp.status_code == 400
    assert resp.get_json() == {
        "error": "DataLad folder on the server must be an absolute path of "
        "letters, digits, . _ - /"
    }
    assert settings_file.read_text() == "{}"


def test_hand_edited_bad_folder_is_ignored(client, settings_file):
    settings_file.write_text(
        json.dumps({"machines": {"slurm": {"server_datalad_bin": "/a;b"}}})
    )
    data = client.get("/global_settings").get_json()
    assert data["machine_id"] == "slurm"
    assert data["effective"]["server_datalad_bin"] == ""
