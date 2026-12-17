import threading
import time

import pytest
from flask import Flask

from gui.gui_readiness_routes import (
    bulk_location_ok,
    is_remote_bids,
    register_readiness_routes,
    run_with_timeout,
)


class FakePM:
    def __init__(self, projects):
        self.projects = projects

    def load_project(self, pid):
        return self.projects.get(pid)


def make_client(common, timeout=5.0, remote_root="/cl_tmp/mrilabgraz/clones"):
    pm = FakePM({"p": {"common": common}})
    app = Flask(__name__)
    register_readiness_routes(
        app,
        project_manager_getter=lambda: pm,
        extract_runtime_config=lambda pj, pipe: pj,
        check_timeout=timeout,
        local_dataset_base=remote_root,
    )
    return app.test_client()


def get(client, pid="p"):
    body = client.get(f"/run_readiness/fs?project_id={pid}").get_json()
    return body, {c["id"]: c for c in body["checks"]}


def test_bids_ok(tmp_path):
    (tmp_path / "dataset_description.json").write_text("{}")
    _, c = get(make_client({"bids_folder": str(tmp_path)}))
    assert c["bids_exists"]["state"] == "ok" and c["bids_exists"]["ok"] is True
    assert c["bids_dataset_description"]["state"] == "ok"
    assert c["bids_exists"]["blocking"] is True


def test_bids_missing_description(tmp_path):
    _, c = get(make_client({"bids_folder": str(tmp_path)}))
    assert c["bids_exists"]["ok"] is True
    d = c["bids_dataset_description"]
    assert d["state"] == "fail" and not d["ok"]
    assert "dataset_description.json" in d["detail"]


def test_bids_missing_dir(tmp_path):
    _, c = get(make_client({"bids_folder": str(tmp_path / "nope")}))
    assert c["bids_exists"]["state"] == "fail"


def test_remote_bids_emits_no_bids_checks():
    _, c = get(make_client({"bids_folder": "/cl_tmp/mrilabgraz/clones/ds1"}))
    assert not any(k.startswith("bids_") for k in c)
    assert is_remote_bids("/cl_tmp/mrilabgraz/clones/ds1", "/cl_tmp/mrilabgraz/clones")
    assert is_remote_bids("ssh://host/x", "")
    assert not is_remote_bids("/data/x", "")
    assert not is_remote_bids("/data/x", "/cl_tmp/mrilabgraz/clones")


def test_container_file(tmp_path):
    f = tmp_path / "a.sif"
    f.write_text("x")
    _, c = get(make_client({"container": str(f)}))
    assert c["container_file"]["state"] == "ok"
    _, c = get(make_client({"container": str(tmp_path / "b.sif")}))
    assert c["container_file"]["state"] == "fail"


def test_container_not_emitted_for_docker():
    _, c = get(make_client({"container": "nipreps/x:1", "container_engine": "docker"}))
    assert "container_file" not in c


def test_output_and_scratch_locations():
    _, c = get(make_client({"output_folder": "/usr/people/x/out", "tmp_folder": "rel"}))
    assert c["output_location"]["state"] == "fail"
    assert c["scratch_location"]["state"] == "fail"


@pytest.mark.parametrize(
    "path,exists,expected",
    [
        ("/usr/people/x/out", True, False),
        ("/usr/people/x/out", False, False),
        ("out", False, False),
        ("  /cl_tmp/mrilabgraz/out  ", True, True),
        ("/tmp/x", True, False),
        ("/tmp/x", False, True),
        ("/data/x", False, True),
    ],
)
def test_bulk_location_ok(path, exists, expected):
    assert bulk_location_ok(path, exists)[0] is expected


def test_bulk_relative_message():
    assert "absolute" in bulk_location_ok("out", True)[1]


def test_run_with_timeout():
    assert run_with_timeout(lambda: 3, 1) == ("ok", 3)
    t = time.time()
    state, _ = run_with_timeout(lambda: time.sleep(1), 0.05)
    assert state == "unknown" and time.time() - t < 0.5


def test_probe_timeout_reports_unknown(tmp_path, monkeypatch):
    import gui.gui_readiness_routes as m

    monkeypatch.setattr(m.os.path, "isdir", lambda p: (time.sleep(0.5) if p != "/cl_tmp" else None) or True)
    t = time.time()
    _, c = get(make_client({"bids_folder": str(tmp_path)}, timeout=0.05))
    assert c["bids_exists"]["state"] == "unknown" and c["bids_exists"]["ok"] is False
    assert time.time() - t < 0.4


def test_unknown_and_missing_project():
    for pid in ("zzz", ""):
        body, c = get(make_client({}), pid)
        assert body["ready"] is False and list(c) == ["project"] and not c["project"]["ok"]


def test_hung_probes_do_not_leak_threads():
    ev = threading.Event()
    try:
        assert run_with_timeout(lambda: ev.wait(), 0.05, key=("k", "/x"))[0] == "unknown"
        before = threading.active_count()
        t = time.time()
        for _ in range(20):
            assert run_with_timeout(lambda: ev.wait(), 0.5, key=("k", "/x")) == ("unknown", None)
        assert time.time() - t < 0.3
        assert threading.active_count() == before
    finally:
        ev.set()
        time.sleep(0.1)


def test_saturated_pool_returns_unknown():
    ev = threading.Event()
    try:
        for i in range(8):
            run_with_timeout(lambda: ev.wait(), 0.01, key=("s", i))
        t = time.time()
        assert run_with_timeout(lambda: 1, 1, key=("s", "new")) == ("unknown", None)
        assert time.time() - t < 0.2
    finally:
        ev.set()
        time.sleep(0.1)


def test_hung_cl_tmp_probe_gives_unknown_locations(monkeypatch):
    import gui.gui_readiness_routes as m

    ev = threading.Event()
    real = m.os.path.isdir
    monkeypatch.setattr(m.os.path, "isdir", lambda p: ev.wait() if p == "/cl_tmp" else real(p))
    try:
        t = time.time()
        _, c = get(make_client({"output_folder": "/cl_tmp/x/out"}, timeout=0.05))
        assert c["output_location"]["state"] == "unknown" and not c["output_location"]["ok"]
        assert time.time() - t < 0.4
    finally:
        ev.set()
        time.sleep(0.1)
