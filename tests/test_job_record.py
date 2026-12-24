import json

import job_record


def _make(tmp_path):
    orig = tmp_path / "ds1_subjects.txt"
    orig.write_text("sub-01\nsub-02\n")
    array = tmp_path / "array.sh"
    array.write_text(f"#!/bin/bash\n#SBATCH --array=0-1\nSUBJECT_LIST='{orig}'\n")
    finish = tmp_path / "finish.sh"
    finish.write_text(
        "#!/bin/bash\n#SBATCH --dependency=afterany:11\n#SBATCH --nodelist=IT01\n"
        f'annex_cohort_finish.sh -s "{orig}"\n'
        "# >>> continue >>>\nbash submit_bids_cohort.sh _continue-batch\n# <<< continue <<<\n"
        "echo end\n"
    )
    return orig, array, finish


def _write(tmp_path):
    orig, array, finish = _make(tmp_path)
    rec = job_record.write_record("bids", "ds1", "11", "12", array, finish, orig,
                                  "/out/ds1", root=tmp_path / "records")
    return orig, rec


def test_copies_point_at_copied_subject_list(tmp_path):
    orig, rec = _write(tmp_path)
    assert rec == tmp_path / "records" / "11"
    assert (rec / "subjects.txt").read_text() == "sub-01\nsub-02\n"
    for name in ("array.sh", "finish.sh"):
        text = (rec / name).read_text()
        assert str(orig) not in text
        assert str(rec / "subjects.txt") in text


def test_finish_copy_drops_continue_block_and_pinned_node(tmp_path):
    _, rec = _write(tmp_path)
    text = (rec / "finish.sh").read_text()
    assert "_continue-batch" not in text
    assert "#SBATCH --nodelist" not in text
    assert "annex_cohort_finish.sh" in text
    assert "echo end" in text


def test_record_json(tmp_path):
    _, rec = _write(tmp_path)
    data = json.loads((rec / "record.json").read_text())
    assert (data["kind"], data["dataset"], data["array_id"], data["finish_id"]) == ("bids", "ds1", "11", "12")
    assert data["output_path"] == "/out/ds1"
    assert data["closed"] is False and data["retry"] is None and data["reported"] == 0
    assert data["submitted"]


def test_cli_writes_under_env_root(tmp_path, monkeypatch):
    orig, array, finish = _make(tmp_path)
    monkeypatch.setenv("PRISM_JOB_RECORDS", str(tmp_path / "env"))
    assert job_record.main(["--kind", "connectoflow", "--dataset", "ds1", "--array-id", "7",
                            "--finish-id", "8", "--array-script", str(array), "--finish-script",
                            str(finish), "--subject-list", str(orig), "--output-path", "/o"]) == 0
    assert (tmp_path / "env" / "7" / "record.json").is_file()


def test_record_remembers_whether_a_next_batch_was_chained(tmp_path):
    _, rec = _write(tmp_path)
    assert json.loads((rec / "record.json").read_text())["has_next"] is True


def test_subregion_record_keeps_the_concat_script(tmp_path, monkeypatch):
    monkeypatch.setenv("PRISM_JOB_RECORDS", str(tmp_path / "env"))
    orig, array, finish = _make(tmp_path)
    concat = tmp_path / "concat.sh"
    concat.write_text(f"#!/bin/bash\n--timepoint-list '{orig}'\n")
    assert job_record.main(["--kind", "subregions", "--dataset", "ds1", "--array-id", "7",
                            "--finish-id", "8", "--array-script", str(array), "--finish-script",
                            str(finish), "--subject-list", str(orig), "--output-path", "/o",
                            "--concat-script", str(concat)]) == 0
    copy = tmp_path / "env" / "7" / "concat.sh"
    assert str(tmp_path / "env" / "7" / "subjects.txt") in copy.read_text()
