import copy

import pilot_marker as pm

CFG = {
    "common": {"container": "a.sif", "input": "/in"},
    "app": {"options": {"x": 1}, "option_help_cache": {"t": 1}},
    "hpc": {"partition": "hpc", "time": "1:00:00"},
    "other": {"ignored": True},
}


def test_hash_equal_and_ignores_other_sections():
    other = copy.deepcopy(CFG)
    other["other"] = {"different": 1}
    assert pm.settings_hash(CFG) == pm.settings_hash(other)


def test_hash_changes_on_real_edits():
    base = pm.settings_hash(CFG)
    for path, val in ((("hpc", "partition"), "gpu"), (("common", "container"), "b.sif")):
        c = copy.deepcopy(CFG)
        c[path[0]][path[1]] = val
        assert pm.settings_hash(c) != base
    c = copy.deepcopy(CFG)
    c["app"]["options"]["x"] = 2
    assert pm.settings_hash(c) != base


def test_hash_ignores_volatile_nested_and_key_order():
    base = pm.settings_hash(CFG)
    c = copy.deepcopy(CFG)
    c["app"]["option_help_cache"] = {"zzz": [1, 2]}
    c["app"]["options"]["nested"] = {"option_help_cache": 5}
    c2 = copy.deepcopy(CFG)
    c2["app"]["options"]["nested"] = {}
    assert pm.settings_hash(c) == pm.settings_hash(c2)
    assert pm.settings_hash(c2) != base  # nested={} is a real addition
    rev = {k: CFG[k] for k in reversed(list(CFG))}
    assert pm.settings_hash(rev) == base


def test_marker_roundtrip(tmp_path):
    root = tmp_path / "m"
    assert pm.read_marker("p", "fmriprep", root) is None
    path = pm.write_marker("p", "fmriprep", {"state": "x"}, root)
    assert path == pm.marker_path("p", "fmriprep", root)
    assert pm.read_marker("p", "fmriprep", root) == {"state": "x"}
    assert not list(root.rglob("*.tmp"))


def test_corrupt_marker_is_none(tmp_path):
    p = pm.marker_path("p", "a", tmp_path)
    p.parent.mkdir(parents=True, exist_ok=True)
    p.write_text("{nope")
    assert pm.read_marker("p", "a", tmp_path) is None


def test_default_root_not_under_home(monkeypatch, tmp_path):
    monkeypatch.setenv("PRISM_JOB_RECORDS", str(tmp_path / "job_records"))
    assert pm.marker_path("p", "a") == tmp_path / "pilot_markers" / "p" / "a.json"


import pytest


@pytest.mark.parametrize("bad", ["../x", "/abs", "a/b", "", ".", "..", "a..b"])
def test_bad_ids_rejected(tmp_path, bad):
    for args in ((bad, "a"), ("p", bad)):
        with pytest.raises(ValueError):
            pm.marker_path(*args, root=tmp_path)
        with pytest.raises(ValueError):
            pm.write_marker(*args, {"s": 1}, root=tmp_path)
        assert pm.read_marker(*args, root=tmp_path) is None
    assert not list(tmp_path.rglob("*"))


def test_normal_ids_accepted(tmp_path):
    assert pm.marker_path("mriqc___bw01", "default", tmp_path).name == "default.json"


def test_candidates(tmp_path):
    (tmp_path / "sub-01" / "ses-1").mkdir(parents=True)
    (tmp_path / "sub-01" / "ses-2").mkdir()
    (tmp_path / "sub-02").mkdir()
    (tmp_path / "stray.txt").write_text("x")
    (tmp_path / "derivatives").mkdir()
    out = pm.list_pilot_candidates(str(tmp_path))
    assert out == {
        "subjects": [{"id": "sub-01", "sessions": 2}, {"id": "sub-02", "sessions": 0}],
        "single_session": ["sub-02"],
        "existing_pilot": None,
    }


def test_candidates_pilot_list(tmp_path):
    (tmp_path / "sub-01").mkdir()
    lst = tmp_path / "pilot.txt"
    lst.write_text("sub-07 \nsub-08\n")
    assert pm.list_pilot_candidates(str(tmp_path), str(lst))["existing_pilot"] == "sub-07"
    assert pm.list_pilot_candidates(str(tmp_path), str(tmp_path / "no.txt"))["existing_pilot"] is None


def test_candidates_missing_dir(tmp_path):
    assert pm.list_pilot_candidates(str(tmp_path / "nope")) == {
        "subjects": [], "single_session": [], "existing_pilot": None}


# ---- state machine ----
import json
import subprocess
from datetime import datetime, timedelta

NOW = datetime(2026, 12, 17, 12, 0, 0)


def _facts(record=None, sacct="COMPLETED", in_head=True, launch=None, now=NOW, calls=None):  # launch: running|completed|failed|None
    def find(subject, started_at):
        if calls is not None:
            calls.append((subject, started_at))
        return record
    return pm.PilotFacts(find_record=find, sacct_state=lambda j: sacct,
                         in_head=lambda o, s: in_head, launch_status=lambda: launch,
                         now=lambda: now)


def _marker(**kw):
    m = pm.new_pilot_marker("sub-01", "H", "42", NOW - timedelta(minutes=5))
    m.update(kw)
    return m


REC = {"finish_id": "7", "array_id": "6"}


def _state(marker, facts, h="H"):
    return pm.pilot_state(marker, h, "/out", facts)


def test_no_marker_not_run():
    assert _state(None, _facts())["state"] == "not_run"


def test_stale_including_waived():
    r = _state(_marker(), _facts(record=REC), h="other")
    assert r["state"] == "stale" and r["detail"] == "Settings changed since the pilot"
    assert _state(pm.waiver_marker("H", NOW), _facts(), h="other")["state"] == "stale"


def test_waived():
    assert _state(pm.waiver_marker("H", NOW), _facts())["state"] == "waived"


def test_launch_failed():
    assert _state(_marker(), _facts(launch="failed", record=REC))["state"] == "failed"


def test_no_record_recent_is_running_old_is_failed():
    r = _state(_marker(), _facts())
    assert r["state"] == "running" and "submitting" in r["detail"]
    old = pm.new_pilot_marker("sub-01", "H", "42", NOW - timedelta(hours=2))
    r = _state(old, _facts())
    assert r["state"] == "failed" and r["detail"] == "no job record found"


def test_pending_states_and_empty_are_running():
    for s in ("PENDING", "RUNNING", "CONFIGURING", "COMPLETING", "REQUEUED",
              "RESIZING", "SUSPENDED", ""):
        assert _state(_marker(), _facts(record=REC, sacct=s))["state"] == "running"


def test_other_state_failed_names_state():
    r = _state(_marker(), _facts(record=REC, sacct="CANCELLED"))
    assert r["state"] == "failed" and "CANCELLED" in r["detail"]


def test_completed_not_in_head():
    r = _state(_marker(), _facts(record=REC, in_head=False))
    assert r["state"] == "failed"
    assert r["detail"] == "finish job completed but sub-01 is not in the dataset HEAD"


def test_verified_variants():
    f = _facts(record=REC)
    assert _state(_marker(), f)["state"] == "needs_verify"
    assert _state(_marker(verified={"ok": True, "detail": "", "at": "x"}), f)["state"] == "done"
    r = _state(_marker(verified={"ok": False, "detail": "bad bold", "at": "x"}), f)
    assert r["state"] == "failed" and r["detail"] == "bad bold"


def test_repilot_passes_new_started_at():
    calls = []
    m = pm.new_pilot_marker("sub-02", "H", "43", NOW)
    _state(m, _facts(record=REC, calls=calls))
    assert calls == [("sub-02", NOW.isoformat(timespec="seconds"))]


def test_record_verification_persists(tmp_path):
    pm.write_marker("p", "fmriprep", _marker(), root=tmp_path)
    pm.record_verification("p", "fmriprep", True, "ok", root=tmp_path)
    v = pm.read_marker("p", "fmriprep", tmp_path)["verified"]
    assert v["ok"] is True and v["detail"] == "ok" and v["at"]
    pm.record_verification("p", "fmriprep", False, "bad", root=tmp_path)
    assert pm.read_marker("p", "fmriprep", tmp_path)["verified"]["ok"] is False


def test_real_find_record_newest_match(tmp_path):
    def mk(aid, subs, sub):
        d = tmp_path / aid
        d.mkdir()
        (d / "subjects.txt").write_text(subs)
        (d / "record.json").write_text(json.dumps({"array_id": aid, "submitted": sub, "subject_list": "/l/d_subjects_pilot.txt"}))
    mk("1", "sub-01\n", "2026-12-17T10:00:00")  # older than start
    mk("2", "sub-01\n", "2026-12-17T12:01:00")
    mk("3", "sub-01\n", "2026-12-17T12:05:00")
    mk("4", "sub-01\nsub-02\n", "2026-12-17T12:06:00")  # not exactly the subject
    (tmp_path / "5").mkdir()  # interrupted write
    r = pm.real_find_record("sub-01", "2026-12-17T12:00:00", root=tmp_path)
    assert r["array_id"] == "3"
    assert pm.real_find_record("sub-09", "2026-12-17T12:00:00", root=tmp_path) is None


def test_real_sacct_state(monkeypatch):
    def fake(out):
        return lambda *a, **k: subprocess.CompletedProcess(a, 0, out, "")
    for out, want in (("COMPLETED\n", "COMPLETED"), ("CANCELLED by 123\n", "CANCELLED"),
                      ("RUNNING+\n", "RUNNING"), ("", "")):
        monkeypatch.setattr(pm.subprocess, "run", fake(out))
        assert pm.real_sacct_state("1") == want

    def boom(*a, **k):
        raise OSError("no sacct")
    monkeypatch.setattr(pm.subprocess, "run", boom)
    assert pm.real_sacct_state("1") == ""


def test_real_in_head(tmp_path):
    g = ["git", "-C", str(tmp_path)]
    subprocess.run(g + ["init", "-q"], check=True)
    (tmp_path / "sub-01").mkdir()
    (tmp_path / "sub-01" / "f.txt").write_text("x")
    subprocess.run(g + ["add", "."], check=True)
    subprocess.run(g + ["-c", "user.name=t", "-c", "user.email=t@t", "commit", "-qm", "m"],
                   check=True)
    assert pm.real_in_head(str(tmp_path), "sub-01") is True
    assert pm.real_in_head(str(tmp_path), "sub-02") is False
    assert pm.real_in_head(str(tmp_path / "nope"), "sub-01") is False


# ---- review fixes ----
def test_real_find_record_dataset_filter(tmp_path):
    for aid, ds in (("1", "A"), ("2", "B")):
        d = tmp_path / aid
        d.mkdir()
        (d / "subjects.txt").write_text("sub-01\n")
        (d / "record.json").write_text(json.dumps(
            {"array_id": aid, "dataset": ds, "subject_list": "/l/d_subjects_pilot.txt", "submitted": f"2026-12-17T12:0{aid}:00"}))
    s = "2026-12-17T12:00:00"
    assert pm.real_find_record("sub-01", s, root=tmp_path, dataset="A")["array_id"] == "1"
    assert pm.real_find_record("sub-01", s, root=tmp_path, dataset="B")["array_id"] == "2"
    assert pm.real_find_record("sub-01", s, root=tmp_path)["array_id"] == "2"
    assert pm.real_find_record("sub-01", s, root=tmp_path, dataset="C") is None


def test_real_find_record_skips_corrupt(tmp_path):
    for aid, body in (("1", "[1]"), ("2", json.dumps({"submitted": 5})), ("3", "{bad")):
        d = tmp_path / aid
        d.mkdir()
        (d / "subjects.txt").write_text("sub-01\n")
        (d / "record.json").write_text(body)
    assert pm.real_find_record("sub-01", "2026-01-01T00:00:00", root=tmp_path) is None


def test_real_in_head_double_dash(monkeypatch, tmp_path):
    seen = []

    def fake(argv, **k):
        seen.append(argv)
        return subprocess.CompletedProcess(argv, 0, "", "")
    monkeypatch.setattr(pm.subprocess, "run", fake)
    pm.real_in_head(str(tmp_path), "--abbrev=1")
    assert seen[0][-2:] == ["--", "--abbrev=1/"]
    monkeypatch.undo()
    subprocess.run(["git", "-C", str(tmp_path), "init", "-q"], check=True)
    assert pm.real_in_head(str(tmp_path), "--abbrev=1") is False


def test_record_without_finish_id_failed():
    for rec in ({}, {"finish_id": None}, {"finish_id": ""}):
        r = _state(_marker(), _facts(record=rec, sacct="COMPLETED"))
        assert r["state"] == "failed" and r["detail"] == "record has no finish id"


def test_unreadable_started_at():
    for m in (_marker(started_at="garbage"), {k: v for k, v in _marker().items()
                                               if k != "started_at"}):
        r = _state(m, _facts(record=REC))
        assert r["state"] == "failed" and r["detail"] == "marker is unreadable (started_at)"
    m = _marker(started_at="2026-12-17T11:58:00+00:00")  # aware marker, naive now
    assert _state(m, _facts())["state"] == "running"


def test_waived_and_stale_beat_launch_failed():
    assert _state(pm.waiver_marker("H", NOW), _facts(launch="failed"))["state"] == "waived"
    assert _state(_marker(), _facts(launch="failed"), h="x")["state"] == "stale"


# ---- final-review fixes ----
def test_hash_ignores_step5_hpc_keys_only_in_hpc():
    base = pm.settings_hash(CFG)
    for k in ("max_concurrent", "notify_email", "monitor_jobs"):
        c = copy.deepcopy(CFG)
        c["hpc"][k] = "zzz"
        assert pm.settings_hash(c) == base, k
    c = copy.deepcopy(CFG)
    c["app"]["options"]["max_concurrent"] = 3
    assert pm.settings_hash(c) != base
    c = copy.deepcopy(CFG)
    c["hpc"]["partition"] = "gpu"
    assert pm.settings_hash(c) != base


def test_no_record_launch_running_is_running_even_after_window():
    old = pm.new_pilot_marker("sub-01", "H", "42", NOW - timedelta(hours=5))
    r = _state(old, _facts(launch="running"))
    assert r["state"] == "running" and r["detail"] == "submitting"


def test_no_record_launch_completed_is_failed():
    r = _state(_marker(), _facts(launch="completed"))
    assert r["state"] == "failed"
    assert r["detail"] == "launch finished without submitting a job; see the cohort log"


def test_no_record_launch_unknown_uses_window():
    assert _state(_marker(), _facts(launch=None))["state"] == "running"
    old = pm.new_pilot_marker("sub-01", "H", "42", NOW - timedelta(hours=2))
    assert _state(old, _facts(launch=None))["state"] == "failed"


def test_real_find_record_output_path_and_pilot_list(tmp_path):
    def mk(aid, out, lst):
        d = tmp_path / aid
        d.mkdir()
        (d / "subjects.txt").write_text("sub-01\n")
        (d / "record.json").write_text(json.dumps(
            {"array_id": aid, "output_path": out, "subject_list": lst,
             "submitted": "2026-12-17T12:0%s:00" % aid}))
    mk("1", "/o/a", "/l/d_subjects_pilot.txt")
    mk("2", "/o/b", "/l/d_subjects_pilot.txt")
    mk("3", "/o/a", "/l/d_subjects.txt")  # newer, but not a pilot list
    s = "2026-12-17T12:00:00"
    assert pm.real_find_record("sub-01", s, root=tmp_path, output_path="/o/a")["array_id"] == "1"
    assert pm.real_find_record("sub-01", s, root=tmp_path, output_path="/o/b")["array_id"] == "2"
    assert pm.real_find_record("sub-01", s, root=tmp_path, output_path="/o/c") is None
