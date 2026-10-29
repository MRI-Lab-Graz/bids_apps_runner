"""The megastudy only uses T1w and BOLD. 2026-10-29: running every modality made
48 ds007522 MRIQC tasks die in the anat IQM node on images we never analyse
(hippocampal T2w / T2star), and one failing image lost the whole subject --
including its good T1w and BOLD reports."""
import json
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "scripts"))

from app_profiles import input_datatypes_for_app


def test_megastudy_mriqc_config_restricts_modalities_to_t1w_and_bold():
    path = ROOT / "configs" / "megastudy_openneuro_mriqc.json"
    if not path.exists():  # local-only config (gitignored)
        pytest.skip("megastudy config not present in this checkout")
    cfg = json.loads(path.read_text())
    opts = cfg["bids_app"]["options"]
    i = opts.index("--modalities")
    assert opts[i + 1 : i + 3] == ["T1w", "bold"]


def test_mriqc_input_filter_ignores_dwi():
    # a dwi-only subject has nothing for `--modalities T1w bold` to process
    assert input_datatypes_for_app("mriqc") == ["anat", "func"]
