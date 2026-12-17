"""--pilot-subject <sub-id> pins the pilot to one subject instead of shuf."""
import subprocess
from pathlib import Path

SCRIPT = Path(__file__).resolve().parents[1] / "scripts" / "submit_bids_cohort.sh"
SRC = SCRIPT.read_text()


def _parse_block() -> str:
    return SRC[SRC.index('COMMAND="${1:-help}"') : SRC.index("# ── Resolve config values")]


def _pick_fn() -> str:
    i = SRC.index("pick_pilot_subject() {")
    return SRC[i : SRC.index("\n}\n", i) + 3]


def _parse(args):
    args = args.split() if isinstance(args, str) else args
    harness = f"""
set -euo pipefail
PILOT=false; PILOT_SUBJECT=""; FILTER_DATASETS=(); CONFIG=x; DRY_RUN=false; RESUME=false
die() {{ echo "[ERROR] $*" >&2; exit 1; }}
{_parse_block()}
echo "PILOT=$PILOT SUBJ=$PILOT_SUBJECT"
"""
    # "$@" via bash -c positional args
    return subprocess.run(["bash", "-c", harness, "x", "submit", *args],
                          capture_output=True, text=True)


def _pick(tmp_path, listing: str, subject: str):
    lst = tmp_path / "list.txt"
    lst.write_text(listing)
    harness = f"""
set -euo pipefail
PILOT_SUBJECT={subject!r} DRY_RUN=false
log() {{ :; }}; warn() {{ echo "WARN $*" >&2; }}; run() {{ "$@"; }}
{_pick_fn()}
pick_pilot_subject ds1 {lst}
"""
    r = subprocess.run(["bash", "-c", harness], capture_output=True, text=True)
    return r, lst.read_text()


def test_flag_implies_pilot():
    r = _parse("--pilot-subject sub-01")
    assert r.returncode == 0, r.stderr
    assert "PILOT=true SUBJ=sub-01" in r.stdout


def test_no_flag_leaves_subject_empty():
    r = _parse("--pilot")
    assert "PILOT=true SUBJ=" in r.stdout and "SUBJ=sub" not in r.stdout


def test_invalid_ids_die():
    for bad in ("../x", "sub-01;rm", "01", "sub-"):
        r = _parse(f"--pilot-subject {bad}")
        assert r.returncode != 0, bad
        assert "ERROR" in r.stderr


def test_present_subject_is_the_whole_list(tmp_path):
    r, out = _pick(tmp_path, "sub-01\nsub-02\nsub-03\n", "sub-02")
    assert r.returncode == 0, r.stderr
    assert out == "sub-02\n"


def test_prefix_is_not_a_match(tmp_path):
    r, out = _pick(tmp_path, "sub-011\nsub-02\n", "sub-01")
    assert r.returncode != 0
    assert "Pilot subject 'sub-01' is not in the input-filtered subject list -- skipping" in r.stderr
    assert out == "sub-011\nsub-02\n"


def test_no_flag_still_uses_shuf(tmp_path):
    lst = tmp_path / "list.txt"
    lst.write_text("sub-01\nsub-02\n")
    harness = f"""
set -euo pipefail
PILOT_SUBJECT="" DRY_RUN=false
log() {{ :; }}; warn() {{ :; }}; run() {{ echo "RUN $*"; }}
{_pick_fn()}
pick_pilot_subject ds1 {lst}
"""
    r = subprocess.run(["bash", "-c", harness], capture_output=True, text=True)
    assert r.returncode == 0, r.stderr
    assert f"RUN shuf -n 1 -o {lst} {lst}" in r.stdout


def test_missing_or_empty_value_dies():
    for args in (["--pilot-subject"], ["--pilot-subject", ""]):
        r = _parse(args)
        assert r.returncode != 0, args
        assert "--pilot-subject needs a value" in r.stderr
        assert "PILOT=" not in r.stdout


def _pick_with(tmp_path, listing, dry):
    lst = tmp_path / "list.txt"
    lst.write_text(listing)
    harness = f"""
set -euo pipefail
PILOT_SUBJECT=sub-09 DRY_RUN={dry}
log() {{ :; }}; warn() {{ echo "WARN $*" >&2; }}; run() {{ "$@"; }}
{_pick_fn()}
pick_pilot_subject ds1 {lst}
"""
    return subprocess.run(["bash", "-c", harness], capture_output=True, text=True), lst


def test_dry_run_skips_membership(tmp_path):
    r, lst = _pick_with(tmp_path, "sub-01\n", "true")
    assert r.returncode == 0, r.stderr
    assert "[DRY-RUN] pilot list <- sub-09" in r.stdout
    assert lst.read_text() == "sub-01\n"


def test_empty_filtered_list_skips(tmp_path):
    r, _ = _pick_with(tmp_path, "", "false")
    assert r.returncode != 0
    assert "not in the input-filtered subject list" in r.stderr


def _check_fn():
    i = SRC.index("check_resumed_pilot_list() {")
    return SRC[i : SRC.index("\n}\n", i) + 3]


def _check(tmp_path, listing, subject="sub-02"):
    lst = tmp_path / "list.txt"
    lst.write_text(listing)
    harness = f"""
set -euo pipefail
PILOT_SUBJECT={subject!r}
warn() {{ echo "WARN $*" >&2; }}
{_check_fn()}
check_resumed_pilot_list ds1 {lst}
"""
    return subprocess.run(["bash", "-c", harness], capture_output=True, text=True)


def test_resumed_pilot_list_must_be_exactly_the_subject(tmp_path):
    assert _check(tmp_path, "sub-02\n").returncode == 0
    for stale in ("sub-03\n", "sub-02\nsub-03\n", ""):
        r = _check(tmp_path, stale)
        assert r.returncode != 0
        assert "[ds1] Existing pilot list does not contain only 'sub-02' -- remove it or run without --resume" in r.stderr


def test_resumed_check_noop_without_pin(tmp_path):
    assert _check(tmp_path, "sub-03\n", subject="").returncode == 0
