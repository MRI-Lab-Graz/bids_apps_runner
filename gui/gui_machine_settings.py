"""Which machine-settings entry applies here, and what may go into it."""

import json
import re
import subprocess
import sys
from pathlib import Path
from typing import Mapping

from flask import jsonify, request

from gui.site_config import remote_configured

_SCRIPTS = Path(__file__).resolve().parent.parent / "scripts"
sys.path.insert(0, str(_SCRIPTS))
import login_node_hygiene  # noqa: E402

SERVER_BIN_ERROR = (
    "DataLad folder on the server must be an absolute path of "
    "letters, digits, . _ - /"
)


def machine_id(system: str, host: str, on_slurm: bool) -> str:
    """One key for a whole cluster (the GUI moves between nodes), else per host."""
    if on_slurm:
        return "slurm"
    system = (system or "unknown").strip().lower()
    host = (host or "unknown").strip().lower()
    return re.sub(r"\s+", "_", f"{system}:{host}")


def machine_overrides(doc: dict, key: str) -> dict:
    """The saved entry for `key`. A cluster without one yet inherits the
    entries saved per node (file order, later wins)."""
    machines = doc.get("machines", {})
    if key in machines:
        return dict(machines[key])
    merged: dict = {}
    if key == "slurm":
        for name, entry in machines.items():
            if name.startswith("linux:"):
                merged.update(entry)
    return merged


def valid_server_bin(value: str) -> bool:
    """Empty, or an absolute path that is safe inside a remote shell command."""
    return re.fullmatch(r"(/[A-Za-z0-9._/-]*)?", value) is not None


def _cluster_server_bin(base_dir: Path) -> str:
    try:
        doc = json.loads((base_dir / "configs" / "cluster.json").read_text("utf-8"))
        return str(doc["datalad"]["remote_bin"] or "")
    except (OSError, ValueError, KeyError, TypeError):
        return ""


def _check_server_bin(host: str, folder: str) -> str:
    """Run the setup precheck for `folder` on the server. "" means it passed.
    A study path that does not exist limits it to the datalad probe."""
    cmd = ["ssh", "-o", "BatchMode=yes", "-o", "ConnectTimeout=15", host]
    cmd += ["bash", "-s", "--", "/nonexistent"] + ([folder] if folder else [])
    try:
        done = subprocess.run(
            login_node_hygiene.compute_node_cmd(cmd, time="00:05:00", mem="1G"),
            input=(_SCRIPTS / "setup_precheck_remote.sh").read_text("utf-8"),
            capture_output=True,
            text=True,
            timeout=330,
        )
    except subprocess.TimeoutExpired:
        return f"No answer from {host} within 5 minutes (the cluster may be busy)"
    if done.returncode == 0:
        return ""
    lines = done.stderr.strip().splitlines() or [f"exit code {done.returncode}"]
    # srun appends its own trailer after the command's error; keep it only if
    # it is all there is (srun itself failed).
    lines = [x for x in lines if not x.startswith("srun: ")] or lines
    if done.returncode == 255:
        return f"Could not reach {host}: {lines[-1]}"
    prefix = "PRECHECK: "
    problems = [x[len(prefix):] for x in lines if x.startswith(prefix)]
    return "\n".join(problems) or lines[-1]


def register_machine_settings_routes(app, *, base_dir: Path, site: Mapping[str, str]):
    @app.route("/server_datalad/check", methods=["POST"])
    def check_server_datalad():
        folder = (request.get_json(silent=True) or {}).get("folder", "")
        source = "yours"
        if folder == "":
            folder = _cluster_server_bin(base_dir)
            source = "cluster.json" if folder else "server"
        # ssh hands the folder to a remote shell, wherever it came from.
        if not isinstance(folder, str) or not valid_server_bin(folder):
            return jsonify({"error": SERVER_BIN_ERROR}), 400
        host = site.get("remote_ssh_host") or ""
        if remote_configured(site):
            message = _check_server_bin(host, folder)
            ok = not message
            message = message or f"DataLad works on {host}"
        else:
            ok = False
            message = (
                "No DataLad server configured: set PRISM_REMOTE_SSH_HOST and "
                "PRISM_REMOTE_BASE_PATH (see site.env.example)."
            )
        return jsonify(
            {"ok": ok, "folder": folder, "source": source, "host": host, "message": message}
        )
