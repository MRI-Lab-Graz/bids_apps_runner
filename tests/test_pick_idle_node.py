"""pick_idle_node pins finish jobs to the least-loaded node. 2026-10-23: the
least-loaded node was IT010131, drained ("Kill task failed"), so every finish
job the driver submitted was pinned to it (ReqNodeNotAvail) and none ever ran.
Only nodes that can actually take work may be chosen."""
import os
import subprocess
from pathlib import Path

SCRIPT = Path(__file__).resolve().parents[1] / "scripts" / "submit_bids_cohort.sh"


def _pick(tmp_path, sinfo_lines, probe_dir="", broken=(), exclude=""):
    bindir = tmp_path / "bin"
    bindir.mkdir()
    fake = bindir / "sinfo"
    # real `sinfo -N --noheader --format="%N %C %t"` prints: name alloc/idle/other/total state
    fake.write_text("#!/bin/sh\ncat <<'EOF'\n" + "\n".join(sinfo_lines) + "\nEOF\n")
    fake.chmod(0o755)
    func = subprocess.run(
        ["sed", "-n", "/^pick_idle_node()/,/^}/p", str(SCRIPT)], capture_output=True, text=True
    ).stdout
    assert func.strip(), "pick_idle_node not found"
    srun = bindir / "srun"
    # fails, like a real probe, when the requested node is in BROKEN
    srun.write_text(
        '#!/bin/sh\nfor a in "$@"; do case "$a" in --nodelist=*) n=${a#--nodelist=};; esac; done\n'
        'case " $BROKEN " in *" $n "*) exit 2;; esac\nexit 0\n'
    )
    srun.chmod(0o755)
    env = {**os.environ, "PATH": f"{bindir}:{os.environ['PATH']}",
           "BROKEN": " ".join(broken), "SBATCH_EXCLUDE": exclude}
    r = subprocess.run(["bash", "-c", func + '\npick_idle_node hpc "$1"', "_", probe_dir],
                       env=env, capture_output=True, text=True)
    return r.stdout.strip()


def test_drained_node_is_never_picked_even_if_least_loaded(tmp_path):
    assert _pick(tmp_path, [
        "IT010131 0/288/0/288 drain",
        "IT010140 100/188/0/288 mix",
        "IT010141 20/268/0/288 mix",
    ]) == "IT010141"


def test_down_and_draining_nodes_are_skipped(tmp_path):
    assert _pick(tmp_path, [
        "a 0/288/0/288 down*",
        "b 0/288/0/288 drng",
        "c 5/283/0/288 alloc",
    ]) == "c"


def test_picks_least_allocated_among_usable(tmp_path):
    assert _pick(tmp_path, [
        "x 200/88/0/288 alloc",
        "y 0/288/0/288 idle",
        "z 50/238/0/288 mix",
    ]) == "y"


def test_no_usable_node_prints_nothing(tmp_path):
    assert _pick(tmp_path, ["a 0/288/0/288 drain", "b 0/288/0/288 down"]) == ""


# 2026-12-19: IT010133/136 had a broken /cl_tmp mount ("Remote I/O error").
# They looked idle, got the finish jobs pinned to them, and both finishes died
# in 0s unable to open their log (exit 0:53).
THREE_NODES = ["a 0/288/0/288 idle", "b 10/278/0/288 mix", "c 20/268/0/288 mix"]


def test_node_that_cannot_read_the_probe_dir_is_skipped(tmp_path):
    assert _pick(tmp_path, THREE_NODES, probe_dir="/data", broken={"a"}) == "b"


def test_no_pin_when_every_candidate_fails_the_probe(tmp_path):
    assert _pick(tmp_path, THREE_NODES, probe_dir="/data", broken={"a", "b", "c"}) == ""


def test_excluded_nodes_are_never_picked(tmp_path):
    assert _pick(tmp_path, THREE_NODES, exclude="a,b") == "c"


def test_config_exclude_nodes_becomes_sbatch_exclude():
    src = SCRIPT.read_text()
    assert ".hpc.exclude_nodes" in src
    assert "export SBATCH_EXCLUDE" in src


def test_finish_jobs_probe_the_output_dataset_before_pinning():
    src = SCRIPT.read_text()
    calls = [line for line in src.splitlines() if 'finish_node="$(pick_idle_node' in line]
    assert len(calls) == 2
    assert all('"$output_clone"' in line for line in calls)
