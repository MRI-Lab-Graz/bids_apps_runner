#!/usr/bin/env python3
"""Run a command (the `srun` that starts the GUI) and relay a login-node port to it.

Usage: gui_relay.py COMMAND [ARGS...]

The GUI's node and port are only known once it runs, so it writes "host port"
into $PRISM_RELAY_FILE (shared filesystem). The relay listens on
127.0.0.1:$PRISM_RELAY_PORT, forwards bytes, and exits with the command --
so it can never outlive the GUI's job.
"""

import os
import signal
import socket
import subprocess
import sys
import threading
from pathlib import Path

START_PORT = 5055  # same as the GUI's; 5000 is AirPlay on Macs


def _listen():
    for port in range(START_PORT, START_PORT + 50):
        try:
            return socket.create_server(("127.0.0.1", port))
        except OSError:
            continue
    sys.exit(f"gui_relay: no free port from {START_PORT}")


def _pipe(src, dst):
    try:
        while chunk := src.recv(65536):
            dst.sendall(chunk)
        dst.shutdown(socket.SHUT_WR)
    except OSError:
        pass


def _forward(client, target_file):
    with client:
        try:
            host, port = target_file.read_text().split()
            upstream = socket.create_connection((host, int(port)), timeout=10)
        except (OSError, ValueError):
            return  # GUI not up yet, or gone
        with upstream:
            upstream.settimeout(None)
            back = threading.Thread(target=_pipe, args=(upstream, client), daemon=True)
            back.start()
            _pipe(client, upstream)
            back.join()


def _accept(server, target_file):
    while True:
        client, _ = server.accept()
        threading.Thread(target=_forward, args=(client, target_file), daemon=True).start()


def main(command):
    server = _listen()
    logs = Path(__file__).resolve().parents[1] / "logs"
    logs.mkdir(exist_ok=True)
    target_file = logs / f"gui_relay_{socket.gethostname()}_{os.getpid()}.target"
    env = dict(os.environ,
               PRISM_RELAY_PORT=str(server.getsockname()[1]),
               PRISM_RELAY_FILE=str(target_file))
    threading.Thread(target=_accept, args=(server, target_file), daemon=True).start()

    # Ctrl+C reaches the child from the terminal; we only need to outlast it.
    # A handler (not SIG_IGN) is reset in the child.
    signal.signal(signal.SIGINT, lambda *_: None)
    child = subprocess.Popen(command, env=env)
    for sig in (signal.SIGTERM, signal.SIGHUP):
        signal.signal(sig, lambda *_: child.terminate())
    try:
        return child.wait()
    finally:
        target_file.unlink(missing_ok=True)


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
