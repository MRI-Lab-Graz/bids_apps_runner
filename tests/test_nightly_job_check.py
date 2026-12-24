import fcntl
import json
import subprocess
import os
from pathlib import Path

import pytest

import job_record
import nightly_job_check as nc

FAKE_SACCT = """#!/usr/bin/env python3
import json, os, sys
db = json.load(open(os.environ["FAKE_SLURM"]))
args = sys.argv[1:]
open(os.environ["FAKE_LOG"], "a").write("sacct " + " ".join(args) + "\\n")
if db.get("down"):
    sys.exit(1)
if "-j" in args:
    print("\\n".join(db["jobs"].get(args[args.index("-j") + 1], [])))
else:
    print("\\n".join(db.get("recent", [])))
"""
FAKE_SQUEUE = """#!/usr/bin/env python3
import json, os
print("\\n".join(json.load(open(os.environ["FAKE_SLURM"])).get("queue", [])))
"""
FAKE_SBATCH = """#!/usr/bin/env python3
import json, os, sys
db = json.load(open(os.environ["FAKE_SLURM"]))
log = os.environ["FAKE_LOG"]
open(log, "a").write("sbatch " + " ".join(sys.argv[1:]) + "\\n")
if db.get("sbatch_fails"):
    sys.exit(1)
print(900 + sum(l.startswith("sbatch ") for l in open(log)))
"""


@pytest.fixture
def slurm(tmp_path, monkeypatch):
    """Fake sacct/squeue/sbatch on PATH; set() rewrites what they answer."""
    bin_dir = tmp_path / "bin"
    bin_dir.mkdir()
    for name, body in (("sacct", FAKE_SACCT), ("squeue", FAKE_SQUEUE), ("sbatch", FAKE_SBATCH)):
        (bin_dir / name).write_text(body)
        (bin_dir / name).chmod(0o755)
    db, log = tmp_path / "slurm.json", tmp_path / "calls.log"
    log.write_text("")
    monkeypatch.setenv("PATH", f"{bin_dir}:{os.environ['PATH']}")
    monkeypatch.setenv("FAKE_SLURM", str(db))
    monkeypatch.setenv("FAKE_LOG", str(log))

    class Slurm:
        root = tmp_path / "records"
        state = {"jobs": {}}

        def set(self, **kw):
            self.state = {**self.state, **kw}
            db.write_text(json.dumps(self.state))

        def calls(self, name):
            return [l for l in log.read_text().splitlines() if l.startswith(name + " ")]

    s = Slurm()
    s.set()
    monkeypatch.setenv("PRISM_JOB_RECORDS", str(s.root))
    return s


def make_record(tmp_path, array_id="11", subjects=("a", "b"), kind="connectoflow", dataset="ds1",
                submitted=None):
    src = tmp_path / f"src{array_id}"
    src.mkdir()
    (src / "subjects.txt").write_text("".join(f"{s}\n" for s in subjects))
    (src / "array.sh").write_text(
        f"#!/bin/bash\n#SBATCH --array=0-{len(subjects) - 1}%25\n#SBATCH --mem=8G\n"
        f"#SBATCH --time=02:00:00\nLIST={src / 'subjects.txt'}\n")
    (src / "finish.sh").write_text(f"#!/bin/bash\n#SBATCH --dependency=afterany:{array_id}\necho\n")
    rec = job_record.write_record(kind, dataset, array_id, str(int(array_id) + 1), src / "array.sh",
                                  src / "finish.sh", src / "subjects.txt", f"/out/{dataset}")
    if submitted:
        data = json.loads((rec / "record.json").read_text())
        data["submitted"] = submitted
        job_record.save_json(rec / "record.json", data)
    return rec


@pytest.mark.parametrize("states,finish,kind,idx,mem,time", [
    ({0: "COMPLETED"}, "COMPLETED", "done", [], 1, 1),
    ({0: "RUNNING"}, "PENDING", "wait", [], 1, 1),
    ({0: "COMPLETED"}, "RUNNING", "wait", [], 1, 1),
    ({0: "FAILED", 1: "COMPLETED"}, "FAILED", "retry", [0], 1, 1),
    ({0: "NODE_FAIL"}, "COMPLETED", "retry", [0], 1, 1),
    ({0: "OUT_OF_MEMORY"}, "FAILED", "retry", [0], 2, 1),
    ({0: "TIMEOUT"}, "FAILED", "retry", [0], 1, 2),
    ({0: "CANCELLED"}, "COMPLETED", "needs_you", [], 1, 1),
    ({0: "PREEMPTED"}, "COMPLETED", "needs_you", [], 1, 1),
    ({0: "COMPLETED"}, "FAILED", "finish", [], 1, 1),
    ({0: "COMPLETED"}, "TIMEOUT", "finish", [], 1, 1),
    ({0: "COMPLETED"}, "CANCELLED", "needs_you", [], 1, 1),
])
def test_assess_table(states, finish, kind, idx, mem, time):
    a = nc.assess({"retry": None, "kind": "connectoflow"}, states, finish, busy=False)
    assert (a.kind, a.indices, a.mem_factor, a.time_factor) == (kind, idx, mem, time)


def test_a_retried_record_that_failed_again_needs_you():
    a = nc.assess({"retry": {}, "kind": "bids"}, {0: "FAILED"}, "COMPLETED", busy=False)
    assert a.kind == "needs_you" and a.indices == []


def test_busy_dataset_waits():
    assert nc.assess({"retry": None, "kind": "bids"}, {0: "FAILED"}, "COMPLETED", busy=True).kind == "wait"


def test_unknown_to_slurm_needs_you():
    assert nc.assess({"retry": None, "kind": "bids"}, None, None, busy=False).kind == "needs_you"


def test_task_states_expands_pending_ranges(slurm):
    slurm.set(jobs={"123": ["123_0|COMPLETED", "123_1|CANCELLED by 2002", "123_[3-4,7%25]|PENDING"]})
    assert nc.task_states("123") == {0: "COMPLETED", 1: "CANCELLED", 3: "PENDING", 4: "PENDING", 7: "PENDING"}


def test_task_states_none_when_unknown_or_down(slurm):
    assert nc.task_states("5") is None
    slurm.set(down=True)
    assert nc.task_states("5") is None


def test_is_busy_matches_name_or_workdir():
    rec = {"dataset": "129", "output_path": "/out/129"}
    assert nc.is_busy(rec, [("fmriprep_129", "/x")])
    assert nc.is_busy(rec, [("other", "/out/129")])
    assert not nc.is_busy(rec, [("fmriprep_1290", "/x")])


def test_corrupt_record_is_reported_and_others_still_assessed(tmp_path, slurm):
    make_record(tmp_path)
    (slurm.root / "99").mkdir()
    (slurm.root / "99" / "record.json").write_text("{half")
    slurm.set(jobs={"11": ["11_0|COMPLETED", "11_1|COMPLETED"], "12": ["12|COMPLETED"]})
    found = {d.name: a for d, _, a in nc.assess_all(slurm.root)}
    assert found["11"].kind == "done"
    assert found["99"].kind == "needs_you" and "record" in found["99"].text


def _failed(array_id):
    return {array_id: [f"{array_id}_0|FAILED"], str(int(array_id) + 1): [f"{int(array_id) + 1}|COMPLETED"]}


def test_newer_record_covering_the_failed_subjects_supersedes(tmp_path, slurm):
    make_record(tmp_path, "11", submitted="2026-01-01T00:00:00")
    make_record(tmp_path, "21", submitted="2026-01-02T00:00:00")
    slurm.set(jobs={**_failed("11"), **_failed("21")})
    found = {d.name: a for d, _, a in nc.assess_all(slurm.root)}
    assert found["11"].kind == "done" and "superseded" in found["11"].text
    assert found["21"].kind == "retry"


def test_the_next_batch_does_not_supersede(tmp_path, slurm):
    make_record(tmp_path, "11", subjects=("a", "b"), submitted="2026-01-01T00:00:00")
    make_record(tmp_path, "21", subjects=("c", "d"), submitted="2026-01-02T00:00:00")
    slurm.set(jobs={**_failed("11"), **_failed("21")})
    assert [a.kind for _, _, a in nc.assess_all(slurm.root)] == ["retry", "retry"]


def _setup_retry(tmp_path, slurm, monkeypatch, kind="connectoflow"):
    rec = make_record(tmp_path, kind=kind, subjects=("sub-a", "sub-b", "sub-c", "sub-d"))
    output = tmp_path / "output"
    output.mkdir()
    data = json.loads((rec / "record.json").read_text())
    data["output_path"] = str(output)
    job_record.save_json(rec / "record.json", data)
    return rec, data


def _tree(path):
    return {p.name: p.read_text() for p in path.iterdir()}


def test_retry_resubmits_only_the_failed_indices_with_more_resources(tmp_path, slurm, monkeypatch):
    rec, record = _setup_retry(tmp_path, slurm, monkeypatch)
    action = nc.Action("retry", "x", [0, 3], 2, 2)
    ids = nc.retry(rec, record, action, dry_run=False)
    script = (rec / "retry.sh").read_text()
    assert "#SBATCH --array=0,3%25" in script
    assert "#SBATCH --mem=16G" in script
    assert "#SBATCH --time=04:00:00" in script
    array_call, finish_call = slurm.calls("sbatch")
    assert array_call.endswith(str(rec / "retry.sh"))
    assert f"--dependency=afterany:{ids[0]}" in finish_call and finish_call.endswith(str(rec / "finish.sh"))
    saved = json.loads((rec / "record.json").read_text())
    assert saved["retry"] == {"array_id": ids[0], "finish_id": ids[1]}


@pytest.mark.parametrize("mem,time,want_mem,want_time", [
    ("96G", "18-00:00:00", "128G", "20-00:00:00"),
    ("4000M", "20:00:00", "8000M", "1-16:00:00"),
])
def test_scaling_formats_and_caps(mem, time, want_mem, want_time):
    out = nc.scale_script(f"#SBATCH --array=0-1\n#SBATCH --mem={mem}\n#SBATCH --time={time}\n", [1], 2, 2)
    assert f"--mem={want_mem}\n" in out and f"--time={want_time}\n" in out
    assert "#SBATCH --array=1\n" in out


def test_bids_retry_submits_a_launcher_that_unlocks_only_the_failed_subjects(tmp_path, slurm, monkeypatch):
    rec, record = _setup_retry(tmp_path, slurm, monkeypatch, kind="bids")
    output = tmp_path / "output"
    for name in ("sub-a", "sub-b", "sub-c"):
        (output / name).mkdir()
    seen = tmp_path / "unlock_args"
    tool = tmp_path / "fake-schedule"
    tool.write_text(f"#!/bin/sh\necho \"$@\" > '{seen}'\necho 555\n")
    tool.chmod(0o755)
    monkeypatch.setenv("ANNEX_SLURM_SCHEDULE", str(tool))
    launcher_id, _ = nc.retry(rec, record, nc.Action("retry", "x", [1]), dry_run=False)
    # the checker itself only submits the launcher: no unlock, nothing blocking
    assert not seen.exists()
    assert slurm.calls("sbatch")[-1].endswith(str(rec / "launch.sh"))
    assert _record_json(rec)["retry"] == {"array_id": launcher_id, "finish_id": "none"}
    launcher = (rec / "launch.sh").read_text()
    assert "#SBATCH --job-name=retry_ds1" in launcher
    subprocess.run(["bash", str(rec / "launch.sh")], check=True, capture_output=True)
    assert (rec / "retry_names.txt").read_text() == "sub-b\n"
    assert "-o sub-b " in seen.read_text() and "sub-a" not in seen.read_text()
    assert "--dependency=afterany:555" in slurm.calls("sbatch")[-1]
    assert _record_json(rec)["retry"]["array_id"] == "555"
    assert _record_json(rec)["retry"]["finish_id"] not in ("none", "")


def test_a_failed_submit_is_never_retried_again(tmp_path, slurm, monkeypatch):
    rec, record = _setup_retry(tmp_path, slurm, monkeypatch)
    slurm.set(sbatch_fails=True, jobs=_failed("11"))
    with pytest.raises(nc.RetryError):
        nc.retry(rec, record, nc.Action("retry", "x", [0]), dry_run=False)
    assert json.loads((rec / "record.json").read_text())["retry"] == {}
    (_, _, again), = nc.assess_all(slurm.root)
    assert again.kind == "needs_you"
    assert len(slurm.calls("sbatch")) == 1


def test_finish_submit_failure_does_not_read_the_old_finish_job(tmp_path, slurm, monkeypatch):
    rec, record = _setup_retry(tmp_path, slurm, monkeypatch)
    (rec / "finish.sh").unlink()
    monkeypatch.setattr(nc, "_sbatch", lambda args, calls=iter(["901"]): next(calls, None) or _raise())
    with pytest.raises(nc.RetryError):
        nc.retry(rec, record, nc.Action("retry", "x", [0]), dry_run=False)
    slurm.set(jobs={"901": ["901_0|COMPLETED"], "12": ["12|COMPLETED"]})
    (_, _, again), = nc.assess_all(slurm.root)
    assert again.kind == "needs_you"


def _raise():
    raise nc.RetryError("finish")


def test_dry_run_changes_nothing(tmp_path, slurm, monkeypatch):
    rec, record = _setup_retry(tmp_path, slurm, monkeypatch, kind="bids")
    before = _tree(rec)
    nc.retry(rec, record, nc.Action("retry", "x", [0]), dry_run=True)
    assert _tree(rec) == before
    assert slurm.calls("sbatch") == []


@pytest.fixture
def notes(tmp_path, monkeypatch):
    log = tmp_path / "notes.log"
    log.write_text("")
    tool = tmp_path / "fake-notify"
    tool.write_text(f"#!/bin/sh\nprintf '%s\\n%s\\n---\\n' \"$1\" \"$2\" >> '{log}'\n")
    tool.chmod(0o755)
    monkeypatch.setenv("PRISM_NOTIFY_CMD", str(tool))
    return lambda: [n for n in log.read_text().split("---\n") if n]


def _record_json(rec):
    return json.loads((rec / "record.json").read_text())


def test_nothing_to_say_sends_nothing(slurm, notes):
    assert nc.main([]) == 0
    assert notes() == []


def test_one_run_retries_then_reports_the_success_once(tmp_path, slurm, notes):
    rec = make_record(tmp_path)
    slurm.set(jobs=_failed("11"))
    assert nc.main([]) == 0
    assert "Retried" in notes()[0] and "ds1" in notes()[0]
    ids = _record_json(rec)["retry"]
    slurm.set(jobs={ids["array_id"]: [f"{ids['array_id']}_0|COMPLETED"],
                    ids["finish_id"]: [f"{ids['finish_id']}|COMPLETED"]})
    nc.main([])
    nc.main([])
    assert len(notes()) == 2 and "Finished" in notes()[1]
    assert _record_json(rec)["closed"] is True
    assert len(slurm.calls("sbatch")) == 2


def test_needs_you_repeats_for_14_nights_then_stops(tmp_path, slurm, notes):
    make_record(tmp_path)
    slurm.set(jobs={"11": ["11_0|CANCELLED"], "12": ["12|COMPLETED"]})
    for _ in range(15):
        nc.main([])
    assert len(notes()) == 14 and "Needs you" in notes()[0]


def test_slurm_down_says_so_and_changes_nothing(tmp_path, slurm, notes):
    rec = make_record(tmp_path)
    before = _record_json(rec)
    slurm.set(down=True, queue=[])
    (Path(os.environ["FAKE_SLURM"]).parent / "bin" / "squeue").write_text("#!/bin/sh\nexit 1\n")
    assert nc.main([]) == 0
    assert "could not be queried" in notes()[0]
    assert slurm.calls("sbatch") == [] and _record_json(rec) == before


def test_unrecorded_failures_are_listed(tmp_path, slurm, notes):
    make_record(tmp_path)
    slurm.set(jobs={"11": ["11_0|RUNNING"], "12": ["12|PENDING"]},
              recent=["50_0|fmriprep_x|FAILED", "50_1|fmriprep_x|FAILED", "51|other|COMPLETED",
                      "11_0|connectoflow_ds1|FAILED"])
    nc.main([])
    assert "fmriprep_x: 2 FAILED" in notes()[0]
    assert "connectoflow_ds1" not in notes()[0] and "other" not in notes()[0]


def test_dry_run_neither_notifies_nor_writes(tmp_path, slurm, notes, capsys):
    rec = make_record(tmp_path)
    slurm.set(jobs=_failed("11"))
    before = _tree(rec)
    assert nc.main(["--dry-run"]) == 0
    assert "Retried" in capsys.readouterr().out
    assert notes() == [] and _tree(rec) == before and slurm.calls("sbatch") == []


def test_a_second_run_exits_while_the_first_holds_the_lock(slurm, notes):
    slurm.root.mkdir(parents=True)
    with open(slurm.root / ".lock", "w") as held:
        fcntl.flock(held, fcntl.LOCK_EX)
        assert nc.main([]) == 0
    assert slurm.calls("sacct") == []


def test_retried_jobs_can_find_user_installed_tools(slurm, notes, monkeypatch):
    """cron's PATH lacks ~/.local/bin, and sbatch hands PATH on to the job."""
    monkeypatch.setenv("PATH", f"{Path(os.environ['FAKE_SLURM']).parent / 'bin'}:/usr/bin:/bin")
    nc.main([])
    assert str(Path.home() / ".local" / "bin") in os.environ["PATH"].split(":")


def test_one_off_srun_commands_are_not_reported(slurm, notes):
    slurm.set(recent=["60|bash|FAILED", "61|uv|FAILED", "62|python3|FAILED", "63|env|FAILED",
                      "64|apptainer|FAILED"])
    nc.main([])
    assert notes() == []


def test_only_one_retry_per_dataset_per_night(tmp_path, slurm, notes):
    make_record(tmp_path, "11", subjects=("a", "b"), submitted="2026-01-01T00:00:00")
    make_record(tmp_path, "21", subjects=("c", "d"), submitted="2026-01-02T00:00:00")
    slurm.set(jobs={**_failed("11"), **_failed("21")})
    nc.main([])
    assert len(slurm.calls("sbatch")) == 2  # one array, one finish
    assert "job 11" in notes()[0] and "job 21" not in notes()[0]


def test_a_stalled_batch_chain_stays_needs_you_after_the_retry_succeeds(tmp_path, slurm, notes):
    rec = make_record(tmp_path, kind="bids")
    data = _record_json(rec)
    data.update(has_next=True, retry={"array_id": "901", "finish_id": "902"}, stalled=True)
    job_record.save_json(rec / "record.json", data)
    slurm.set(jobs={"901": ["901_0|COMPLETED"], "902": ["902|COMPLETED"], "12": ["12|FAILED"]})
    nc.main([])
    assert "Needs you" in notes()[0] and "chain" in notes()[0] and "Finished" not in notes()[0]
    assert _record_json(rec)["closed"] is False


def test_a_failed_original_finish_with_a_next_batch_is_remembered(tmp_path, slurm, notes):
    rec = make_record(tmp_path)
    data = _record_json(rec)
    data["has_next"] = True
    job_record.save_json(rec / "record.json", data)
    slurm.set(jobs={"11": ["11_0|COMPLETED"], "12": ["12|FAILED"]})
    nc.main([])
    assert _record_json(rec)["stalled"] is True and "chain" in notes()[0]


def test_one_odd_record_does_not_abort_the_run(tmp_path, slurm, notes):
    broken = make_record(tmp_path, "11", dataset="dsx")
    data = _record_json(broken)
    del data["reported"], data["retry"]
    job_record.save_json(broken / "record.json", data)
    make_record(tmp_path, "21")
    slurm.set(jobs={**_failed("21"), "11": ["11_junk|FAILED"]})
    assert nc.main([]) == 0
    assert "dsx" in notes()[0] or "records/11" in notes()[0]
    assert len(slurm.calls("sbatch")) == 2


def test_a_job_waiting_for_over_a_week_is_mentioned(tmp_path, slurm, notes):
    rec = make_record(tmp_path, submitted="2020-01-01T00:00:00")
    slurm.set(jobs={"11": ["11_0|PENDING"], "12": ["12|PENDING"]})
    nc.main([])
    assert "waiting" in notes()[0] and _record_json(rec)["closed"] is False


# --- unattended runs: several retries, save-job reruns, subregion jobs ---

_RETRIED = {"array_id": "901", "finish_id": "902"}


@pytest.mark.parametrize("retries,kind", [(1, "retry"), (2, "retry"), (3, "needs_you")])
def test_a_failing_job_is_retried_up_to_three_times(retries, kind):
    record = {"retry": _RETRIED, "retries": retries, "kind": "connectoflow"}
    assert nc.assess(record, {0: "FAILED"}, "COMPLETED", busy=False).kind == kind


def test_a_failed_retry_launcher_is_not_mistaken_for_task_zero():
    record = {"retry": {"array_id": "901", "finish_id": "none"}, "retries": 1, "kind": "bids"}
    assert nc.assess(record, {0: "FAILED"}, None, busy=False).kind == "needs_you"


def test_an_already_reported_finish_failure_is_left_alone():
    record = {"retry": None, "reported": 2, "kind": "bids"}
    assert nc.assess(record, {0: "COMPLETED"}, "FAILED", busy=False).kind == "needs_you"


def test_a_failed_finish_job_is_rerun_without_its_old_dependency(tmp_path, slurm, notes):
    rec = make_record(tmp_path)
    slurm.set(jobs={"11": ["11_0|COMPLETED", "11_1|COMPLETED"], "12": ["12|FAILED"]})
    nc.main([])
    (call,) = slurm.calls("sbatch")
    assert call.endswith(str(rec / "finish_retry.sh"))
    assert "--dependency" not in (rec / "finish_retry.sh").read_text()
    assert _record_json(rec)["retry"] == {"array_id": "11", "finish_id": "901"}
    assert _record_json(rec)["retries"] == 1
    assert "Retried" in notes()[0]


def test_retries_are_counted(tmp_path, slurm, notes):
    rec = make_record(tmp_path)
    slurm.set(jobs=_failed("11"))
    nc.main([])
    ids = _record_json(rec)["retry"]
    slurm.set(jobs={ids["array_id"]: [f"{ids['array_id']}_0|FAILED"],
                    ids["finish_id"]: [f"{ids['finish_id']}|COMPLETED"]})
    nc.main([])
    assert _record_json(rec)["retries"] == 2 and len(slurm.calls("sbatch")) == 4


def test_subregion_retry_unlocks_results_dir_and_reruns_concat(tmp_path, slurm, monkeypatch):
    rec, record = _setup_retry(tmp_path, slurm, monkeypatch, kind="subregions")
    for name in ("sub-b", "subregion_results"):
        (tmp_path / "output" / name).mkdir()
    (rec / "concat.sh").write_text("#!/bin/bash\n#SBATCH --dependency=afterany:11\necho\n")
    seen = tmp_path / "unlock_args"
    tool = tmp_path / "fake-schedule"
    tool.write_text(f"#!/bin/sh\necho \"$@\" > '{seen}'\necho 555\n")
    tool.chmod(0o755)
    monkeypatch.setenv("ANNEX_SLURM_SCHEDULE", str(tool))
    nc.retry(rec, record, nc.Action("retry", "x", [1]), dry_run=False)
    subprocess.run(["bash", str(rec / "launch.sh")], check=True, capture_output=True)
    assert "-o subregion_results " in seen.read_text()
    concat_call, finish_call = slurm.calls("sbatch")[-2:]
    assert "--dependency=afterany:555" in concat_call and concat_call.endswith(str(rec / "concat.sh"))
    assert "--dependency=afterany:902" in finish_call
