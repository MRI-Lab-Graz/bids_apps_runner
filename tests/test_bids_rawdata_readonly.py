"""Raw BIDS data is never writable from a container.

Every container call binds the raw dataset to /bids, and it must be
`:ro`: a BIDS app (or a bug in our wrapper) must not be able to add, change or
delete anything in the rawdata. Outputs go to /output, scratch to /tmp.

Found 2026-12-17: scripts/prism_hpc.py bound `{bids_dir}:/bids` read-write in
four places while hpc_datalad_runner.py and prism_local.py were already `:ro`.
"""
import re
import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "scripts"))
sys.path.insert(0, str(Path(__file__).resolve().parent))

SCRIPTS = Path(__file__).resolve().parent.parent / "scripts"
GENERATORS = ["hpc_datalad_runner.py", "prism_hpc.py", "prism_local.py"]

# ":/bids" as a bind target -- not "/bids_filter.json", not a "/bids" CLI arg
# (those have no leading colon) -- not followed by ":ro".
RW_BIDS_BIND = re.compile(r":/bids(?![\w./-])(?!:ro)")


@pytest.mark.parametrize("name", GENERATORS)
def test_generators_never_bind_the_raw_dataset_writable(name):
    offenders = [
        f"{name}:{n}: {line.strip()}"
        for n, line in enumerate((SCRIPTS / name).read_text().splitlines(), 1)
        if RW_BIDS_BIND.search(line)
    ]
    assert offenders == []


def test_generated_array_scripts_bind_bids_read_only_and_nowhere_else(tmp_path):
    import hpc_datalad_runner
    from test_hpc_datalad_runner import _base_config, _freesurfer_bids_config

    subjects = tmp_path / "subjects.txt"
    subjects.write_text("sub-01\n")
    for config in (_base_config(), _freesurfer_bids_config()):
        script = hpc_datalad_runner.BidsAppComputeScriptGenerator(
            config, "ds001", str(subjects), 1
        ).generate_script()
        binds = re.findall(r'-B "?\$\{BIDS_DIR\}"?:(\S+)', script)
        assert binds == ["/bids:ro"]
