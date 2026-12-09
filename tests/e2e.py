"""Helpers for end-to-end tests, which run app.py under gunicorn and talk to it with git and HTTP;
their fixtures are in conftest.py."""

import base64
import contextlib
import http.client
import os
import shutil
import socket
import subprocess
import sys
from pathlib import Path
from typing import NamedTuple

import helpers
from repocapsule import storage

PROJECT_DIR = Path(__file__).resolve().parent.parent
USERNAME, PASSWORD = "git", "s3cret-long-enough-to-encrypt"
OTHER_PASSWORD = "another-s3cret-long-enough"


class Server(NamedTuple):
    port: int
    root: Path


class Response(NamedTuple):
    status: int
    headers: http.client.HTTPMessage
    body: bytes


@contextlib.contextmanager
def run_server(root, *gunicorn_args, **env):
    # Bind the socket here and hand it to gunicorn: connections queue in the backlog
    # until it is ready, so there is no port race and no need to poll for startup.
    sock = socket.create_server(("127.0.0.1", 0))
    port = sock.getsockname()[1]
    # Keep the server's cache of decrypted repos (and its lock) out of the real temp dir.
    tmp = Path(f"{root}.tmp")
    tmp.mkdir(exist_ok=True)
    env = {**os.environ, "REPOCAPSULE_DIR": str(root), "TMPDIR": str(tmp), **env}
    env.pop("GUNICORN_CMD_ARGS", None)
    proc = subprocess.Popen(
        [sys.executable, "-m", "gunicorn", "--bind", f"fd://{sock.fileno()}", *gunicorn_args],
        cwd=PROJECT_DIR, env=env, pass_fds=[sock.fileno()],
    )
    sock.close()
    try:
        yield Server(port, root)
    finally:
        proc.terminate()
        proc.wait(timeout=10)


def repo_url(server, repo, auth=f"{USERNAME}:{PASSWORD}"):
    creds = f"{auth}@" if auth else ""
    return f"http://{creds}127.0.0.1:{server.port}/{repo}"


def client_git(git_env, *args, cwd=None, check=True):
    return subprocess.run(["git", *args], cwd=cwd, env=git_env, check=check,
                          capture_output=True, text=True)


def request(server, path, auth=(USERNAME, PASSWORD), method="GET", body=None, headers=()):
    """Send a request with the path exactly as given (no client-side normalization)."""
    headers = dict(headers)
    if auth:
        headers["Authorization"] = "Basic " + base64.b64encode(":".join(auth).encode()).decode()
    conn = http.client.HTTPConnection("127.0.0.1", server.port, timeout=10)
    conn.request(method, path, body=body, headers=headers)
    resp = conn.getresponse()
    response = Response(resp.status, resp.headers, resp.read())
    conn.close()
    return response


def overview(server):
    """Fetch the overview page, without a password."""
    return request(server, "/", auth=None)


def capsule_paths(root, name):
    """Return the paths of the capsules stored for repo `name` under `root`."""
    store = storage.CapsuleStore(str(root), f"{root}.work")
    return [root / capsule.path for capsule in helpers.capsules(store, name)]


def sole_capsule(root, name):
    """Return the one capsule stored for repo `name` under `root`."""
    [capsule] = capsule_paths(root, name)
    return capsule


def new_capsule(root, name, stamp="20260101T000000Z.alice.00000000"):
    """Return a path for a capsule of repo `name` that a server could have written."""
    return root / f"{name}.{stamp}{storage.SUFFIX}"


def capsule_id(path):
    return helpers.capsule_fields(path.name).id


def make_conflict(server, git_env, work_repo, tmp_path, name):
    """Put repo `name` in conflict, as two servers pushing to it before syncing would.

    Return (capsule "a": main at "from-a", tag v1; capsule "b": main at "from-b" and branch
    only-b; a clone of "b"). Both sides start from work_repo's commit.
    """
    url = repo_url(server, f"{name}.git")
    client_git(git_env, "push", "--quiet", url, "main", cwd=work_repo)
    client_git(git_env, "commit", "--quiet", "--allow-empty", "-m", "from-b", cwd=work_repo)
    client_git(git_env, "push", "--quiet", url, "main", "main:only-b", cwd=work_repo)
    old_clone = tmp_path / "old-clone"
    client_git(git_env, "clone", "--quiet", url, str(old_clone))
    b = sole_capsule(server.root, name)
    kept = tmp_path / b.name
    shutil.copy(b, kept)
    client_git(git_env, "reset", "--quiet", "--hard", "HEAD~", cwd=work_repo)
    client_git(git_env, "commit", "--quiet", "--allow-empty", "-m", "from-a", cwd=work_repo)
    client_git(git_env, "tag", "v1", cwd=work_repo)
    client_git(git_env, "push", "--quiet", url, "+main", "v1", ":only-b", cwd=work_repo)
    a = sole_capsule(server.root, name)
    shutil.move(kept, b)  # synced in from the other server
    return capsule_id(a), capsule_id(b), old_clone
