"""Which machine-settings entry applies here, and what may go into it."""

import re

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
