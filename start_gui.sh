#!/bin/bash
# Start script for BIDS App Runner GUI

# On a bare SLURM login node, run the GUI on a compute node instead.
# PRISM_GUI_ON_LOGIN=1 keeps it here (e.g. when the queue is full).
if command -v sbatch >/dev/null 2>&1 && [ -z "${SLURM_JOB_ID:-}${SLURM_JOBID:-}" ] && [ -z "${PRISM_GUI_ON_NODE:-}${PRISM_GUI_ON_LOGIN:-}" ]; then
    echo "Starting the GUI on a compute node (PRISM_GUI_ON_LOGIN=1 keeps it on this login node)..."
    exec "$(dirname "${BASH_SOURCE[0]}")/scripts/start_gui_on_node.sh"
fi

# Get the project directory (same as this script's location)
PROJECT_DIR="$( cd "$( dirname "${BASH_SOURCE[0]}" )" && pwd )"
VENV_PATH="$PROJECT_DIR/.appsrunner"

# Activate virtual environment
if [ ! -d "$VENV_PATH" ]; then
    echo "Error: Virtual environment not found at $VENV_PATH"
    echo "Please run ./scripts/install.sh first"
    exit 1
fi
source "$VENV_PATH/bin/activate"

# Set PYTHONPATH to include the project directory
export PYTHONPATH="$PROJECT_DIR:$PYTHONPATH"

echo "--------------------------------------------------------"
echo "  BIDS App Runner GUI - Starting..."
echo "--------------------------------------------------------"

# Site settings (scratch root, remote DataLad server, data dir) come from
# site.env, read by the app itself -- see site.env.example. Missing files are
# fine: defaults are per-user.

# Run the app. (No password login; access is gated by the per-run token
# printed below, which is always required.)
PRISM_GUI_DISABLE_LOGIN=1 python "$PROJECT_DIR/prism_app_runner.py"
