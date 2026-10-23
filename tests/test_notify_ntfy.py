from pathlib import Path

SCRIPT = Path(__file__).resolve().parent.parent / "scripts" / "notify_ntfy.sh"


def _source() -> str:
    return SCRIPT.read_text()


class TestNotifyReliability:
    """Regression test: notify_ntfy.sh silently failed even when ntfy.sh
    itself was reachable (confirmed real incident, 2026-09-21). ntfy.sh
    round-robins across several backend IPs, at least one of which is
    routinely unreachable from this HPC, and IPv6 is unreachable from this
    host entirely ("Network is unreachable"). A bare `curl --max-time 10`
    with no retry hit a dead backend, timed out, and gave up -- reported as
    "failed to reach ntfy.sh" even though a plain `curl -v` to the same URL
    immediately afterward succeeded. Verified fix empirically: 3 real calls
    against the actual configured topic, one of which hit the same dead-IP
    timeout and was rescued by the retry.
    """

    def test_curl_call_forces_ipv4(self):
        assert "curl -4 " in _source(), (
            "IPv6 is unreachable from this host -- must skip it with -4, "
            "not waste a connection attempt on a route that never works"
        )

    def test_curl_call_retries(self):
        source = _source()
        assert "--retry" in source, (
            "a single bad IP from ntfy.sh's round-robin DNS must not kill "
            "the whole notification -- one retry against a re-resolved IP "
            "is what actually recovers from the routine bad-backend case"
        )

    def test_max_time_budget_accounts_for_the_retry(self):
        # the old 10s max-time barely covered ONE failed connection attempt
        # (confirmed: a dead backend took ~7.7s just to time out) -- with a
        # retry added, the overall budget must be large enough to survive
        # one bad attempt AND still complete a real one afterward.
        import re

        source = _source()
        curl_line = next(line for line in source.splitlines() if line.strip().startswith("curl -4"))
        match = re.search(r"--max-time (\d+)", curl_line)
        assert match, "no --max-time flag found on the curl invocation"
        assert int(match.group(1)) >= 20


class TestDedupeKey:
    """2026-10-23: a 20-task array failing identically sent 20 pushes.
    NTFY_DEDUPE_KEY lets only the first caller per key send; the rest exit 0
    silently. Unset key = unchanged behaviour."""

    def _run(self, tmp_path, key, n=3):
        import os
        import subprocess

        bindir = tmp_path / "bin"
        bindir.mkdir(exist_ok=True)
        calls = tmp_path / "calls.txt"
        fake = bindir / "curl"
        fake.write_text(f'#!/bin/sh\necho x >> "{calls}"\n')
        fake.chmod(0o755)
        env = {
            **os.environ,
            "PATH": f"{bindir}:{os.environ['PATH']}",
            "NTFY_SERVER": "http://example.invalid",
            "NTFY_TOPIC": "t",
            "NTFY_DEDUPE_DIR": str(tmp_path / "dedupe"),
        }
        if key:
            env["NTFY_DEDUPE_KEY"] = key
        for _ in range(n):
            r = subprocess.run(["bash", str(SCRIPT), "title", "msg"], env=env, capture_output=True)
            assert r.returncode == 0
        return len(calls.read_text().split()) if calls.exists() else 0

    def test_same_key_sends_once(self, tmp_path):
        assert self._run(tmp_path, "job123") == 1

    def test_no_key_sends_every_time(self, tmp_path):
        assert self._run(tmp_path, None) == 3

    def test_different_keys_each_send(self, tmp_path):
        assert self._run(tmp_path, "a", n=1) == 1
        assert self._run(tmp_path, "b", n=1) == 2  # calls.txt accumulates


def test_array_trap_templates_dedupe_per_array_job():
    src = (SCRIPT.parent / "hpc_datalad_runner.py").read_text()
    assert src.count("NTFY_DEDUPE_KEY") >= 2  # bids-app and subregion templates
