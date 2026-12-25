"""One machine-settings entry per cluster, and the server DataLad folder."""

import json
import subprocess

import pytest
from flask import Flask

import prism_app_runner
from gui import gui_machine_settings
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


SITE = {"remote_ssh_host": "data-server", "remote_base_path": "/srv/data"}


@pytest.fixture
def check(tmp_path, monkeypatch):
    """POST the check route with a fake ssh; `.calls` holds what would have run."""
    monkeypatch.delenv("PRISM_GUI_ON_NODE", raising=False)
    monkeypatch.setattr(
        gui_machine_settings.login_node_hygiene,
        "compute_node_cmd",
        lambda cmd, **kw: list(cmd),
    )
    calls = []
    result = {"code": 0, "stderr": "", "raise": None}

    def fake_run(cmd, **kw):
        calls.append((cmd, kw))
        if result["raise"]:
            raise result["raise"]
        return subprocess.CompletedProcess(cmd, result["code"], "", result["stderr"])

    monkeypatch.setattr(gui_machine_settings.subprocess, "run", fake_run)

    def post(folder, site=SITE, **fake):
        result.update(fake)
        app = Flask(__name__)
        gui_machine_settings.register_machine_settings_routes(
            app, base_dir=tmp_path, site=site
        )
        resp = app.test_client().post("/server_datalad/check", json={"folder": folder})
        return resp.status_code, resp.get_json()

    post.calls = calls
    return post


def test_check_ok(check):
    status, data = check("/srv/u/bin")
    assert status == 200
    assert data["ok"] is True
    assert (data["folder"], data["source"], data["host"]) == (
        "/srv/u/bin",
        "yours",
        "data-server",
    )
    [(cmd, kw)] = check.calls
    assert "BatchMode=yes" in cmd and "ConnectTimeout=15" in cmd
    assert cmd[-6:] == ["data-server", "bash", "-s", "--", "/nonexistent", "/srv/u/bin"]
    assert kw["timeout"] == 330
    assert "datalad create" in kw["input"]


def test_check_reports_precheck_lines(check):
    status, data = check(
        "/srv/u/bin",
        code=1,
        stderr="banner\nPRECHECK: no datalad there. Fix: a\nPRECHECK: b. Fix: c\n",
    )
    assert status == 200
    assert data["ok"] is False
    assert data["message"] == "no datalad there. Fix: a\nb. Fix: c"


def test_check_failure_without_precheck_lines(check):
    _, data = check("", code=1, stderr="srun: error: no nodes\n")
    assert data["ok"] is False
    assert data["message"] == "srun: error: no nodes"


def test_check_unreachable(check):
    _, data = check("", code=255, stderr="warning\nssh: connect refused\n")
    assert data["ok"] is False
    assert data["message"] == "Could not reach data-server: ssh: connect refused"


def test_check_timeout(check):
    status, data = check("", **{"raise": subprocess.TimeoutExpired("ssh", 330)})
    assert status == 200
    assert data["ok"] is False
    assert data["message"] == (
        "No answer from data-server within 5 minutes (the cluster may be busy)")


def test_check_empty_uses_cluster_json(check, tmp_path):
    (tmp_path / "configs").mkdir()
    (tmp_path / "configs" / "cluster.json").write_text(
        json.dumps({"datalad": {"remote_bin": "/opt/dl/bin"}})
    )
    _, data = check("")
    assert (data["folder"], data["source"]) == ("/opt/dl/bin", "cluster.json")
    assert check.calls[0][0][-2:] == ["/nonexistent", "/opt/dl/bin"]


def test_check_empty_without_cluster_json(check):
    _, data = check("")
    assert (data["folder"], data["source"]) == ("", "server")
    assert check.calls[0][0][-2:] == ["--", "/nonexistent"]


@pytest.mark.parametrize("folder", ["/a;rm", 5])
def test_check_refuses_bad_folder_without_running(check, folder):
    status, data = check(folder)
    assert status == 400
    assert data == {"error": gui_machine_settings.SERVER_BIN_ERROR}
    assert check.calls == []


def test_check_without_server(check):
    status, data = check("", site={"remote_ssh_host": "", "remote_base_path": ""})
    assert status == 200
    assert data["ok"] is False
    assert "PRISM_REMOTE_SSH_HOST" in data["message"]
    assert "PRISM_REMOTE_BASE_PATH" in data["message"]
    assert check.calls == []


def test_check_route_is_registered():
    assert "/server_datalad/check" in {
        r.rule for r in prism_app_runner.app.url_map.iter_rules()
    }


TRAILER = "srun: error: node1: task 0: Exited with exit code {}\n"


@pytest.mark.parametrize(
    "code, stderr, message",
    [
        (255, "ssh: refused\n", "Could not reach data-server: ssh: refused"),
        (1, "bash: boom\n", "bash: boom"),
        (2, "bash: boom\n", "bash: boom"),
    ],
)
def test_check_ignores_srun_trailer(check, code, stderr, message):
    _, data = check("", code=code, stderr=stderr + TRAILER.format(code))
    assert data["message"] == message


def test_check_keeps_srun_error_when_nothing_else(check):
    stderr = "srun: error: Unable to allocate resources\n"
    _, data = check("", code=1, stderr=stderr)
    assert data["message"] == stderr.strip()
