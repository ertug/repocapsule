"""Tests of serve.py, which runs the server without a container."""

import os
import re
import socket
import subprocess
import sys

from e2e import PROJECT_DIR, Server, overview

SCRIPT = PROJECT_DIR / "serve.py"


def test_serves_a_relative_folder_from_any_folder(tmp_path):
    (tmp_path / "repos").mkdir()
    sock = socket.create_server(("127.0.0.1", 0))
    env = {k: v for k, v in os.environ.items() if k != "GUNICORN_CMD_ARGS"}
    proc = subprocess.Popen(
        [sys.executable, str(SCRIPT), "repos", "--bind", f"fd://{sock.fileno()}"],
        cwd=tmp_path, env={**env, "TMPDIR": str(tmp_path)}, pass_fds=[sock.fileno()],
    )
    try:
        resp = overview(Server(sock.getsockname()[1], tmp_path / "repos"))
        assert resp.status == 200 and b"No repositories yet" in resp.body
    finally:
        sock.close()
        proc.terminate()
        proc.wait(timeout=10)


def test_needs_a_folder():
    for args in ([], ["--bind", "127.0.0.1:0"]):
        result = subprocess.run([sys.executable, str(SCRIPT), *args],
                                capture_output=True, text=True, timeout=30, check=False)
        assert result.returncode != 0
        assert "usage: uv run serve.py <folder>" in result.stderr


def test_pins_the_requirements():
    block = re.search(r"^# /// script$(.*?)^# ///$", SCRIPT.read_text(), re.M | re.S)
    assert block
    pinned = set(re.findall(r'"([^"]+==[^"]+)"', block.group(1)))
    required = {line.strip() for line in (PROJECT_DIR / "requirements.txt").read_text().splitlines()
                if line.strip() and not line.startswith("#")}
    assert pinned == required
