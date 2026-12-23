#!/usr/bin/env bash
# lib_storage_guard.sh -- back off while the shared filesystem is slow.
#
#   storage_guard DIR   time one tiny metadata operation in DIR/.git (create,
#                       remove); log the latency. If it is slower than
#                       ANNEX_STORAGE_MAX_MS (default 1000) or hangs, pause
#                       ANNEX_STORAGE_PAUSE seconds (default 60) and probe again,
#                       for at most ANNEX_STORAGE_WAIT_MAX seconds (default 1800).
#                       Returns 1 if it never recovered: the caller stops and a
#                       re-run resumes, instead of hammering a struggling server.
#
# Why: /cl_tmp has one metadata server for everyone. It went down twice while
# our finish job was busy (2026-12-21, 2026-12-22); whether we helped cannot be
# seen from here, so we measure and yield. Test hook: ANNEX_STORAGE_PROBE_CMD
# replaces the probe, ANNEX_STORAGE_PROBE_TIMEOUT bounds it (default 20 s).

_storage_probe_ms() {
    local dir="$1" t0 t1
    t0=$(date +%s%N)
    if [[ -n "${ANNEX_STORAGE_PROBE_CMD:-}" ]]; then
        timeout "${ANNEX_STORAGE_PROBE_TIMEOUT:-20}" bash -c "$ANNEX_STORAGE_PROBE_CMD" || return 1
    else
        timeout "${ANNEX_STORAGE_PROBE_TIMEOUT:-20}" bash -c \
            'f="$1/.git/.storage_probe"; : > "$f" && rm -f -- "$f"' _ "$dir" || return 1
    fi
    t1=$(date +%s%N)
    echo $(( (t1 - t0) / 1000000 ))
}

storage_guard() {
    local dir="$1" max="${ANNEX_STORAGE_MAX_MS:-1000}" pause="${ANNEX_STORAGE_PAUSE:-60}"
    local limit="${ANNEX_STORAGE_WAIT_MAX:-1800}" waited=0 ms
    while :; do
        if ms=$(_storage_probe_ms "$dir") && (( ms <= max )); then
            echo "[$(date '+%Y-%m-%d %H:%M:%S')] storage probe: ${ms} ms"
            return 0
        fi
        if (( waited >= limit )); then
            echo "[$(date '+%Y-%m-%d %H:%M:%S')] storage still slow after ${waited}s -- giving up, re-run to resume" >&2
            return 1
        fi
        echo "[$(date '+%Y-%m-%d %H:%M:%S')] storage probe: ${ms:-no answer} ms (limit ${max}) -- pausing ${pause}s"
        sleep "$pause"
        waited=$(( waited + pause ))
    done
}

# run_guarded DIR CMD...  run CMD, probing the filesystem every
# ANNEX_STORAGE_SAMPLE seconds (default 30) while it works. A slow probe
# freezes CMD's whole process group (SIGSTOP: it stops doing I/O but keeps its
# place); a good one resumes it. If it stays slow past ANNEX_STORAGE_WAIT_MAX
# the work is terminated (returns 1; a re-run resumes). Otherwise returns CMD's
# own exit code.
run_guarded() {
    local dir="$1"; shift
    local sample="${ANNEX_STORAGE_SAMPLE:-30}" max="${ANNEX_STORAGE_MAX_MS:-1000}"
    local pause="${ANNEX_STORAGE_PAUSE:-60}" limit="${ANNEX_STORAGE_WAIT_MAX:-1800}"
    local pid ms rc frozen=0 waited=0 t
    set -m; "$@" & pid=$!; set +m      # own process group: pgid == pid
    while kill -0 "$pid" 2>/dev/null; do
        for (( t = 0; t < (frozen ? pause : sample); t++ )); do
            kill -0 "$pid" 2>/dev/null || break
            sleep 1
        done
        kill -0 "$pid" 2>/dev/null || break
        if ms=$(_storage_probe_ms "$dir") && (( ms <= max )); then
            echo "[$(date '+%Y-%m-%d %H:%M:%S')] storage probe: ${ms} ms"
            if (( frozen )); then
                echo "[$(date '+%Y-%m-%d %H:%M:%S')] storage recovered -- resuming"
                kill -CONT -- "-$pid" 2>/dev/null; frozen=0; waited=0
            fi
            continue
        fi
        if (( ! frozen )); then
            echo "[$(date '+%Y-%m-%d %H:%M:%S')] storage probe: ${ms:-no answer} ms (limit ${max}) -- pausing the work"
            kill -STOP -- "-$pid" 2>/dev/null; frozen=1
        fi
        waited=$(( waited + pause ))
        if (( waited >= limit )); then
            echo "[$(date '+%Y-%m-%d %H:%M:%S')] storage still slow after ${waited}s -- giving up, re-run to resume" >&2
            kill -CONT -- "-$pid" 2>/dev/null; kill -TERM -- "-$pid" 2>/dev/null
            wait "$pid" 2>/dev/null
            return 1
        fi
    done
    wait "$pid"; rc=$?
    return "$rc"
}
