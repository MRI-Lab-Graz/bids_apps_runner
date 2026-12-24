"""Helpers for running the GUI in its own small compute-node allocation."""

import os

LOCAL_REFUSAL = (
    "Local execution is disabled while the GUI runs in its own small "
    "compute-node allocation: a container started here would compete with "
    "the GUI for that allocation's few cores and memory. Use HPC / SLURM "
    "(cohort submit) instead. --dry-run is still allowed."
)


def gui_on_node(env=None):
    """True iff PRISM_GUI_ON_NODE is set to something other than empty/0."""
    env = os.environ if env is None else env
    return env.get("PRISM_GUI_ON_NODE", "").strip() not in ("", "0")


def local_run_refused(runner_args, env=None):
    """Return LOCAL_REFUSAL if a local run must be refused, else None."""
    if gui_on_node(env) and "--dry-run" not in runner_args:
        return LOCAL_REFUSAL
    return None


def announce_to_relay(host, port, env=None):
    """Tell gui_relay.py where this GUI listens. Returns the login-node port it
    relays from, or "" when no relay started this GUI."""
    env = os.environ if env is None else env
    target, relay_port = env.get("PRISM_RELAY_FILE"), env.get("PRISM_RELAY_PORT")
    if not (target and relay_port):
        return ""
    with open(target, "w", encoding="utf-8") as f:
        f.write(f"{host} {port}")
    return relay_port


def format_tunnel_recipe(node, port, token, login_host):
    """Instructions for reaching the node-hosted GUI from a laptop."""
    return (
        "GUI is running on a compute node. To open it from your computer:\n"
        f"  1. Terminal:  ssh -L {port}:{node}:{port} {login_host}\n"
        f"  2. or VS Code: PORTS tab -> Forward a Port -> {node}:{port}\n"
        f"  3. Browse to: http://localhost:{port}/?token={token}\n"
    )
