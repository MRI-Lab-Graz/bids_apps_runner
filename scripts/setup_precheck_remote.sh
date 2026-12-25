#!/usr/bin/env bash
# Runs on the DataLad server before cohort setup writes anything there:
#   bash -s -- <study_path> [remote_bin] < setup_precheck_remote.sh
# Exit 0 = go. Exit 1 = one "PRECHECK: <problem>. Fix: <action>" line each on
# stderr. Changes nothing in <study_path>; only ref and index commands there.
# Commands get </dev/null where they could eat the rest of this script.
study="$1"
[[ -z "${2:-}" ]] || export PATH="$2:$PATH" # last: ssh drops empty arguments
bad=0
problem() { echo "PRECHECK: $1. Fix: $2" >&2; bad=1; }

# Can datalad really create a dataset here? A folder that was given must hold it:
# otherwise the one on PATH answers and the setting is silently ignored.
if [[ -n "${2:-}" && ! ( -f "$2/datalad" && -x "$2/datalad" ) ]]; then
    problem "no datalad in $2" "give the bin folder of a DataLad install, or leave it empty"
elif tmp=$(mktemp -d); then
    trap 'chmod -R u+w "$tmp" 2>/dev/null; rm -rf "$tmp"' EXIT
    if ! out=$(datalad create "$tmp/probe" 2>&1 </dev/null); then
        problem "datalad cannot create a dataset on the server (${out##*$'\n'})" \
            "repair the server's datalad, or set 'DataLad folder on the server' (This machine, in the GUI) or datalad.remote_bin to a working one"
    fi
else
    problem "cannot create a temporary directory on the server" "free space in its temp directory"
fi

# Its own repo only: a plain directory inside another repo is not our business.
real=$(cd "$study" 2>/dev/null && pwd -P)
if [[ -n "$real" && "$(git -C "$real" rev-parse --show-toplevel 2>/dev/null)" == "$real" ]]; then
    cd "$study" || exit 1
    if ! branch=$(git symbolic-ref -q --short HEAD); then
        problem "study repo $study has a detached HEAD" "check out its default branch there"
    elif [[ "$branch" == derivatives ]]; then
        problem "study repo $study is on the branch derivatives" "check out its default branch there"
    fi
    git diff-index --cached --quiet HEAD -- >/dev/null 2>&1 ||
        problem "study repo $study has staged changes or no commit" "commit or unstage them there"
    [[ ! -e "$(git rev-parse --git-path index.lock)" ]] ||
        problem "study repo $study has an index.lock" \
            "make sure no git process is running there, then remove .git/index.lock"
elif [[ -e "$study/.git" ]]; then
    out=$(git -C "$study" rev-parse --show-toplevel 2>&1)
    problem "git cannot read study repo $study (${out%%$'\n'*})" "repair the repo or its permissions"
else
    echo "Note: $study is not a git repository of its own; study repo checks skipped"
fi
exit "$bad"
