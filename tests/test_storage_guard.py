"""scripts/lib_storage_guard.sh -- the finish job backs off when scratch is slow.

Two outages of /cl_tmp (2026-12-21, 2026-12-22) hit while a finish job was
doing many small-file operations. We cannot prove we were the cause, so the
finish step times a trivial metadata operation before every chunk, logs it,
pauses while the storage is slow and gives up (resumably) rather than keep
hammering a sick filesystem.
"""

import os
import time
import subprocess
from pathlib import Path

import pytest

from test_annex_cohort_finish import FINISH, STUB, _touch, ds, run  # noqa: F401

LIB = Path(__file__).resolve().parent.parent / "scripts" / "lib_storage_guard.sh"


def _guard(ds, env=None):
    return subprocess.run(
        ["bash", "-c", f'source "{LIB}"; storage_guard "$1"', "_", str(ds)],
        capture_output=True, text=True, env={**os.environ, **(env or {})},
    )


def test_a_healthy_filesystem_passes_and_logs_the_latency(ds):
    r = _guard(ds)
    assert r.returncode == 0
    assert "storage probe:" in r.stdout and "ms" in r.stdout
    assert not (ds / ".git" / ".storage_probe").exists()  # leaves nothing behind


def test_a_slow_filesystem_is_waited_on_then_given_up(ds):
    r = _guard(ds, {"ANNEX_STORAGE_MAX_MS": "0", "ANNEX_STORAGE_PAUSE": "1", "ANNEX_STORAGE_WAIT_MAX": "2"})
    assert r.returncode == 1
    assert "pausing" in r.stdout
    assert "giving up" in (r.stdout + r.stderr)


def test_a_filesystem_that_recovers_lets_the_work_continue(ds, tmp_path):
    counter = tmp_path / "n"
    counter.write_text("0")
    # first probe is slow, later ones are instant
    probe = f'n=$(cat {counter}); echo $((n+1)) > {counter}; [ "$n" -ge 1 ] || sleep 0.3'
    r = _guard(ds, {"ANNEX_STORAGE_MAX_MS": "100", "ANNEX_STORAGE_PAUSE": "1",
                    "ANNEX_STORAGE_WAIT_MAX": "30", "ANNEX_STORAGE_PROBE_CMD": probe})
    assert r.returncode == 0
    assert "pausing" in r.stdout


def test_a_hung_probe_counts_as_slow(ds):
    r = _guard(ds, {"ANNEX_STORAGE_PROBE_CMD": "sleep 5", "ANNEX_STORAGE_PROBE_TIMEOUT": "1",
                    "ANNEX_STORAGE_PAUSE": "1", "ANNEX_STORAGE_WAIT_MAX": "2"})
    assert r.returncode == 1


def test_the_finish_script_checks_before_every_chunk(run, ds):  # noqa: F811
    _touch(ds, "sub-01/a", "sub-01/b", "sub-01/c")
    proc, calls = run("--chunk", "1")
    assert proc.returncode == 0, proc.stderr
    assert proc.stdout.count("storage probe:") == len(calls) == 3


def test_the_finish_script_stops_without_touching_anything_when_storage_stays_slow(run, ds):  # noqa: F811
    _touch(ds, "sub-01/a")
    proc, calls = run(env={"ANNEX_STORAGE_MAX_MS": "0", "ANNEX_STORAGE_PAUSE": "1",
                           "ANNEX_STORAGE_WAIT_MAX": "2"})
    assert proc.returncode != 0
    assert calls == []
    assert (ds / "sub-01" / "a").is_file() and not (ds / "sub-01" / "a").is_symlink()


# ── in-chunk probing: run_guarded CMD... ────────────────────────────────────


def _run_guarded(ds, tool, env):
    return subprocess.Popen(
        ["bash", "-c", f'source "{LIB}"; run_guarded "$@"', "_", str(ds), "bash", "-c", tool],
        stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True,
        env={**os.environ, "ANNEX_STORAGE_SAMPLE": "1", "ANNEX_STORAGE_PAUSE": "1", **env},
    )


def test_run_guarded_probes_while_the_work_runs_and_keeps_its_exit_code(ds):
    p = _run_guarded(ds, "sleep 3.5; exit 7", {})
    out, _ = p.communicate(timeout=30)
    assert p.returncode == 7
    assert out.count("storage probe:") >= 2


def test_run_guarded_freezes_the_work_while_storage_is_slow_and_resumes(ds, tmp_path):
    flag, count = tmp_path / "slow", tmp_path / "count"
    tool = f'for i in $(seq 1 60); do echo $i > {count}; sleep 0.2; done'
    env = {"ANNEX_STORAGE_MAX_MS": "100", "ANNEX_STORAGE_WAIT_MAX": "60",
           "ANNEX_STORAGE_PROBE_CMD": f'[ ! -e {flag} ] || sleep 0.3'}
    p = _run_guarded(ds, tool, env)
    time.sleep(1.5)
    flag.touch()
    time.sleep(3)  # the next probe sees the slowdown and freezes the tool
    frozen = count.read_text()
    time.sleep(2)
    assert count.read_text() == frozen
    flag.unlink()
    out, _ = p.communicate(timeout=60)
    assert p.returncode == 0
    assert "pausing" in out and "resuming" in out


def test_run_guarded_stops_the_work_when_storage_never_recovers(ds, tmp_path):
    pidfile = tmp_path / "pid"
    tool = f'echo $$ > {pidfile}; sleep 60'
    env = {"ANNEX_STORAGE_MAX_MS": "100", "ANNEX_STORAGE_WAIT_MAX": "2",
           "ANNEX_STORAGE_PROBE_CMD": "sleep 0.3"}
    p = _run_guarded(ds, tool, env)
    out, err = p.communicate(timeout=60)
    assert p.returncode == 1
    assert "giving up" in err
    time.sleep(0.5)
    assert subprocess.run(["kill", "-0", pidfile.read_text().strip()], capture_output=True).returncode != 0


def test_the_finish_script_also_probes_while_a_chunk_is_running(run, ds, tmp_path):  # noqa: F811
    _touch(ds, "sub-01/a")
    slow = tmp_path / "slow-finish"
    slow.write_text(STUB.replace('echo "$*" >> "$CALLS"', 'echo "$*" >> "$CALLS"; sleep 3.5'))
    slow.chmod(0o755)
    proc, calls = run(env={"ANNEX_SLURM_FINISH": str(slow), "ANNEX_STORAGE_SAMPLE": "1"})
    assert proc.returncode == 0, proc.stderr
    assert proc.stdout.count("storage probe:") >= 3  # one before the chunk, more during it
