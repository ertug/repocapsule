"""Fixtures of the end-to-end tests; see e2e.py."""

import os
import subprocess

import pytest

from e2e import client_git, run_server


@pytest.fixture(scope="session")
def git_env(tmp_path_factory):
    """Environment for client-side git and gpg commands, isolated from the user's config."""
    home = tmp_path_factory.mktemp("home")
    gnupghome = home / "gnupg"
    gnupghome.mkdir(mode=0o700)
    yield {
        **os.environ,
        "HOME": str(home),
        "GNUPGHOME": str(gnupghome),
        "GIT_CONFIG_NOSYSTEM": "1",
        "GIT_CONFIG_GLOBAL": "/dev/null",
        "GIT_TERMINAL_PROMPT": "0",
        "GIT_AUTHOR_NAME": "Test", "GIT_AUTHOR_EMAIL": "test@example.com",
        "GIT_COMMITTER_NAME": "Test", "GIT_COMMITTER_EMAIL": "test@example.com",
    }
    subprocess.run(["gpgconf", "--homedir", str(gnupghome), "--kill", "gpg-agent"], check=False)


@pytest.fixture(scope="session")
def server(tmp_path_factory):
    with run_server(tmp_path_factory.mktemp("repos")) as srv:
        yield srv


@pytest.fixture
def repos(tmp_path):
    """An empty capsule directory for a test that needs its own server."""
    root = tmp_path / "repos"
    root.mkdir()
    return root


@pytest.fixture
def make_server(repos):
    """Start a server of its own on `repos`, with extra gunicorn arguments and environment."""
    return lambda *gunicorn_args, **env: run_server(repos, *gunicorn_args, **env)


@pytest.fixture
def work_repo(tmp_path, git_env):
    """A local repo with one commit."""
    work = tmp_path / "work"
    client_git(git_env, "init", "--quiet", "--initial-branch=main", str(work))
    (work / "a.txt").write_text("hello\n")
    client_git(git_env, "add", ".", cwd=work)
    client_git(git_env, "commit", "--quiet", "-m", "init", cwd=work)
    return work
