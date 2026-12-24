#!/bin/bash
# Run the GUI on a compute node (never on the login node).
# Inside an existing allocation it just starts the GUI; otherwise it opens an
# interactive srun and starts the GUI there, relaying a login-node port to it
# (scripts/gui_relay.py). Env: PRISM_COMPUTE_PARTITION,
# PRISM_GUI_TIME (default 08:00:00), PRISM_LOGIN_HOST.
set -euo pipefail

REPO="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"

if [ -n "${SLURM_JOB_ID:-}" ]; then
    export PRISM_GUI_ON_NODE=1 PRISM_GUI_HOST="$(hostname)" PRISM_LOGIN_HOST="${PRISM_LOGIN_HOST:-$(hostname)}"
    exec "$REPO/start_gui.sh"
fi

if ! command -v srun >/dev/null 2>&1; then
    echo "srun not found: run this on the cluster" >&2
    exit 2
fi

args=(--pty)
[ -n "${PRISM_COMPUTE_PARTITION:-}" ] && args+=("--partition=$PRISM_COMPUTE_PARTITION")
args+=(--cpus-per-task=2 --mem=4G "--time=${PRISM_GUI_TIME:-08:00:00}"
       "--export=ALL,PRISM_GUI_ON_NODE=1,PRISM_LOGIN_HOST=${PRISM_LOGIN_HOST:-$(hostname)}")

# The relay runs srun as its child, so it lives exactly as long as the job and
# a plain `localhost:<port>` forward reaches whichever node the GUI got.
exec python3 "$REPO/scripts/gui_relay.py" srun "${args[@]}" bash -c 'export PRISM_GUI_HOST=$(hostname); exec "$0"' "$REPO/start_gui.sh"
