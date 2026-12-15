"""A missing DataLad must stop a DataLad project, not silently skip the fetch.

2026-12-15: the compute nodes' system python3 (3.12) could not load the
python3.10 .appsrunner venv, so `datalad --version` failed inside the job.
get_subject_data() logged "DataLad not available, skipping data retrieval",
returned True, and MRIQC then ran on a BIDS tree with no sub-* folders
("Querying BIDS dataset ... got an empty result") for every subject.
"""

import subprocess
import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts"))

import prism_datalad


@pytest.fixture
def datalad_dataset(tmp_path):
    (tmp_path / ".datalad").mkdir()
    (tmp_path / ".datalad" / "config").write_text("")
    return str(tmp_path)


def _broken_datalad(monkeypatch):
    def run(cmd, **kwargs):
        return subprocess.CompletedProcess(
            cmd, 1, "", "ModuleNotFoundError: No module named 'datalad'"
        )

    monkeypatch.setattr(prism_datalad.subprocess, "run", run)


def test_get_subject_data_raises_when_datalad_is_broken(monkeypatch, datalad_dataset):
    _broken_datalad(monkeypatch)
    with pytest.raises(prism_datalad.DataLadUnavailableError) as exc:
        prism_datalad.get_subject_data(datalad_dataset, "144050")
    # The cause must reach the log, not just "not available".
    assert "No module named 'datalad'" in str(exc.value)


def test_save_results_and_unlock_raise_too(monkeypatch, datalad_dataset):
    _broken_datalad(monkeypatch)
    with pytest.raises(prism_datalad.DataLadUnavailableError):
        prism_datalad.save_results(datalad_dataset, "144050")
    with pytest.raises(prism_datalad.DataLadUnavailableError):
        prism_datalad.unlock_dataset(datalad_dataset)


def test_datalad_missing_from_path_also_raises(monkeypatch, datalad_dataset):
    def run(cmd, **kwargs):
        raise FileNotFoundError("datalad")

    monkeypatch.setattr(prism_datalad.subprocess, "run", run)
    with pytest.raises(prism_datalad.DataLadUnavailableError):
        prism_datalad.get_subject_data(datalad_dataset, "144050")


def test_non_datalad_dataset_is_unaffected(monkeypatch, tmp_path):
    _broken_datalad(monkeypatch)
    assert prism_datalad.get_subject_data(str(tmp_path), "144050") is True
    assert prism_datalad.save_results(str(tmp_path), "144050") is True


def test_working_datalad_still_proceeds(monkeypatch, datalad_dataset):
    calls = []

    def run(cmd, **kwargs):
        calls.append(cmd)
        return subprocess.CompletedProcess(cmd, 0, "datalad 1.6.0", "")

    monkeypatch.setattr(prism_datalad.subprocess, "run", run)
    monkeypatch.setattr(prism_datalad, "run_datalad_command", lambda *a, **k: True)
    assert prism_datalad.get_subject_data(datalad_dataset, "144050") is True
    assert calls and calls[0][:2] == ["datalad", "--version"]
