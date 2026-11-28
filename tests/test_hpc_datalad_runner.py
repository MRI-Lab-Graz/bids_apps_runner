import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts"))

import hpc_datalad_runner


def _base_config():
    return {
        "paths": {
            "shared_input_base": "/tmp/input base",
            "shared_output_base": "/tmp/output base",
            "scratch_dir": "/tmp/scratch base",
            "container": "/containers/fmriprep 24.0.0.sif",
            "templateflow_dir": "/tmp/template flow",
            "fs_license": "/tmp/license file.txt",
            "log_dir": "/tmp/log dir",
        },
        "hpc": {
            "partition": "standard",
            "time": "24:00:00",
            "mem": "32G",
            "cpus": 8,
            "max_concurrent": 10,
            "modules": ["apptainer/1.3.0"],
            "environment": {"TEMPLATEFLOW_HOME": "/tmp/template flow"},
        },
        "bids_app": {
            "app_name": "fmriprep",
            "analysis_level": "participant",
            "output_dir_name": "fmriprep",
            "options": ["--skip-bids-validation", "--output-spaces", "MNI152NLin6Asym"],
        },
    }


def _write_subject_list(tmp_path, subjects):
    list_path = tmp_path / "subjects.txt"
    list_path.write_text("\n".join(subjects) + "\n")
    return str(list_path)


def test_array_generator_rejects_unsafe_dataset_id(tmp_path):
    subj_list = _write_subject_list(tmp_path, ["sub-01"])
    with pytest.raises(ValueError):
        hpc_datalad_runner.BidsAppComputeScriptGenerator(
            _base_config(), "ds; touch /tmp/pwned", subj_list, 1
        )


def test_array_generator_has_no_datalad_or_git_calls(tmp_path):
    subj_list = _write_subject_list(tmp_path, ["sub-01", "sub-02"])
    script = hpc_datalad_runner.BidsAppComputeScriptGenerator(
        _base_config(), "ds001", subj_list, 2
    ).generate_script()

    assert "datalad" not in script
    assert "git " not in script
    assert "git-annex" not in script
    assert "flock" not in script


def test_array_generator_notifies_on_both_error_and_timeout(tmp_path):
    """A SLURM --time timeout kills the task with SIGTERM directly -- that
    never runs as a "failing command", so an ERR-only trap misses it (this
    is exactly how 11 subjects timed out silently on study 134, unnoticed
    for two days). Both traps must route through the same notifier."""
    subj_list = _write_subject_list(tmp_path, ["sub-01"])
    script = hpc_datalad_runner.BidsAppComputeScriptGenerator(
        _base_config(), "ds001", subj_list, 1
    ).generate_script()

    assert "trap '_notify_failure error' ERR" in script
    assert 'trap \'_notify_failure "timeout or terminated"\' TERM' in script
    assert "notify_ntfy.sh" in script
    # the notify call must carry the app name and dataset id for the message
    assert "fmriprep (ds001) task failed" in script


def test_array_generator_notify_script_path_is_absolute(tmp_path):
    subj_list = _write_subject_list(tmp_path, ["sub-01"])
    gen = hpc_datalad_runner.BidsAppComputeScriptGenerator(
        _base_config(), "ds001", subj_list, 1
    )
    notify_path = gen._notify_script_path()
    assert notify_path.startswith("/")
    assert notify_path.endswith("scripts/notify_ntfy.sh")


def test_array_generator_sbatch_logs_land_inside_output_dataset_not_external_log_dir(
    tmp_path,
):
    """Regression test for a real incident: a 31-dataset mriqc pilot cohort
    got every single result committed locally but never pushed, because
    the SBATCH --output/--error paths pointed at the external
    paths.log_dir (only checked paths.get("output_dir", "") directly,
    which is never set for cohort/array-mode configs -- only
    shared_output_base is). datalad-slurm reads those exact SBATCH paths
    back via `scontrol show job` and tries to save them for provenance;
    pointing them outside the dataset makes `datalad slurm-finish` fail
    with "path not underneath the reference dataset" for every log file,
    aborting before the push. _base_config() here deliberately has
    shared_output_base + log_dir but no explicit paths.output_dir, i.e.
    exactly the cohort/array-mode shape that was broken.
    """
    subj_list = _write_subject_list(tmp_path, ["sub-01"])
    script = hpc_datalad_runner.BidsAppComputeScriptGenerator(
        _base_config(), "ds001", subj_list, 1
    ).generate_script()

    expected_log_dir = "/tmp/output base/ds001/fmriprep/.slurm_logs"
    assert f"#SBATCH --output={expected_log_dir}/slurm-%A_%a.out" in script
    assert f"#SBATCH --error={expected_log_dir}/slurm-%A_%a.err" in script
    # the external log_dir must not be used for the SBATCH log destination
    assert "--output=/tmp/log dir" not in script
    assert "--error=/tmp/log dir" not in script


def test_resolve_output_dir_respects_explicit_override(tmp_path):
    config = _base_config()
    config["paths"]["output_dir"] = "/explicit/output/path"
    subj_list = _write_subject_list(tmp_path, ["sub-01"])
    script = hpc_datalad_runner.BidsAppComputeScriptGenerator(
        config, "ds001", subj_list, 1
    ).generate_script()

    assert "#SBATCH --output=/explicit/output/path/.slurm_logs/slurm-%A_%a.out" in script
    assert "OUT_DIR=/explicit/output/path" in script


def _fastsurfer_bids_config(gpu=True):
    config = _base_config()
    config["paths"]["container"] = "/containers/fastsurfer_bids_cuda-v2.5.4.sif"
    config["bids_app"] = {
        "app_name": "fastsurfer",
        "analysis_level": "participant",
        "output_dir_name": "fastsurfer",
        "execution_adapter": "fastsurfer-bids",
        "options": ["--3T", "--cereb"],
    }
    if gpu:
        config["hpc"]["sbatch_gres"] = "gpu:1"
    return config


def test_fastsurfer_bids_adapter_calls_run_fastsurfer_bids_py(tmp_path):
    subj_list = _write_subject_list(tmp_path, ["sub-01", "sub-02"])
    script = hpc_datalad_runner.BidsAppComputeScriptGenerator(
        _fastsurfer_bids_config(gpu=True), "ds001", subj_list, 2
    ).generate_script()

    # Uses the FastSurfer-bids entrypoint via apptainer exec, not the
    # generic apptainer run /bids /output participant convention -- the
    # container's default ENTRYPOINT is run_fastsurfer.sh, which doesn't
    # understand that convention at all.
    assert "python3 /fastsurfer/run_fastsurfer_bids.py" in script
    assert '"$APPTAINER_BIN" exec' in script
    assert "--participant_label" in script
    assert '"${SUBJECT_LABEL}"' in script
    assert "--nv" in script
    # slurm_nohog kills any job that touches a GPU index other than the one
    # SLURM assigned -- --cleanenv strips CUDA_VISIBLE_DEVICES before the
    # container starts unless explicitly re-passed via --env. _shell_quote
    # wraps the value in single quotes since it contains ${...}.
    assert "--env 'CUDA_VISIBLE_DEVICES" in script
    assert "${CUDA_VISIBLE_DEVICES:-}" in script
    # And not the generic path's flags for this same job.
    assert "--participant-label" not in script
    assert "-w /tmp/wdir" not in script
    # Passthrough options after the BIDS-App's own args, separated by --.
    assert "-- \\\n    --3T \\\n    --cereb" in script


def test_fastsurfer_bids_adapter_cpu_only_forces_empty_cuda_visible_devices(tmp_path):
    subj_list = _write_subject_list(tmp_path, ["sub-01", "sub-02"])
    script = hpc_datalad_runner.BidsAppComputeScriptGenerator(
        _fastsurfer_bids_config(gpu=False), "ds001", subj_list, 2
    ).generate_script()

    # No sbatch_gres requesting a GPU -- --nv must not be added (the node's
    # GPUs, if any, aren't reserved for this job), and CUDA_VISIBLE_DEVICES
    # must be forced empty so any CUDA-probing library (e.g. PyTorch just
    # checking torch.cuda.is_available()) can't touch a device slurm_nohog
    # would flag as misuse against an allocation with zero GPUs.
    assert "--nv" not in script
    assert "--env CUDA_VISIBLE_DEVICES=" in script
    assert "${CUDA_VISIBLE_DEVICES:-}" not in script


def test_generic_bids_app_gpu_request_passes_through_cuda_visible_devices(tmp_path):
    # Same slurm_nohog exposure as fastsurfer-bids: a GPU job whose
    # CUDA_VISIBLE_DEVICES doesn't survive --cleanenv will use physical GPU 0
    # regardless of what SLURM actually assigned, and gets killed as
    # "misuse". Covers the generic _run_bids_app path (qsiprep/fmriprep/etc,
    # not just the FastSurfer-specific one).
    config = _base_config()
    config["hpc"]["sbatch_gres"] = "gpu:1"
    subj_list = _write_subject_list(tmp_path, ["sub-01"])
    script = hpc_datalad_runner.BidsAppComputeScriptGenerator(
        config, "ds001", subj_list, 1
    ).generate_script()

    assert "--env" in script
    assert "CUDA_VISIBLE_DEVICES=${CUDA_VISIBLE_DEVICES:-}" in script


def test_fastsurfer_bids_adapter_binds_fs_license(tmp_path):
    subj_list = _write_subject_list(tmp_path, ["sub-01"])
    script = hpc_datalad_runner.BidsAppComputeScriptGenerator(
        _fastsurfer_bids_config(), "ds001", subj_list, 1
    ).generate_script()

    assert "-B '/tmp/license file.txt':/fs/license.txt:ro" in script
    assert "--fs_license \\\n    /fs/license.txt" in script


def test_fastsurfer_bids_adapter_script_is_valid_bash(tmp_path):
    import subprocess

    subj_list = _write_subject_list(tmp_path, ["sub-01", "sub-02", "sub-03"])
    script = hpc_datalad_runner.BidsAppComputeScriptGenerator(
        _fastsurfer_bids_config(), "ds001", subj_list, 3
    ).generate_script()

    script_path = subj_list.replace("subjects.txt", "job.sh")
    with open(script_path, "w") as f:
        f.write(script)
    result = subprocess.run(["bash", "-n", script_path], capture_output=True, text=True)
    assert result.returncode == 0, result.stderr


def test_fastsurfer_cross_execution_adapter_does_not_use_bids_entrypoint(tmp_path):
    # execution_adapter "fastsurfer-cross" (or unset) must still fall through
    # to the generic apptainer-run path here -- only "fastsurfer-bids" is
    # implemented in this generator so far.
    config = _fastsurfer_bids_config()
    config["bids_app"]["execution_adapter"] = "fastsurfer-cross"
    subj_list = _write_subject_list(tmp_path, ["sub-01"])
    script = hpc_datalad_runner.BidsAppComputeScriptGenerator(
        config, "ds001", subj_list, 1
    ).generate_script()

    assert "run_fastsurfer_bids.py" not in script
    assert '"$APPTAINER_BIN" run' in script


def _freesurfer_bids_config():
    config = _base_config()
    config["paths"]["container"] = "/containers/freesurfer_bids_8.2.0.sif"
    config["bids_app"] = {
        "app_name": "freesurfer",
        "analysis_level": "participant",
        "output_dir_name": "freesurfer",
        "execution_adapter": "freesurfer-bids",
        "options": ["--3T"],
    }
    return config


def test_freesurfer_bids_adapter_calls_run_py(tmp_path):
    subj_list = _write_subject_list(tmp_path, ["sub-01", "sub-02"])
    script = hpc_datalad_runner.BidsAppComputeScriptGenerator(
        _freesurfer_bids_config(), "ds001", subj_list, 2
    ).generate_script()

    # Uses the wrapper's own entrypoint via apptainer exec, not the generic
    # apptainer run convention -- run.py auto-discovers a subject's sessions
    # and dispatches cross-sectional -> base template -> longitudinal
    # internally, so no per-session looping is needed at this layer either.
    assert "python /run.py" in script
    assert '"$APPTAINER_BIN" exec' in script
    assert "--participant_label" in script
    assert '"${SUBJECT_LABEL}"' in script
    # recon-all is CPU-only: no GPU handling at all for this adapter.
    assert "--nv" not in script
    assert "CUDA_VISIBLE_DEVICES" not in script
    # And not the generic path's flags for this same job.
    assert "--participant-label" not in script
    assert "-w /tmp/wdir" not in script
    # Passthrough options after the wrapper's own runtime-managed args.
    assert "--3T" in script
    # Regression: /scratch and /local-scratch are empty dirs baked into the
    # image (meant to be bind-mounted at runtime), not writable otherwise --
    # confirmed root cause of a real pilot failure (mri_binarize/seg2cc
    # "could not open file" during corpus-callosum segmentation).
    assert '-B "${TMP_DIR}":/scratch' in script
    assert '-B "${TMP_DIR}":/local-scratch' in script


def test_freesurfer_bids_adapter_binds_fs_license(tmp_path):
    subj_list = _write_subject_list(tmp_path, ["sub-01"])
    script = hpc_datalad_runner.BidsAppComputeScriptGenerator(
        _freesurfer_bids_config(), "ds001", subj_list, 1
    ).generate_script()

    assert "-B '/tmp/license file.txt':/fs/license.txt:ro" in script
    assert "--license_file \\\n    /fs/license.txt" in script


def test_freesurfer_bids_group_level_omits_participant_label(tmp_path):
    # Unlike fastsurfer-bids (participant-only), run.py supports group1/
    # group2 analysis levels too, and --participant_label must not be
    # passed for those.
    config = _freesurfer_bids_config()
    config["bids_app"]["analysis_level"] = "group1"
    subj_list = _write_subject_list(tmp_path, ["sub-01"])
    script = hpc_datalad_runner.BidsAppComputeScriptGenerator(
        config, "ds001", subj_list, 1
    ).generate_script()

    assert "--participant_label" not in script
    assert "group1" in script


def test_freesurfer_bids_session_label_passes_through(tmp_path):
    # --session_label restricts a longitudinal run to a subset of a
    # subject's BIDS sessions (default with no flag: every session found).
    # Unlike --participant_label/--license_file, the adapter never sets
    # this itself, so it must survive _prepare_freesurfer_bids_options
    # rather than being silently dropped as a runtime-managed flag.
    config = _freesurfer_bids_config()
    config["bids_app"]["options"] = ["--session_label", "1", "2"]
    subj_list = _write_subject_list(tmp_path, ["sub-01"])
    script = hpc_datalad_runner.BidsAppComputeScriptGenerator(
        config, "ds001", subj_list, 1
    ).generate_script()

    assert "--session_label \\\n    1 \\\n    2" in script


def test_freesurfer_bids_adapter_script_is_valid_bash(tmp_path):
    import subprocess

    subj_list = _write_subject_list(tmp_path, ["sub-01", "sub-02", "sub-03"])
    script = hpc_datalad_runner.BidsAppComputeScriptGenerator(
        _freesurfer_bids_config(), "ds001", subj_list, 3
    ).generate_script()

    script_path = subj_list.replace("subjects.txt", "job.sh")
    with open(script_path, "w") as f:
        f.write(script)
    result = subprocess.run(["bash", "-n", script_path], capture_output=True, text=True)
    assert result.returncode == 0, result.stderr


def test_array_generator_uses_persistent_clones_and_per_task_scratch():
    script = hpc_datalad_runner.BidsAppComputeScriptGenerator(
        _base_config(), "ds001", "/tmp/subjects.txt", 2
    ).generate_script()

    assert "BIDS_DIR='/tmp/input base/ds001'" in script
    assert "OUT_DIR='/tmp/output base/ds001/fmriprep'" in script
    assert "WORK_DIR='/tmp/scratch base'/ds001/${SLURM_ARRAY_JOB_ID}_${SLURM_ARRAY_TASK_ID}" in script
    assert '#SBATCH --array=0-1%10' in script


def test_array_generator_quotes_shell_values():
    script = hpc_datalad_runner.BidsAppComputeScriptGenerator(
        _base_config(), "ds001", "/tmp/subjects.txt", 1
    ).generate_script()

    assert "export TEMPLATEFLOW_HOME='/tmp/template flow'" in script
    assert "-B '/tmp/template flow':/templateflow:ro" in script
    assert "-B '/tmp/license file.txt':/fs/license.txt:ro" in script
    assert "'/containers/fmriprep 24.0.0.sif'" in script
    assert "--output-spaces \\\n    MNI152NLin6Asym" in script


def test_array_generator_passes_templateflow_and_fs_license_into_container_env():
    """Regression test: a bind mount alone does nothing for the containerized
    process -- `--cleanenv` strips the host's `export TEMPLATEFLOW_HOME=...`
    (see _module_and_env) before it ever reaches the container, so the app
    only finds /templateflow or /fs/license.txt if the SAME `--env` flag
    passed to `apptainer/singularity run` also names them. Confirmed real
    incident (2026-09-16): fmriprep ran for real (well past the earlier
    --skip-bids-validation fix, well into real nipype workflow stages) then
    hard-failed with "a valid license file is required for FreeSurfer" even
    though /fs/license.txt was correctly bound -- the container's own `--env`
    flag never mentioned it.
    """
    script = hpc_datalad_runner.BidsAppComputeScriptGenerator(
        _base_config(), "ds001", "/tmp/subjects.txt", 1
    ).generate_script()

    env_line = next(line for line in script.splitlines() if line.strip().startswith("--env "))
    assert "TEMPLATEFLOW_HOME=/templateflow" in env_line
    assert "FS_LICENSE=/fs/license.txt" in env_line


def test_array_generator_wires_per_subject_bids_filter_file():
    """Cross-sectional study design (2026-09-21): a subject contributes one
    scan, but a multi-session subject's raw BIDS dir still has several --
    without a --bids-filter-file, fmriprep processes every session it finds
    regardless of what build_qa_subject_list.py actually selected. The array
    script must look up <subject_lists_dir>/<ds>_bids_filters/sub-X.json at
    runtime (per-subject, since one array script serves the whole batch) and
    only pass --bids-filter-file when that subject actually has one -- a
    single-scan subject (the common case) must get neither the bind nor the
    CLI flag, matching build_qa_subject_list.py only writing filter files for
    multi-candidate subjects.
    """
    script = hpc_datalad_runner.BidsAppComputeScriptGenerator(
        _base_config(), "ds001", "/tmp/subject_lists/ds001_subjects.txt", 1
    ).generate_script()

    assert "BIDS_FILTER_FILE=/tmp/subject_lists/ds001_bids_filters/sub-${SUBJECT_LABEL}.json" in script
    assert '-B "${BIDS_FILTER_FILE}:/bids_filter.json:ro"' in script
    assert "APPTAINER_FILTER_BIND[@]" in script
    assert "BIDS_FILTER_CLI_ARGS[@]" in script
    # unconditionally initialized (empty arrays), never left unset under set -u
    assert "APPTAINER_FILTER_BIND=()" in script
    assert "BIDS_FILTER_CLI_ARGS=()" in script


def test_array_generator_pairs_bids_filter_file_with_no_track_sessions():
    """2026-09-21 postmortem: a --bids-filter-file alone isn't enough --
    fmriprep's own config._create_processing_groups() discovers ALL of a
    subject's raw sessions regardless of the filter file and passes that
    full list into niworkflows.utils.bids.collect_data as the "reserved"
    session_id, which then hard-fails with 'Conflicting entities for
    "session" found' the moment the filter narrows any acquisition's
    session below that full list -- confirmed via ds004592 (100% of its
    array) and ds005339 (about half), and verified against the real
    niworkflows/fmriprep source in the container with a synthetic
    multi-session subject. --no-track-sessions makes fmriprep pass
    session_id=None instead, which collect_data treats as unrestricted and
    defers entirely to --bids-filter-file. It must ride along in the same
    conditional as --bids-filter-file -- a single-scan subject (no filter
    file) must not get it.
    """
    script = hpc_datalad_runner.BidsAppComputeScriptGenerator(
        _base_config(), "ds001", "/tmp/subject_lists/ds001_subjects.txt", 1
    ).generate_script()

    filter_block = script[script.index("BIDS_FILTER_FILE=") : script.index("BIDS_FILTER_FILE=") + 600]
    assert "--no-track-sessions" in filter_block
    # same conditional as --bids-filter-file, not a separate always-on flag
    assert "BIDS_FILTER_CLI_ARGS=(--bids-filter-file /bids_filter.json --no-track-sessions)" in script


def test_array_generator_rejects_unsafe_sbatch_value():
    config = _base_config()
    config["hpc"]["sbatch_qos"] = "normal; touch /tmp/pwned"

    with pytest.raises(ValueError):
        hpc_datalad_runner.BidsAppComputeScriptGenerator(
            config, "ds001", "/tmp/subjects.txt", 1
        ).generate_script()


def test_generate_script_writes_single_line_subject_list(tmp_path):
    config_path = tmp_path / "config.json"
    import json

    config_path.write_text(json.dumps(_base_config()))
    output_path = tmp_path / "job.sh"

    script = hpc_datalad_runner.generate_script(
        str(config_path), "sub-07", str(output_path)
    )

    subjects_file = tmp_path / "job.sh.subjects.txt"
    assert subjects_file.read_text().strip() == "sub-07"
    assert "#SBATCH --array=0-0" in script
    assert "datalad" not in script


def test_generate_script_rejects_unsafe_subject(tmp_path):
    config_path = tmp_path / "config.json"
    import json

    config_path.write_text(json.dumps(_base_config()))

    with pytest.raises(SystemExit):
        hpc_datalad_runner.generate_script(
            str(config_path), "sub-01; touch /tmp/pwned", str(tmp_path / "job.sh")
        )


def _mega_study_config():
    config = _base_config()
    config["datasets"] = [
        "ds001",
        {"id": "ds002", "options_extra": ["--use-syn-sdc"]},
        {"id": "ds003", "hpc_overrides": {"time": "48:00:00"}},
        {
            "id": "ds004",
            "options_extra": ["--bids-filter-file", "/opt/bids_filter.json"],
            "apptainer_args_extra": ["-B /host/filter.json:/opt/bids_filter.json:ro"],
        },
    ]
    return config


def test_apply_dataset_options_override_merges_matching_dataset():
    config = _mega_study_config()
    hpc_datalad_runner._apply_dataset_options_override(config, "ds002")
    assert config["bids_app"]["options"][-1] == "--use-syn-sdc"


def test_apply_dataset_options_override_leaves_other_datasets_untouched():
    config = _mega_study_config()
    original_options = list(config["bids_app"]["options"])
    hpc_datalad_runner._apply_dataset_options_override(config, "ds001")
    assert config["bids_app"]["options"] == original_options


def test_apply_dataset_hpc_override_replaces_matching_key():
    """Regression test: megastudy_openneuro_mriqc.json's flat 8h walltime
    was too short for datasets with an unusually dense per-subject protocol
    (12-19 sessions, dozens of DWI runs) -- every subject in 4 such datasets
    hit the wall-clock limit mid-workflow. hpc_overrides lets one dataset in
    a shared mega-study config get a longer --time without bumping it for
    every other (fast) dataset sharing the same config."""
    config = _mega_study_config()
    original_time = config["hpc"]["time"]
    hpc_datalad_runner._apply_dataset_options_override(config, "ds003")
    assert config["hpc"]["time"] == "48:00:00"
    assert original_time != "48:00:00"


def test_apply_dataset_hpc_override_leaves_other_datasets_untouched():
    config = _mega_study_config()
    original_time = config["hpc"]["time"]
    hpc_datalad_runner._apply_dataset_options_override(config, "ds001")
    assert config["hpc"]["time"] == original_time


def test_apply_dataset_apptainer_args_override_merges_matching_dataset():
    """Regression test: a --bids-filter-file flag is useless unless the file
    it points to is actually bind-mounted into the container -- confirmed
    real need: ds003823's acq-lc T1w scans (a small-FOV locus-coeruleus
    sequence MRIQC's structural workflow can't assess) had to be filtered
    out via --bids-filter-file, which needed its own explicit bind since
    none of _run_participant()'s existing binds (BIDS_DIR/OUT_DIR/TMP_DIR)
    cover an arbitrary repo-config path."""
    config = _mega_study_config()
    hpc_datalad_runner._apply_dataset_options_override(config, "ds004")
    assert config["bids_app"]["apptainer_args"][-1] == "-B /host/filter.json:/opt/bids_filter.json:ro"
    assert config["bids_app"]["options"][-2:] == ["--bids-filter-file", "/opt/bids_filter.json"]


def test_apply_dataset_apptainer_args_override_leaves_other_datasets_untouched():
    config = _mega_study_config()
    hpc_datalad_runner._apply_dataset_options_override(config, "ds001")
    assert "apptainer_args" not in config["bids_app"]


def test_generate_array_script_applies_dataset_options_override(tmp_path):
    import json

    config_path = tmp_path / "config.json"
    config_path.write_text(json.dumps(_mega_study_config()))
    subj_list = _write_subject_list(tmp_path, ["sub-01"])

    script_ds002 = hpc_datalad_runner.generate_array_script(
        str(config_path), "ds002", subj_list
    )
    assert "--use-syn-sdc" in script_ds002

    script_ds001 = hpc_datalad_runner.generate_array_script(
        str(config_path), "ds001", subj_list
    )
    assert "--use-syn-sdc" not in script_ds001


def test_generate_array_script_applies_dataset_hpc_override(tmp_path):
    import json

    config_path = tmp_path / "config.json"
    config_path.write_text(json.dumps(_mega_study_config()))
    subj_list = _write_subject_list(tmp_path, ["sub-01"])

    script_ds003 = hpc_datalad_runner.generate_array_script(
        str(config_path), "ds003", subj_list
    )
    assert "#SBATCH --time=48:00:00" in script_ds003

    script_ds001 = hpc_datalad_runner.generate_array_script(
        str(config_path), "ds001", subj_list
    )
    assert "#SBATCH --time=48:00:00" not in script_ds001


def test_subregion_generator_notifies_on_both_error_and_timeout(tmp_path):
    timepoint_list = tmp_path / "timepoints.txt"
    timepoint_list.write_text("sub-01_ses-1\n")

    script = hpc_datalad_runner.SubregionSegmentationScriptGenerator(
        _base_config(), "ds001", str(timepoint_list), 1, ["thalamus"], "cross"
    ).generate_script()

    assert "trap '_notify_failure error' ERR" in script
    assert 'trap \'_notify_failure "timeout or terminated"\' TERM' in script
    assert "notify_ntfy.sh" in script
    assert "fmriprep subregions (ds001) task failed" in script


def test_array_generator_cleans_up_scratch_on_failure(tmp_path):
    """Regression test: the normal cleanup step (rm -rf WORK_DIR) only runs
    on the success path, so a failed/timed-out task always leaked its
    scratch dir. Real incident: 687 orphaned per-task scratch dirs found on
    the openneuro MRIQC scratch volume (closely matching the failed task
    count) and 11 on study 134's freesurfer scratch (matching its timed-out
    subjects)."""
    subj_list = _write_subject_list(tmp_path, ["sub-01"])
    script = hpc_datalad_runner.BidsAppComputeScriptGenerator(
        _base_config(), "ds001", subj_list, 1
    ).generate_script()

    notify_fn_start = script.index("_notify_failure() {")
    notify_fn_end = script.index("trap '_notify_failure error' ERR", notify_fn_start)
    notify_fn_body = script[notify_fn_start:notify_fn_end]
    assert 'rm -rf "${WORK_DIR}"' in notify_fn_body
    # must guard against WORK_DIR being unset if the failure happened
    # before _workdirs() ran (set -u would otherwise abort the trap itself)
    assert "${WORK_DIR:-}" in notify_fn_body


def test_subregion_generator_cleans_up_scratch_on_failure(tmp_path):
    timepoint_list = tmp_path / "timepoints.txt"
    timepoint_list.write_text("sub-01_ses-1\n")
    script = hpc_datalad_runner.SubregionSegmentationScriptGenerator(
        _base_config(), "ds001", str(timepoint_list), 1, ["thalamus"], "cross"
    ).generate_script()

    notify_fn_start = script.index("_notify_failure() {")
    notify_fn_end = script.index("trap '_notify_failure error' ERR", notify_fn_start)
    notify_fn_body = script[notify_fn_start:notify_fn_end]
    assert 'rm -rf "${WORK_DIR}"' in notify_fn_body
    assert "${WORK_DIR:-}" in notify_fn_body


# ── memory flag: unit differs per app (checked against each container's --help)


def _mem_lines(container, app, options=(), mem="32G"):
    cfg = _base_config()
    cfg["paths"]["container"] = container
    cfg["hpc"]["mem"] = mem
    cfg["bids_app"] = {"app_name": app, "analysis_level": "participant",
                       "output_dir_name": app, "options": list(options)}
    script = hpc_datalad_runner.BidsAppComputeScriptGenerator(
        cfg, "ds001", _write_subject_list(Path("/tmp"), ["sub-01"]), 1
    ).generate_script()
    return [l.strip(" \\") for l in script.splitlines() if "--mem" in l and "SBATCH" not in l]


@pytest.mark.parametrize("container,app", [
    ("/c/fmriprep_25.2.7.sif", "fmriprep"),
    ("/c/qsiprep_26.2.0.sif", "qsiprep"),
    ("/c/qsirecon_26.0.1.sif", "qsirecon"),
    ("/c/xcp_d_26.3.0.sif", "xcp_d"),
])
def test_mb_apps_get_mem_mb_not_a_gb_number(container, app):
    # fMRIPrep/QSIPrep/QSIRecon parse --mem as MB: --mem=32 meant 32 MB.
    # Reserve 2 GB of the SLURM allocation for the container's own overhead.
    assert _mem_lines(container, app) == ["--mem-mb=30720"]


def test_mriqc_keeps_gb_flag():
    assert _mem_lines("/c/mriqc_24.0.2.sif", "mriqc") == ["--mem=32"]


@pytest.mark.parametrize("explicit", ["--mem=30000", "--mem-mb=15000", "--mem_mb=15000"])
def test_explicit_memory_option_suppresses_the_auto_flag(explicit):
    assert _mem_lines("/c/fmriprep_25.2.7.sif", "fmriprep", [explicit]) == [explicit]


# ── guarded tractogram deletion (qsirecon): bids_app.prune_tractograms ────────

_PRUNE = {"atlas_dir": "/atlas dir", "atlases": ["Poly244", "Ref156"], "hold_dir": "/hold base"}


def _prune_script(prune):
    cfg = _base_config()
    cfg["bids_app"] = {"app_name": "qsirecon", "analysis_level": "participant",
                       "output_dir_name": "qsirecon", "options": []}
    cfg["paths"]["container"] = "/c/qsirecon_26.0.1.sif"
    if prune is not None:
        cfg["bids_app"]["prune_tractograms"] = prune
    return hpc_datalad_runner.BidsAppComputeScriptGenerator(
        cfg, "ds001", _write_subject_list(Path("/tmp"), ["sub-01"]), 1
    ).generate_script()


def test_prune_block_runs_after_the_app_and_before_cleanup():
    s = _prune_script(_PRUNE)
    assert "prune_tractograms.py" in s
    assert s.index("qsirecon finished for") < s.index("prune_tractograms.py") < s.index("--- Cleanup ---")
    assert "--atlases Poly244 Ref156" in s
    assert "-B '/atlas dir':/atlases:ro" in s
    assert "-B '/hold base/ds001':/hold" in s  # one hold folder per dataset
    assert '"sub-${SUBJECT_LABEL}"' in s


def test_deletion_must_be_asked_for_in_the_config():
    assert "--delete" not in _prune_script(_PRUNE)
    assert "--delete" in _prune_script(dict(_PRUNE, delete=True))


def test_no_prune_block_unless_configured():
    assert "prune_tractograms" not in _prune_script(None)


@pytest.mark.parametrize("missing", ["atlas_dir", "atlases", "hold_dir"])
def test_prune_config_must_be_complete(missing):
    prune = {k: v for k, v in _PRUNE.items() if k != missing}
    with pytest.raises(ValueError, match=missing):
        _prune_script(prune)


# ── one name for XCP-D's time-limited matrix: bids_app.rename_timed_matrices ──


def _xcpd_script(extra):
    cfg = _base_config()
    cfg["bids_app"] = {"app_name": "xcp_d", "analysis_level": "participant",
                       "output_dir_name": "xcp_d", "options": [], **extra}
    cfg["paths"]["container"] = "/c/xcp_d_26.3.0.sif"
    return hpc_datalad_runner.BidsAppComputeScriptGenerator(
        cfg, "ds001", _write_subject_list(Path("/tmp"), ["sub-01"]), 1
    ).generate_script()


def test_rename_step_runs_after_the_app_only_when_configured():
    s = _xcpd_script({"rename_timed_matrices": {"seconds": 240}})
    assert s.index("xcp_d finished for") < s.index("rename_timed_matrices.py") < s.index("--- Cleanup ---")
    assert '"${OUT_DIR}" "sub-${SUBJECT_LABEL}" --seconds 240' in s
    assert "rename_timed_matrices" not in _xcpd_script({})
