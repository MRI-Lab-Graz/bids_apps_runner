#!/usr/bin/env bash
# cleanup_scratch.sh -- reclaim orphaned per-task scratch directories left
# behind by failed/timed-out/killed SLURM jobs.
#
# Background: every array task's WORK_DIR follows
#   <scratch_dir>/<dataset_id>/<SLURM_ARRAY_JOB_ID>_<SLURM_ARRAY_TASK_ID>
# (see hpc_datalad_runner.py's _workdirs()). The normal cleanup step
# (rm -rf "$WORK_DIR") only runs on the success path -- `set -e` skips it
# on any failure, and a SLURM TERM-killed task never reaches it either.
# hpc_datalad_runner.py's failure trap now also cleans up after itself
# going forward, but this script is a safety net for everything that trap
# can't see (scancel -9, OOM-kill, node crash) and for the backlog that
# had already accumulated by the time this was written (498G / 687 dirs on
# the openneuro MRIQC scratch volume, 48G / 11 dirs on study 134's
# freesurfer scratch -- found 2026-08-07, /cl_tmp at 90% capacity).
#
# Deletion rule: a per-task dir is a candidate only if BOTH
#   (a) older than --min-age-days, AND
#   (b) its <jobid>_<taskid> is not a live SLURM job (RUNNING/PENDING) --
#       checked regardless of age, so a legitimately long-running job
#       (like study 134's freesurfer subjects, which ran past 20h) is
#       never touched even if it outlives the age threshold.
#
# Scratch roots are discovered dynamically, not hardcoded: every
# .paths.scratch_dir found across configs/*.json and
# projects/*/logs/cohort/*.json (plus any --config-dir) that starts with --scope-prefix (default
# /cl_tmp/mrilabgraz) -- new studies land here all the time and shouldn't
# need this script edited to be covered.
#
# Only ever descends into the exact <root>/<dataset_id>/<jobid>_<taskid>
# shape _workdirs() actually creates (checked via a strict regex) -- never
# a bare age-based sweep of arbitrary paths under a scratch root, so a
# stray non-scratch file/dir living there for other reasons is untouched.
#
# Usage:
#   scripts/cleanup_scratch.sh                    # dry-run (default), 7 days
#   scripts/cleanup_scratch.sh --live              # actually delete
#   scripts/cleanup_scratch.sh --min-age-days 3
#   scripts/cleanup_scratch.sh --live --min-age-days 3
#   scripts/cleanup_scratch.sh --scope-prefix /cl_tmp/mrilab
#   scripts/cleanup_scratch.sh --config-dir /cl_tmp/.../configs  # configs outside the repo (repeatable)
set -euo pipefail

REPO_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"

# jq lives at ~/.local/bin/jq (user-local install), absent from cron's
# minimal PATH -- confirmed real incident (2026-09-08): this script's own
# `jq`-based scratch_dir discovery silently found nothing under cron for a
# full month (Aug 8 - Sep 8, every 03:15 run logged "No scratch_dir values
# found ... nothing to do"), while ~3TB of orphaned per-task scratch piled
# up across openneuro's mriqc datasets undetected. Same failure shape as
# lib_clone_check.sh's matching git-annex-PATH fix: fails closed, silently,
# instead of erroring loudly.
if [[ -x "${HOME}/.local/bin/jq" ]]; then
    PATH="${HOME}/.local/bin:${PATH}"
fi

MIN_AGE_DAYS=7
LIVE=false
SCOPE_PREFIXES=()
CONFIG_DIRS=("${REPO_DIR}/configs" "${REPO_DIR}/projects")

usage() {
    grep '^#' "$0" | sed '1d;s/^# \{0,1\}//'
    exit 0
}

while [[ $# -gt 0 ]]; do
    case "$1" in
        --live)          LIVE=true; shift ;;
        --min-age-days)  MIN_AGE_DAYS="$2"; shift 2 ;;
        # Repeatable, not a single value -- e.g. --scope-prefix /cl_tmp/mrilabgraz
        # --scope-prefix /cl_tmp/mrilab covers both lab scratch roots (they're
        # separate top-level dirs, not one a subdir of the other, so a single
        # prefix can't cover both -- deliberately not relying on "/cl_tmp/mrilab"
        # substring-matching "/cl_tmp/mrilabgraz/..." too, since that's fragile
        # if either directory naming ever changes).
        --scope-prefix)  SCOPE_PREFIXES+=("$2"); shift 2 ;;
        --config-dir)    CONFIG_DIRS+=("$2"); shift 2 ;;
        -h|--help)       usage ;;
        *) echo "Unknown option: $1" >&2; usage ;;
    esac
done
[[ ${#SCOPE_PREFIXES[@]} -eq 0 ]] && SCOPE_PREFIXES=("/cl_tmp/mrilabgraz")

log() { echo "[$(date '+%Y-%m-%d %H:%M:%S')] $*"; }

_in_scope() {
    local path="$1" prefix
    for prefix in "${SCOPE_PREFIXES[@]}"; do
        [[ "$path" == "$prefix"* ]] && return 0
    done
    return 1
}

# ── Discover scratch roots from every known config, not a hardcoded list ──
mapfile -t ALL_SCRATCH_DIRS < <(
    find "${CONFIG_DIRS[@]}" -name "*.json" -type f 2>/dev/null \
        -exec jq -r '.paths.scratch_dir // empty' {} \; 2>/dev/null \
        | sort -u
)
SCRATCH_ROOTS=()
for d in "${ALL_SCRATCH_DIRS[@]:-}"; do
    [[ -z "$d" ]] && continue
    _in_scope "$d" && SCRATCH_ROOTS+=("$d")
done

if [[ ${#SCRATCH_ROOTS[@]} -eq 0 ]]; then
    log "No scratch_dir values found under any of: ${SCOPE_PREFIXES[*]} -- nothing to do."
    exit 0
fi

log "$($LIVE && echo "LIVE run" || echo "DRY-RUN") -- min age ${MIN_AGE_DAYS}d, scope ${SCOPE_PREFIXES[*]}"
log "Scratch roots in scope:"
printf '  %s\n' "${SCRATCH_ROOTS[@]}"

# ── Live SLURM job/task ids -- never touch one of these regardless of age ──
mapfile -t LIVE_TASK_IDS < <(squeue -u "$(whoami)" -h -o "%i" 2>/dev/null)
_is_live() {
    local jt="$1" id
    for id in "${LIVE_TASK_IDS[@]:-}"; do
        [[ "$id" == "$jt" ]] && return 0
    done
    return 1
}

total_candidates=0
total_bytes=0
deleted=0

for root in "${SCRATCH_ROOTS[@]}"; do
    [[ -d "$root" ]] || continue
    while IFS= read -r dir; do
        [[ -z "$dir" ]] && continue
        jt="$(basename "$dir")"
        if _is_live "$jt"; then
            log "skip (live job) ${dir}"
            continue
        fi
        size=$(du -sb "$dir" 2>/dev/null | cut -f1)
        size=${size:-0}
        total_candidates=$((total_candidates + 1))
        total_bytes=$((total_bytes + size))
        if $LIVE; then
            log "DELETE ${dir} ($((size / 1024 / 1024))MB)"
            rm -rf "$dir"
            deleted=$((deleted + 1))
        else
            log "[dry-run] would delete ${dir} ($((size / 1024 / 1024))MB)"
        fi
    done < <(find "$root" -mindepth 2 -maxdepth 2 -type d \
                  -regextype posix-extended -regex '.*/[0-9]+_[0-9]+' \
                  -mtime "+${MIN_AGE_DAYS}" 2>/dev/null)
done

# ── Known leftovers that are not per-task dirs (2026-12-23) ──
# Only these exact shapes, older than the same threshold:
#   <root>/<name>/.bids_db-*   pybids databases a task left in its work dir
#   <root>/apptainer_build_*   apptainer build sandboxes (their directories are
#                              read-only, so they are made writable first)
# The now-empty <root>/<name> goes too. A cache (apptainer_cache) is not a
# leftover and is never touched.
reap() {
    local dir="$1" size
    size=$(du -sb "$dir" 2>/dev/null | cut -f1); size=${size:-0}
    total_candidates=$((total_candidates + 1)); total_bytes=$((total_bytes + size))
    if $LIVE; then
        log "DELETE ${dir} ($((size / 1024 / 1024))MB)"
        chmod -R u+w -- "$dir" 2>/dev/null
        rm -rf -- "$dir"
        deleted=$((deleted + 1))
        [[ "$(dirname "$dir")" == "$root" ]] || rmdir -- "$(dirname "$dir")" 2>/dev/null || true
    else
        log "[dry-run] would delete ${dir} ($((size / 1024 / 1024))MB)"
    fi
}
for root in "${SCRATCH_ROOTS[@]}"; do
    [[ -d "$root" ]] || continue
    while IFS= read -r dir; do
        [[ -n "$dir" ]] && reap "$dir"
    done < <(
        find "$root" -mindepth 2 -maxdepth 2 -type d -name '.bids_db-*' -mtime "+${MIN_AGE_DAYS}" 2>/dev/null
        find "$root" -mindepth 1 -maxdepth 1 -type d -name 'apptainer_build_*' -mtime "+${MIN_AGE_DAYS}" 2>/dev/null
    )
done

total_mb=$((total_bytes / 1024 / 1024))
if $LIVE; then
    summary="Deleted ${deleted} orphaned scratch dir(s), reclaimed ~${total_mb}MB."
else
    summary="[dry-run] ${total_candidates} orphaned scratch dir(s) would be deleted, ~${total_mb}MB reclaimable. Re-run with --live to actually delete."
fi
log "$summary"

notify_tag="mag"
$LIVE && notify_tag="wastebasket"
"${REPO_DIR}/scripts/notify_ntfy.sh" "Scratch cleanup: $($LIVE && echo LIVE || echo DRY-RUN)" \
    "$summary" default "$notify_tag" >/dev/null 2>&1 || true
