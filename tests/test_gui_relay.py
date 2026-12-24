"""gui_relay.py forwards a login-node port to the GUI its child command announces."""
import os
import subprocess
import sys
from pathlib import Path

from gui_node import announce_to_relay

RELAY = Path(__file__).resolve().parents[1] / "scripts" / "gui_relay.py"

# Stands in for `srun ... start_gui.sh`: serve, announce, then use the relay.
CHILD = r"""
import os, socket, sys, threading
srv = socket.create_server(("127.0.0.1", 0))
def serve():
    conn, _ = srv.accept()
    with conn:
        conn.sendall(b"echo:" + conn.recv(100))
threading.Thread(target=serve, daemon=True).start()
with open(os.environ["PRISM_RELAY_FILE"], "w") as f:
    f.write("127.0.0.1 %d" % srv.getsockname()[1])
with socket.create_connection(("127.0.0.1", int(os.environ["PRISM_RELAY_PORT"])), timeout=10) as c:
    c.sendall(b"hi")
    print(c.recv(100).decode())
print(os.environ["PRISM_RELAY_FILE"])
sys.exit(7)
"""


def test_relays_to_the_announced_target_and_ends_with_the_child():
    r = subprocess.run(
        [sys.executable, str(RELAY), sys.executable, "-c", CHILD],
        capture_output=True, text=True, timeout=60,
    )
    assert r.returncode == 7, r.stderr
    reply, target_file = r.stdout.split()
    assert reply == "echo:hi"
    assert not os.path.exists(target_file)  # nothing stale left behind


def test_announce_writes_the_target_only_under_a_relay(tmp_path):
    target = tmp_path / "t"
    assert announce_to_relay("node1", 5056, {}) == ""
    env = {"PRISM_RELAY_FILE": str(target), "PRISM_RELAY_PORT": "5055"}
    assert announce_to_relay("node1", 5056, env) == "5055"
    assert target.read_text() == "node1 5056"
