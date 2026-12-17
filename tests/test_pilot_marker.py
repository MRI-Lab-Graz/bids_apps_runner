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
