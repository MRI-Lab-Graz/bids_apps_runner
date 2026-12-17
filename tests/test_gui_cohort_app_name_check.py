import pytest

from test_cohort_readiness import client, disposable_project, _save  # noqa: F401


def _readiness(client, project_id, tmp_path, output_folder, app_name):
    bids_dir = tmp_path / "bids"
    bids_dir.mkdir(exist_ok=True)
    container = tmp_path / "app.sif"
    container.write_text("fake")
    common = {
        "bids_folder": str(bids_dir),
        "output_folder": output_folder,
        "container": str(container),
        "container_engine": "apptainer",
    }
    if app_name is not None:
        common["pipeline_app_name"] = app_name
    _save(
        project_id,
        common,
        {"analysis_level": "participant", "options": [], "mounts": []},
        hpc={"partition": "hpc", "time": "20:00:00", "mem": "32G", "cpus": 1},
    )
    data = client.get(f"/cohort/readiness?project_id={project_id}").get_json()
    return {c["id"]: c for c in data["checks"]}


def test_equal_names_ok(client, disposable_project, tmp_path):
    by_id = _readiness(client, disposable_project, tmp_path, str(tmp_path / "freesurfer"), "freesurfer")
    c = by_id["app_name_matches_output"]
    assert c["ok"] is True and c["blocking"] is True
    assert c["label"] == "App name matches output folder name"


def test_differing_names_fail_and_name_both(client, disposable_project, tmp_path):
    by_id = _readiness(client, disposable_project, tmp_path, str(tmp_path / "freesurfer"), "freesurfer_bids")
    c = by_id["app_name_matches_output"]
    assert c["ok"] is False
    assert c["detail"] == "App name 'freesurfer_bids' differs from output folder 'freesurfer'."


def test_trailing_slash_matching_name_ok(client, disposable_project, tmp_path):
    by_id = _readiness(client, disposable_project, tmp_path, str(tmp_path / "freesurfer") + "/", "freesurfer")
    assert by_id["app_name_matches_output"]["ok"] is True


def test_trailing_slash_nonmatching_name_still_fails(client, disposable_project, tmp_path):
    # derive_cohort_config rstrips "/" before basename, so the slash is
    # irrelevant and the mismatch is real (the "or app_name" fallback only
    # applies to an empty/root path).
    by_id = _readiness(client, disposable_project, tmp_path, str(tmp_path / "freesurfer") + "/", "freesurfer_bids")
    assert by_id["app_name_matches_output"]["ok"] is False


def test_unset_pipeline_app_name_is_a_mismatch(client, disposable_project, tmp_path):
    by_id = _readiness(client, disposable_project, tmp_path, str(tmp_path / "freesurfer"), None)
    c = by_id["app_name_matches_output"]
    assert c["ok"] is False
    assert "bids_app" in c["detail"] and "freesurfer" in c["detail"]
    assert c["detail"].endswith(
        "App name 'bids_app' differs from output folder 'freesurfer'. "
        "pipeline_app_name is not set, so app_name defaults to 'bids_app'."
    )


def test_missing_output_folder_not_emitted(client, disposable_project, tmp_path):
    by_id = _readiness(client, disposable_project, tmp_path, "", "freesurfer")
    assert "app_name_matches_output" not in by_id
