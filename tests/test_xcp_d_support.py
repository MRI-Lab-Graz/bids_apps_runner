import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts"))

import app_profiles
import check_app_output


def _tree(tmp_path):
    bids = tmp_path / "fmriprep"
    out = tmp_path / "xcp_d"
    for s in ("sub-01", "sub-02"):
        (bids / s).mkdir(parents=True)
    (out / "sub-01" / "func").mkdir(parents=True)
    (out / "sub-01.html").write_text("")
    (out / "sub-01" / "func" / "sub-01_task-rest_desc-denoised_bold.nii.gz").write_text("")
    (out / "sub-02" / "func").mkdir(parents=True)  # started, never finished
    return bids, out


def test_xcp_d_checker_requires_report_and_denoised_bold_per_subject(tmp_path):
    bids, out = _tree(tmp_path)
    checker = check_app_output.XCPDChecker(bids, out)
    assert checker.check_pipeline(out) is False
    text = " ".join(checker.missing_items)
    assert "sub-02" in text and "sub-01" not in text


def test_xcp_d_checker_is_registered():
    assert check_app_output.BIDSOutputValidator.PIPELINE_CHECKERS["xcp_d"] is check_app_output.XCPDChecker


def test_xcp_d_profile_resolves_from_container_name():
    profile = app_profiles.resolve_app_profile({}, {}, container_ref="/c/xcp_d/xcp_d_0.11.0.sif")
    assert profile["name"] == "xcp_d"


def test_xcp_d_profile_adds_no_unverified_resource_flags():
    # xcp_d 26.3.0 takes --mem-mb, not --mem: the NiPreps flags would emit
    # --mem=<GB> and fail every task at startup.
    assert not app_profiles.CATALOG["xcp_d"]["supports_nipreps_resource_flags"]
