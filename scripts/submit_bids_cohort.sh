#!/usr/bin/env bash
# submit_bids_cohort.sh
#
# Orchestrate any BIDS app across multiple datasets on a SLURM/DataLad HPC.
# Works with fMRIPrep, QSIPrep, MRIQC, or any other BIDS-app container.
#
# Two-phase workflow, built on annex-slurm (annex-slurm/bin/, design:
# docs/superpowers/specs/2026-09-09-annex-slurm-design.md) so that no
# datalad/git operations ever happen inside a parallel SLURM job -- only in
# this script before submission and in the chained finish job after it.
# annex-slurm replaced the `datalad-slurm` extension (2026-10): that flow's
# datalad unlock/status/save/slurm-finish all compare index against worktree
# and hang on repos with git-annex keys-DB drift (dataset 134).
# ──────────────────
# Phase 1 – setup (run once, needs DataLad + network access)
#   • Pre-clones every dataset to shared HPC storage (fast subsequent clones;
#     metadata-only -- no file content yet)
#   • Creates the per-dataset output DataLad repos on the DataLad SSH server
#
# Phase 2 – submit (run after setup, submits SLURM array jobs)
#   • Builds subject lists from pre-cloned datasets
#   • Prefetches (`datalad get`) only this cohort's own subject list -- not
#     the whole dataset -- so array tasks never call it themselves; still
#     runs once, sequentially, before scheduling
#   • Generates a plain SLURM array job script per dataset (via
#     hpc_datalad_runner.py) -- the script itself contains no datalad/git calls
#   • `annex-slurm-schedule`s the array job: unlocks only the existing output
#     of THIS batch's subjects (plus loose dataset-root files) -- explicit
#     paths, never the whole tree -- then sbatches it; records job IDs in
#     submission.log
#   • Chains a dependent finish job (--dependency=afterany) that runs
#     annex_cohort_finish.sh once the array completes: per subject, commits
#     the not-yet-annexed output via annex-slurm-finish (content-verified push),
#     then re-scans and fails unless nothing is left unannexed
#
# Usage
# ─────
#   ./scripts/submit_bids_cohort.sh setup              [OPTIONS]
#   ./scripts/submit_bids_cohort.sh submit              [OPTIONS]
#   ./scripts/submit_bids_cohort.sh submit-subregions   [OPTIONS]
#   ./scripts/submit_bids_cohort.sh status
#
#   submit-subregions runs FreeSurfer's segment_subregions (thalamus /
#   hippo-amygdala / brainstem, requires .subregion_segmentation.enabled in
#   the config) directly against an ALREADY-FINISHED output dataset -- no
#   fresh recon-all array, no dependency to wait on. Use this instead of
#   `submit` to add subregion segmentation to a cohort that already
#   completed; `submit` always schedules a full recon-all array too.
#
#   IMPORTANT -- run `submit`/`submit-subregions` somewhere that survives a
#   dropped connection: nohup ./scripts/submit_bids_cohort.sh submit ... \
#     > submit.log 2>&1 & disown   (or a tmux/screen session; the GUI runs
#   it under srun on a login node). The annex-slurm-schedule call this
#   script makes runs synchronously, in this process, and unlocks the
#   batch's existing output before it submits anything. That window is now
#   seconds (explicit paths) instead of hours (the old whole-dataset unlock --
#   confirmed real incident, 2026-09-02, 134_subregions: a killed
#   `submit-subregions` left 142,592 files unlocked with no finish job in
#   existence to ever re-annex them), but an interrupted submit can still
#   leave the batch's subjects unlocked with no job to re-annex them; the
#   next `submit` run's finish job (annex_cohort_finish.sh) commits them,
#   since it finds every still-unannexed file by filesystem scan.
#
# Options
#   -c CONFIG      Path to config JSON  (default: configs/cohort_hpc_example.json)
#   -d DATASET_ID  Process only this dataset (can be repeated)
#   --dry-run      Print commands without executing
#   --resume       Reuse existing subject lists (job scripts are always regenerated)
#   --pilot        submit only: narrow to one randomly-chosen subject per
#                  dataset (separate _pilot-suffixed subject list/array
#                  script, never touches the real cohort's files) -- a real
#                  "submit" through the full container/mount/DataLad
#                  provenance path, just for one subject, to sanity-check
#                  everything before committing to the whole cohort
#   --pilot-subject sub-XX
#                  submit only: like --pilot, but pin the pilot to this
#                  subject (must survive the input filter, else skipped).
#                  With --dry-run the subject is not checked against the
#                  filtered list.
#
# Prerequisites
# ─────────────
#   • jq             (JSON parsing)
#   • python3        (hpc_datalad_runner.py)
#   • datalad        (available via module or PATH; setup/prefetch only)
#   • sbatch         (SLURM, only needed for submit phase)
#   • ssh + rsync access to the DataLad server (setup, and annex-slurm-finish's
#     content push)
#   • .datalad-slurm-venv at the repo root -- a dedicated venv pinned to a
#     uv-managed portable Python (not a symlink to the system python3), used
#     for the working git-annex on login AND compute nodes. Compute nodes on
#     a cluster can run a different system python3 than the login node, which
#     silently breaks any venv/uv-tool install that just symlinks to system
#     python (both .appsrunner and a plain `uv tool install git-annex` hit
#     this). Set up once with:
#       uv python install 3.10
#       uv venv --python 3.10 .datalad-slurm-venv
#       uv pip install --python .datalad-slurm-venv/bin/python datalad git-annex
#     (the name is historical; the datalad-slurm extension is no longer needed)
#
# Edit the TODO values in your config JSON before running.

set -euo pipefail

SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"

# Dispatches the cohort prefetch to a compute node when run from a login
# node -- see CLAUDE.md and tests/test_lib_prefetch.py.
# shellcheck source=lib_prefetch.sh
source "${SCRIPT_DIR}/lib_prefetch.sh"
# Which dataset-root entries belong to a subject (what to unlock before an
# array job, what to commit after) -- shared with annex_cohort_finish.sh.
# shellcheck source=lib_annex_paths.sh
source "${SCRIPT_DIR}/lib_annex_paths.sh"
REPO_DIR="$(dirname "$SCRIPT_DIR")"
# The repo's own datalad/git-annex wherever this runs: a user-level datalad
# may be broken on some compute nodes.
[[ -d "${REPO_DIR}/.datalad-slurm-venv/bin" ]] && export PATH="${REPO_DIR}/.datalad-slurm-venv/bin:$PATH"

# ── Defaults ──────────────────────────────────────────────────────────────────
CONFIG="${REPO_DIR}/configs/cohort_hpc_example.json"
DRY_RUN=false
RESUME=false
PILOT=false
PILOT_SUBJECT=""         # --pilot-subject: pin the pilot instead of a random pick
FILTER_DATASETS=()
SUBJ_LISTS_DIR=""        # resolved from config
# Only ever set via --batch-idx/--submission-log/--commit-prefix, used by
# the internal `_continue-batch` command (see cmd_continue_batch).
CONTINUE_BATCH_IDX=""
CONTINUE_SUBMISSION_LOG=""
CONTINUE_COMMIT_PREFIX=""

# ── Helpers ───────────────────────────────────────────────────────────────────
log()  { echo "[$(date '+%H:%M:%S')] $*"; }
warn() { echo "[WARN] $*" >&2; }
die()  { echo "[ERROR] $*" >&2; exit 1; }

run() {
    if $DRY_RUN; then
        echo "[DRY-RUN] $*"
    else
        "$@"
    fi
}

# Narrow a dataset's subject list to the pilot subject: PILOT_SUBJECT if given
# (must already be in the filtered list), else one random subject.
pick_pilot_subject() {
    local ds="$1" list="$2"
    if [[ -z "$PILOT_SUBJECT" ]]; then
        log "[$ds] Picking 1 random subject for pilot..."
        run shuf -n 1 -o "$list" "$list" \
            || { warn "[$ds] Failed to build pilot subject list"; return 1; }
    elif $DRY_RUN; then
        echo "[DRY-RUN] pilot list <- ${PILOT_SUBJECT}"
    elif grep -Fxq -- "$PILOT_SUBJECT" "$list"; then
        log "[$ds] Pilot subject: ${PILOT_SUBJECT}"
        printf '%s\n' "$PILOT_SUBJECT" > "$list"
    else
        warn "[$ds] Pilot subject '${PILOT_SUBJECT}' is not in the input-filtered subject list -- skipping"
        return 1
    fi
}

# --resume reuses an existing pilot list; with a pinned subject it must be
# exactly that subject, or the pin would be silently ignored.
check_resumed_pilot_list() {
    local ds="$1" list="$2"
    [[ -z "$PILOT_SUBJECT" ]] && return 0
    [[ "$(cat "$list")" == "$PILOT_SUBJECT" ]] && return 0
    warn "[$ds] Existing pilot list does not contain only '${PILOT_SUBJECT}' -- remove it or run without --resume"
    return 1
}

# Require jq for JSON parsing
require_jq() {
    command -v jq &>/dev/null || die "jq is required (apt/brew install jq)"
}

# Parse paths from config
cfg() { jq -r "$1" "$CONFIG"; }

check_todos() {
    if grep -q '"TODO' "$CONFIG"; then
        die "Config still has TODO placeholders: $(grep -o '"TODO[^"]*"' "$CONFIG" | head -5 | tr '\n' ' ')\nEdit $CONFIG before running."
    fi
}

# (The post-finish "did the push land?" and "anything left uncommitted?"
# checks that used to live here as shared heredoc blocks are gone: they were
# built on `git ls-remote`/`git annex find --not --in` and `git status`, the
# last of which hangs on repos with git-annex keys-DB drift. annex-slurm-finish
# now verifies the pushed ref and every object's checksum on the remote
# itself, and annex_cohort_finish.sh's final re-scan is the "nothing left
# uncommitted" contract -- see scripts/annex_cohort_finish.sh.)

# ── Argument parsing ──────────────────────────────────────────────────────────
COMMAND="${1:-help}"
shift || true

while [[ $# -gt 0 ]]; do
    case "$1" in
        -c|--config)      CONFIG="$2";           shift 2 ;;
        -d|--dataset)     FILTER_DATASETS+=("$2"); shift 2 ;;
        --dry-run)        DRY_RUN=true;           shift ;;
        --resume)         RESUME=true;            shift ;;
        --pilot)          PILOT=true;             shift ;;
        --pilot-subject)  [[ $# -ge 2 && -n "${2:-}" ]] || die "--pilot-subject needs a value (e.g. sub-01)"
                          PILOT=true; PILOT_SUBJECT="$2"; shift 2 ;;
        # Internal, used only by the finish-job chain a batched cohort
        # submits into itself (see schedule_one_batch/cmd_continue_batch) --
        # not documented in cmd_help's public command list.
        --batch-idx)       CONTINUE_BATCH_IDX="$2";      shift 2 ;;
        --submission-log)  CONTINUE_SUBMISSION_LOG="$2"; shift 2 ;;
        --commit-prefix)   CONTINUE_COMMIT_PREFIX="$2";  shift 2 ;;
        -h|--help)        COMMAND=help;           shift ;;
        *) die "Unknown option: $1" ;;
    esac
done
[[ -z "$PILOT_SUBJECT" || "$PILOT_SUBJECT" =~ ^sub-[A-Za-z0-9]+$ ]] \
    || die "--pilot-subject needs an id like sub-01 (got '${PILOT_SUBJECT}')"

# ── Resolve config values ─────────────────────────────────────────────────────
resolve_config() {
    require_jq
    [[ -f "$CONFIG" ]] || die "Config not found: $CONFIG"
    # Normalize to an absolute path: finish jobs embed $CONFIG verbatim into
    # a self-chained `_continue-batch` call (see continue_block) that runs
    # after `cd "${output_clone}"` on a compute node -- a relative CONFIG
    # (e.g. from `-c configs/foo.json` on the login node) no longer resolves
    # there, silently breaking multi-batch chaining after batch 1's push
    # already succeeded. Confirmed real incident (2026-08-11): every batched
    # dataset in the megastudy_openneuro_mriqc cohort stalled after batch 1.
    CONFIG="$(realpath "$CONFIG")"

    SHARED_INPUT_BASE="$(jq -r '.paths.shared_input_base // ""' "$CONFIG")"
    SHARED_OUTPUT_BASE="$(jq -r '.paths.shared_output_base // ""' "$CONFIG")"
    # input_dir/output_dir, when present, are used verbatim in place of the
    # shared_input_base/shared_output_base + dataset_id composition below --
    # this lets a caller (e.g. the GUI) point directly at an existing
    # project's bids_folder/output_folder so paths are identical to local
    # execution instead of having to fit this script's own layout convention.
    INPUT_DIR_OVERRIDE="$(jq -r '.paths.input_dir // ""' "$CONFIG")"
    OUTPUT_DIR_OVERRIDE="$(jq -r '.paths.output_dir // ""' "$CONFIG")"
    SUBJ_LISTS_DIR="$(cfg '.paths.subject_lists_dir')"
    OUTPUT_URL_TPL="$(cfg '.datalad.output_url_template')"
    UPDATE_INPUT="$(jq -r '.datalad.update_input // false' "$CONFIG")"
    # Branch the main input clone must follow (derivative inputs: "derivatives").
    INPUT_BRANCH="$(jq -r '.datalad.input_branch // ""' "$CONFIG")"
    # Optional bin dir on the DataLad server put first on PATH for the remote
    # `datalad` calls in setup (a user-owned venv; the server's system datalad
    # can be too old for its git). Empty = use the server's own.
    # Cluster facts (configs/cluster.json); a study config only overrides.
    local cluster_file="${CLUSTER_CONFIG:-${SCRIPT_DIR}/../configs/cluster.json}"
    cluster_cfg() { [[ ! -f "$cluster_file" ]] || jq -r "$1 // empty | if type == \"array\" then join(\",\") else . end" "$cluster_file"; }
    # PRISM_REMOTE_BIN is the GUI user's own folder (machine setting).
    REMOTE_BIN="$(jq -r '.datalad.remote_bin // ""' "$CONFIG")"
    [[ -n "$REMOTE_BIN" ]] || REMOTE_BIN="${PRISM_REMOTE_BIN:-}"
    [[ -n "$REMOTE_BIN" ]] || REMOTE_BIN="$(cluster_cfg '.datalad.remote_bin')"
    # Nodes no job of this cohort may land on (broken mounts etc.). Exported so
    # every sbatch -- array, finish, chained batches -- honours it.
    local exclude_nodes
    exclude_nodes="$(jq -r '.hpc.exclude_nodes // "" | if type == "array" then join(",") else . end' "$CONFIG")"
    [[ -n "$exclude_nodes" ]] || exclude_nodes="$(cluster_cfg '.hpc.exclude_nodes')"
    if [[ -n "$exclude_nodes" ]]; then export SBATCH_EXCLUDE="$exclude_nodes"; fi
    # Finish jobs annex in bulk unless told not to (see annex-slurm-finish).
    if [[ "$(jq -r '.datalad.bulk_add == false' "$CONFIG")" == "true" ]]; then export ANNEX_SLURM_BULK=0; fi
    # Support both new generic key and legacy openneuro_url_template
    INPUT_URL_TPL="$(cfg '.datalad.input_url_template // .datalad.openneuro_url_template // ""')"

    # Build dataset list (filtered if -d was given). Each entry may be a
    # plain ID string or an object ({"id": ..., "options_extra": [...],
    # "apptainer_args_extra": [...], "hpc_overrides": {...}}) carrying
    # per-dataset bids_app.options/bids_app.apptainer_args/hpc overrides
    # consumed by hpc_datalad_runner.py --array-mode; only the id is needed
    # here since every path/URL below is keyed off the plain ID string.
    mapfile -t ALL_DATASETS < <(jq -r '.datasets[] | if type=="object" then .id else . end' "$CONFIG")
    if [[ ${#FILTER_DATASETS[@]} -gt 0 ]]; then
        DATASETS=("${FILTER_DATASETS[@]}")
    else
        DATASETS=("${ALL_DATASETS[@]}")
    fi

    APP_OUT_DIR="$(jq -r '.bids_app.output_dir_name // .bids_app.app_name // "output"' "$CONFIG")"
    APP_NAME="$(jq -r '.bids_app.app_name // "bids_app"' "$CONFIG")"
    LOG_DIR_BASE="$(cfg '.paths.log_dir')"
    mapfile -t HPC_MODULES < <(jq -r '.hpc.modules[]? // empty' "$CONFIG")

    # Cohorts get split into sequential batches of this many subjects, each
    # with its own array+finish job pair, so a slow/failed finish only costs
    # one batch instead of the whole study (see schedule_one_batch below for
    # why batches can't just be pre-scheduled with SBATCH --dependency).
    # jq's `//` only substitutes on null/absent, not on 0 -- so an explicit
    # `"batch_size": 0` in the config is a real, working escape hatch back to
    # today's single-array-per-dataset behavior, not accidentally defaulted
    # away.
    BATCH_SIZE="$(jq -r '.hpc.batch_size // 10' "$CONFIG")"
    [[ "$BATCH_SIZE" =~ ^[0-9]+$ ]] || die "hpc.batch_size must be a non-negative integer, got: ${BATCH_SIZE}"

    # Optional FreeSurfer subregion segmentation follow-up (thalamus /
    # hippo-amygdala / brainstem, see submit_subregion_segmentation below).
    SUBREGION_ENABLED="$(jq -r '.subregion_segmentation.enabled // false' "$CONFIG")"
    mapfile -t SUBREGION_STRUCTURES < <(jq -r '.subregion_segmentation.structures[]? // empty' "$CONFIG")
    SUBREGION_MODE="$(jq -r '.subregion_segmentation.mode // "cross"' "$CONFIG")"
    mapfile -t SUBREGION_SESSIONS < <(jq -r '.subregion_segmentation.sessions[]? // empty' "$CONFIG")
}

# Sets INPUT_CLONE for dataset $1 (depends on resolve_config)
resolve_input_clone() {
    local ds="$1"
    if [[ -n "$INPUT_DIR_OVERRIDE" ]]; then
        INPUT_CLONE="$INPUT_DIR_OVERRIDE"
    else
        INPUT_CLONE="${SHARED_INPUT_BASE}/${ds}"
    fi
}

# Sets OUTPUT_CLONE and PUSH_LOCK_DIR for dataset $1 (depends on resolve_config)
resolve_output_clone() {
    local ds="$1"
    if [[ -n "$OUTPUT_DIR_OVERRIDE" ]]; then
        OUTPUT_CLONE="$OUTPUT_DIR_OVERRIDE"
        PUSH_LOCK_DIR="$(dirname "$OUTPUT_DIR_OVERRIDE")"
    else
        OUTPUT_CLONE="${SHARED_OUTPUT_BASE}/${ds}/${APP_OUT_DIR}"
        PUSH_LOCK_DIR="${SHARED_OUTPUT_BASE}/${ds}"
    fi
}

# Refuses to schedule work against a stale output clone. A local "derivatives"
# branch that's behind origin/derivatives (because an earlier run from
# somewhere else already pushed there since this clone last synced) will
# silently reprocess subjects whose derivatives already exist upstream --
# the array job burns hours of compute per subject, then the dependent
# finish job's `datalad push` fails with a non-fast-forward rejection,
# discovered only after everything already ran. Confirmed real incident:
# 069_BW01/qsiprep reprocessed all 23 subjects because its output clone
# hadn't been updated since a prior run pushed 17 days earlier.
# Fast-forwards automatically when that's all that's needed; a true
# divergence (this clone has its own unpushed commit too) needs a human,
# so it aborts instead of guessing which side to keep.
# Returns 1 (caller should skip the dataset) on divergence or fetch failure.
check_output_clone_fresh() {
    local ds="$1" output_clone="$2"
    [[ -d "${output_clone}/.datalad" ]] || return 0

    run git -C "$output_clone" fetch origin \
        || { warn "[$ds] Could not fetch origin to check output clone freshness"; return 1; }
    git -C "$output_clone" show-ref --verify --quiet refs/remotes/origin/derivatives || return 0

    local local_rev origin_rev
    local_rev=$(git -C "$output_clone" rev-parse derivatives 2>/dev/null) || return 0
    origin_rev=$(git -C "$output_clone" rev-parse origin/derivatives 2>/dev/null) || return 0
    [[ "$local_rev" == "$origin_rev" ]] && return 0

    if git -C "$output_clone" merge-base --is-ancestor "$local_rev" origin/derivatives; then
        log "[$ds] Output clone is behind origin/derivatives -- fast-forwarding..."
        run git -C "$output_clone" merge --ff-only origin/derivatives \
            || { warn "[$ds] Fast-forward update of output clone failed"; return 1; }
        return 0
    fi

    # Local is purely ahead (its own unpushed commits, e.g. a finish/recover
    # job still mid-push) with nothing new upstream -- not a real divergence,
    # since origin has no subjects this clone doesn't already know about.
    # Confirmed real false-positive: 082_KK02_Slackline flagged as
    # "DIVERGED" while a recover job was mid-push, purely ahead by 10
    # commits / 0 behind.
    if git -C "$output_clone" merge-base --is-ancestor origin/derivatives "$local_rev"; then
        return 0
    fi

    warn "[$ds] Output clone's derivatives branch has DIVERGED from origin/derivatives" \
         "-- refusing to submit (would reprocess subjects already pushed upstream and" \
         "fail to push its own results). Reconcile manually first: cd ${output_clone}"
    return 1
}

# Picks the currently least-loaded node in the given partition (by
# allocated/total CPU ratio), for finish jobs specifically -- these do
# latency-sensitive git-annex add/commit work (I/O-bound, not CPU-bound),
# and this cluster's default scheduler prefers packing small (1-cpu) jobs
# onto already-partially-allocated big nodes rather than spreading them to
# idle ones. Confirmed real incident: a finish job landed on a node with
# 209-210/288 CPUs allocated to unrelated large jobs (a 128-core
# simulation, a 64-core NetLogo run, etc.) and went from a healthy
# ~90-235s/subject to indefinite (300s+) timeouts on every subsequent
# subject, purely from losing shared filesystem I/O bandwidth to its
# neighbors -- moving the identical work to a genuinely idle node fixed it
# immediately. Echoes nothing and always exits 0: prints the chosen
# hostname on success, empty string if sinfo is unavailable/returns
# nothing usable, so a caller can safely do
# `#SBATCH --nodelist=${node}` only when non-empty and fall through to
# normal scheduling otherwise -- this must never block a finish job
# submission on sinfo being flaky.
pick_idle_node() {
    local partition="$1" probe_dir="${2:-}" node v
    local -a clean=()
    # Only nodes that can take work: a drained node looks "least loaded"
    # (nothing runs on it) and pinning to it left every finish job pending
    # with ReqNodeNotAvail forever (IT010131, 2026-10-23).
    # A node with a broken /cl_tmp mount looks just as idle (jobs die on it in
    # seconds), so probe_dir must be readable there (IT010133/136, 2026-12-19).
    # SLURM_* is stripped: inside a job, srun would make a step of the current
    # allocation, which cannot reach another node.
    for v in $(compgen -e | grep '^SLURM_'); do clean+=(-u "$v"); done
    for node in $(sinfo -p "$partition" -N --noheader --format="%N %C %t" 2>/dev/null \
        | awk -v skip=",${SBATCH_EXCLUDE:-}," '$3 ~ /^(idle|mix|alloc)$/ && !index(skip, ","$1",") {split($2,c,"/"); alloc=c[1]; total=c[4]; if (total+0>0) print alloc/total, $1}' \
        | sort -n \
        | head -5 \
        | awk '{print $2}'); do
        if [[ -z "$probe_dir" ]] || env "${clean[@]}" srun --partition="$partition" --nodelist="$node" \
            --immediate=30 --time=1 --mem=100M ls -d "$probe_dir" </dev/null >/dev/null 2>&1; then
            echo "$node"
            return 0
        fi
    done
    return 0
}

# Submit a follow-up array+finish job pair that runs FreeSurfer's
# segment_subregions (thalamus / hippo-amygdala / brainstem subfields,
# https://surfer.nmr.mgh.harvard.edu/fswiki/SubregionSegmentation) against
# an already-completed recon-all output tree, once the main finish job for
# this dataset has safely committed+pushed. Purely post-processing: reads
# no BIDS input, writes new derivative files into subject/timepoint
# directories the main run already produced in output_clone. Only called
# when config .subregion_segmentation.enabled is true (see resolve_config).
submit_subregion_segmentation() {
    local ds="$1" output_clone="$2" main_finish_job_id="$3" commit_prefix="$4"

    [[ ${#SUBREGION_STRUCTURES[@]} -gt 0 ]] || { warn "[$ds] Subregion segmentation enabled but no structures selected -- skipping"; return 0; }

    local timepoint_list="${SUBJ_LISTS_DIR}/${ds}_subregion_timepoints_${SUBREGION_MODE}.txt"

    log "[$ds] Building subregion segmentation timepoint list (${SUBREGION_MODE})..."
    if [[ "$SUBREGION_MODE" == "cross" ]]; then
        # Cross-sectional timepoint dirs: sub-XXX_ses-YYY, excluding
        # longitudinal (.long.) output dirs.
        run bash -c "ls -d '${output_clone}'/sub-*_ses-*/ 2>/dev/null \
            | xargs -n1 basename \
            | grep -v '\.long\.' \
            | sort > '${timepoint_list}'"
        if [[ ${#SUBREGION_SESSIONS[@]} -gt 0 ]]; then
            local session_pattern
            session_pattern=$(printf '_ses-%s$|' "${SUBREGION_SESSIONS[@]}")
            session_pattern="${session_pattern%|}"
            run bash -c "grep -E '${session_pattern}' '${timepoint_list}' > '${timepoint_list}.filtered' && mv '${timepoint_list}.filtered' '${timepoint_list}'"
        fi
    else
        # Longitudinal base dirs: sub-XXX (no _ses- suffix, not a .long.
        # dir) that actually have a base-tps file -- confirms it's a real
        # FreeSurfer -base template, not e.g. a lone single-session
        # subject processed without the longitudinal steps. segment_subregions
        # --long-base processes every timepoint listed in base-tps in one
        # call, so there's no per-session filtering here (SUBREGION_SESSIONS
        # is ignored in this mode).
        run bash -c "for d in '${output_clone}'/sub-*/; do \
                b=\$(basename \"\$d\"); \
                case \"\$b\" in *_ses-*|*.long.*) continue ;; esac; \
                [[ -f \"\${d}base-tps\" ]] && echo \"\$b\"; \
            done | sort > '${timepoint_list}'"
    fi

    local n_timepoints
    n_timepoints=$(wc -l < "$timepoint_list" | tr -d ' ')
    if [[ "$n_timepoints" -eq 0 ]]; then
        warn "[$ds] No ${SUBREGION_MODE} timepoints found for subregion segmentation -- skipping"
        return 0
    fi

    # Split into batches of BATCH_SIZE, same knob/behavior as the main
    # recon-all array (see resolve_config) -- a large subregion run hits the
    # exact same slow-NFS-touch-file problem as the main array (confirmed
    # real incident: dataset 134's single unbatched 117-timepoint schedule
    # took hours just unlocking touch files before it could even sbatch),
    # and datalad-slurm's `-o .` conflict rule means later batches can't be
    # pre-declared up front either -- see schedule_one_batch's header comment
    # for why chaining from each batch's own finish job is required instead.
    if [[ "$BATCH_SIZE" -gt 0 && "$BATCH_SIZE" -lt "$n_timepoints" ]]; then
        local batch01_file
        batch01_file=$(_subregion_batch_timepoint_list "$ds" 1)
        if [[ -f "$batch01_file" ]] && $RESUME; then
            log "[$ds] Subregion batch timepoint lists exist, skipping re-split (--resume)"
        else
            log "[$ds] Splitting ${n_timepoints} subregion timepoints into batches of ${BATCH_SIZE}..."
            local batch_prefix="${SUBJ_LISTS_DIR}/${ds}_subregion_timepoints_${SUBREGION_MODE}_batch"
            bash -c "awk -v n='${BATCH_SIZE}' -v pre='${batch_prefix}' '{b=int((NR-1)/n)+1; fn=sprintf(\"%s%02d.txt\", pre, b); print > fn}' '${timepoint_list}'" \
                || { warn "[$ds] Failed to split subregion timepoint list into batches"; return 1; }
        fi

        local next_timepoint_list
        next_timepoint_list=$(_subregion_batch_timepoint_list "$ds" 2)
        [[ -f "$next_timepoint_list" ]] || next_timepoint_list=""

        schedule_one_subregion_batch "$ds" "$output_clone" "$batch01_file" "$main_finish_job_id" \
            "$commit_prefix" 1 "$next_timepoint_list" "$SUBREGION_SUBMISSION_LOG"
    else
        schedule_one_subregion_batch "$ds" "$output_clone" "$timepoint_list" "$main_finish_job_id" \
            "$commit_prefix" "" "" "$SUBREGION_SUBMISSION_LOG"
    fi
}

# Schedule one subregion segmentation array+concat+finish job trio for a
# batch of timepoints (or, when batch_idx is empty, every timepoint in one
# shot -- the pre-batching behavior). Mirrors schedule_one_batch's chaining
# pattern: once THIS batch's finish job has committed + pushed + verified, it
# invokes `submit_bids_cohort.sh _continue-subregion-batch` for the next
# batch, if any -- see schedule_one_batch's own header comment for why this
# can't just be pre-scheduled up front with SBATCH --dependency.
schedule_one_subregion_batch() {
    local ds="$1" output_clone="$2" timepoint_list="$3" main_finish_job_id="$4" \
          commit_prefix="$5" batch_idx="$6" next_timepoint_list="$7" submission_log="$8"

    local n_timepoints
    n_timepoints=$(wc -l < "$timepoint_list" | tr -d ' ')
    if [[ "$n_timepoints" -eq 0 ]]; then
        warn "[$ds] Subregion batch timepoint list is empty: ${timepoint_list}"
        return 1
    fi

    local batch_label="" job_name_suffix=""
    if [[ -n "$batch_idx" ]]; then
        batch_label=" (batch ${batch_idx})"
        job_name_suffix="_batch$(printf '%02d' "$batch_idx")"
    fi
    local has_next=false
    [[ -n "$next_timepoint_list" ]] && has_next=true

    log "[$ds] ${n_timepoints} ${SUBREGION_MODE} timepoint(s)${batch_label} for subregion segmentation: ${SUBREGION_STRUCTURES[*]}"

    local scripts_dir="$(dirname "$(realpath "$CONFIG")")/generated"
    local subregion_array_script="${scripts_dir}/${ds}_bids_subregions_${SUBREGION_MODE}${job_name_suffix}.sh"

    # main_finish_job_id is empty both when called from cmd_submit_subregions
    # (running against an already-finished cohort, no fresh main array to
    # wait on) and for every batch after the first (chained from the
    # previous batch's own finish job instead) -- in either case the array
    # can start right away.
    local dependency_desc="no dependency (runs immediately)"
    [[ -n "$main_finish_job_id" ]] && dependency_desc="depending on finish job ${main_finish_job_id}"

    if $DRY_RUN; then
        echo "[DRY-RUN] Generate+schedule subregion array${batch_label} (${SUBREGION_STRUCTURES[*]}, ${SUBREGION_MODE}) for ${n_timepoints} timepoint(s), ${dependency_desc}"
        echo "[DRY-RUN]   then sbatch a dependent finish job: annex_cohort_finish.sh (commit + push + verify per timepoint)"
        $has_next && echo "[DRY-RUN]   finish job would then chain subregion batch $((batch_idx + 1)) from ${next_timepoint_list}"
        return 0
    fi

    local -a dependency_args=()
    [[ -n "$main_finish_job_id" ]] && dependency_args=(--dependency "afterany:${main_finish_job_id}")

    run python3 "${SCRIPT_DIR}/hpc_datalad_runner.py" \
        --config "$CONFIG" \
        --subregion-mode \
        --dataset-id "$ds" \
        --timepoint-list "$timepoint_list" \
        --structures "${SUBREGION_STRUCTURES[@]}" \
        --seg-mode "$SUBREGION_MODE" \
        "${dependency_args[@]}" \
        --output "$subregion_array_script" \
        || { warn "[$ds] Subregion segmentation script generation failed${batch_label}"; return 1; }

    mkdir -p "${LOG_DIR_BASE}/${ds}" "${output_clone}/.slurm_logs/${ds}"

    # Unlock only this batch's own timepoints (plus subregion_results/, the
    # concat job's cross-subject output dir -- see this function's own header
    # comment on why that needs covering too), never the whole dataset.
    # segment_subregions writes only inside each timepoint's own SUBJECTS_DIR
    # entry (confirmed against hpc_datalad_runner.py's
    # SubregionSegmentationScriptGenerator: no dataset-root report files the
    # way mriqc/fMRIPrep write), so no --root-files here. Unlocking ~10
    # directories instead of the whole ~142K-file tree turns the vulnerable
    # "unlocked with no job to re-annex it if this gets killed" window from
    # hours into seconds -- confirmed real incident (2026-09-07/08,
    # 134_subregions): three separate whole-dataset unlock attempts each
    # failed differently (dropped session, stale SSH hang, then the recovery
    # lock job itself timing out at 8h) before ever reaching sbatch. Prints
    # the job id; see annex_schedule_batch in lib_annex_paths.sh.
    local subregion_job_id
    subregion_job_id=$(annex_schedule_batch "$output_clone" "$timepoint_list" "$subregion_array_script" \
        --extra "subregion_results") \
        || { warn "[$ds] Scheduling the subregion array failed${batch_label}"; return 1; }
    log "[$ds] Scheduled subregion segmentation array job ${subregion_job_id}${batch_label} (${n_timepoints} timepoints, ${dependency_desc})"

    # Concatenate per-timepoint volume outputs into cohort-wide CSVs
    # (https://surfer.nmr.mgh.harvard.edu/fswiki/ConcatenateSubregionsResults)
    # once the array finishes -- reimplemented in concat_subregion_results.py
    # rather than calling FreeSurfer's own ConcatenateSubregionsResults.sh,
    # which expects <subject>/stats/<file>.stats with a header line;
    # segment_subregions (the tool this pipeline actually runs) writes plain
    # "label value" files with no header straight into <subject>/mri/, so
    # that script finds nothing against this tool's real output (confirmed
    # against the FS 8.2 image's own source). A plain (non-array) sbatch job
    # that needs no unlock of its own: subregion_results/ is already in the
    # array's unlock scope above, and the finish job below commits it via
    # --extra "subregion_results". Writes into output_clone/subregion_results/,
    # kept in the dataset next to the raw per-subject output.
    local results_dir="${output_clone}/subregion_results"
    local concat_script="${scripts_dir}/${ds}_bids_subregions_${SUBREGION_MODE}${job_name_suffix}_concat.sh"
    cat > "$concat_script" <<EOF
#!/bin/bash
#SBATCH --job-name=concat_${ds}_subregions${job_name_suffix}
#SBATCH --dependency=afterany:${subregion_job_id}
#SBATCH --partition=$(cfg '.hpc.partition')
#SBATCH --time=00:30:00
#SBATCH --mem=2G
#SBATCH --cpus-per-task=1
#SBATCH --output=${LOG_DIR_BASE}/${ds}/concat-subregions-%j.out
#SBATCH --error=${LOG_DIR_BASE}/${ds}/concat-subregions-%j.err
set -euo pipefail
python3 "${SCRIPT_DIR}/concat_subregion_results.py" \\
    --subjects-dir "${output_clone}" \\
    --mode "${SUBREGION_MODE}" \\
    --structures ${SUBREGION_STRUCTURES[*]} \\
    --timepoint-list "${timepoint_list}" \\
    --results-dir "${results_dir}"
EOF
    chmod +x "$concat_script"

    local concat_job_id
    concat_job_id=$(sbatch "$concat_script" 2>&1 | grep -oP '\d+$') \
        || { warn "[$ds] Failed to submit dependent concat job${batch_label}"; return 1; }
    log "[$ds] Submitted subregion concat job ${concat_job_id}${batch_label} (runs after ${subregion_job_id} completes, writes to ${results_dir})"

    # Chain a finish job for the subregion output -- same pattern as the
    # main finish job in cmd_submit (one commit + push covering the whole
    # subregion array AND the concatenated results, once both complete).
    local module_load_line=""
    if [[ ${#HPC_MODULES[@]} -gt 0 ]]; then
        module_load_line="module load ${HPC_MODULES[*]}"
    fi
    local notify_email mail_lines=""
    notify_email="$(cfg '.hpc.notify_email // ""')"
    if [[ -n "$notify_email" ]]; then
        mail_lines="#SBATCH --mail-user=${notify_email}
#SBATCH --mail-type=END,FAIL"
    fi

    local finish_node finish_node_line=""
    finish_node="$(pick_idle_node "$(cfg '.hpc.partition')" "$output_clone")"
    [[ -n "$finish_node" ]] && finish_node_line="#SBATCH --nodelist=${finish_node}"

    local continue_block=""
    if $has_next; then
        continue_block="
# This subregion batch's outputs are committed, pushed and verified above, so
# the next subregion batch's unlock can go ahead. Chained from here rather
# than pre-scheduled up front; see schedule_one_batch()'s header comment in
# submit_bids_cohort.sh for why.
bash \"${REPO_DIR}/scripts/submit_bids_cohort.sh\" _continue-subregion-batch \\
    --config \"${CONFIG}\" -d \"${ds}\" --batch-idx $((batch_idx + 1)) \\
    --submission-log \"${submission_log}\" --commit-prefix \"${commit_prefix}\""
    fi

    local subregion_finish_script="${scripts_dir}/${ds}_bids_subregions_${SUBREGION_MODE}${job_name_suffix}_finish.sh"
    cat > "$subregion_finish_script" <<EOF
#!/bin/bash
#SBATCH --job-name=finish_${ds}_subregions${job_name_suffix}
#SBATCH --dependency=afterany:${concat_job_id}
#SBATCH --partition=$(cfg '.hpc.partition')
${finish_node_line}
# 3h was not enough: job 5505212 (a 3-subject retry finish) exceeded it
# mid-\`datalad save\` with no output at all, leaving the array's outputs
# staged but uncommitted (see the datalad-slurm known-bug comment below).
#SBATCH --time=12:00:00
# 2G was not enough either -- see the matching comment on the main finish
# job template in cmd_submit (job 5692339, real OOM kill, 2026-09-16).
#SBATCH --mem=8G
# 4, not 1: incremental_datalad_save.sh below runs annex hashing with -J 4
# parallel jobs, so the finish job needs the cpus for that to actually help.
#SBATCH --cpus-per-task=4
#SBATCH --output=${LOG_DIR_BASE}/${ds}/finish-subregions-%j.out
#SBATCH --error=${LOG_DIR_BASE}/${ds}/finish-subregions-%j.err
${mail_lines}
set -euo pipefail
${module_load_line}
# See the matching comment on the main finish job template in cmd_submit
# for what this best-effort ntfy push covers and why it's non-fatal.
_notify_failure() {
    echo "subregion finish job for ${ds}${batch_label} failed at line \$LINENO" >&2
    "${REPO_DIR}/scripts/notify_ntfy.sh" "Cohort finish FAILED: ${ds} (subregions)" \
        "subregion finish job \$SLURM_JOB_ID for ${ds}${batch_label} (concat job ${concat_job_id}) failed at line \$LINENO on \$(hostname) -- see ${LOG_DIR_BASE}/${ds}/finish-subregions-\$SLURM_JOB_ID.err" \
        high x >/dev/null 2>&1 || true
}
trap _notify_failure ERR
export PATH="${REPO_DIR}/.datalad-slurm-venv/bin:\$PATH"
cd "${output_clone}"
# Commit + push through annex-slurm -- see the matching comment on the main
# finish job template in schedule_one_batch for why never \`slurm-finish\`,
# \`datalad save\` or \`git status\`. The scope is this batch's own timepoints
# plus subregion_results/ (the concat job's cross-subject output). Like the
# main finish job it is dependency-chained with "afterany", so a TIMEOUT'd
# concat/array element's partial output is committed rather than abandoned,
# and it only exits 0 once a re-scan finds nothing left unannexed.
"${REPO_DIR}/scripts/annex_cohort_finish.sh" -d "${output_clone}" -s "${timepoint_list}" \\
    -m "${commit_prefix}Subregion segmentation job ${subregion_job_id} for ${ds}${batch_label}" \\
    --extra "subregion_results" --extra ".slurm_logs/${ds}"
${continue_block}
EOF
    chmod +x "$subregion_finish_script"

    local subregion_finish_job_id
    subregion_finish_job_id=$(sbatch "$subregion_finish_script" 2>&1 | grep -oP '\d+$') \
        || { warn "[$ds] Failed to submit dependent subregion finish job${batch_label}"; return 1; }

    mkdir -p "$(dirname "$submission_log")"
    echo "${ds} ${subregion_job_id} ${n_timepoints} ${subregion_finish_job_id} ${batch_idx:--}" >> "$submission_log"
    log "[$ds] Submitted subregion finish job ${subregion_finish_job_id}${batch_label} (runs after ${concat_job_id} completes)"
}

# ── Phase 1: setup ────────────────────────────────────────────────────────────
cmd_setup() {
    check_todos
    resolve_config

    local mkdir_targets=("$SUBJ_LISTS_DIR")
    [[ -n "$SHARED_INPUT_BASE" ]] && mkdir_targets+=("$SHARED_INPUT_BASE")
    [[ -n "$SHARED_OUTPUT_BASE" ]] && mkdir_targets+=("$SHARED_OUTPUT_BASE")
    mkdir -p "${mkdir_targets[@]}"

    log "Setting up ${#DATASETS[@]} dataset(s)..."
    local failed=0

    for DS in "${DATASETS[@]}"; do
        local input_url="${INPUT_URL_TPL/\{dataset_id\}/$DS}"
        resolve_input_clone "$DS"
        local input_clone="$INPUT_CLONE"
        local output_url="${OUTPUT_URL_TPL/\{dataset_id\}/$DS}"
        resolve_output_clone "$DS"
        local output_clone="$OUTPUT_CLONE"
        # "Setup done" for the GUI. Removed first, so a failed re-run cannot
        # leave an earlier run's marker behind.
        local done_marker="${output_clone}/.git/prism_setup_done"
        run rm -f "$done_marker"

        log "[$DS] --- setup ---"

        # 1. Clone input dataset
        if [[ -d "${input_clone}/.datalad" ]]; then
            log "[$DS] Input already cloned at ${input_clone}"
        else
            log "[$DS] Cloning input from ${input_url}"
            run datalad clone "$input_url" "$input_clone" \
                || { warn "[$DS] Input clone failed – skipping"; failed=$((failed + 1)); continue; }
        fi

        # 1a. Clone extra input datasets (extra_inputs.py), next to the main one
        local ex_name ex_url ex_clone ex_failed=false
        while IFS=$'\t' read -r ex_name ex_url ex_clone _; do
            [[ -n "$ex_name" ]] || continue
            if [[ -d "${ex_clone}/.datalad" ]]; then
                log "[$DS] Extra input '${ex_name}' already cloned at ${ex_clone}"
            else
                log "[$DS] Cloning extra input '${ex_name}' from ${ex_url}"
                run datalad clone "$ex_url" "$ex_clone" \
                    || { warn "[$DS] Extra input '${ex_name}' clone failed – skipping"; ex_failed=true; break; }
            fi
        done < <(python3 "${SCRIPT_DIR}/extra_inputs.py" list "$CONFIG" "$DS")
        if $ex_failed; then failed=$((failed + 1)); continue; fi

        # 2. Create output dataset on DataLad server (requires SSH access)
        #    The server-side path must exist; adjust the remote command for your setup.
        #    Example assumes 'datalad create' on server via SSH; skip if already done.
        #    NOTE: this creates a *plain* dataset, not a real RIA-store layout, so
        #    output_url_template must use ssh:// (plain git+annex over ssh), not
        #    ria+ssh:// -- the latter requires a proper RIA store and will fail
        #    with "RIA URI not recognized" against a plain `datalad create`.
        local server_path
        case "$output_url" in
            ssh://*)     server_path="${output_url#ssh://}" ;;
            ria+ssh://*) server_path="${output_url#ria+ssh://}" ;;
            *) die "[$DS] output_url_template must start with ssh:// (or ria+ssh:// for a real RIA store): $output_url" ;;
        esac
        local ssh_host="${server_path%%/*}"
        local remote_path="/${server_path#*/}"
        # The parent is the STUDY dataset: <study> in <study>/derivatives/<app>
        # of the output URL. Not the input dataset -- for qsirecon/xcp_d that is
        # itself a derivative (qsiprep/fmriprep output), and registering there
        # nests the output inside the wrong repo. Input URL is only the
        # fallback for an output path that isn't under derivatives/.
        # The folder registered there is the URL's, which may differ from app_name.
        local reg_host reg_path reg_app="$APP_NAME"
        if [[ "$remote_path" == */derivatives/* ]]; then
            reg_host="$ssh_host"
            reg_path="${remote_path%/derivatives/*}"
            reg_app="${remote_path##*/derivatives/}"
            reg_app="${reg_app%/}"
        elif [[ "$input_url" == ssh://* ]]; then
            local input_server_path="${input_url#ssh://}"
            reg_host="${input_server_path%%/*}"
            reg_path="/${input_server_path#*/}"
        else
            reg_host="${input_url%%:*}"
            reg_path="${input_url#*:}"
        fi
        # Look before writing: a bad server or study repo skips this dataset
        # with nothing changed there. ssh_host too when it is another machine.
        local check_host precheck_failed=false
        for check_host in "$reg_host" "$ssh_host"; do
            run ssh "$check_host" bash -s -- "$reg_path" "$REMOTE_BIN" \
                < "${SCRIPT_DIR}/setup_precheck_remote.sh" || { precheck_failed=true; break; }
            [[ "$ssh_host" != "$reg_host" ]] || break
        done
        if $precheck_failed; then
            warn "[$DS] Server precheck failed – skipping"; failed=$((failed + 1)); continue
        fi

        log "[$DS] Creating output dataset on DataLad server..."
        local remote_path_prefix=""
        [[ -n "$REMOTE_BIN" ]] && remote_path_prefix="export PATH='${REMOTE_BIN}':\$PATH; "
        # Fatal: an existing dataset makes this succeed (test -d), so a failure
        # is real -- and carrying on would run the steps below against a
        # directory that is not a repo, i.e. against the shared STUDY repo
        # (2026-12-17: config written to it, branch left on `derivatives`).
        run ssh "$ssh_host" \
            "${remote_path_prefix}mkdir -p '${remote_path}' && \
             (test -d '${remote_path}/.datalad' || datalad create '${remote_path}')" \
            || { warn "[$DS] Could not create output dataset on server – skipping"; failed=$((failed + 1)); continue; }

        # 2a. Tell the server-side repo to update its checked-out working
        # tree on push instead of rejecting it. Without this, a push is
        # rejected with "remote rejected (branch is currently checked out)"
        # any time someone has that branch checked out server-side -- which
        # happens routinely, since this repo doubles as a browsable working
        # copy people inspect directly (real incident 2026-07-29: exactly
        # this rejection silently blocked a finish job's push against
        # 129/freesurfer). `updateInstead` (git >=2.3) makes both safe at
        # once: the push succeeds AND the working tree it left checked out
        # updates to match, so anyone browsing it also always sees current
        # data. Idempotent (a plain `git config` overwrite), run
        # unconditionally like the `gc.auto 0` fix below so it also
        # retroactively covers datasets set up before this fix existed --
        # except this one lives server-side, so it needs its own ssh call.
        run ssh "$ssh_host" \
            "git -C '${remote_path}' config receive.denyCurrentBranch updateInstead" \
            || { warn "[$DS] Could not set receive.denyCurrentBranch=updateInstead on server repo – skipping"; failed=$((failed + 1)); continue; }

        # 2b. Register the output dataset as a subdataset of the study dataset
        #    on the server, on its "derivatives" branch only, so a plain clone
        #    of the study keeps showing raw BIDS data -- the derivatives link is
        #    opt-in via `git checkout derivatives`. Colleagues work in that
        #    repo: the commit is built from git objects and the branch moved
        #    with a compare-and-swap; worktree, index and HEAD are never touched.
        run ssh "$reg_host" bash -s -- "$reg_path" "$reg_app" "$REMOTE_BIN" <<'REMOTE_SCRIPT' \
            || { warn "[$DS] Could not register derivatives/${reg_app} on the study dataset – skipping"; failed=$((failed + 1)); continue; }
set -eo pipefail
cd "$1"
app_path="derivatives/$2"
[[ -z "${3:-}" ]] || export PATH="$3:$PATH"
ref=refs/heads/derivatives
fail() { echo "Study repo $PWD: $1" >&2; exit 1; }
if [[ "$(git rev-parse --show-toplevel 2>/dev/null)" != "$(pwd -P)" ]]; then
    echo "Note: $PWD is not a git repository of its own; registration skipped"
    exit 0
fi

# graft <tree> <path> <"mode type sha">: print <tree> with <path> set to that entry.
graft() {
    local name="${2%%/*}" entry="$3" rest
    if [[ "$2" == */* ]]; then
        entry=$(git ls-tree "$1" -- "$name") || return 1
        entry="${entry%%$'\t'*}"
        [[ "${entry:=040000 tree $empty}" == "040000 tree "* ]] || return 1
        entry=$(graft "${entry##* }" "${2#*/}" "$3") || return 1
        entry="040000 tree $entry"
    fi
    rest=$(git ls-tree "$1" | awk -F'\t' -v name="$name" '$2 != name') || return 1
    printf '%s%s\t%s\n' "${rest:+$rest$'\n'}" "$entry" "$name" | git mktree
}
gitmodules=$(mktemp)
trap 'rm -f "$gitmodules"' EXIT

for _ in 1 2 3 4 5; do
    old=$(git rev-parse -q --verify "$ref^{commit}") || old=""
    base=$(git rev-parse --verify "${old:-HEAD}^{commit}")
    : > "$gitmodules"
    entry=$(git ls-tree "$base" -- .gitmodules)
    if [[ -n "$entry" ]]; then
        git cat-file blob "$base:.gitmodules" > "$gitmodules"
    fi
    link=$(git ls-tree "$base" -- "$app_path")
    [[ -z "$link" || "$link" == "160000 "* ]] || fail "$app_path is tracked there as plain files"
    # No grep -q: with pipefail its early exit could read as "not registered".
    if [[ -n "$link" ]] && git config -f "$gitmodules" --get-regexp '\.path$' |
            cut -d' ' -f2- | grep -xF "$app_path" >/dev/null; then
        exit 0
    fi
    [[ "$(git symbolic-ref -q HEAD || true)" != "$ref" ]] ||
        fail "the branch derivatives is checked out; check out its default branch there"
    head=$(cd "$app_path" && [[ "$(git rev-parse --show-toplevel)" == "$(pwd -P)" ]] &&
        git rev-parse -q --verify "HEAD^{commit}") || fail "$app_path is not a repository with a commit"
    git config -f "$gitmodules" "submodule.$app_path.path" "$app_path"
    git config -f "$gitmodules" "submodule.$app_path.url" "./$app_path"
    blob=$(git hash-object -w --stdin < "$gitmodules")
    empty=$(git mktree </dev/null)
    tree=$(graft "$base" .gitmodules "100644 blob $blob")
    tree=$(graft "$tree" "$app_path" "160000 commit $head")
    new=$(git commit-tree "$tree" -p "$base" -m "Register $2 derivatives subdataset")
    # All zeros: the branch must not exist yet.
    if git update-ref "$ref" "$new" "${old:-$(printf '%040d' 0)}"; then exit 0; fi
done
fail "could not move the branch derivatives (someone else keeps changing it, or it is locked)"
REMOTE_SCRIPT

        # 3. Clone output to shared HPC location (for cheap per-job clones)
        if [[ -d "${output_clone}/.datalad" ]]; then
            log "[$DS] Output already cloned at ${output_clone}"
        else
            log "[$DS] Cloning output from ${output_url}"
            run mkdir -p "$(dirname "$output_clone")"
            run datalad clone "$output_url" "$output_clone" \
                || { warn "[$DS] Output clone failed – skipping"; failed=$((failed + 1)); continue; }
        fi

        # 3a. Disable git's automatic gc on this clone. A cohort's finish
        # job adds thousands of new small files in one batch (e.g. a
        # 150-subject run easily produces tens of thousands of new
        # git-annex objects) -- past git's default 6700-loose-object
        # threshold, `git gc --auto` fires on nearly every add/commit
        # during that batch, and each attempt repacks the *whole*,
        # ever-growing history. Confirmed real incident: a subregion-
        # segmentation finish job for a 150-subject FreeSurfer cohort was
        # on pace to take ~30 hours (vs. its 3-hour SBATCH limit) at
        # ~7 min/timepoint, 96% sustained CPU, entirely from this --
        # unrelated to data volume (only ~283MB of actual new content).
        # Idempotent and safe to re-run against an already-set clone; run
        # unconditionally (not just on first clone) so it also retroactively
        # covers datasets set up before this fix existed.
        run git -C "$output_clone" config gc.auto 0

        # 3b. Work on a local "derivatives" branch, not the remote's checked-out
        #    master. Every BIDS app run through this script pushes here so we
        #    never hit "remote rejected (branch is currently checked out)" --
        #    git only guards the branch that's actually checked out server-side,
        #    so a same-named local branch pushes cleanly with no special-casing.
        #    Merge derivatives -> master later, whenever convenient.
        if git -C "$output_clone" show-ref --verify --quiet refs/heads/derivatives; then
            run git -C "$output_clone" checkout derivatives
        else
            run git -C "$output_clone" checkout -b derivatives
        fi

        $DRY_RUN || printf '%s\n%s\n' "$(date +%F)" "$output_url" > "$done_marker"
        log "[$DS] Setup complete"
    done

    log "Setup finished. Failures: ${failed}/${#DATASETS[@]}"
    [[ $failed -eq 0 ]] || { warn "Re-run with -d DATASET_ID for failed datasets"; return 1; }
}

# ── Phase 2: submit ───────────────────────────────────────────────────────────

# Brings every extra input (extra_inputs.py) up to date and fetches this
# cohort's content, through run_prefetch like the main input (never on the
# login node). Freshness happens here, at submit time, rather than in setup:
# a clone updated weeks ago would hand QSIRecon a stale fMRIPrep state.
# Paths the `get` patterns name that don't exist (e.g. no FreeSurfer output
# for an anat-less subject) are a warning, not a failure.
# Opt-in (datalad.update_input): when the main input is itself a derivative
# dataset that grows (qsirecon on qsiprep output, xcp_d on fmriprep output), a
# clone from setup time is stale. Runs through run_prefetch, so never on the
# login node. Must precede subject-list discovery, which reads this clone.
update_main_input() {
    local ds="$1" input_clone="$2"
    [[ "$UPDATE_INPUT" == "true" || -n "$INPUT_BRANCH" ]] || return 0
    [[ -d "${input_clone}/.datalad" ]] || return 0
    PREFETCH_LOG_DIR="${LOG_DIR_BASE}/${ds}"
    mkdir -p "$PREFETCH_LOG_DIR" 2>/dev/null || true
    log "[$ds] Updating main input clone..."
    run run_prefetch "${ds}_input" "cd '${input_clone}' && $(checkout_branch_cmd "$INPUT_BRANCH")'$(prefetch_datalad_bin)' update --how merge" \
        || { warn "[$ds] Update of main input failed"; return 1; }
}

filter_extra_inputs() {
    local name url clone branch
    # The filter asks the clone which subjects exist, so update it first: a
    # stale one silently drops new subjects from the list (2026-11-29).
    PREFETCH_LOG_DIR="${LOG_DIR_BASE}/${1}"
    mkdir -p "$PREFETCH_LOG_DIR" 2>/dev/null || true
    while IFS=$'\t' read -r name url clone branch; do
        [[ -n "$name" ]] || continue
        # </dev/null: srun would otherwise swallow the rest of the list.
        run run_prefetch "${1}_${name}" "cd '${clone}' && $(checkout_branch_cmd "$branch")'$(prefetch_datalad_bin)' update --how merge" </dev/null \
            || { warn "[$1] Update of extra input '${name}' failed"; return 1; }
    done < <(python3 "${SCRIPT_DIR}/extra_inputs.py" list "$CONFIG" "$1")
    python3 "${SCRIPT_DIR}/extra_inputs.py" filter "$CONFIG" "$1" "$2" \
        || { warn "[$1] No subject exists in every extra input -- skipping"; return 1; }
}

prefetch_extra_inputs() {
    local ds="$1" subj_list="$2" name url clone branch
    PREFETCH_LOG_DIR="${LOG_DIR_BASE}/${ds}"
    mkdir -p "$PREFETCH_LOG_DIR" 2>/dev/null || true
    local -a subj_ids
    mapfile -t subj_ids < "$subj_list"
    local subj_targets="" s
    for s in "${subj_ids[@]}"; do subj_targets+="$(printf '%q ' "${s}/")"; done

    while IFS=$'\t' read -r name url clone branch; do
        [[ -n "$name" ]] || continue
        log "[$ds] Updating + prefetching extra input '${name}'..."
        # Install the subject subdatasets (no content) first so nested get
        # paths exist on disk before they are checked below.
        run run_prefetch "${ds}_${name}" "cd '${clone}' && $(checkout_branch_cmd "$branch")'$(prefetch_datalad_bin)' update --how merge && '$(prefetch_datalad_bin)' get -n -r --recursion-limit 1 ${subj_targets}" \
            || { warn "[$ds] Update of extra input '${name}' failed"; return 1; }
        local -a targets
        mapfile -t targets < <(python3 "${SCRIPT_DIR}/extra_inputs.py" targets "$CONFIG" "$ds" "$name" "$subj_list")
        if [[ ${#targets[@]} -eq 0 ]]; then
            warn "[$ds] Nothing to fetch from extra input '${name}'"; return 1
        fi
        run run_prefetch "${ds}_${name}" "cd '${clone}' && '$(prefetch_datalad_bin)' get $(printf '%q ' "${targets[@]}")" \
            || { warn "[$ds] Prefetch of extra input '${name}' failed"; return 1; }
    done < <(python3 "${SCRIPT_DIR}/extra_inputs.py" list "$CONFIG" "$ds")
}

# Prefetches (`datalad get`) only the subjects in $subj_list -- not the
# whole dataset -- since array tasks no longer call `datalad get`
# themselves (datalad-slurm keeps all git/annex operations outside the
# job). git-annex's own parallel transfer workers can transiently race on
# the same lock ("transfer already in progress, or unable to take transfer
# lock") under heavy concurrency across many subjects -- confirmed against
# a real 150-subject dataset: a second `datalad get` cleared 27 such
# errors with zero new failures. Retrying is safe/idempotent
# (already-fetched content just reports "notneeded"), so retry a few times
# before actually giving up -- a real, unrecoverable problem (bad URL,
# missing permissions, etc) will still fail all 3 attempts and surface the
# same way as before.
#
# Scoped by BIDS datatype (anat/func/dwi/...) whenever the app profile
# (scripts/app_profiles.py) declares one via required_datatypes -- e.g. a
# FreeSurfer/FastSurfer/CAT12 cohort only reads anat, so there's no reason
# to pull other subjects' dwi/func data onto shared scratch. Apps with no
# declared (or unrecognized) profile fall back to the previous
# whole-subject-directory behavior, since guessing wrong here means a real
# run failing on missing input.
prefetch_cohort_subjects() {
    local ds="$1" input_clone="$2" subj_list="$3" app_name="${4:-}"
    local -a subj_ids
    mapfile -t subj_ids < "$subj_list"
    if [[ ${#subj_ids[@]} -eq 0 ]]; then
        warn "[$ds] Subject list is empty -- nothing to prefetch"
        return 1
    fi

    local -a datatypes=()
    if [[ -n "$app_name" ]]; then
        mapfile -t datatypes < <(python3 "${SCRIPT_DIR}/app_profiles.py" --required-datatypes "$app_name" 2>/dev/null)
    fi

    # Where run_prefetch's dispatched job writes its SBATCH --output. Must
    # live under /cl_tmp with the rest of the cohort logs, never /usr/people
    # (CLAUDE.md: the home filesystem has no quota for this).
    PREFETCH_LOG_DIR="${LOG_DIR_BASE}/${ds}"
    mkdir -p "$PREFETCH_LOG_DIR" 2>/dev/null || true

    local subj_targets=""
    local s
    for s in "${subj_ids[@]}"; do
        subj_targets+="'${s}/' "
    done

    local -a targets_arr=()
    if [[ ${#datatypes[@]} -eq 0 ]]; then
        log "[$ds] Prefetching ${#subj_ids[@]} subject(s) (no datatype restriction for app '${app_name:-unknown}')..."
        for s in "${subj_ids[@]}"; do
            targets_arr+=("${s}/")
        done
    else
        log "[$ds] Prefetching ${#subj_ids[@]} subject(s), scoped to datatype(s) ${datatypes[*]} (per '${app_name}' app profile)..."
        # The datatype subdirectories below don't exist on disk at all until
        # each subject's own subdataset is installed (this dataset is one
        # subdataset per subject) -- install (`-n`/--no-data) the subject
        # subdatasets first, without fetching any file content yet, so the
        # glob below (against the real filesystem, not a pattern string
        # handed to a nested shell) has a real directory tree to match.
        local install_ok=false
        for attempt in 1 2 3; do
            if run bash -c "cd '${input_clone}' && datalad get -n -r --recursion-limit 1 ${subj_targets} 2>/dev/null"; then
                install_ok=true
                break
            fi
            if [[ $attempt -lt 3 ]]; then
                warn "[$ds] Subdataset install attempt ${attempt}/3 had failures, retrying..."
                sleep 5
            fi
        done
        if ! $install_ok; then
            warn "[$ds] Subdataset install failed after 3 attempts"
            return 1
        fi

        # Resolve which datatype dirs actually exist right here (not inside
        # a nested `bash -c` string) so only real, existing paths are ever
        # handed to `datalad get` below -- covers both session-level
        # (sub-X/ses-Y/anat) and session-less (sub-X/anat) BIDS layouts.
        # This matters because `datalad get` given a nonexistent literal
        # path doesn't just skip it: it reports that one target
        # "impossible" and exits non-zero even though every other target
        # succeeded, which would make the retry loop below misreport a
        # fully-successful fetch as a failure.
        # `A && B`/`A || B` as a standalone statement aborts the whole
        # script under `set -e` whenever the left side is false (bash
        # treats the compound statement's own exit status as the trigger,
        # not just the last element of a pipeline) -- every conditional
        # below is an explicit if/then specifically to avoid that, since
        # "directory doesn't exist for this subject/datatype combo" and
        # "nullglob was already off" are both expected, non-error outcomes
        # here, not something that should ever abort submission.
        local dt match nullglob_was_off
        nullglob_was_off=1
        if shopt -q nullglob; then
            nullglob_was_off=0
        fi
        shopt -s nullglob
        for s in "${subj_ids[@]}"; do
            for dt in "${datatypes[@]}"; do
                for match in "${input_clone}/${s}"/*/"${dt}" "${input_clone}/${s}/${dt}"; do
                    if [[ -d "$match" ]]; then
                        targets_arr+=("${match#"${input_clone}"/}")
                    fi
                done
            done
        done
        if [[ $nullglob_was_off -eq 1 ]]; then
            shopt -u nullglob
        fi

        if [[ ${#targets_arr[@]} -eq 0 ]]; then
            warn "[$ds] No ${datatypes[*]} data found under these subjects -- nothing to fetch"
            return 1
        fi
    fi

    # BIDS apps refuse a root without dataset_description.json. In a derivative
    # input (qsiprep/fmriprep output) it is an ANNEXED link, dangling until
    # fetched; in a raw dataset it is a plain file and this is a no-op.
    if [[ -e "${input_clone}/dataset_description.json" || -L "${input_clone}/dataset_description.json" ]]; then
        targets_arr+=("dataset_description.json")
    fi

    log "[$ds] Fetching content..."
    local prefetch_ok=false
    for attempt in 1 2 3; do
        # Each target is %q-escaped individually (rather than relying on the
        # naive single-quote wrapping used elsewhere in this file) since
        # targets_arr entries came from real filesystem paths, not
        # hand-built literals.
        # Routed through run_prefetch: this is the transfer that actually
        # moves file content (40 GB for ds004592, 52 GB for ds005339, with
        # git-annex checksumming every byte). On a login node it dispatches
        # to a compute node via `sbatch --wait`, which keeps the ordering
        # guarantee -- content is present before the array is scheduled.
        # The `-n` subdataset install above stays inline deliberately: it
        # transfers no file content, only subdataset metadata.
        if run run_prefetch "${ds}" "cd '${input_clone}' && '$(prefetch_datalad_bin)' get $(printf '%q ' "${targets_arr[@]}")"; then
            prefetch_ok=true
            break
        fi
        if [[ $attempt -lt 3 ]]; then
            warn "[$ds] Prefetch attempt ${attempt}/3 had failures, retrying..."
            sleep 5
        fi
    done
    if ! $prefetch_ok; then
        warn "[$ds] Prefetch failed after 3 attempts"
        return 1
    fi
    return 0
}

# Path a given batch's subject-list file would live at, whether or not it's
# actually been created yet -- callers check -f themselves. batch_idx is
# 1-based, zero-padded to 2 digits (matches the awk splitter in cmd_submit).
# --resume reuses an existing subject list, so it must be re-filtered for image
# input too. If that drops anyone, the batch splits made from the unfiltered
# list are stale: delete them so the normal path re-splits the filtered list.
refilter_resumed_list() {
    local input_clone="$1" subj_list="$2" app_name="$3" before after
    before=$(wc -l < "$subj_list")
    python3 "${SCRIPT_DIR}/filter_subjects_by_input.py" "$input_clone" "$subj_list" "$app_name" || return 1
    after=$(wc -l < "$subj_list")
    [[ "$after" -lt "$before" ]] && rm -f "${subj_list%.txt}"_batch[0-9][0-9].txt
    return 0
}

_batch_subj_list() {
    local ds="$1" subj_list_suffix="$2" batch_idx="$3"
    echo "${SUBJ_LISTS_DIR}/${ds}_subjects${subj_list_suffix}_batch$(printf '%02d' "$batch_idx").txt"
}

# Same idea as _batch_subj_list, for subregion segmentation timepoint lists
# (see schedule_one_subregion_batch below).
_subregion_batch_timepoint_list() {
    local ds="$1" batch_idx="$2"
    echo "${SUBJ_LISTS_DIR}/${ds}_subregion_timepoints_${SUBREGION_MODE}_batch$(printf '%02d' "$batch_idx").txt"
}

# Schedule one array+finish job pair for a batch of subjects (or, when
# batch_idx is empty, today's single whole-cohort array -- everything below
# reduces to the pre-batching behavior byte-for-byte in that case, same
# filenames included).
#
# Batches are NOT pre-scheduled up front with SBATCH --dependency: scheduling
# unlocks the batch's existing output (annex-slurm-schedule), and annex-slurm
# supports strictly sequential batches only -- overlapping ones are out of
# scope in its design (docs/superpowers/specs/2026-09-09-annex-slurm-design.md),
# because a batch's unlock must not race the previous batch's commit.
# (Under the old datalad-slurm flow this was forced by its open-job conflict
# rule instead; the chaining itself is unchanged.)
#
# So this chains itself: once THIS batch's finish job has committed, pushed
# and verified, it invokes `submit_bids_cohort.sh _continue-batch` for the
# next one, if any -- see the "continue_block" below and cmd_continue_batch.
# That only ever runs from inside an already-`sbatch`-dispatched finish job,
# on a real compute node, so it never touches the HPC login-node policy.
#
# Sets _SCHEDULED_ARRAY_JOB_ID / _SCHEDULED_FINISH_JOB_ID on success.
# Returns 1 (with a [WARN]) on failure -- callers decide what that means:
# cmd_submit's loop counts one more failed dataset and continues to the
# next; cmd_continue_batch has no such fallback, so its failure propagates
# (no `||` guard) and fails the finish job that invoked it, surfacing via
# SLURM's own --mail-type=FAIL instead of the chain silently stalling.
schedule_one_batch() {
    local ds="$1" output_clone="$2" subj_list="$3" array_script="$4" \
          finish_script="$5" commit_prefix="$6" batch_idx="$7" \
          next_subj_list="$8" submission_log="$9"

    local n_subjects
    n_subjects=$(wc -l < "$subj_list" | tr -d ' ')
    if [[ "$n_subjects" -eq 0 ]]; then
        warn "[$ds] Batch subject list is empty: ${subj_list}"
        return 1
    fi

    local batch_label="" job_name_suffix=""
    if [[ -n "$batch_idx" ]]; then
        batch_label=" (batch ${batch_idx})"
        job_name_suffix="_batch$(printf '%02d' "$batch_idx")"
    fi
    local has_next=false
    [[ -n "$next_subj_list" ]] && has_next=true

    log "[$ds] ${n_subjects} subjects${batch_label}"

    # Always regenerated, --resume too: an existing script may come from another
    # round sharing this generated/ dir and read that round's subject list.
    log "[$ds] Generating array script${batch_label}..."
    run python3 "${SCRIPT_DIR}/hpc_datalad_runner.py" \
        --config "$CONFIG" \
        --array-mode \
        --dataset-id "$ds" \
        --subject-list "$subj_list" \
        --output "$array_script" \
        || { warn "[$ds] Script generation failed${batch_label}"; return 1; }

    if [[ ! -d "${output_clone}/.datalad" ]]; then
        warn "[$ds] Output not cloned at ${output_clone} – run setup first"
        return 1
    fi

    if $DRY_RUN; then
        echo "[DRY-RUN] (cd ${output_clone} && annex-slurm-schedule <unlock existing output of ${n_subjects} subject(s) + loose root files> -- --parsable ${array_script})"
        echo "[DRY-RUN]   then sbatch a dependent finish job: annex_cohort_finish.sh (commit + push + verify per subject)"
        $has_next && echo "[DRY-RUN]   finish job would then chain batch $((batch_idx + 1)) from ${next_subj_list}"
        _SCHEDULED_ARRAY_JOB_ID="DRY-RUN"
        _SCHEDULED_FINISH_JOB_ID="DRY-RUN"
        return 0
    fi

    # Ensure log dir exists, and pre-create the array job's own SBATCH
    # --output/--error location, which lives *inside* the output dataset (see
    # hpc_datalad_runner.py) so the finish job commits those logs with the
    # rest of the output.
    mkdir -p "${LOG_DIR_BASE}/${ds}" "${output_clone}/.slurm_logs/${ds}"

    # Unlocks only the existing output this batch's array will overwrite (the
    # batch's subjects + the loose root-level files BIDS apps rewrite) --
    # explicit paths, never the whole tree -- then sbatches; prints the job id.
    # See annex_schedule_batch in lib_annex_paths.sh. `||` on the assignment
    # keeps set -e from killing the whole submit before the warning below.
    local job_id
    job_id=$(annex_schedule_batch "$output_clone" "$subj_list" "$array_script" --root-files) \
        || { warn "[$ds] Scheduling the array failed${batch_label}"; return 1; }
    log "[$ds] ${commit_prefix}Scheduled array job ${job_id}${batch_label} (${n_subjects} subjects)"

    local module_load_line=""
    if [[ ${#HPC_MODULES[@]} -gt 0 ]]; then
        module_load_line="module load ${HPC_MODULES[*]}"
    fi
    # Notify on the finish job only (not the per-subject array, which would
    # send one email per task).
    local notify_email
    notify_email="$(cfg '.hpc.notify_email // ""')"
    local mail_lines=""
    if [[ -n "$notify_email" ]]; then
        mail_lines="#SBATCH --mail-user=${notify_email}
#SBATCH --mail-type=END,FAIL"
    fi
    local finish_node finish_node_line=""
    finish_node="$(pick_idle_node "$(cfg '.hpc.partition')" "$output_clone")"
    [[ -n "$finish_node" ]] && finish_node_line="#SBATCH --nodelist=${finish_node}"

    local continue_block=""
    if $has_next; then
        continue_block="
# This batch's outputs are committed, pushed and verified above, so it is
# safe to unlock the next batch's. Chained from here rather than pre-scheduled
# up front; see schedule_one_batch()'s own comment in submit_bids_cohort.sh.
bash \"${REPO_DIR}/scripts/submit_bids_cohort.sh\" _continue-batch \\
    --config \"${CONFIG}\" -d \"${ds}\" --batch-idx $((batch_idx + 1)) \\
    --submission-log \"${submission_log}\" --commit-prefix \"${commit_prefix}\""
    else
        # No next batch -- this cohort is actually done, not just one more
        # batch in the chain. Distinct from the per-batch "Cohort finish OK"
        # above (2026-09-21: the per-batch notification alone made it look
        # like nothing ever really finished, since every batch's message
        # reads the same regardless of whether more are coming).
        continue_block="
TOTAL_SUBJECTS=\$(wc -l < \"${SUBJ_LISTS_DIR}/${ds}_subjects.txt\" 2>/dev/null | tr -d ' ')
\"${REPO_DIR}/scripts/notify_ntfy.sh\" \"Dataset COMPLETE: ${ds}\" \\
    \"${ds}: all batches finished -- \${TOTAL_SUBJECTS:-?} subject(s) committed + pushed (${APP_NAME}).\" \\
    default tada >/dev/null 2>&1 || true"
    fi

    local scratch_base
    scratch_base="$(cfg '.paths.scratch_dir // empty')"

    cat > "$finish_script" <<EOF
#!/bin/bash
#SBATCH --job-name=finish_${ds}${job_name_suffix}
#SBATCH --dependency=afterany:${job_id}
#SBATCH --partition=$(cfg '.hpc.partition')
${finish_node_line}
# 3h was not enough: job 5505212 (a 3-subject retry finish) exceeded it
# mid-\`datalad save\` with no output at all, leaving the array's outputs
# staged but uncommitted (see the datalad-slurm known-bug comment below).
#SBATCH --time=12:00:00
# 2G was not enough either: job 5692339 (ds007522 mriqc finish) was OOM-killed
# at 4.7G RSS mid-save/push, silently (no error text, just a truncated log) --
# confirmed real incident, 2026-09-16, discovered 2026-09-21 while diagnosing
# a stalled cohort. git-annex hashing a large batch's worth of MRIQC/fMRIPrep
# output easily exceeds 2G; 8G gives real headroom without over-requesting.
#SBATCH --mem=8G
# 4, not 1: incremental_datalad_save.sh below runs annex hashing with -J 4
# parallel jobs, so the finish job needs the cpus for that to actually help.
#SBATCH --cpus-per-task=4
#SBATCH --output=${LOG_DIR_BASE}/${ds}/finish-%j.out
#SBATCH --error=${LOG_DIR_BASE}/${ds}/finish-%j.err
${mail_lines}
set -euo pipefail
${module_load_line}
# Best-effort ntfy push on failure (see scripts/notify_ntfy.sh -- silently
# no-ops if configs/ntfy.conf isn't set up). Catches anything below that
# exits non-zero: a failed annex-slurm-finish chunk, or annex_cohort_finish.sh's
# final re-scan finding files that are still not annexed.
_notify_failure() {
    echo "finish job for ${ds}${batch_label} failed at line \$LINENO" >&2
    "${REPO_DIR}/scripts/notify_ntfy.sh" "Cohort finish FAILED: ${ds}" \
        "finish job \$SLURM_JOB_ID for ${ds}${batch_label} (array ${job_id}, ${n_subjects} subjects) failed at line \$LINENO on \$(hostname) -- see ${LOG_DIR_BASE}/${ds}/finish-\$SLURM_JOB_ID.err" \
        high x >/dev/null 2>&1 || true
}
trap _notify_failure ERR
# The array has ended (afterany). A task killed at its time limit never ran its
# own scratch cleanup, so remove what this array left behind.
# ponytail: a nightly retry array has a new job id and is not swept.
if [[ -n "${scratch_base}" ]]; then rm -rf "${scratch_base}/${ds}/${job_id}_"* || true; fi
# Compute nodes here can run a different system python3 than the login node
# (observed 3.12 vs 3.10), and the system/uv-tool git-annex shares that
# problem -- the dedicated venv holds the only git-annex that works on both.
export PATH="${REPO_DIR}/.datalad-slurm-venv/bin:\$PATH"
cd "${output_clone}"
# Commit + push this array's output through annex-slurm, never through
# \`slurm-finish\`/\`datalad save\`/\`git status\`: all of them compare index
# against worktree and hang on repos with git-annex keys-DB drift (dataset
# 134, docs/superpowers/specs/2026-09-09-annex-slurm-design.md).
# annex_cohort_finish.sh lists each subject's not-yet-annexed files with
# \`find\`, commits them per subject in chunks (an interruption costs one
# chunk; a re-run resumes where it stopped), content-verifies every object
# on the remote, and only exits 0 once a re-scan finds nothing unannexed.
# This finish job is dependency-chained with "afterany", so it also runs
# when some array elements TIMEOUT'd -- whatever those wrote is committed
# too, never silently abandoned as untracked. --root-files catches the loose
# report files BIDS apps write next to the subject directories; the array's
# own SLURM logs live inside the dataset (see hpc_datalad_runner.py).
# Exit 3 = everything present is committed, but a listed subject has no output:
# the chain still continues, and the job fails at the very end.
missing=0
"${REPO_DIR}/scripts/annex_cohort_finish.sh" -d "${output_clone}" -s "${subj_list}" \\
    -m "${commit_prefix}${APP_NAME} array ${job_id} for ${ds}${batch_label}" \\
    --root-files --extra ".slurm_logs/${ds}" --flag-missing \\
    || { rc=\$?; (( rc == 3 )) || { _notify_failure; exit "\$rc"; }; missing=1; }

(( missing )) || "${REPO_DIR}/scripts/notify_ntfy.sh" "Cohort finish OK: ${ds}" "${ds}${batch_label} committed + pushed: array job ${job_id}, ${n_subjects} subjects (commit \$(git rev-parse --short HEAD))." default white_check_mark >/dev/null 2>&1 || true
# >>> continue >>>
${continue_block}
# <<< continue <<<
if (( missing )); then _notify_failure; exit 3; fi
EOF
    chmod +x "$finish_script"

    local finish_job_id
    finish_job_id=$(sbatch "$finish_script" 2>&1 | grep -oP '\d+$') \
        || { warn "[$ds] Failed to submit dependent finish job${batch_label}"; return 1; }

    mkdir -p "$(dirname "$submission_log")"
    echo "${ds} ${job_id} ${n_subjects} ${finish_job_id} ${batch_idx:--}" >> "$submission_log"
    log "[$ds] Submitted finish job ${finish_job_id}${batch_label} (runs after ${job_id} completes)"
    # Snapshot for nightly_job_check.py's one retry (never blocks a submit).
    python3 "${SCRIPT_DIR}/job_record.py" --kind bids --dataset "$ds" \
        --array-id "$job_id" --finish-id "$finish_job_id" \
        --array-script "$array_script" --finish-script "$finish_script" \
        --subject-list "$subj_list" --output-path "$output_clone" \
        || warn "[$ds] Could not record job ${job_id} -- the nightly check will not retry it"

    _SCHEDULED_ARRAY_JOB_ID="$job_id"
    _SCHEDULED_FINISH_JOB_ID="$finish_job_id"
    return 0
}

cmd_submit() {
    check_todos
    resolve_config

    local scripts_dir="$(dirname "$(realpath "$CONFIG")")/generated"
    # Pilot submissions log to a "pilot_"-prefixed file specifically so
    # `cmd_status`'s `submission_*.log` glob (which always picks the most
    # recent match) can never pick up a pilot run's tiny 1-subject log in
    # place of the real cohort's -- e.g. piloting a fix while a real array
    # job is still in progress must not make status checks blind to it.
    local submission_log_prefix="submission"
    $PILOT && submission_log_prefix="pilot_submission"
    local submission_log="${REPO_DIR}/logs/${submission_log_prefix}_$(date '+%Y%m%d_%H%M%S').log"
    mkdir -p "$scripts_dir" "$(dirname "$submission_log")"
    # Deliberately NOT prefixed "submission_*" -- cmd_status's log_glob
    # picks the most-recently-modified submission_*.log, and this file is
    # always written a few seconds after the main one in the same
    # cmd_submit run, so sharing that prefix would make it shadow the real
    # cohort's submission log there.
    SUBREGION_SUBMISSION_LOG="${REPO_DIR}/logs/subregions_${submission_log_prefix}_$(date '+%Y%m%d_%H%M%S').log"

    log "Submitting ${#DATASETS[@]} dataset(s)..."
    log "Submission log: ${submission_log}"

    local submitted=0 skipped=0 failed=0

    for DS in "${DATASETS[@]}"; do
        # Pilot mode gets its own _pilot-suffixed subject list/array/finish
        # scripts -- entirely separate from the real cohort's files, so a
        # pilot run can never clobber (or be skipped in favor of, under
        # --resume) the real subject list, and vice versa.
        local subj_list_suffix=""
        $PILOT && subj_list_suffix="_pilot"
        local subj_list="${SUBJ_LISTS_DIR}/${DS}_subjects${subj_list_suffix}.txt"
        # ${APP_NAME} in the script filenames (not in $subj_list -- subject
        # lists are deliberately shared across apps run on the same dataset)
        # keeps two different apps' generated array/finish scripts for the
        # same dataset+batch from colliding. Without it, --resume's "script
        # already exists, skip generation" would silently reuse one app's
        # script (container, options, everything) for a different app's
        # submission -- confirmed real incident (2026-09-15, megastudy
        # openneuro fmriprep): 5 datasets' "fmriprep" array jobs actually ran
        # the mriqc container because their scripts already existed from an
        # earlier mriqc cohort run against the same dataset+batch numbers.
        local array_script="${scripts_dir}/${DS}_${APP_NAME}_bids_array${subj_list_suffix}.sh"
        resolve_input_clone "$DS"
        local input_clone="$INPUT_CLONE"
        resolve_output_clone "$DS"
        local output_clone="$OUTPUT_CLONE"
        local finish_script="${scripts_dir}/${DS}_${APP_NAME}_bids_finish${subj_list_suffix}.sh"

        log "[$DS] --- submit ---"
        $PILOT && log "[$DS] PILOT MODE: will submit only ${PILOT_SUBJECT:-1 randomly-chosen subject}"

        check_output_clone_fresh "$DS" "$output_clone" \
            || { failed=$((failed + 1)); continue; }

        update_main_input "$DS" "$input_clone" \
            || { failed=$((failed + 1)); continue; }

        # Build subject list from pre-cloned dataset (reads BIDS directory names)
        if [[ -f "$subj_list" ]] && $RESUME; then
            log "[$DS] Subject list exists, skipping (--resume)"
            if $PILOT; then
                check_resumed_pilot_list "$DS" "$subj_list" \
                    || { failed=$((failed + 1)); continue; }
            fi
            if ! $DRY_RUN && ! $PILOT; then
                refilter_resumed_list "$input_clone" "$subj_list" "$APP_NAME" \
                    || { warn "[$DS] No subject has input for '${APP_NAME}' -- skipping"; failed=$((failed + 1)); continue; }
                filter_extra_inputs "$DS" "$subj_list" \
                    || { failed=$((failed + 1)); continue; }
            fi
        else
            if [[ ! -d "$input_clone" ]]; then
                warn "[$DS] Input not cloned at ${input_clone} – run setup first"
                failed=$((failed + 1)); continue
            fi
            log "[$DS] Building subject list..."
            run bash -c "ls -d ${input_clone}/sub-*/ 2>/dev/null \
                | xargs -I{} basename {} \
                | sort > ${subj_list}" \
                || { warn "[$DS] Failed to build subject list"; failed=$((failed + 1)); continue; }
            # Contract: only subjects with image input for this app get an
            # array task (beh-only subjects made ds003823 MRIQC tasks fail).
            # Before the pilot pick, so the pilot can't draw a dud.
            if ! $DRY_RUN; then
                python3 "${SCRIPT_DIR}/filter_subjects_by_input.py" "$input_clone" "$subj_list" "$APP_NAME" \
                    || { warn "[$DS] No subject has input for '${APP_NAME}' -- skipping"; rm -f "$subj_list"; failed=$((failed + 1)); continue; }
                filter_extra_inputs "$DS" "$subj_list" \
                    || { rm -f "$subj_list"; failed=$((failed + 1)); continue; }
            fi
            if $PILOT; then
                pick_pilot_subject "$DS" "$subj_list" \
                    || { failed=$((failed + 1)); continue; }
            fi
        fi

        local n_subjects
        n_subjects=$(wc -l < "$subj_list" | tr -d ' ')
        if [[ "$n_subjects" -eq 0 ]]; then
            warn "[$DS] Subject list is empty – skipping"
            failed=$((failed + 1)); continue
        fi
        log "[$DS] ${n_subjects} subjects$($PILOT && echo ' (PILOT)')"

        prefetch_cohort_subjects "$DS" "$input_clone" "$subj_list" "$APP_NAME" \
            || { failed=$((failed + 1)); continue; }
        prefetch_extra_inputs "$DS" "$subj_list" \
            || { failed=$((failed + 1)); continue; }

        local commit_prefix=""
        $PILOT && commit_prefix="[PILOT] "

        if [[ ! -d "${output_clone}/.datalad" ]]; then
            warn "[$DS] Output not cloned at ${output_clone} – run setup first"
            failed=$((failed + 1)); continue
        fi

        local _SCHEDULED_ARRAY_JOB_ID="" _SCHEDULED_FINISH_JOB_ID=""

        if [[ "$BATCH_SIZE" -gt 0 && "$BATCH_SIZE" -lt "$n_subjects" ]]; then
            # Cohort is bigger than one batch -- split it and schedule only
            # batch 1 here. Batch 2+ get scheduled later, from inside each
            # preceding batch's own finish job (see schedule_one_batch).
            local batch01_file
            batch01_file=$(_batch_subj_list "$DS" "$subj_list_suffix" 1)
            if [[ -f "$batch01_file" ]] && $RESUME; then
                log "[$DS] Batch subject lists exist, skipping re-split (--resume)"
            else
                log "[$DS] Splitting ${n_subjects} subjects into batches of ${BATCH_SIZE}..."
                # Deliberately NOT run()-wrapped/DRY_RUN-gated like the
                # scheduling steps below -- splitting a text file into
                # smaller text files touches no network/git/scheduler state
                # (same harmlessness class as the mkdir calls elsewhere in
                # this script), and schedule_one_batch always needs a real
                # batch01_file to read n_subjects from, dry-run or not. This
                # also makes --dry-run actually usable for previewing the
                # full batch shape without requiring a prior real split.
                local batch_prefix="${SUBJ_LISTS_DIR}/${DS}_subjects${subj_list_suffix}_batch"
                bash -c "awk -v n='${BATCH_SIZE}' -v pre='${batch_prefix}' '{b=int((NR-1)/n)+1; fn=sprintf(\"%s%02d.txt\", pre, b); print > fn}' '${subj_list}'" \
                    || { warn "[$DS] Failed to split subject list into batches"; failed=$((failed + 1)); continue; }
            fi

            local next_batch_file
            next_batch_file=$(_batch_subj_list "$DS" "$subj_list_suffix" 2)
            [[ -f "$next_batch_file" ]] || next_batch_file=""

            schedule_one_batch "$DS" "$output_clone" "$batch01_file" \
                "${scripts_dir}/${DS}_${APP_NAME}_bids_array_batch01.sh" \
                "${scripts_dir}/${DS}_${APP_NAME}_bids_finish_batch01.sh" \
                "$commit_prefix" 1 "$next_batch_file" "$submission_log" \
                || { failed=$((failed + 1)); continue; }
        else
            schedule_one_batch "$DS" "$output_clone" "$subj_list" "$array_script" "$finish_script" \
                "$commit_prefix" "" "" "$submission_log" \
                || { failed=$((failed + 1)); continue; }
        fi

        submitted=$((submitted + 1))

        if [[ "$SUBREGION_ENABLED" == "true" ]] && ! $PILOT; then
            submit_subregion_segmentation "$DS" "$output_clone" "$_SCHEDULED_FINISH_JOB_ID" "$commit_prefix" \
                || warn "[$DS] Subregion segmentation submission failed (main run was still submitted successfully)"
        fi
    done

    log ""
    log "Submitted: ${submitted}  Skipped: ${skipped}  Failed: ${failed}"
    $DRY_RUN || log "Job IDs written to: ${submission_log}"
}

# ── Phase 2b: submit-subregions ──────────────────────────────────────────────
# Runs subregion segmentation directly against an ALREADY-FINISHED output
# dataset -- no fresh recon-all array, no dependency to wait on. Use this
# (rather than re-running `submit`) to add subregion segmentation to a
# cohort that already completed: re-running `submit` would schedule a brand
# new full recon-all array for every subject again, which is both wasteful
# and unnecessary when the output is already there.
cmd_submit_subregions() {
    check_todos
    resolve_config

    [[ "$SUBREGION_ENABLED" == "true" ]] \
        || die "Config .subregion_segmentation.enabled is not true in ${CONFIG} -- nothing to submit."
    [[ ${#SUBREGION_STRUCTURES[@]} -gt 0 ]] \
        || die "Config .subregion_segmentation.structures is empty in ${CONFIG} -- nothing to submit."

    local scripts_dir="$(dirname "$(realpath "$CONFIG")")/generated"
    mkdir -p "$scripts_dir" "$SUBJ_LISTS_DIR"
    local submission_log_prefix="submission"
    $PILOT && submission_log_prefix="pilot_submission"
    SUBREGION_SUBMISSION_LOG="${REPO_DIR}/logs/subregions_${submission_log_prefix}_$(date '+%Y%m%d_%H%M%S').log"

    log "Submitting subregion segmentation (${SUBREGION_STRUCTURES[*]}, ${SUBREGION_MODE}) for ${#DATASETS[@]} dataset(s)..."
    log "Runs directly against each dataset's already-cloned output -- no recon-all re-run."

    local submitted=0 failed=0
    for DS in "${DATASETS[@]}"; do
        resolve_output_clone "$DS"
        local output_clone="$OUTPUT_CLONE"
        log "[$DS] --- submit-subregions ---"

        if [[ ! -d "${output_clone}/.datalad" ]]; then
            warn "[$DS] Output not cloned at ${output_clone} -- run setup first"
            failed=$((failed + 1)); continue
        fi
        check_output_clone_fresh "$DS" "$output_clone" \
            || { failed=$((failed + 1)); continue; }

        if submit_subregion_segmentation "$DS" "$output_clone" "" ""; then
            submitted=$((submitted + 1))
        else
            failed=$((failed + 1))
        fi
    done

    log ""
    log "Submitted: ${submitted}  Failed: ${failed}"
    $DRY_RUN || log "Job IDs written to: ${SUBREGION_SUBMISSION_LOG}"
}

# ── Phase 3: status ───────────────────────────────────────────────────────────
cmd_status() {
    resolve_config

    # Find most recent submission log -- pilot submissions log to a
    # separately-prefixed pilot_submission_*.log (see cmd_submit), so
    # --pilot here reads that instead of the real cohort's log; without
    # it, checking status right after only a pilot submit would silently
    # fall through to whatever unrelated dataset's real submission log
    # happens to be most recent.
    local log_glob="submission_"
    $PILOT && log_glob="pilot_submission_"
    local log_file
    log_file=$(ls -t "${REPO_DIR}/logs/${log_glob}"*.log 2>/dev/null | head -1) \
        || die "No $($PILOT && echo 'pilot ')submission log found in ${REPO_DIR}/logs/"

    log "Reading: ${log_file}"
    echo ""
    printf "%-20s %-6s %-12s %-10s %-10s %-40s %s\n" "DATASET" "BATCH" "JOB_ARRAY" "SUBJECTS" "PROGRESS" "ARRAY_STATUS" "FINISH_STATUS"
    printf "%-20s %-6s %-12s %-10s %-10s %-40s %s\n" "-------" "-----" "---------" "--------" "--------" "------------" "-------------"

    # One row per (dataset, batch) line actually present in the log --
    # batched cohorts append one line per batch as each is scheduled (the
    # later ones potentially hours/days after this file was created, from
    # inside a prior batch's finish job -- see schedule_one_batch), so a
    # batch not yet scheduled simply has no row yet, which is the correct
    # "what's been scheduled so far" view. batch_info is a 5th field added
    # alongside batching; unbatched lines just leave it empty/"-" and `read`
    # handles a short line fine as long as every named var is declared here.
    while read -r ds job_id n_subjects finish_job_id batch_info; do
        local status progress finish_status terminal_count
        [[ -z "$batch_info" ]] && batch_info="-"

        # squeue only shows currently-queued (PENDING/RUNNING) tasks -- once a
        # task finishes (success or failure) it drops out of squeue entirely,
        # so squeue alone is blind to COMPLETED/FAILED/OUT_OF_MEMORY subjects.
        # sacct keeps full historical accounting regardless of queue state.
        status=$(sacct -j "$job_id" --noheader --format=JobID,State --parsable2 2>/dev/null \
            | awk -F'|' -v jid="$job_id" '$1 ~ ("^" jid "_[0-9]+$") {print $2}' \
            | sort | uniq -c | awk '{printf "%s:%s ", $2, $1}' | sed 's/ $//')
        [[ -z "$status" ]] && status="UNKNOWN"

        terminal_count=$(sacct -j "$job_id" --noheader --format=JobID,State --parsable2 2>/dev/null \
            | awk -F'|' -v jid="$job_id" '$1 ~ ("^" jid "_[0-9]+$") && $2 !~ /PENDING|RUNNING/' \
            | wc -l)
        progress="${terminal_count}/${n_subjects}"

        finish_status="-"
        if [[ -n "$finish_job_id" ]]; then
            finish_status=$(sacct -j "$finish_job_id" --noheader --format=JobID,State --parsable2 2>/dev/null \
                | awk -F'|' -v jid="$finish_job_id" '$1 == jid {print $2}')
            [[ -z "$finish_status" ]] && finish_status="UNKNOWN"
        fi

        printf "%-20s %-6s %-12s %-10s %-10s %-40s %s\n" "$ds" "$batch_info" "$job_id" "$n_subjects" "$progress" "$status" "$finish_status"
    done < "$log_file"

    # Subregion segmentation follow-up jobs (see submit_subregion_segmentation),
    # if any were submitted -- same log format, different file/prefix. Unlike
    # the main submission log above, having none here is a normal, common
    # case (most cohorts never run subregion segmentation), not a die()-worthy
    # error -- but `ls` on a glob that matches nothing exits 2, and under
    # `set -euo pipefail` a bare `var=$(...)` assignment DOES abort the
    # script on that (real incident: this took cmd_status from printing a
    # perfectly good status table to reporting the whole command "failed
    # (exit 2)" for any cohort with no subregion job). `|| true` is the fix --
    # explicitly means "no match is fine, leave it empty", the same as the
    # `if` guard three lines down already assumed it would.
    local subregion_log_glob="subregions_submission_"
    $PILOT && subregion_log_glob="subregions_pilot_submission_"
    local subregion_log_file
    subregion_log_file=$(ls -t "${REPO_DIR}/logs/${subregion_log_glob}"*.log 2>/dev/null | head -1) || true
    if [[ -n "$subregion_log_file" ]]; then
        echo ""
        log "Reading: ${subregion_log_file}"
        echo ""
        printf "%-20s %-6s %-14s %-10s %-10s %-40s %s\n" "DATASET" "BATCH" "SUBREGION_JOB" "TIMEPTS" "PROGRESS" "ARRAY_STATUS" "FINISH_STATUS"
        printf "%-20s %-6s %-14s %-10s %-10s %-40s %s\n" "-------" "-----" "-------------" "-------" "--------" "------------" "-------------"
        while read -r ds job_id n_timepoints finish_job_id batch_info; do
            local status progress finish_status terminal_count
            [[ -z "$batch_info" ]] && batch_info="-"
            status=$(sacct -j "$job_id" --noheader --format=JobID,State --parsable2 2>/dev/null \
                | awk -F'|' -v jid="$job_id" '$1 ~ ("^" jid "_[0-9]+$") {print $2}' \
                | sort | uniq -c | awk '{printf "%s:%s ", $2, $1}' | sed 's/ $//')
            [[ -z "$status" ]] && status="UNKNOWN"

            terminal_count=$(sacct -j "$job_id" --noheader --format=JobID,State --parsable2 2>/dev/null \
                | awk -F'|' -v jid="$job_id" '$1 ~ ("^" jid "_[0-9]+$") && $2 !~ /PENDING|RUNNING/' \
                | wc -l)
            progress="${terminal_count}/${n_timepoints}"

            finish_status="-"
            if [[ -n "$finish_job_id" ]]; then
                finish_status=$(sacct -j "$finish_job_id" --noheader --format=JobID,State --parsable2 2>/dev/null \
                    | awk -F'|' -v jid="$finish_job_id" '$1 == jid {print $2}')
                [[ -z "$finish_status" ]] && finish_status="UNKNOWN"
            fi

            printf "%-20s %-6s %-14s %-10s %-10s %-40s %s\n" "$ds" "$batch_info" "$job_id" "$n_timepoints" "$progress" "$status" "$finish_status"
        done < "$subregion_log_file"
    fi
}

# ── Help ──────────────────────────────────────────────────────────────────────
# ── Internal: continue a batched cohort's chain ────────────────────────────────
# Not a user-facing command (undocumented in cmd_help) -- invoked only by a
# batch's own finish job once it has committed+pushed, to schedule the next
# batch. See schedule_one_batch's header comment for why this can't just be
# pre-scheduled up front with SBATCH --dependency.
cmd_continue_batch() {
    [[ -n "$CONTINUE_BATCH_IDX" ]] || die "_continue-batch requires --batch-idx"
    [[ -n "$CONTINUE_SUBMISSION_LOG" ]] || die "_continue-batch requires --submission-log"
    [[ ${#FILTER_DATASETS[@]} -eq 1 ]] || die "_continue-batch requires exactly one -d DATASET_ID"

    resolve_config
    local ds="${DATASETS[0]}"
    local scripts_dir="$(dirname "$(realpath "$CONFIG")")/generated"
    resolve_output_clone "$ds"
    local output_clone="$OUTPUT_CLONE"

    local subj_list
    subj_list=$(_batch_subj_list "$ds" "" "$CONTINUE_BATCH_IDX")
    [[ -f "$subj_list" ]] || die "[$ds] Batch ${CONTINUE_BATCH_IDX} subject list not found: ${subj_list}"

    local padded_idx
    padded_idx="$(printf '%02d' "$CONTINUE_BATCH_IDX")"
    local array_script="${scripts_dir}/${ds}_${APP_NAME}_bids_array_batch${padded_idx}.sh"
    local finish_script="${scripts_dir}/${ds}_${APP_NAME}_bids_finish_batch${padded_idx}.sh"

    local next_subj_list
    next_subj_list=$(_batch_subj_list "$ds" "" $((CONTINUE_BATCH_IDX + 1)))
    [[ -f "$next_subj_list" ]] || next_subj_list=""

    local _SCHEDULED_ARRAY_JOB_ID="" _SCHEDULED_FINISH_JOB_ID=""
    schedule_one_batch "$ds" "$output_clone" "$subj_list" "$array_script" "$finish_script" \
        "$CONTINUE_COMMIT_PREFIX" "$CONTINUE_BATCH_IDX" "$next_subj_list" "$CONTINUE_SUBMISSION_LOG"
}

# ── Internal: continue a batched subregion segmentation chain ─────────────────
# Not a user-facing command (undocumented in cmd_help) -- invoked only by a
# subregion batch's own finish job once it has committed+pushed, to schedule
# the next subregion batch. See schedule_one_batch's header comment for why
# this can't just be pre-scheduled up front with SBATCH --dependency.
cmd_continue_subregion_batch() {
    [[ -n "$CONTINUE_BATCH_IDX" ]] || die "_continue-subregion-batch requires --batch-idx"
    [[ -n "$CONTINUE_SUBMISSION_LOG" ]] || die "_continue-subregion-batch requires --submission-log"
    [[ ${#FILTER_DATASETS[@]} -eq 1 ]] || die "_continue-subregion-batch requires exactly one -d DATASET_ID"

    resolve_config
    local ds="${DATASETS[0]}"
    resolve_output_clone "$ds"
    local output_clone="$OUTPUT_CLONE"

    local timepoint_list
    timepoint_list=$(_subregion_batch_timepoint_list "$ds" "$CONTINUE_BATCH_IDX")
    [[ -f "$timepoint_list" ]] || die "[$ds] Subregion batch ${CONTINUE_BATCH_IDX} timepoint list not found: ${timepoint_list}"

    local next_timepoint_list
    next_timepoint_list=$(_subregion_batch_timepoint_list "$ds" $((CONTINUE_BATCH_IDX + 1)))
    [[ -f "$next_timepoint_list" ]] || next_timepoint_list=""

    schedule_one_subregion_batch "$ds" "$output_clone" "$timepoint_list" "" \
        "$CONTINUE_COMMIT_PREFIX" "$CONTINUE_BATCH_IDX" "$next_timepoint_list" "$CONTINUE_SUBMISSION_LOG"
}

cmd_help() {
    sed -n '2,/^# Edit/p' "${BASH_SOURCE[0]}" | sed 's/^# \?//'
}

# ── Dispatch ──────────────────────────────────────────────────────────────────
case "$COMMAND" in
    setup)             cmd_setup             ;;
    submit)            cmd_submit            ;;
    submit-subregions) cmd_submit_subregions ;;
    status)            cmd_status            ;;
    _continue-batch)   cmd_continue_batch    ;;
    _continue-subregion-batch) cmd_continue_subregion_batch ;;
    help|-h|--help)    cmd_help              ;;
    *) die "Unknown command: $COMMAND  (use setup | submit | submit-subregions | status)" ;;
esac
