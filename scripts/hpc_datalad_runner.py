#!/usr/bin/env python3
"""
HPC DataLad Runner - Generate SLURM compute scripts for the annex-slurm workflow

Generates SLURM job scripts that contain *no* datalad/git calls at all. Git
provenance (input retrieval, output recording, push) is handled outside the
job by annex-slurm (`annex-slurm-schedule` before, `annex_cohort_finish.sh`
after; see submit_bids_cohort.sh): SLURM jobs only do
compute, reading from an already-cloned, already-fetched input dataset and
writing into an already-cloned output dataset. This avoids per-job git
operations entirely instead of serializing them with flock.

A single subject is just a one-task array (`--array=0-0`); array mode and
single-subject mode share the same generator.

Author: BIDS Apps Runner Team
Version: 3.0.0
"""

import os
import sys
import json
import logging
import re
import shlex
import subprocess
import argparse
from pathlib import Path
from typing import Dict, Optional

import extra_inputs
from app_profiles import (
    CATALOG,
    check_gpu_request_feasible,
    resolve_app_name,
    resolve_app_profile,
)

_SAFE_SUBJECT_PATTERN = re.compile(r"^[A-Za-z0-9][A-Za-z0-9_-]{0,127}$")
_SAFE_SHELL_NAME_PATTERN = re.compile(r"^[A-Za-z0-9][A-Za-z0-9_.-]{0,127}$")
_SAFE_ENV_KEY_PATTERN = re.compile(r"^[A-Za-z_][A-Za-z0-9_]*$")
_SAFE_SLURM_DIRECTIVE_PATTERN = re.compile(r"^[A-Za-z][A-Za-z0-9-]*$")
_SAFE_SLURM_VALUE_PATTERN = re.compile(r"^[A-Za-z0-9._%/@:+,=~-]+$")


def _shell_quote(value: object) -> str:
    return shlex.quote(str(value))


def _validate_subject(subject: str) -> str:
    normalized = (
        subject.replace("sub-", "", 1) if subject.startswith("sub-") else subject
    )
    if not _SAFE_SUBJECT_PATTERN.fullmatch(normalized):
        raise ValueError(f"Invalid subject identifier: {subject}")
    return normalized


def _validate_shell_name(value: object, label: str) -> str:
    normalized = str(value or "").strip()
    if not _SAFE_SHELL_NAME_PATTERN.fullmatch(normalized):
        raise ValueError(f"Invalid {label}: {value}")
    return normalized


def _validate_sbatch_directive_name(value: object) -> str:
    normalized = str(value or "").strip()
    if not _SAFE_SLURM_DIRECTIVE_PATTERN.fullmatch(normalized):
        raise ValueError(f"Invalid SBATCH directive: {value}")
    return normalized


def _validate_sbatch_value(value: object, label: str) -> str:
    normalized = str(value or "").strip()
    if not normalized or not _SAFE_SLURM_VALUE_PATTERN.fullmatch(normalized):
        raise ValueError(f"Invalid {label}: {value}")
    return normalized


_MEM_UNIT_TO_GB = {"K": 1 / (1024 * 1024), "M": 1 / 1024, "G": 1, "T": 1024}


_NPROCS_ALIASES = ("--nprocs", "--n_procs", "--n-procs", "--n_cpus", "--n-cpus", "-n-cpus")
_OMP_ALIASES = ("--omp-nthreads", "--omp_nthreads", "--ants-nthreads")
_MEM_ALIASES = ("--mem", "--mem_gb", "--mem-gb", "--mem-mb", "--mem_mb")


def _has_flag(options, aliases) -> bool:
    for opt in options:
        token = str(opt).split("=", 1)[0]
        if token in aliases:
            return True
    return False


def _mem_to_gb(mem: str) -> int:
    """Convert a SLURM-style --mem value (e.g. "16G", "32000M") to whole GB,
    for passing to nipreps-style --mem/--mem-gb flags. Falls back to 4 if the
    value can't be parsed rather than failing script generation."""
    match = re.fullmatch(r"(\d+(?:\.\d+)?)\s*([KMGT]?)", str(mem or "").strip())
    if not match:
        return 4
    value, unit = match.groups()
    gb = float(value) * _MEM_UNIT_TO_GB.get(unit or "M", 1 / 1024)
    return max(1, round(gb))


def _mem_to_mb(mem: str) -> int:
    """SLURM --mem value to MB, minus 2 GB the container keeps for its own
    overhead (an --mem-mb equal to the whole allocation risks an OOM kill)."""
    return max(1024, _mem_to_gb(mem) * 1024 - 2048)


def _infer_execution_adapter(bids_app: Dict, container_ref: str) -> str:
    """Resolve execution adapter the same way prism_hpc.py/prism_local.py do:
    an explicit bids_app.execution_adapter checked against every catalog
    entry's own alias table (not just fastsurfer's), then falling through to
    the normal app_profile/container-sniffing resolution's
    execution_adapter_default."""
    explicit = str(bids_app.get("execution_adapter", "")).strip().lower()
    if explicit:
        for profile in CATALOG.values():
            aliases = profile.get("execution_adapter_aliases", {})
            if explicit in aliases:
                return aliases[explicit]

    name = resolve_app_name(
        {"container": container_ref},
        {"app_profile": bids_app.get("app_profile", "")},
        container_ref=container_ref,
    )
    return CATALOG.get(name, {}).get("execution_adapter_default", "")


def _prepare_fastsurfer_bids_options(options) -> list:
    """Normalize passthrough options for run_fastsurfer_bids.py (mirrors
    prism_hpc.py/prism_local.py's helper of the same purpose): drop
    runtime-managed flags so they can't be passed through twice."""
    forbidden = {
        "--participant_label",
        "--participant-label",
        "--session_label",
        "--session-label",
        "--fs_license",
    }
    opts = [str(x) for x in (options or [])]
    cleaned = []
    i = 0
    while i < len(opts):
        token = opts[i]
        if token in forbidden:
            if i + 1 < len(opts) and not opts[i + 1].startswith("-"):
                i += 2
            else:
                i += 1
            continue
        if token.startswith("--") and "=" in token and token.split("=", 1)[0] in forbidden:
            i += 1
            continue
        cleaned.append(token)
        i += 1
    return cleaned


def _prepare_freesurfer_bids_options(options) -> list:
    """Normalize passthrough options for run.py (bids-apps/freesurfer,
    fs8.2 branch; mirrors prism_hpc.py/prism_local.py's helper of the same
    purpose): drop runtime-managed flags so they can't be passed through
    twice. --session_label is deliberately NOT forbidden -- unlike
    participant_label/license_file, the adapter never sets it itself, so
    there's no double-set conflict, and it's the documented way to
    restrict a longitudinal run to a subset of a subject's BIDS sessions
    (default with no flag: every session found)."""
    forbidden = {
        "--participant_label",
        "--license_file",
    }
    opts = [str(x) for x in (options or [])]
    cleaned = []
    i = 0
    while i < len(opts):
        token = opts[i]
        if token in forbidden:
            if i + 1 < len(opts) and not opts[i + 1].startswith("-"):
                i += 2
            else:
                i += 1
            continue
        if token.startswith("--") and "=" in token and token.split("=", 1)[0] in forbidden:
            i += 1
            continue
        cleaned.append(token)
        i += 1
    return cleaned


def setup_logging(log_level="INFO"):
    """Setup logging configuration."""
    logging.basicConfig(
        level=getattr(logging, log_level.upper()),
        format="%(asctime)s - %(name)s - %(levelname)s - %(message)s",
        handlers=[logging.StreamHandler(sys.stdout)],
    )


def validate_compute_config(config: Dict) -> bool:
    """Validate the config sections needed to generate a compute script."""
    paths = config.get("paths", {})
    if not paths.get("container"):
        logging.error("Missing required config: paths.container")
        return False

    gpu_error = check_gpu_request_feasible(config.get("hpc", {}))
    if gpu_error:
        logging.error(gpu_error)
        return False
    return True


class BidsAppComputeScriptGenerator:
    """Generate a plain (no datalad/git calls) SLURM array job script.

    Works with any BIDS app (fMRIPrep, QSIPrep, MRIQC, ...). Covers both a
    full cohort (one array task per subject) and a single ad-hoc subject
    (an array of size 1). Reads input from an already-cloned, already-fetched
    dataset and writes into an already-cloned output dataset; both clones are
    expected to already exist (see submit_bids_cohort.sh `setup`). Git
    provenance (retrieval, commit, push) happens outside the job via
    `annex-slurm-schedule` / `annex_cohort_finish.sh`.

    Workflow per array task:
      1. Resolve subject from list file via $SLURM_ARRAY_TASK_ID
      2. Set up per-task scratch directory
      3. Run BIDS app via apptainer run (invokes the container's entrypoint/
         runscript), reading from the shared input clone and writing into
         the shared output clone
      4. Clean up scratch

    Required config keys (top-level JSON sections):
      paths.shared_input_base   – local HPC input dataset clone root
      paths.shared_output_base  – local HPC output dataset clone root
      paths.scratch_dir         – per-task compute scratch base
      paths.container           – apptainer .sif path
      paths.templateflow_dir    – (optional) host TemplateFlow directory
      paths.fs_license          – (optional) host FreeSurfer license.txt
      paths.log_dir             – base log directory
      hpc.partition / time / mem / cpus / max_concurrent / modules / environment
      bids_app.app_name         – used in job name and commit messages
      bids_app.analysis_level   – passed as BIDS positional arg (default: participant)
      bids_app.output_dir_name  – output subdirectory name (default: app_name)
      bids_app.options          – flat list of extra CLI flags for the container
    """

    def __init__(
        self,
        config: Dict,
        dataset_id: str,
        subject_list_path: str,
        n_subjects: int,
    ) -> None:
        self.config = config
        self.dataset_id = _validate_shell_name(dataset_id, "dataset_id")
        self.subject_list_path = subject_list_path
        self.n_subjects = n_subjects

        self.hpc = config.get("hpc", {})
        self.paths = config.get("paths", {})
        self.bids_app = config.get("bids_app", {})
        self._app_name = self.bids_app.get("app_name") or "bids_app"
        self._out_dir_name = self.bids_app.get("output_dir_name") or self._app_name

    # ── public ────────────────────────────────────────────────────────────────

    def generate_script(self) -> str:
        parts = [
            self._header(),
            self._resolve_subject(),
            self._info_block(),
            self._module_and_env(),
            self._workdirs(),
            self._run_bids_app(),
            self._cleanup(),
            self._footer(),
        ]
        return "\n".join(parts)

    # ── private sections ──────────────────────────────────────────────────────

    def _resolve_output_dir(self) -> str:
        """The actual, dataset-scoped output directory in effect for this
        run: an explicit paths.output_dir override, or the
        shared_output_base + dataset_id + output_dir_name composition
        otherwise (the same composition submit_bids_cohort.sh's own
        resolve_output_clone() computes in bash). Used by both _header()
        (to place SBATCH log files inside it, so the finish job can commit
        them for provenance -- see _header()'s comment) and _workdirs()
        (as OUT_DIR), so the two can never disagree about where the
        output dataset actually is -- unlike paths.get("output_dir", "")
        alone, which is only ever set for single-dataset GUI-derived
        configs and is always empty for cohort/array-mode runs, silently
        skipping the in-dataset log placement below.
        """
        output_dir = self.paths.get("output_dir")
        if output_dir:
            return output_dir
        return (
            f"{self.paths.get('shared_output_base', '/shared/derivatives')}"
            f"/{self.dataset_id}/{self._out_dir_name}"
        )

    def _header(self) -> str:
        partition = _validate_sbatch_value(
            self.hpc.get("partition", "compute"), "partition"
        )
        time_limit = _validate_sbatch_value(self.hpc.get("time", "24:00:00"), "time")
        mem = _validate_sbatch_value(self.hpc.get("mem", "32G"), "mem")
        cpus = int(self.hpc.get("cpus", 8))
        max_concurrent = int(self.hpc.get("max_concurrent", 50))
        array_spec = f"0-{self.n_subjects - 1}%{max_concurrent}"

        # The SBATCH --output/--error paths must live *inside* the output
        # dataset: the finish job (annex_cohort_finish.sh --extra
        # .slurm_logs/<ds>) commits them alongside the job's real output.
        # (The old datalad-slurm flow read these paths back via `scontrol
        # show job` and failed with "path not underneath the reference
        # dataset" for every log file outside the dataset, aborting before
        # it could push -- the same placement rule, a different consumer.) Use a
        # dedicated subdirectory of the *actual* resolved output dataset
        # instead -- always, not only when an explicit paths.output_dir
        # override happens to be set (real incident: every dataset in a
        # 31-dataset mriqc cohort pilot run got its results committed
        # locally but never pushed, because this fell through to the
        # external paths.log_dir for every single one of them).
        log_dir = f"{self._resolve_output_dir()}/.slurm_logs"
        out_log = f"{log_dir}/slurm-%A_%a.out"
        err_log = f"{log_dir}/slurm-%A_%a.err"

        header = f"""#!/bin/bash
#SBATCH --job-name={self._app_name}_{self.dataset_id}
#SBATCH --array={array_spec}
#SBATCH --partition={partition}
#SBATCH --time={time_limit}
#SBATCH --mem={mem}
#SBATCH --cpus-per-task={cpus}
#SBATCH --output={out_log}
#SBATCH --error={err_log}
"""
        for key, value in self.hpc.items():
            if key.startswith("sbatch_"):
                directive = _validate_sbatch_directive_name(
                    key.replace("sbatch_", "").replace("_", "-")
                )
                val = _validate_sbatch_value(value, directive)
                header += f"#SBATCH --{directive}={val}\n"
        return header

    def _resolve_subject(self) -> str:
        quoted_list = _shell_quote(self.subject_list_path)
        # Cross-sectional study design (2026-09-21): a subject contributes
        # exactly one scan, but the BIDS dir on disk may still have several
        # sessions/runs/tasks. build_qa_subject_list.py's --bids-filters-out
        # writes one <ds>_bids_filters/sub-X.json for every QA-valid subject
        # (since 2026-09-28 -- previously only multi-candidate subjects got
        # one, on the wrong assumption that "nothing to disambiguate" meant
        # fmriprep's default was already correct; it isn't, fmriprep
        # processes every task/session it finds regardless -- confirmed via
        # ds003849/ds004182/ds005901 processing 2-5 unrelated tasks per
        # subject with zero filter files). This array script only needs to
        # know where that directory lives; a dataset that predates this
        # mechanism entirely (no _bids_filters dir at all, or a subject this
        # script was never rerun for) still falls through safely below.
        filters_dir = Path(self.subject_list_path).parent / f"{self.dataset_id}_bids_filters"
        quoted_filters_dir = _shell_quote(str(filters_dir))
        return f"""
# Resolve subject from list file
SUBJECT_LIST={quoted_list}
SUBJECT=$(sed -n "$((SLURM_ARRAY_TASK_ID + 1))p" "$SUBJECT_LIST" | tr -d '[:space:]')
if [[ -z "$SUBJECT" ]]; then
    echo "ERROR: no subject for array task $SLURM_ARRAY_TASK_ID in $SUBJECT_LIST" >&2
    exit 1
fi
SUBJECT_LABEL="${{SUBJECT#sub-}}"

# See build_qa_subject_list.py's --bids-filters-out: restricts this subject
# to the single QA-selected session/run when one was pinned for them, so a
# multi-session subject doesn't get every session processed for a
# cross-sectional study that only wants one scan per subject.
#
# 2026-09-21 postmortem: a filter file alone isn't enough. fmriprep's own
# config._create_processing_groups() discovers ALL of a subject's raw
# sessions (ignoring --bids-filter-file entirely) and passes that full list
# into niworkflows.utils.bids.collect_data as the "reserved" session_id.
# collect_data then hard-fails with 'Conflicting entities for "session"
# found: <filtered> // <all-raw-sessions>' the moment any bids_filters entry
# narrows an acquisition's session below that full list -- confirmed via
# ds004592 (100% of its array) and ds005339 (about half). --no-track-sessions
# makes fmriprep pass session_id=None instead of the raw session list, which
# collect_data treats as "unrestricted" and defers entirely to
# --bids-filter-file -- verified against the real niworkflows/fmriprep code
# in the container with a synthetic multi-session subject. Only applied
# alongside an actual filter file: it also fits this study's cross-sectional
# design (one scan per subject -- session-tracked outputs/FreeSurfer IDs
# were never wanted here anyway), but a subject with no filter file at all
# (dataset predates --bids-filters-out, or hasn't been rerun since) gets
# fmriprep's normal default, unchanged.
BIDS_FILTER_FILE={quoted_filters_dir}/sub-${{SUBJECT_LABEL}}.json
APPTAINER_FILTER_BIND=()
BIDS_FILTER_CLI_ARGS=()
if [[ -f "$BIDS_FILTER_FILE" ]]; then
    APPTAINER_FILTER_BIND=(-B "${{BIDS_FILTER_FILE}}:/bids_filter.json:ro")
    BIDS_FILTER_CLI_ARGS=(--bids-filter-file /bids_filter.json --no-track-sessions)
fi
"""

    def _notify_script_path(self) -> str:
        return str(Path(__file__).resolve().parent / "notify_ntfy.sh")

    def _info_block(self) -> str:
        # Two traps, not one: a bash command failure fires ERR, but a SLURM
        # job hitting its --time limit kills the task with SIGTERM directly
        # -- that never runs as a "failing command" so ERR alone misses it.
        # This is exactly the failure mode that went unnoticed for two days
        # on study 134 (11 subjects TIMEOUT, nobody watching): a single
        # shared _notify_failure() function/best-effort curl call for both
        # signals closes that gap without needing separate wiring per case.
        notify_cmd = (
            'NTFY_DEDUPE_KEY="${SLURM_ARRAY_JOB_ID}" '
            '"%s" "%s (%s) task failed" '
            '"sub-${SUBJECT_LABEL} (task $SLURM_ARRAY_TASK_ID) on $(hostname): $1 '
            '[first failure of array ${SLURM_ARRAY_JOB_ID}; further failures not pushed -- check sacct]" '
            'high x >/dev/null 2>&1 || true'
        ) % (self._notify_script_path(), self._app_name, self.dataset_id)
        return (
            """
echo "========================================"
echo "Array job:  ${SLURM_ARRAY_JOB_ID}[${SLURM_ARRAY_TASK_ID}]"
echo "Subject:    sub-${SUBJECT_LABEL}"
echo "Node:       ${SLURM_JOB_NODELIST}"
echo "Started:    $(date)"
echo "========================================"

set -e
set -u
_notify_failure() {
    echo "FAILED ($1) at line $LINENO (task $SLURM_ARRAY_TASK_ID, sub-${SUBJECT_LABEL})" >&2
    # _cleanup() (the normal "rm -rf WORK_DIR" step) only runs on the
    # success path -- set -e skips straight past it on any failure, and a
    # TERM-killed task never reaches it either. That's the exact mechanism
    # behind hundreds of orphaned per-task scratch dirs found on the
    # openneuro MRIQC scratch volume (687, closely matching the failed
    # task count) and study 134's freesurfer scratch (11, matching its
    # timed-out subjects). WORK_DIR may not be set yet if the failure
    # happened before _workdirs() ran, hence the guard.
    if [[ -n "${WORK_DIR:-}" ]]; then
        rm -rf "${WORK_DIR}" 2>/dev/null || true
    fi
    NOTIFY_CMD_PLACEHOLDER
}
trap '_notify_failure error' ERR
trap '_notify_failure "timeout or terminated"' TERM

# Pre-flight: verify user is resolvable (apptainer requires getpwuid to succeed)
if ! getent passwd "$(id -u)" > /dev/null 2>&1; then
    echo "FATAL: Cannot resolve user UID $(id -u) on $(hostname)" >&2
    echo "       Apptainer will fail with: Couldn't determine user account information" >&2
    echo "       HPC admin must configure LDAP/sssd on compute nodes so getent passwd $(id -u) works" >&2
    exit 1
fi

if command -v apptainer &> /dev/null; then
    APPTAINER_BIN=apptainer
elif command -v singularity &> /dev/null; then
    APPTAINER_BIN=singularity
else
    echo "ERROR: neither apptainer nor singularity found on this node" >&2
    exit 1
fi
# Cheap, permanent diagnostic: confirmed real incident (study 134
# subregion segmentation, 2026-08-13) where all 117 array tasks failed
# with "executable file not found in $PATH" inside the container -- root
# cause never confirmed directly since nothing logged which runtime/
# version actually ran, only reproduced five weeks later by process of
# elimination (apptainer is no longer installed anywhere on this cluster,
# so today's fallback to singularity can't hit whatever broke then). This
# line means the next time behavior differs between apptainer and
# singularity, the log says which one ran without any investigation.
echo "Container runtime: ${APPTAINER_BIN} ($(command -v "${APPTAINER_BIN}")), $(${APPTAINER_BIN} --version 2>&1 | head -1)"
"""
        ).replace("NOTIFY_CMD_PLACEHOLDER", notify_cmd)

    def _module_and_env(self) -> str:
        lines = []
        modules = self.hpc.get("modules", [])
        if modules:
            lines.append("# Load modules")
            lines.append("module load " + " ".join(_shell_quote(m) for m in modules))
            lines.append("")

        env_vars = self.hpc.get("environment", {})
        if env_vars:
            lines.append("# Environment variables")
            for key, value in env_vars.items():
                key = str(key).strip()
                if not _SAFE_ENV_KEY_PATTERN.fullmatch(key):
                    raise ValueError(f"Invalid env var name: {key}")
                lines.append(f"export {key}={_shell_quote(value)}")
            lines.append("")

        return "\n" + "\n".join(lines)

    def _workdirs(self) -> str:
        """Compute-only working directories.

        BIDS_DIR/OUT_DIR point directly at the persistent, already-cloned
        input/output dataset working copies (no per-task clone): multiple
        array tasks write to distinct sub-XXX/ subdirectories of the same
        output clone concurrently, which is safe because nothing here ever
        touches git -- that happens later, once, via annex_cohort_finish.sh.
        Only the scratch/tmp directory is per-task, matching what SLURM
        already isolates per job.
        """
        scratch = _shell_quote(self.paths.get("scratch_dir", "/scratch/$USER/bids_app"))
        ds_id = _shell_quote(self.dataset_id)
        log_dir = _shell_quote(
            f"{self.paths.get('log_dir', '$HOME/logs/bids_app')}/{self.dataset_id}"
        )
        # input_dir/output_dir, when given, are used verbatim -- this lets a
        # caller point directly at an existing project's bids_folder/output_folder
        # (e.g. the GUI's project-derived config) without it having to fit the
        # shared_input_base/shared_output_base + dataset_id composition below.
        input_dir = self.paths.get("input_dir")
        bids_dir = _shell_quote(
            input_dir
            if input_dir
            else f"{self.paths.get('shared_input_base', '/shared/input')}/{self.dataset_id}"
        )
        out_dir = _shell_quote(self._resolve_output_dir())

        return f"""
# Working directories
BIDS_DIR={bids_dir}
OUT_DIR={out_dir}
WORK_DIR={scratch}/{ds_id}/${{SLURM_ARRAY_JOB_ID}}_${{SLURM_ARRAY_TASK_ID}}
TMP_DIR="${{WORK_DIR}}/tmp"

mkdir -p "${{TMP_DIR}}" {log_dir}
echo "Input:   ${{BIDS_DIR}}"
echo "Output:  ${{OUT_DIR}}"
echo "Scratch: ${{WORK_DIR}}"
"""

    def _run_fastsurfer_bids(self) -> str:
        """FastSurfer-bids adapter: run_fastsurfer_bids.py (inside the
        container) auto-discovers a subject's sessions via pybids and
        dispatches to FastSurfer's longitudinal pipeline (long_fastsurfer.sh)
        for subjects with >=2 sessions, or the cross-sectional pipeline
        (brun_fastsurfer.sh) otherwise. Mirrors the fastsurfer_bids_mode
        branch in prism_hpc.py/prism_local.py, adapted for this array job's
        runtime $SUBJECT_LABEL/$BIDS_DIR/$OUT_DIR/$TMP_DIR bash variables --
        the subject isn't known at script-generation time here, it's
        resolved from the subject list file via $SLURM_ARRAY_TASK_ID.
        """
        analysis_level = self.bids_app.get("analysis_level", "participant")
        options = _prepare_fastsurfer_bids_options(self.bids_app.get("options", []))
        container = _shell_quote(self.paths.get("container", "TODO_CONTAINER_PATH"))

        # slurm_nohog (the cluster's GPU-misuse watchdog) kills any job that
        # doesn't use the exact GPU index SLURM assigned it, or that touches
        # a GPU device at all with no gres/gpu allocation -- confirmed by
        # the HPC admin against job IDs cancelled today. --cleanenv strips
        # CUDA_VISIBLE_DEVICES (which SLURM sets on the host to the assigned
        # index) before the container starts, so the container always fell
        # back to physical device 0 regardless of what was actually granted.
        # Mirrors the fix already applied in _run_bids_app below.
        hpc_requests_gpu = any(
            "gpu" in str(v).lower()
            for k, v in self.hpc.items()
            if k.startswith("sbatch_") and v
        )
        env_pairs = (
            ["CUDA_VISIBLE_DEVICES=${CUDA_VISIBLE_DEVICES:-}"]
            if hpc_requests_gpu
            else ["CUDA_VISIBLE_DEVICES="]
        )
        extra_env = f"    --env {_shell_quote(','.join(env_pairs))} \\\n"

        apptainer_args = [str(a) for a in (self.bids_app.get("apptainer_args") or [])]
        if hpc_requests_gpu and "--nv" not in apptainer_args:
            apptainer_args.append("--nv")
        extra_apptainer_args = "".join(f"    {a} \\\n" for a in apptainer_args)

        fs = (self.paths.get("fs_license") or "").strip()
        extra_binds = f"    -B {_shell_quote(fs)}:/fs/license.txt:ro \\\n" if fs else ""

        # Built as a list and joined explicitly (rather than juxtaposed
        # f-string fragments) so the very last argument never ends up with a
        # trailing " \" immediately followed by a blank line -- that pattern
        # silently truncates the command in bash (fixed for the same reason
        # in prism_hpc.py::create_slurm_job).
        fs_args = [
            "python3 /fastsurfer/run_fastsurfer_bids.py",
            "/bids",
            "/output",
            _shell_quote(analysis_level),
            "--participant_label",
            '"${SUBJECT_LABEL}"',
        ]
        if fs:
            fs_args += ["--fs_license", "/fs/license.txt"]
        if options:
            fs_args += ["--"] + [_shell_quote(str(opt)) for opt in options]
        fs_cmd = " \\\n    ".join(fs_args)

        return f"""
# Run FastSurfer (BIDS, longitudinal-aware): {self._app_name}
echo "--- Running run_fastsurfer_bids.py for sub-${{SUBJECT_LABEL}} ---"
"$APPTAINER_BIN" exec \\
    --cleanenv \\
{extra_env}{extra_apptainer_args}    -B "${{BIDS_DIR}}":/bids:ro \\
    -B "${{OUT_DIR}}":/output \\
{extra_binds}    -B "${{TMP_DIR}}":/tmp \\
    {container} \\
    {fs_cmd}

echo "run_fastsurfer_bids.py finished for sub-${{SUBJECT_LABEL}}"
"""

    def _add_skip_validation(self, options: list, flag: Optional[str]) -> None:
        """Append the app's validator-skip flag when the output dataset sits
        inside the BIDS root: the validator then reads our own derivatives
        and fails on them (study 144, FreeSurfer's fsaverage link)."""
        bids = self.paths.get("input_dir") or (
            f"{self.paths.get('shared_input_base', '/shared/input')}/{self.dataset_id}"
        )
        inside = os.path.normpath(self._resolve_output_dir()).startswith(
            os.path.normpath(bids) + os.sep
        )
        if flag and inside and flag not in options:
            options.append(flag)

    def _run_freesurfer_bids(self) -> str:
        """FreeSurfer-bids adapter: run.py (bids-apps/freesurfer, fs8.2
        branch, inside the container) auto-discovers a subject's sessions
        and dispatches cross-sectional -> base template -> longitudinal
        internally in one call. Mirrors the freesurfer_bids_mode branch in
        prism_hpc.py/prism_local.py, adapted for this array job's runtime
        $SUBJECT_LABEL/$BIDS_DIR/$OUT_DIR/$TMP_DIR bash variables -- the
        subject isn't known at script-generation time here, it's resolved
        from the subject list file via $SLURM_ARRAY_TASK_ID.

        Unlike _run_fastsurfer_bids above, recon-all is CPU-only: no --nv,
        no CUDA_VISIBLE_DEVICES handling needed.

        /scratch and /local-scratch are bind-mounted to the same per-task
        TMP_DIR as /tmp: they're empty directories baked into the
        freesurfer-bids image (Dockerfile_fs8), meant to be mapped to real
        writable storage at runtime -- unmounted, they're stuck on the
        read-only squashfs layer. Confirmed root cause of a real pilot
        failure: FreeSurfer's own internal tools (mri_binarize, during the
        corpus-callosum segmentation step run by seg2cc) write temp files
        under /scratch regardless, and fail with "could not open file" if
        it isn't writable.
        """
        analysis_level = self.bids_app.get("analysis_level", "participant")
        options = _prepare_freesurfer_bids_options(self.bids_app.get("options", []))
        self._add_skip_validation(
            options, CATALOG["freesurfer_bids"]["skip_validation_flag"]
        )
        container = _shell_quote(self.paths.get("container", "TODO_CONTAINER_PATH"))

        apptainer_args = [str(a) for a in (self.bids_app.get("apptainer_args") or [])]
        extra_apptainer_args = "".join(f"    {a} \\\n" for a in apptainer_args)

        fs = (self.paths.get("fs_license") or "").strip()
        extra_binds = f"    -B {_shell_quote(fs)}:/fs/license.txt:ro \\\n" if fs else ""

        # Built as a list and joined explicitly, same reasoning as
        # _run_fastsurfer_bids above: avoids a trailing " \" immediately
        # followed by a blank line, which silently truncates the command.
        fs_args = ["python /run.py", "/bids", "/output", _shell_quote(analysis_level)]
        if analysis_level == "participant":
            fs_args += ["--participant_label", '"${SUBJECT_LABEL}"']
        if fs:
            fs_args += ["--license_file", "/fs/license.txt"]
        fs_args += [_shell_quote(str(opt)) for opt in options]
        fs_cmd = " \\\n    ".join(fs_args)

        return f"""
# Run FreeSurfer (BIDS, longitudinal-aware): {self._app_name}
echo "--- Running run.py for sub-${{SUBJECT_LABEL}} ---"
"$APPTAINER_BIN" exec \\
{extra_apptainer_args}    -B "${{BIDS_DIR}}":/bids:ro \\
    -B "${{OUT_DIR}}":/output \\
{extra_binds}    -B "${{TMP_DIR}}":/tmp \\
    -B "${{TMP_DIR}}":/scratch \\
    -B "${{TMP_DIR}}":/local-scratch \\
    {container} \\
    {fs_cmd}

echo "run.py finished for sub-${{SUBJECT_LABEL}}"
"""

    def _run_bids_app(self) -> str:
        app_name = self._app_name
        analysis_level = self.bids_app.get("analysis_level", "participant")
        options = list(self.bids_app.get("options", []))

        # Nipreps-convention resource caps (mriqc/fmriprep/qsiprep/qsirecon
        # honor these) so the app's own worker pool respects the SLURM
        # allocation instead of auto-detecting the whole (possibly much
        # larger) node. Without this, internal process/thread counts can
        # exceed --cpus-per-task and exhaust a node's shared process limit
        # (ulimit -u) or --mem when several array tasks share one node.
        # Resolved via the shared app profile catalog (scripts/app_profiles.py)
        # -- only known NiPreps apps get these flags; other BIDS apps may not
        # recognize them at all.
        container_path = self.paths.get("container", "")
        profile = resolve_app_profile(
            {"pipeline_app_name": app_name, "container": container_path},
            {
                "app_profile": self.bids_app.get("app_profile", ""),
                "app_profile_overrides": self.bids_app.get("app_profile_overrides") or {},
            },
            container_ref=container_path,
        )

        execution_adapter = _infer_execution_adapter(self.bids_app, container_path)
        if execution_adapter == "fastsurfer-bids":
            return self._run_fastsurfer_bids()
        if execution_adapter == "freesurfer-bids":
            return self._run_freesurfer_bids()

        # Force CPU-only execution unless a GPU was actually requested via
        # sbatch_gres (mirrors the --nv gating in prism_hpc.py/prism_local.py).
        # DSI Studio (bundled in qsiprep) auto-probes CUDA at startup even
        # when no --nv/GPU device is mounted into the container; on nodes
        # with a partial/broken NVIDIA userspace stack that probe can hang
        # indefinitely instead of failing fast, which is what stalled every
        # task of job 5365074 at the raw_gqi (DSIStudioGQIReconstruction)
        # step for the full 24h walltime. Setting CUDA_VISIBLE_DEVICES=
        # makes any CUDA-aware tool see zero devices immediately and fall
        # back to its CPU path.
        #
        # When a GPU *is* requested, --cleanenv still strips the
        # CUDA_VISIBLE_DEVICES that SLURM sets on the host to the assigned
        # GPU index -- confirmed by the HPC admin's slurm_nohog watchdog log
        # ("Misuse detected: Job N assigned [X] but using [0]. Action:
        # Immediate Cancel.") against several of our GPU jobs. Explicitly
        # re-passing it through is required, not optional, or a GPU job is
        # just as likely to get killed as a CPU-only one that touches a
        # device it was never allocated.
        hpc_requests_gpu = any(
            "gpu" in str(v).lower()
            for k, v in self.hpc.items()
            if k.startswith("sbatch_") and v
        )
        env_pairs = (
            ["CUDA_VISIBLE_DEVICES=${CUDA_VISIBLE_DEVICES:-}"]
            if hpc_requests_gpu
            else ["CUDA_VISIBLE_DEVICES="]
        )

        # QSIPrep's ExtendedEddy interface does NOT auto-detect CUDA -- it
        # only runs eddy_cuda if the eddy config it's given has
        # "use_cuda": true (default shipped config has it false, so eddy
        # runs on CPU even with a GPU allocated and --nv passed). It also
        # hardcodes the binary name "eddy_cuda10.2" regardless of which
        # CUDA-versioned eddy binary the image actually ships (this image
        # only has eddy_cuda11.0), so a same-named shim has to be bound in
        # too. Verified against qsiprep_26.0.0.sif: bind-mounting a file
        # onto a not-yet-existing path inside the image works fine even
        # though the SIF itself is read-only.
        qsiprep_gpu_dir = Path(__file__).resolve().parent.parent / "patches" / "qsiprep_gpu"
        if hpc_requests_gpu and app_name == "qsiprep":
            eddy_shim = qsiprep_gpu_dir / "eddy_cuda10.2"
            eddy_config = qsiprep_gpu_dir / "eddy_params_gpu.json"
            apptainer_args_gpu_eddy = [
                f'-B "{eddy_shim}":/app/.pixi/envs/qsiprep/bin/eddy_cuda10.2:ro',
                f'-B "{eddy_config}":/opt/eddy_params_gpu.json:ro',
            ]
            if not _has_flag(options, ("--eddy-config",)):
                options.append("--eddy-config=/opt/eddy_params_gpu.json")
        else:
            apptainer_args_gpu_eddy = []

        self._add_skip_validation(options, profile.get("skip_validation_flag"))

        if profile.get("supports_nipreps_resource_flags"):
            cpus = int(self.hpc.get("cpus", 8))
            mem_gb = _mem_to_gb(self.hpc.get("mem", "32G"))
            if not _has_flag(options, _NPROCS_ALIASES):
                options.append(f"--nprocs={cpus}")
            if not _has_flag(options, _OMP_ALIASES):
                options.append(f"--omp-nthreads={cpus}")
            if not _has_flag(options, _MEM_ALIASES):
                if profile.get("mem_unit") == "mb":
                    options.append(f"--mem-mb={_mem_to_mb(self.hpc.get('mem', '32G'))}")
                else:
                    options.append(f"--mem={mem_gb}")

            # --nprocs/--omp-nthreads alone are not always sufficient: some
            # underlying libraries (e.g. AFNI, invoked by nipype's afni
            # interfaces) don't consistently honor MRIQC's own CLI flags and
            # instead read thread-count env vars directly, defaulting to the
            # *node's* full core count if unset. With --cleanenv, plain host
            # `export` doesn't reach the container -- these must be passed
            # explicitly via --env so several array tasks sharing one large
            # node don't collectively exhaust its shared process limit
            # (ulimit -u) the same way unconstrained internal threading did.
            env_pairs.extend(
                f"{var}={cpus}"
                for var in (
                    "OMP_NUM_THREADS",
                    "MKL_NUM_THREADS",
                    "OPENBLAS_NUM_THREADS",
                    "NUMEXPR_NUM_THREADS",
                    "ITK_GLOBAL_DEFAULT_NUMBER_OF_THREADS",
                )
            )
        for auto_opt in profile.get("auto_options") or []:
            if auto_opt not in options:
                options.append(auto_opt)

        container = _shell_quote(self.paths.get("container", "TODO_CONTAINER_PATH"))

        # --nv exposes the node's NVIDIA driver/devices to the container --
        # without it, requesting --gres=gpu:1 reserves a GPU at the SLURM
        # level but the container still can't see it at all. Mirrors
        # prism_hpc.py's/prism_local.py's gating. Note this alone is *not*
        # sufficient for qsiprep's eddy step to actually use the GPU -- see
        # the --eddy-config/eddy_cuda10.2 shim wiring above.
        apptainer_args = [str(a) for a in (self.bids_app.get("apptainer_args") or [])]
        if hpc_requests_gpu and "--nv" not in apptainer_args:
            apptainer_args.append("--nv")
        apptainer_args.extend(apptainer_args_gpu_eddy)
        extra_apptainer_args = "".join(f"    {a} \\\n" for a in apptainer_args)

        extra_binds = ""
        tf = (self.paths.get("templateflow_dir") or "").strip()
        if tf:
            extra_binds += f"    -B {_shell_quote(tf)}:/templateflow:ro \\\n"
            env_pairs.append("TEMPLATEFLOW_HOME=/templateflow")
        fs = (self.paths.get("fs_license") or "").strip()
        if fs:
            extra_binds += f"    -B {_shell_quote(fs)}:/fs/license.txt:ro \\\n"
            env_pairs.append("FS_LICENSE=/fs/license.txt")
        # Extra input datasets (extra_inputs.py): always read-only, so no task
        # can write into another pipeline's dataset.
        for spec in extra_inputs.specs(self.config, self.dataset_id):
            extra_binds += f"    -B {_shell_quote(spec['clone'])}:{spec['mount']}:ro \\\n"

        # Built after every env_pairs.append() above (GPU/CUDA, nipreps
        # resource flags, templateflow, fs_license) -- a bind mount without
        # the matching env var pointing at it inside the container is a
        # no-op, e.g. fmriprep's own "a valid license file is required"
        # error despite /fs/license.txt being correctly bound (confirmed
        # real incident, 2026-09-16: the whole 7-dataset openneuro megastudy
        # got this far before failing, past the earlier --skip-bids-validation
        # fix, because extra_env used to be built here before these two
        # binds/env vars were ever added).
        extra_env = ""
        if env_pairs:
            extra_env = f"    --env {_shell_quote(','.join(env_pairs))} \\\n"

        extra_flags = ""
        for opt in options:
            extra_flags += f" \\\n    {_shell_quote(str(opt))}"

        fmap_bind = (
            '    "${FMAP_BINDS[@]}" \\\n' if self.bids_app.get("dwi_fieldmaps_only") else ""
        )

        return f"""
{self._dwi_fieldmaps_block()}
# Run BIDS app: {app_name}
echo "--- Running {app_name} for sub-${{SUBJECT_LABEL}} ---"
"$APPTAINER_BIN" run \\
    --cleanenv \\
{extra_apptainer_args}{extra_env}    -B "${{BIDS_DIR}}":/bids:ro \\
{fmap_bind}    -B "${{OUT_DIR}}":/output \\
{extra_binds}    -B "${{TMP_DIR}}":/tmp \\
    "${{APPTAINER_FILTER_BIND[@]}}" \\
    {container} \\
    /bids /output {_shell_quote(analysis_level)} \\
    --participant-label "${{SUBJECT_LABEL}}"{extra_flags} \\
    "${{BIDS_FILTER_CLI_ARGS[@]}}" \\
    -w /tmp/wdir

echo "{app_name} finished for sub-${{SUBJECT_LABEL}}"
{self._prune_tractograms_block(container)}{self._rename_timed_matrices_block()}"""

    def _dwi_fieldmaps_block(self) -> str:
        """Optional (bids_app.dwi_fieldmaps_only): per session with DWI, copy the
        fieldmaps whose IntendedFor names a dwi file to scratch and bind that
        over fmap/, so a task fieldmap cannot collide with them (BIDS
        inheritance; --bids-filter-file does not help). Raw data is untouched.
        Fails closed: DWI without such a fieldmap stops the task. Empty string
        when not configured."""
        if not self.bids_app.get("dwi_fieldmaps_only"):
            return ""
        return r"""
# >>> dwi fieldmaps >>>
FMAP_BINDS=()
for dwi in "${BIDS_DIR}/sub-${SUBJECT_LABEL}"/dwi "${BIDS_DIR}/sub-${SUBJECT_LABEL}"/ses-*/dwi; do
    [[ -d "$dwi" ]] || continue
    base=$(dirname "$dwi")
    rel=${base#"${BIDS_DIR}/"}
    view="${WORK_DIR}/fmap_view/$(basename "$base")"
    mkdir -p "$view"
    for j in "$base"/fmap/*.json; do
        [[ -e "$j" ]] || continue
        python3 -c 'import json,sys
v = json.load(open(sys.argv[1])).get("IntendedFor") or []
sys.exit(not any("dwi/" in x for x in ([v] if isinstance(v, str) else v)))' "$j" || continue
        cp -L -- "${j%.json}".* "$view/"
    done
    if [[ -z "$(ls -A "$view")" ]]; then
        echo "[ERROR] ${rel}: DWI but no fieldmap with IntendedFor a dwi file -- refusing to run without distortion correction" >&2
        exit 1
    fi
    FMAP_BINDS+=(-B "${view}:/bids/${rel}/fmap:ro")
done
# <<< dwi fieldmaps <<<
"""

    def _prune_tractograms_block(self, container: str) -> str:
        """Optional (bids_app.prune_tractograms): after the app succeeded, verify the
        connectome (scripts/prune_tractograms.py) and move the ~9 GB QSIRecon
        tractogram out of the output dataset into a hold folder -- deleted instead
        only with "delete": true. A failed check fails this task (set -e), nothing
        lost. Runs in the app container, which
        is where scipy lives. Empty string when not configured."""
        cfg = self.bids_app.get("prune_tractograms")
        if not cfg:
            return ""
        for key in ("atlas_dir", "atlases", "hold_dir"):
            if not cfg.get(key):
                raise ValueError(f"bids_app.prune_tractograms.{key} is required")
        script = Path(__file__).resolve().parent / "prune_tractograms.py"
        hold = f"{str(cfg['hold_dir']).rstrip('/')}/{self.dataset_id}"
        atlases = " ".join(_shell_quote(str(a)) for a in cfg["atlases"])
        # Deletion is irreversible: only when the config says so explicitly.
        delete = " --delete" if cfg.get("delete") is True else ""
        return f"""
# Verify the connectome, then move the tractogram to the hold folder (deleted only if configured)
mkdir -p {_shell_quote(hold)}
"$APPTAINER_BIN" exec --cleanenv \\
    -B "${{OUT_DIR}}":/output \\
    -B {_shell_quote(str(cfg['atlas_dir']))}:/atlases:ro \\
    -B {_shell_quote(hold)}:/hold \\
    -B {_shell_quote(str(script))}:/prune_tractograms.py:ro \\
    {container} \\
    python /prune_tractograms.py /output "sub-${{SUBJECT_LABEL}}" \\
    --atlas-dir /atlases --atlases {atlases} --hold-dir /hold{delete}
"""

    def _rename_timed_matrices_block(self) -> str:
        """Optional (bids_app.rename_timed_matrices.seconds): XCP-D names its
        time-limited matrix by volume count, which differs per study; give it one
        name (scripts/rename_timed_matrices.py, standard library, runs on the
        host). Empty string when not configured."""
        cfg = self.bids_app.get("rename_timed_matrices")
        if not cfg:
            return ""
        script = Path(__file__).resolve().parent / "rename_timed_matrices.py"
        return f"""
# One file name for the time-limited matrix in every study
python3 {_shell_quote(str(script))} "${{OUT_DIR}}" "sub-${{SUBJECT_LABEL}}" --seconds {int(cfg["seconds"])}
"""

    def _cleanup(self) -> str:
        return """
# Remove per-task scratch
echo "--- Cleanup ---"
rm -rf "${WORK_DIR}"
"""

    def _footer(self) -> str:
        return """
echo "========================================"
echo "Completed sub-${SUBJECT_LABEL}"
echo "End: $(date) | Duration: ${SECONDS}s"
echo "========================================"
"""


_SUBREGION_STRUCTURES = ("thalamus", "hippo-amygdala", "brainstem")
_SUBREGION_MODES = ("cross", "longitudinal")


class SubregionSegmentationScriptGenerator:
    """Generate a plain SLURM array job script that runs FreeSurfer's
    `segment_subregions` (thalamus / hippo-amygdala / brainstem subfields,
    https://surfer.nmr.mgh.harvard.edu/fswiki/SubregionSegmentation) against
    an already-completed recon-all output tree.

    This is post-processing, not a fresh BIDS run: it reads no BIDS input,
    only the freesurfer-bids pipeline's own output dataset (paths.output_dir
    doubles as FreeSurfer's SUBJECTS_DIR here), and writes new derivative
    files into subject/timepoint directories that already exist. It reuses
    the exact same container as the freesurfer-bids adapter -- FreeSurfer's
    own bin/segment_subregions ships inside it already (confirmed against
    freesurfer_bids_8.2.0.sif), no separate image needed.

    Mirrors BidsAppComputeScriptGenerator's structure/conventions, but each
    array task resolves a "timepoint" (a cross-sectional sub-XXX_ses-YYY
    session directory, or a longitudinal sub-XXX base directory) from a
    pre-built list file rather than a BIDS subject ID -- see
    submit_bids_cohort.sh's submit_subregion_segmentation(), which builds
    that list by scanning the output dataset's existing directory names.
    """

    def __init__(
        self,
        config: Dict,
        dataset_id: str,
        timepoint_list_path: str,
        n_timepoints: int,
        structures: list,
        mode: str,
        dependency: Optional[str] = None,
    ) -> None:
        self.config = config
        self.dataset_id = _validate_shell_name(dataset_id, "dataset_id")
        self.timepoint_list_path = timepoint_list_path
        self.n_timepoints = n_timepoints
        self.structures = list(structures)
        self.mode = mode
        self.dependency = dependency

        self.hpc = config.get("hpc", {})
        self.paths = config.get("paths", {})
        self.bids_app = config.get("bids_app", {})
        self._app_name = self.bids_app.get("app_name") or "bids_app"

    def generate_script(self) -> str:
        parts = [
            self._header(),
            self._resolve_timepoint(),
            self._info_block(),
            self._workdirs(),
            self._run_segmentation(),
            self._cleanup(),
            self._footer(),
        ]
        return "\n".join(parts)

    def _resolve_output_dir(self) -> str:
        """See BidsAppComputeScriptGenerator._resolve_output_dir() -- same
        rationale (must match _workdirs()'s OUT_DIR, not just an explicit
        override, so the SBATCH logs actually land inside the dataset and are committed
        inside the dataset). This class's OUT_DIR doubles as FreeSurfer's
        SUBJECTS_DIR, so unlike the BIDS-app composition there's no
        output_dir_name suffix here.
        """
        output_dir = self.paths.get("output_dir")
        if output_dir:
            return output_dir
        return f"{self.paths.get('shared_output_base', '/shared/derivatives')}/{self.dataset_id}"

    def _header(self) -> str:
        partition = _validate_sbatch_value(
            self.hpc.get("partition", "compute"), "partition"
        )
        time_limit = _validate_sbatch_value(self.hpc.get("time", "24:00:00"), "time")
        mem = _validate_sbatch_value(self.hpc.get("mem", "32G"), "mem")
        cpus = int(self.hpc.get("cpus", 8))
        max_concurrent = int(self.hpc.get("max_concurrent", 50))
        array_spec = f"0-{self.n_timepoints - 1}%{max_concurrent}"

        log_dir = f"{self._resolve_output_dir()}/.slurm_logs"
        out_log = f"{log_dir}/subregions-%A_%a.out"
        err_log = f"{log_dir}/subregions-%A_%a.err"

        header = f"""#!/bin/bash
#SBATCH --job-name={self._app_name}_subregions_{self.dataset_id}
#SBATCH --array={array_spec}
#SBATCH --partition={partition}
#SBATCH --time={time_limit}
#SBATCH --mem={mem}
#SBATCH --cpus-per-task={cpus}
#SBATCH --output={out_log}
#SBATCH --error={err_log}
"""
        if self.dependency:
            dependency = _validate_sbatch_value(self.dependency, "dependency")
            header += f"#SBATCH --dependency={dependency}\n"
        return header

    def _resolve_timepoint(self) -> str:
        quoted_list = _shell_quote(self.timepoint_list_path)
        return f"""
# Resolve timepoint (cross-sectional sub-XXX_ses-YYY dir, or longitudinal
# sub-XXX base dir) from list file
TIMEPOINT_LIST={quoted_list}
TIMEPOINT=$(sed -n "$((SLURM_ARRAY_TASK_ID + 1))p" "$TIMEPOINT_LIST" | tr -d '[:space:]')
if [[ -z "$TIMEPOINT" ]]; then
    echo "ERROR: no timepoint for array task $SLURM_ARRAY_TASK_ID in $TIMEPOINT_LIST" >&2
    exit 1
fi
"""

    def _notify_script_path(self) -> str:
        return str(Path(__file__).resolve().parent / "notify_ntfy.sh")

    def _info_block(self) -> str:
        # See BidsAppComputeScriptGenerator._info_block()'s comment: ERR
        # alone misses a SLURM --time timeout (SIGTERM, not a failing
        # command), so both traps share one notify function.
        notify_cmd = (
            'NTFY_DEDUPE_KEY="${SLURM_ARRAY_JOB_ID}" '
            '"%s" "%s subregions (%s) task failed" '
            '"${TIMEPOINT} (task $SLURM_ARRAY_TASK_ID) on $(hostname): $1 '
            '[first failure of array ${SLURM_ARRAY_JOB_ID}; further failures not pushed -- check sacct]" '
            'high x >/dev/null 2>&1 || true'
        ) % (self._notify_script_path(), self._app_name, self.dataset_id)
        return (
            """
echo "========================================"
echo "Array job:  ${SLURM_ARRAY_JOB_ID}[${SLURM_ARRAY_TASK_ID}]"
echo "Timepoint:  ${TIMEPOINT}"
echo "Node:       ${SLURM_JOB_NODELIST}"
echo "Started:    $(date)"
echo "========================================"

set -e
set -u
_notify_failure() {
    echo "FAILED ($1) at line $LINENO (task $SLURM_ARRAY_TASK_ID, ${TIMEPOINT})" >&2
    # See BidsAppComputeScriptGenerator._info_block()'s comment: the normal
    # cleanup step never runs on a failure/timeout path, which is why
    # orphaned scratch accumulates.
    if [[ -n "${WORK_DIR:-}" ]]; then
        rm -rf "${WORK_DIR}" 2>/dev/null || true
    fi
    NOTIFY_CMD_PLACEHOLDER
}
trap '_notify_failure error' ERR
trap '_notify_failure "timeout or terminated"' TERM

# Pre-flight: verify user is resolvable (apptainer requires getpwuid to succeed)"""
        ).replace("NOTIFY_CMD_PLACEHOLDER", notify_cmd) + "\n" + """
if ! getent passwd "$(id -u)" > /dev/null 2>&1; then
    echo "FATAL: Cannot resolve user UID $(id -u) on $(hostname)" >&2
    echo "       Apptainer will fail with: Couldn't determine user account information" >&2
    exit 1
fi

if command -v apptainer &> /dev/null; then
    APPTAINER_BIN=apptainer
elif command -v singularity &> /dev/null; then
    APPTAINER_BIN=singularity
else
    echo "ERROR: neither apptainer nor singularity found on this node" >&2
    exit 1
fi
# Cheap, permanent diagnostic: confirmed real incident (study 134
# subregion segmentation, 2026-08-13) where all 117 array tasks failed
# with "executable file not found in $PATH" inside the container -- root
# cause never confirmed directly since nothing logged which runtime/
# version actually ran, only reproduced five weeks later by process of
# elimination (apptainer is no longer installed anywhere on this cluster,
# so today's fallback to singularity can't hit whatever broke then). This
# line means the next time behavior differs between apptainer and
# singularity, the log says which one ran without any investigation.
echo "Container runtime: ${APPTAINER_BIN} ($(command -v "${APPTAINER_BIN}")), $(${APPTAINER_BIN} --version 2>&1 | head -1)"
"""

    def _workdirs(self) -> str:
        scratch = _shell_quote(self.paths.get("scratch_dir", "/scratch/$USER/bids_app"))
        ds_id = _shell_quote(self.dataset_id)
        out_dir = _shell_quote(self._resolve_output_dir())

        return f"""
# Working directories -- OUT_DIR IS the FreeSurfer SUBJECTS_DIR (the
# already-completed recon-all output from the freesurfer-bids pipeline;
# this step post-processes it, it reads no BIDS input)
OUT_DIR={out_dir}
WORK_DIR={scratch}/{ds_id}/${{SLURM_ARRAY_JOB_ID}}_${{SLURM_ARRAY_TASK_ID}}
TMP_DIR="${{WORK_DIR}}/tmp"

mkdir -p "${{TMP_DIR}}"
echo "SUBJECTS_DIR: ${{OUT_DIR}}"
echo "Scratch:      ${{WORK_DIR}}"
"""

    def _run_segmentation(self) -> str:
        container = _shell_quote(self.paths.get("container", "TODO_CONTAINER_PATH"))
        fs = (self.paths.get("fs_license") or "").strip()
        extra_binds = (
            f"    -B {_shell_quote(fs)}:/fs/license.txt:ro \\\n" if fs else ""
        )
        env_pairs = ["SUBJECTS_DIR=/subjects"]
        if fs:
            env_pairs.append("FS_LICENSE=/fs/license.txt")
        env_flag = f"    --env {_shell_quote(','.join(env_pairs))} \\\n"

        # --cross vs --long-base: segment_subregions' own two mutually
        # exclusive run modes (see its --help). In longitudinal mode
        # TIMEPOINT is a base directory name; --long-base reads that base's
        # `base-tps` file and processes every timepoint referenced in it in
        # one call, so there's no per-session equivalent there.
        mode_flag = "--cross" if self.mode == "cross" else "--long-base"

        calls = []
        for structure in self.structures:
            calls.append(
                f'echo "--- segment_subregions {structure} {mode_flag} ${{TIMEPOINT}} ---"\n'
                f'"$APPTAINER_BIN" exec \\\n'
                f"{env_flag}"
                f'    -B "${{OUT_DIR}}":/subjects \\\n'
                f"{extra_binds}"
                f'    -B "${{TMP_DIR}}":/tmp \\\n'
                f'    -B "${{TMP_DIR}}":/scratch \\\n'
                f'    -B "${{TMP_DIR}}":/local-scratch \\\n'
                f"    {container} \\\n"
                f"    segment_subregions {_shell_quote(structure)} {mode_flag} \"${{TIMEPOINT}}\" \\\n"
                f"    --temp-dir /tmp"
            )
        seg_calls = "\n\n".join(calls)

        return f"""
# Run FreeSurfer subregion segmentation: {", ".join(self.structures)} ({self.mode})
{seg_calls}

echo "segment_subregions finished for ${{TIMEPOINT}}"
"""

    def _cleanup(self) -> str:
        return """
# Remove per-task scratch
echo "--- Cleanup ---"
rm -rf "${WORK_DIR}"
"""

    def _footer(self) -> str:
        return """
echo "========================================"
echo "Completed ${TIMEPOINT}"
echo "End: $(date) | Duration: ${SECONDS}s"
echo "========================================"
"""


def generate_subregion_script(
    config_path: str,
    dataset_id: str,
    timepoint_list_path: str,
    structures: list,
    mode: str,
    dependency: Optional[str] = None,
    output_path: Optional[str] = None,
) -> str:
    """Generate a SLURM array job script running segment_subregions for
    every timepoint in timepoint_list_path.

    Args:
        config_path: Path to JSON config (cohort_hpc_example.json format)
        dataset_id: Dataset identifier used as directory name and job label
        timepoint_list_path: Path to plain-text file, one timepoint dir name
            per line (see SubregionSegmentationScriptGenerator's docstring)
        structures: subset of ("thalamus", "hippo-amygdala", "brainstem")
        mode: "cross" or "longitudinal"
        dependency: optional SBATCH --dependency value, e.g. "afterany:123"
        output_path: Optional path to save the script

    Returns:
        Generated script content
    """
    try:
        with open(config_path, "r") as f:
            config = json.load(f)
    except Exception as e:
        logging.error(f"Failed to load config: {e}")
        sys.exit(1)

    if not validate_compute_config(config):
        sys.exit(1)

    bad_structures = [s for s in structures if s not in _SUBREGION_STRUCTURES]
    if bad_structures:
        logging.error(
            f"Invalid structure(s): {bad_structures} (valid: {_SUBREGION_STRUCTURES})"
        )
        sys.exit(1)
    if mode not in _SUBREGION_MODES:
        logging.error(f"Invalid mode: {mode} (valid: {_SUBREGION_MODES})")
        sys.exit(1)

    try:
        with open(timepoint_list_path, "r") as f:
            timepoints = [line.strip() for line in f if line.strip()]
    except Exception as e:
        logging.error(f"Failed to read timepoint list: {e}")
        sys.exit(1)

    if not timepoints:
        logging.error(f"Timepoint list is empty: {timepoint_list_path}")
        sys.exit(1)

    generator = SubregionSegmentationScriptGenerator(
        config=config,
        dataset_id=dataset_id,
        timepoint_list_path=timepoint_list_path,
        n_timepoints=len(timepoints),
        structures=structures,
        mode=mode,
        dependency=dependency,
    )
    script = generator.generate_script()

    if output_path:
        try:
            Path(output_path).parent.mkdir(parents=True, exist_ok=True)
            with open(output_path, "w") as f:
                f.write(script)
            os.chmod(output_path, 0o755)
            logging.info(f"Subregion segmentation script saved to: {output_path}")
        except Exception as e:
            logging.error(f"Failed to save script: {e}")
            sys.exit(1)

    return script


def _apply_dataset_options_override(config: Dict, dataset_id: str) -> None:
    """Merge per-dataset ``options_extra``/``apptainer_args_extra``/
    ``hpc_overrides`` overrides into ``bids_app.options``/
    ``bids_app.apptainer_args``/``hpc``.

    ``config["datasets"]`` entries may be plain ID strings or objects
    (``{"id": ..., "options_extra": [...], "apptainer_args_extra": [...],
    "hpc_overrides": {...}}``) so a mega-study cohort config can share one
    container/app/walltime across datasets with differing needs (e.g.
    fmriprep flags for datasets lacking fieldmaps, an extra bind mount for a
    dataset-specific input file, or a longer --time for datasets with an
    unusually dense per-subject protocol) while still using the same
    ``bids_app``/``hpc`` block for everything else. ``options_extra`` and
    ``apptainer_args_extra`` each extend their target list; ``hpc_overrides``
    keys (e.g. "time", "mem") replace the corresponding ``hpc`` key outright.
    Confirmed real incidents this covers:
    - megastudy_openneuro_mriqc.json's flat 8h `time` (sized for a typical
      1-2 session OpenNeuro dataset) was too short for
      ds006072/ds006373/ds006707/ds007328, whose subjects have 12-19
      sessions and, for ds006072/ds007328, dozens of DWI runs each -- every
      subject in those 4 datasets hit the wall-clock limit on 2026-08-15
      mid-workflow, not from any error.
    - ds003823 ships two T1w acquisitions per session (acq-wholebrain and a
      small-FOV acq-lc locus-coeruleus scan MRIQC's structural workflow
      can't assess); excluding acq-lc needs a --bids-filter-file, which in
      turn needs its own bind mount since -B "${BIDS_DIR}":/bids:ro and the
      other binds this class's _run_participant() already sets up don't
      cover an arbitrary repo-config-directory path (deliberately no
      reliance on apptainer's default home-dir auto-bind, matching how
      fs_license is always bind-mounted explicitly rather than assumed
      visible -- see _run_participant()'s extra_binds).
    Mutates ``config`` in place.
    """
    for entry in config.get("datasets", []):
        if isinstance(entry, dict) and entry.get("id") == dataset_id:
            extra = entry.get("options_extra") or []
            if extra:
                config.setdefault("bids_app", {})
                options = list(config["bids_app"].get("options", []))
                options.extend(extra)
                config["bids_app"]["options"] = options
            apptainer_args_extra = entry.get("apptainer_args_extra") or []
            if apptainer_args_extra:
                config.setdefault("bids_app", {})
                apptainer_args = list(config["bids_app"].get("apptainer_args", []))
                apptainer_args.extend(apptainer_args_extra)
                config["bids_app"]["apptainer_args"] = apptainer_args
            hpc_overrides = entry.get("hpc_overrides") or {}
            if hpc_overrides:
                config.setdefault("hpc", {})
                config["hpc"].update(hpc_overrides)
            return


def generate_array_script(
    config_path: str,
    dataset_id: str,
    subject_list_path: str,
    output_path: Optional[str] = None,
) -> str:
    """Generate a SLURM array job script for all subjects in one dataset.

    Args:
        config_path: Path to JSON config (cohort_hpc_example.json format)
        dataset_id: Dataset identifier used as directory name and job label
        subject_list_path: Path to plain-text file, one subject per line
        output_path: Optional path to save the script

    Returns:
        Generated script content
    """
    try:
        with open(config_path, "r") as f:
            config = json.load(f)
    except Exception as e:
        logging.error(f"Failed to load config: {e}")
        sys.exit(1)

    if not validate_compute_config(config):
        sys.exit(1)

    _apply_dataset_options_override(config, dataset_id)

    try:
        with open(subject_list_path, "r") as f:
            subjects = [line.strip() for line in f if line.strip()]
    except Exception as e:
        logging.error(f"Failed to read subject list: {e}")
        sys.exit(1)

    if not subjects:
        logging.error(f"Subject list is empty: {subject_list_path}")
        sys.exit(1)

    generator = BidsAppComputeScriptGenerator(
        config=config,
        dataset_id=dataset_id,
        subject_list_path=subject_list_path,
        n_subjects=len(subjects),
    )
    script = generator.generate_script()

    if output_path:
        try:
            Path(output_path).parent.mkdir(parents=True, exist_ok=True)
            with open(output_path, "w") as f:
                f.write(script)
            os.chmod(output_path, 0o755)
            logging.info(f"Array script saved to: {output_path}")
        except Exception as e:
            logging.error(f"Failed to save script: {e}")
            sys.exit(1)

    return script


def generate_script(
    config_path: str, subject: str, output_path: Optional[str] = None
) -> str:
    """Generate a SLURM script for a single ad-hoc subject.

    A single subject is generated as a one-task array job, sharing the same
    `BidsAppComputeScriptGenerator` used for full cohorts. Since the script
    resolves its subject from a list file, a one-line subject list is
    written alongside the generated script.

    Args:
        config_path: Path to JSON config file (cohort_hpc_example.json format)
        subject: Subject ID to process
        output_path: Path to save the script (required: the subject list is
            written next to it and the script needs that fixed path)

    Returns:
        Generated script content
    """
    try:
        with open(config_path, "r") as f:
            config = json.load(f)
    except Exception as e:
        logging.error(f"Failed to load config: {e}")
        sys.exit(1)

    if not validate_compute_config(config):
        sys.exit(1)

    try:
        normalized_subject = _validate_subject(subject)
    except ValueError as e:
        logging.error(str(e))
        sys.exit(1)

    if not output_path:
        logging.error("--output is required for single-subject mode")
        sys.exit(1)

    subject_list_path = f"{output_path}.subjects.txt"
    try:
        Path(subject_list_path).parent.mkdir(parents=True, exist_ok=True)
        with open(subject_list_path, "w") as f:
            f.write(f"sub-{normalized_subject}\n")
    except Exception as e:
        logging.error(f"Failed to write subject list: {e}")
        sys.exit(1)

    dataset_id = config.get("bids_app", {}).get("app_name") or "adhoc"
    generator = BidsAppComputeScriptGenerator(
        config=config,
        dataset_id=dataset_id,
        subject_list_path=subject_list_path,
        n_subjects=1,
    )
    script = generator.generate_script()

    try:
        Path(output_path).parent.mkdir(parents=True, exist_ok=True)
        with open(output_path, "w") as f:
            f.write(script)
        os.chmod(output_path, 0o755)
        logging.info(f"Script saved to: {output_path}")
    except Exception as e:
        logging.error(f"Failed to save script: {e}")
        sys.exit(1)

    return script


def submit_job(script_path: str, dry_run: bool = False) -> Optional[str]:
    """Submit a plain SLURM job script directly via sbatch.

    NOTE: this bypasses annex-slurm -- it submits the compute script as
    a regular SLURM job with no provenance recording. Outputs written by the
    job will never be committed/pushed unless something else later runs
    `annex_cohort_finish.sh` for it. Production cohort runs should go through
    `submit_bids_cohort.sh submit` (which schedules the script via
    `annex-slurm-schedule` and chains an `annex_cohort_finish.sh` job).

    Args:
        script_path: Path to the job script
        dry_run: If True, print command but don't execute

    Returns:
        Job ID if successful, None otherwise
    """
    cmd = ["sbatch", script_path]

    if dry_run:
        logging.info(f"DRY RUN - Would execute: {' '.join(cmd)}")
        return "DRY_RUN_JOB_ID"

    try:
        result = subprocess.run(cmd, capture_output=True, text=True, check=True)

        output = result.stdout.strip()
        if "Submitted batch job" in output:
            job_id = output.split()[-1]
            logging.info(f"Submitted job {job_id}: {script_path}")
            return job_id
        else:
            logging.error(f"Failed to parse job ID: {output}")
            return None
    except subprocess.CalledProcessError as e:
        logging.error(f"Failed to submit job: {e.stderr}")
        return None
    except FileNotFoundError:
        logging.error("sbatch not found - are you on an HPC system with SLURM?")
        return None


def main():
    """CLI interface for the HPC DataLad runner."""
    parser = argparse.ArgumentParser(
        description="Generate plain SLURM compute scripts for the annex-slurm workflow"
    )
    parser.add_argument(
        "-c", "--config", required=True, help="Path to JSON config file"
    )
    parser.add_argument("-o", "--output", help="Path to save generated script")
    parser.add_argument(
        "--submit",
        action="store_true",
        help="Submit the script directly via sbatch after generation "
        "(bypasses annex-slurm; prefer submit_bids_cohort.sh for real runs)",
    )
    parser.add_argument(
        "--dry-run",
        action="store_true",
        help="Show what would be done without executing",
    )
    parser.add_argument(
        "--log-level",
        default="INFO",
        choices=["DEBUG", "INFO", "WARNING", "ERROR"],
        help="Logging verbosity",
    )

    mode = parser.add_mutually_exclusive_group(required=True)
    mode.add_argument("-s", "--subject", help="Subject ID for a single ad-hoc script")
    mode.add_argument(
        "--array-mode",
        action="store_true",
        help="Generate a SLURM array job script (requires --dataset-id and --subject-list)",
    )
    mode.add_argument(
        "--subregion-mode",
        action="store_true",
        help="Generate a subregion segmentation array job script (requires "
        "--dataset-id, --timepoint-list, --structures, --seg-mode)",
    )

    parser.add_argument("--dataset-id", help="Dataset accession ID (array mode)")
    parser.add_argument(
        "--subject-list", help="Path to subject list file, one per line (array mode)"
    )
    parser.add_argument(
        "--timepoint-list",
        help="Path to timepoint list file, one dir name per line (subregion mode)",
    )
    parser.add_argument(
        "--structures",
        nargs="+",
        choices=list(_SUBREGION_STRUCTURES),
        help="Structures to segment (subregion mode)",
    )
    parser.add_argument(
        "--seg-mode",
        choices=list(_SUBREGION_MODES),
        help="cross or longitudinal (subregion mode)",
    )
    parser.add_argument(
        "--dependency",
        help="Optional SBATCH --dependency value, e.g. afterany:12345 (subregion mode)",
    )

    args = parser.parse_args()
    setup_logging(args.log_level)

    if args.array_mode:
        if not args.dataset_id or not args.subject_list:
            parser.error("--array-mode requires --dataset-id and --subject-list")
        script = generate_array_script(
            args.config, args.dataset_id, args.subject_list, args.output
        )
    elif args.subregion_mode:
        if not args.dataset_id or not args.timepoint_list or not args.structures or not args.seg_mode:
            parser.error(
                "--subregion-mode requires --dataset-id, --timepoint-list, "
                "--structures, and --seg-mode"
            )
        script = generate_subregion_script(
            args.config,
            args.dataset_id,
            args.timepoint_list,
            args.structures,
            args.seg_mode,
            args.dependency,
            args.output,
        )
    else:
        script = generate_script(args.config, args.subject, args.output)

    if not args.output:
        print(script)

    if args.submit and args.output:
        submit_job(args.output, args.dry_run)


if __name__ == "__main__":
    main()
