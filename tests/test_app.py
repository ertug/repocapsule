"""Tests of app.py: end-to-end ones run it under gunicorn and talk to it with git and HTTP,
and unit tests at the end cover its request and response parsing."""

import base64
import hashlib
import io
import os
import re
import shutil
import subprocess
import sys
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

import pytest

from e2e import (
    OTHER_PASSWORD,
    PASSWORD,
    PROJECT_DIR,
    USERNAME,
    capsule_id,
    capsule_paths,
    client_git,
    make_conflict,
    new_capsule,
    overview,
    repo_url,
    request,
    sole_capsule,
)
from helpers import capsule_fields, damage, plaintext_message
from repocapsule import PROJECT_URL, __version__, app, storage


def _default_branch(git_env, url, tmp_path):
    """Clone `url` and return the branch the clone checked out."""
    clone = tmp_path / "clone"
    client_git(git_env, "clone", "--quiet", url, str(clone))
    return client_git(git_env, "branch", "--show-current", cwd=clone).stdout.strip()


def _name_after_checksum(capsule):
    """Rename `capsule` so that its id is the checksum of its contents; return its new path."""
    with capsule.open("rb") as f:
        checksum = hashlib.file_digest(f, "sha256").hexdigest()[:8]
    stamp = capsule.name.removesuffix(storage.SUFFIX)[:-8] + checksum
    return capsule.rename(capsule.with_name(stamp + storage.SUFFIX))


def _gpg(git_env, *args, passphrase=PASSWORD, check=True):
    # Encrypt as the server does (gpg.Encryption.encrypt): gpg's default key stretching takes
    # ~0.1s per message, paid again by every request that decrypts it.
    return subprocess.run(["gpg", "--batch", "--quiet", "--yes", "--pinentry-mode", "loopback",
                           "--passphrase-fd", "0", "--compress-algo", "none",
                           "--s2k-count", "65536", *args],
                          env=git_env, input=passphrase, check=check,
                          capture_output=True, text=True)


def _decrypt(git_env, capsule, tmp_path, passphrase=PASSWORD):
    """Decrypt a stored capsule with plain gpg and return the path of the plaintext bundle."""
    plain = tmp_path / (capsule.name.removesuffix(".gpg"))
    _gpg(git_env, "--output", str(plain), "--decrypt", str(capsule), passphrase=passphrase)
    return plain


def _write_capsule(git_env, work_repo, capsule, tmp_path):
    """Store `work_repo` as an encrypted capsule the way it would be moved in by hand, named
    after its checksum instead of the id in path `capsule`; return its path."""
    plain = tmp_path / "plain.bundle"
    client_git(git_env, "bundle", "create", "--quiet", str(plain), "--all", cwd=work_repo)
    capsule.parent.mkdir(parents=True, exist_ok=True)
    _gpg(git_env, "--symmetric", "--output", str(capsule), str(plain))
    return _name_after_checksum(capsule)


@pytest.fixture(scope="session")
def guarded(server, git_env, tmp_path_factory):
    """The name of a repo on `server` with password PASSWORD."""
    work = tmp_path_factory.mktemp("guarded")
    client_git(git_env, "init", "--quiet", "--initial-branch=main", str(work))
    client_git(git_env, "commit", "--quiet", "--allow-empty", "-m", "init", cwd=work)
    client_git(git_env, "push", repo_url(server, "guarded.git"), "main", cwd=work)
    return "guarded"


# Credential parsing is covered by test_credentials; these cover the 401 for no password, and for
# a wrong one on both the read and the push path.
@pytest.mark.parametrize("auth, service", [
    (None, "git-upload-pack"),
    ((USERNAME, OTHER_PASSWORD), "git-upload-pack"),
    ((USERNAME, OTHER_PASSWORD), "git-receive-pack"),
])
def test_rejects_bad_or_missing_credentials(server, guarded, auth, service):
    resp = request(server, f"/{guarded}.git/info/refs?service={service}", auth=auth)
    assert resp.status == 401
    assert resp.headers["WWW-Authenticate"] == 'Basic realm="git"'


def test_upload_is_not_read_before_the_password_is_checked(server, guarded):
    # Announces a body it never sends: the server must answer without waiting for it.
    resp = request(server, f"/{guarded}.git/git-receive-pack", auth=(USERNAME, OTHER_PASSWORD),
                   method="POST", headers={"Content-Length": str(10**9)})
    assert resp.status == 401


@pytest.mark.parametrize("username", ["bob", "", "a.b@example.com"])
def test_any_username_can_read(server, guarded, username):
    resp = request(server, f"/{guarded}.git/info/refs?service=git-upload-pack",
                   auth=(username, PASSWORD))
    assert resp.status == 200


@pytest.mark.parametrize("username", ["", "a.b@example.com"])
def test_push_needs_a_username_that_can_name_a_capsule(server, guarded, username):
    resp = request(server, f"/{guarded}.git/info/refs?service=git-receive-pack",
                   auth=(username, PASSWORD))
    assert resp.status == 403 and b"needs a username" in resp.body


def test_capsule_is_named_after_the_pushing_user(server, git_env, work_repo):
    client_git(git_env, "push", repo_url(server, "named.git", auth=f"bob:{PASSWORD}"), "main",
               cwd=work_repo)
    assert capsule_fields(sole_capsule(server.root, "named").name).user == "bob"


def test_creating_a_repo_needs_a_long_password(server, git_env, work_repo):
    url = repo_url(server, "weak.git", auth=f"{USERNAME}:short")
    result = client_git(git_env, "push", url, "main", cwd=work_repo, check=False)
    assert result.returncode != 0
    assert "must be at least 24 characters" in result.stderr
    assert not capsule_paths(server.root, "weak")


def test_push_creates_repo_and_clone_round_trips(server, git_env, work_repo, tmp_path):
    # git sends a push chunked, without a Content-Length, once its pack exceeds http.postBuffer
    # (1MiB by default).
    (work_repo / "big.bin").write_bytes(os.urandom(3 * 1024 * 1024))
    client_git(git_env, "add", "big.bin", cwd=work_repo)
    client_git(git_env, "commit", "--quiet", "-m", "big", cwd=work_repo)
    push = client_git({**git_env, "GIT_TRACE_CURL": "1", "GIT_TRACE_CURL_NO_DATA": "1"},
                      "push", repo_url(server, "work/project.git"), "main", cwd=work_repo)
    assert "=> Send header: Transfer-Encoding: chunked" in push.stderr

    capsule = sole_capsule(server.root, "work/project")
    assert b"big.bin" not in capsule.read_bytes()
    assert _gpg(git_env, "--decrypt", str(capsule), passphrase="wrong", check=False).returncode
    client_git(git_env, "bundle", "verify", "--quiet", str(_decrypt(git_env, capsule, tmp_path)),
               cwd=work_repo)

    clone = tmp_path / "clone"
    client_git(git_env, "clone", "--quiet", repo_url(server, "work/project.git"), str(clone))
    assert (clone / "big.bin").read_bytes() == (work_repo / "big.bin").read_bytes()
    assert (clone / "a.txt").read_text() == "hello\n"


def test_dot_git_is_optional_in_urls(server, git_env, work_repo, tmp_path):
    client_git(git_env, "push", repo_url(server, "work/plain"), "main", cwd=work_repo)
    clone = tmp_path / "clone"
    client_git(git_env, "clone", "--quiet", repo_url(server, "work/plain.git"), str(clone))
    assert (clone / "a.txt").read_text() == "hello\n"


def test_capsule_is_encrypted_with_the_password_of_its_first_push(
        server, git_env, work_repo, tmp_path):
    url = repo_url(server, "theirs.git", auth=f"{USERNAME}:{OTHER_PASSWORD}")
    client_git(git_env, "push", url, "main", cwd=work_repo)
    _decrypt(git_env, sole_capsule(server.root, "theirs"), tmp_path, passphrase=OTHER_PASSWORD)


def test_push_to_existing_repo(server, git_env, work_repo, tmp_path):
    url = repo_url(server, "existing.git")
    client_git(git_env, "push", url, "main", cwd=work_repo)

    clone = tmp_path / "clone"
    client_git(git_env, "clone", "--quiet", url, str(clone))
    (clone / "a.txt").write_text("changed\n")
    client_git(git_env, "commit", "--quiet", "-am", "second", cwd=clone)
    client_git(git_env, "push", "--quiet", cwd=clone)

    plain = _decrypt(git_env, sole_capsule(server.root, "existing"), tmp_path)
    heads = client_git(git_env, "bundle", "list-heads", str(plain), "refs/heads/main").stdout
    assert heads.split()[0] == client_git(git_env, "rev-parse", "HEAD", cwd=clone).stdout.strip()


def test_serves_repo_created_outside_the_server(server, git_env, work_repo, tmp_path):
    _write_capsule(git_env, work_repo, new_capsule(server.root, "external"), tmp_path)

    clone = tmp_path / "clone"
    client_git(git_env, "clone", "--quiet", repo_url(server, "external.git"), str(clone))
    assert (clone / "a.txt").exists()


@pytest.mark.parametrize("branches, expected", [
    (["aaa", "main"], "main"),
    (["trunk", "master"], "master"),
    (["aaa", "trunk"], "trunk"),
    (["zzz", "dev"], "dev"),
])
def test_clone_checks_out_the_default_branch(
        server, git_env, work_repo, tmp_path, branches, expected):
    url = repo_url(server, f"head-{'-'.join(branches)}.git")
    client_git(git_env, "push", url, *(f"main:{b}" for b in branches), cwd=work_repo)
    assert _default_branch(git_env, url, tmp_path) == expected
    assert (tmp_path / "clone" / "a.txt").exists()


def test_deleting_heads_branch_moves_head(server, git_env, work_repo, tmp_path):
    url = repo_url(server, "moved.git")
    client_git(git_env, "push", url, "main", "main:dev", cwd=work_repo)
    client_git(git_env, "push", url, ":main", cwd=work_repo)
    assert _default_branch(git_env, url, tmp_path) == "dev"


def test_deleting_every_branch_removes_the_capsule(server, git_env, work_repo):
    url = repo_url(server, "deleted.git")
    client_git(git_env, "push", url, "main", "main:dev", cwd=work_repo)
    client_git(git_env, "push", url, ":main", ":dev", cwd=work_repo)
    assert not capsule_paths(server.root, "deleted")
    assert request(server, "/deleted.git/info/refs?service=git-upload-pack").status == 404


def test_deleting_a_nested_repo_keeps_its_folders(server, git_env, work_repo):
    client_git(git_env, "push", repo_url(server, "gone/deep/app.git"), "main", cwd=work_repo)
    client_git(git_env, "push", repo_url(server, "gone/deep/app.git"), ":main", cwd=work_repo)
    assert list((server.root / "gone" / "deep").iterdir()) == []
    client_git(git_env, "push", repo_url(server, "gone/deep/app.git"), "main", cwd=work_repo)
    assert sole_capsule(server.root, "gone/deep/app")


def test_non_ascii_repo_name_is_rejected(server, git_env, work_repo):
    before = sorted(server.root.iterdir())
    push = client_git(git_env, "push", repo_url(server, "caf%C3%A9.git"), "main", cwd=work_repo,
                      check=False)
    assert push.returncode != 0 and "not a valid repository path" in push.stderr
    assert sorted(server.root.iterdir()) == before


def test_push_that_changes_no_ref_leaves_the_capsule_alone(server, git_env, work_repo):
    url = repo_url(server, "unchanged.git")
    client_git(git_env, "push", url, "main", cwd=work_repo)
    capsule = sole_capsule(server.root, "unchanged")
    before = capsule.read_bytes()  # gpg output differs on every write

    # git itself skips the request for up-to-date or non-fast-forward pushes, so send a
    # receive-pack request that carries no ref updates (just a flush packet).
    resp = request(server, "/unchanged.git/git-receive-pack", method="POST", body=b"0000",
                   headers={"Content-Type": "application/x-git-receive-pack-request"})
    assert resp.status == 200
    assert capsule.read_bytes() == before


def test_failed_capsule_write_keeps_old_capsule_and_creates_no_folders(
        tmp_path, git_env, work_repo, repos, make_server):
    shim = tmp_path / "bin"
    shim.mkdir()
    real_git = shutil.which("git")
    (shim / "git").write_text('#!/bin/sh\n'
                              'case " $* " in *" bundle create "*) exit 1;; esac\n'
                              f'exec {real_git} "$@"\n')
    (shim / "git").chmod(0o755)
    kept = _write_capsule(git_env, work_repo, new_capsule(repos, "kept"), tmp_path)
    before = kept.read_bytes()

    with make_server(PATH=f"{shim}:{os.environ['PATH']}") as srv:
        client_git(git_env, "commit", "--quiet", "--allow-empty", "-m", "second", cwd=work_repo)
        result = client_git(git_env, "push", repo_url(srv, "kept.git"), "main", cwd=work_repo,
                            check=False)
        fresh = client_git(git_env, "push", repo_url(srv, "fresh/nested.git"), "main",
                           cwd=work_repo, check=False)

    assert result.returncode != 0 and fresh.returncode != 0
    assert kept.read_bytes() == before
    assert list(repos.iterdir()) == [kept]


def test_tampered_capsule_is_not_served(server, git_env, work_repo, tmp_path):
    url = repo_url(server, "tampered.git")
    client_git(git_env, "push", url, "main", cwd=work_repo)
    capsule = sole_capsule(server.root, "tampered")
    damage(capsule)

    # Indistinguishable from a capsule the sync app is still writing.
    response = request(server, "/tampered.git/info/refs?service=git-upload-pack")
    assert response.status == 503 and response.headers["Retry-After"] == "30"
    result = client_git(git_env, "clone", "--quiet", url, str(tmp_path / "clone"), check=False)
    assert result.returncode != 0 and "can't be read yet" in result.stderr


def test_plaintext_capsule_is_not_served(server, git_env, work_repo, tmp_path):
    """Whoever can write to the storage can make an OpenPGP message without any password, which
    gpg reads without asking for one."""
    url = repo_url(server, "forged.git")
    client_git(git_env, "push", url, "main", cwd=work_repo)
    capsule = sole_capsule(server.root, "forged")
    forged = new_capsule(server.root, "forged", "20270101T000000Z.alice.deadbeef")
    plain = _decrypt(git_env, capsule, tmp_path)
    forged.write_bytes(plaintext_message(plain))
    forged = _name_after_checksum(forged)
    capsule.unlink()

    for auth in ((USERNAME, PASSWORD), (USERNAME, "any-other-password-long-enough")):
        response = request(server, "/forged.git/info/refs?service=git-upload-pack", auth=auth)
        assert response.status == 503
    result = client_git(git_env, "clone", "--quiet", url, str(tmp_path / "clone"), check=False)
    assert result.returncode != 0 and "can't be read yet" in result.stderr


@pytest.mark.skipif(os.geteuid() == 0, reason="root ignores folder permissions")
def test_push_to_an_unwritable_folder_explains_itself(
        git_env, work_repo, repos, make_server, tmp_path):
    with make_server() as srv:
        url = repo_url(srv, "app.git")
        client_git(git_env, "push", url, "main", cwd=work_repo)
        before = sorted(repos.iterdir())

        repos.chmod(0o555)
        try:
            result = client_git(git_env, "push", url, "main:other", cwd=work_repo, check=False)
            assert result.returncode != 0
            assert "remote: error: cannot push to app.git: the server can't write" in result.stderr
            assert "returned error: 500" in result.stderr

            # Reading needs no write access, and a wrong password learns nothing about it.
            client_git(git_env, "clone", "--quiet", url, str(tmp_path / "clone"))
            wrong_url = repo_url(srv, "app.git", auth=f"{USERNAME}:{OTHER_PASSWORD}")
            wrong = client_git(git_env, "push", wrong_url, "main:other", cwd=work_repo, check=False)
            assert wrong.returncode != 0 and "can't write" not in wrong.stderr
        finally:
            repos.chmod(0o755)
        assert sorted(repos.iterdir()) == before

        client_git(git_env, "push", url, "main:other", cwd=work_repo)


def test_concurrent_pushes_all_land_and_reads_succeed(
        tmp_path, git_env, work_repo, repos, make_server):
    branches = [f"b{i}" for i in range(6)]
    with make_server("--workers", "2") as srv:
        url = repo_url(srv, "busy.git")
        client_git(git_env, "push", url, "main", cwd=work_repo)
        with ThreadPoolExecutor(2 * len(branches)) as pool:
            pushes = [pool.submit(client_git, git_env, "push", url, f"main:{b}", cwd=work_repo)
                      for b in branches]
            reads = [pool.submit(client_git, git_env, "ls-remote", url) for _ in branches]
            for future in pushes + reads:
                future.result()
    plain = _decrypt(git_env, sole_capsule(repos, "busy"), tmp_path)
    heads = client_git(git_env, "bundle", "list-heads", str(plain)).stdout
    assert {line.split()[1] for line in heads.splitlines()} >= {f"refs/heads/{b}" for b in branches}


def test_repo_with_two_capsules_is_a_conflict(server, git_env, work_repo, tmp_path):
    url = repo_url(server, "split/app.git")
    client_git(git_env, "push", url, "main", cwd=work_repo)
    other = _write_capsule(git_env, work_repo, new_capsule(server.root, "split/app"), tmp_path)
    capsules = capsule_paths(server.root, "split/app")

    clone = client_git(git_env, "clone", "--quiet", url, str(tmp_path / "clone"), check=False)
    assert clone.returncode != 0
    assert "split/app.git has more than one capsule" in clone.stderr
    # Each on one line of the wrapped message: a push still syncing first, then a conflict.
    assert "Cloud storage may still be syncing a push" in clone.stderr
    assert "again shortly. If this lasts, it is a conflict:" in clone.stderr
    assert f"split/{other.name}" in clone.stderr
    capsule_urls = [f"http://127.0.0.1:{server.port}/split/app@{capsule_id(c)}.git"
                    for c in capsules]
    for capsule_url in capsule_urls:
        assert capsule_url in clone.stderr

    client_git(git_env, "commit", "--quiet", "--allow-empty", "-m", "second", cwd=work_repo)
    push = client_git({**git_env, "GIT_CURL_VERBOSE": "1"}, "push", url, "main", cwd=work_repo,
                      check=False)
    assert push.returncode != 0 and "split/app.git has more than one capsule" in push.stderr
    assert "POST " not in push.stderr  # refused before uploading anything
    for capsule_url in capsule_urls:
        assert capsule_url in push.stderr
    assert capsule_paths(server.root, "split/app") == capsules

    for i, capsule in enumerate(capsules):
        capsule_url = repo_url(server, f"split/app@{capsule_id(capsule)}.git")
        clone = tmp_path / f"capsule-{i}"
        client_git(git_env, "clone", "--quiet", capsule_url, str(clone))
        assert client_git(git_env, "log", "--format=%s", cwd=clone).stdout == "init\n"
        push = client_git(git_env, "push", capsule_url, "main", cwd=work_repo, check=False)
        assert push.returncode != 0 and "read-only" in push.stderr
    assert capsule_paths(server.root, "split/app") == capsules

    other.unlink()  # resolved by hand
    client_git(git_env, "push", url, "main", cwd=work_repo)
    gone = f"/split/app@{capsule_id(other)}.git/info/refs?service=git-upload-pack"
    assert request(server, gone).status == 404


def _log(git_env, repo, *revs):
    return client_git(git_env, "log", "--format=%s", *revs, cwd=repo).stdout.split()


def _resolve_as_documented(server, git_env, tmp_path, name, a, b):
    """Run the steps in docs/advanced-usage.md to resolve conflict of capsules `a` and `b` of
    repo `name`; return the branches the second fetch rejected."""
    resolve = tmp_path / "app-resolve"
    run = lambda *args, check=True: client_git(git_env, *args, cwd=resolve, check=check)  # noqa: E731
    client_git(git_env, "init", "--quiet", "-b", "resolving", str(resolve))
    run("remote", "add", "a", repo_url(server, f"{name}@{a}.git"))
    run("remote", "add", "b", repo_url(server, f"{name}@{b}.git"))
    run("fetch", "--quiet", "a", "refs/*:refs/*")
    fetch = run("fetch", "b", "refs/*:refs/*", check=False)
    rejected = [line.split()[2] for line in fetch.stderr.splitlines()
                if line.startswith(" ! [rejected]")]
    assert (fetch.returncode != 0) == bool(rejected)
    for branch in rejected:
        run("switch", "--quiet", branch)
        run("merge", "--quiet", f"b/{branch}")
    run("push", "--quiet", repo_url(server, f"{name}@{a}+{b}.git"), "refs/heads/*", "refs/tags/*")
    return rejected


def test_resolving_a_conflict_as_documented(server, git_env, work_repo, tmp_path):
    a, b, old_clone = make_conflict(server, git_env, work_repo, tmp_path, "readme/app")
    assert _resolve_as_documented(server, git_env, tmp_path, "readme/app", a, b) == ["main"]

    capsule = sole_capsule(server.root, "readme/app")
    assert capsule_id(capsule) not in (a, b)
    clone = tmp_path / "clone"
    client_git(git_env, "clone", "--quiet", repo_url(server, "readme/app.git"), str(clone))
    assert {"from-a", "from-b", "init"} <= set(_log(git_env, clone))
    assert _log(git_env, clone, "-1", "origin/only-b") == ["from-b"]
    assert client_git(git_env, "tag", cwd=clone).stdout == "v1\n"
    client_git(git_env, "pull", "--quiet", cwd=old_clone)
    assert _log(git_env, old_clone) == _log(git_env, clone, "main")
    assert request(server, f"/readme/app@{a}.git/info/refs?service=git-upload-pack").status \
        == 404


def test_resolving_a_conflict_left_by_a_crash(server, git_env, work_repo, tmp_path):
    """A crash between writing a capsule and deleting the old one leaves two capsules, one
    behind the other; the steps in docs/advanced-usage.md resolve that too, with nothing to
    merge."""
    url = repo_url(server, "crash/app.git")
    client_git(git_env, "push", "--quiet", url, "main", cwd=work_repo)
    older = sole_capsule(server.root, "crash/app")
    kept = tmp_path / older.name
    shutil.copy(older, kept)
    client_git(git_env, "commit", "--quiet", "--allow-empty", "-m", "newer", cwd=work_repo)
    client_git(git_env, "push", "--quiet", url, "main", cwd=work_repo)
    newer = sole_capsule(server.root, "crash/app")
    shutil.move(kept, older)  # never deleted

    a, b = capsule_id(older), capsule_id(newer)
    assert _resolve_as_documented(server, git_env, tmp_path, "crash/app", a, b) == []
    clone = tmp_path / "clone"
    client_git(git_env, "clone", "--quiet", url, str(clone))
    assert _log(git_env, clone) == _log(git_env, work_repo)


def _on_pre_push(repo, script):
    """Run shell `script` in the client's pre-push hook of `repo`: after git has read the
    server's refs, and before it uploads, as a sync app could change storage then."""
    hook = Path(repo) / ".git" / "hooks" / "pre-push"
    hook.write_text(f"#!/bin/sh\n{script}\n")
    hook.chmod(0o755)


def test_conflict_arising_while_pushing_rejects_the_push(server, git_env, work_repo, tmp_path):
    url = repo_url(server, "race/new.git")
    client_git(git_env, "push", "--quiet", url, "main", cwd=work_repo)
    capsule = sole_capsule(server.root, "race/new")
    # A copy has the checksum of the original, so it differs in the time only.
    other = new_capsule(server.root, "race/new", f"20260101T000000Z.alice.{capsule_id(capsule)}")
    _on_pre_push(work_repo, f"cp '{capsule}' '{other}'")
    client_git(git_env, "commit", "--quiet", "--allow-empty", "-m", "second", cwd=work_repo)
    push = client_git(git_env, "push", url, "main", cwd=work_repo, check=False)
    # git shows the server's message only for its first request, not the upload.
    assert push.returncode != 0 and "HTTP 409" in push.stderr
    assert capsule_paths(server.root, "race/new") == sorted([capsule, other])
    retry = client_git(git_env, "push", url, "main", cwd=work_repo, check=False)
    assert retry.returncode != 0 and "race/new.git has more than one capsule" in retry.stderr


def test_conflict_resolved_while_pushing_rejects_the_push(server, git_env, work_repo, tmp_path):
    a, b, _ = make_conflict(server, git_env, work_repo, tmp_path, "race/gone")
    [kept, removed] = capsule_paths(server.root, "race/gone")
    # Another resolution replaced the capsules between the advertisement and the upload.
    _on_pre_push(work_repo, f"rm '{removed}'")
    # A branch the remaining capsule lacks, so that git itself would have no reason to refuse.
    push = client_git(git_env, "push", repo_url(server, f"race/gone@{a}+{b}.git"), "main:brand-new",
                      cwd=work_repo, check=False)
    assert push.returncode != 0 and "HTTP 409" in push.stderr
    assert capsule_paths(server.root, "race/gone") == [kept]
    refs = client_git(git_env, "ls-remote", repo_url(server, "race/gone.git")).stdout
    assert "brand-new" not in refs


def test_push_listing_capsules_after_the_conflict_is_resolved(server, git_env, work_repo, tmp_path):
    a, b, _ = make_conflict(server, git_env, work_repo, tmp_path, "stale/app")
    [kept, removed] = capsule_paths(server.root, "stale/app")
    removed.unlink()
    push = client_git(git_env, "push", repo_url(server, f"stale/app@{a}+{b}.git"), "main:brand-new",
                      cwd=work_repo, check=False)
    assert push.returncode != 0 and "stale/app.git is not in conflict" in push.stderr
    assert f"http://127.0.0.1:{server.port}/stale/app.git" in push.stderr
    assert "more than one capsule" not in push.stderr
    assert capsule_paths(server.root, "stale/app") == [kept]


def test_resolving_push_must_list_every_capsule(server, git_env, work_repo, tmp_path):
    """The other wrong lists are covered by test_storage.py."""
    a, b, _ = make_conflict(server, git_env, work_repo, tmp_path, "missing/app")
    capsules = capsule_paths(server.root, "missing/app")
    push = client_git(git_env, "push", repo_url(server, f"missing/app@{a}+00000000.git"),
                      "main", cwd=work_repo, check=False)
    assert push.returncode != 0 and f"Not listed: {b}." in push.stderr
    assert "Not a capsule of missing/app.git: 00000000." in push.stderr
    assert "missing/app.git has more than one capsule" in push.stderr
    assert capsule_paths(server.root, "missing/app") == capsules


def test_url_listing_capsules_cant_be_fetched(server, git_env, work_repo, tmp_path):
    a, b, _ = make_conflict(server, git_env, work_repo, tmp_path, "fetch/app")
    resp = request(server, f"/fetch/app@{a}+{b}.git/info/refs?service=git-upload-pack")
    assert resp.status == 403 and b"can only be pushed to" in resp.body


def test_git_responses_have_a_content_length(server, git_env, work_repo):
    client_git(git_env, "push", repo_url(server, "sized.git"), "main", cwd=work_repo)
    resp = request(server, "/sized.git/info/refs?service=git-upload-pack")
    assert resp.status == 200
    assert resp.headers["Transfer-Encoding"] is None
    assert int(resp.headers["Content-Length"]) == len(resp.body) > 0


def test_protocol_v2(server, git_env, work_repo):
    url = repo_url(server, "v2.git")
    client_git(git_env, "push", url, "main", cwd=work_repo)
    result = client_git({**git_env, "GIT_TRACE_PACKET": "1"},
                        "-c", "protocol.version=2", "ls-remote", url)
    assert "version 2" in result.stderr
    assert "refs/heads/main" in result.stdout


# The overview is only GET of "/".
@pytest.mark.parametrize("method, path", [("POST", "/"), ("GET", "/index.html"),
                                          ("GET", "/my-app"), ("GET", "/favicon.ico")])
def test_non_repo_paths_are_404(server, method, path):
    assert request(server, path, method=method).status == 404


@pytest.mark.parametrize("path", ["/../escape.git/info/refs?service=git-receive-pack",
                                  "/a/../../escape.git/info/refs?service=git-receive-pack"])
def test_path_traversal_is_rejected(server, path):
    assert request(server, path).status == 400
    assert not capsule_paths(server.root.parent, "escape")


def test_nul_in_repo_path_is_rejected(server):
    assert request(server, "/a%00b.git/info/refs?service=git-upload-pack").status == 400


@pytest.mark.parametrize("method, path", [("POST", "/"), ("GET", "/index.html"),
                                          ("GET", "/../escape.git/info/refs")])
def test_authentication_comes_before_routing(server, method, path):
    assert request(server, path, auth=None, method=method).status == 401


def test_overview_url_is_logged(repos, make_server, tmp_path):
    log = tmp_path / "server.log"
    with make_server("--error-logfile", str(log)) as srv:
        # Answered only once a worker runs, which the master forks after logging the URL.
        assert overview(srv).status == 200
        text = log.read_text()
    assert f"  repocapsule {__version__} is ready\n" in text
    assert "To see an overview of your repos, open this URL in a browser:" in text
    [port] = re.findall(r"^    http://localhost:(\d+)/$", text, re.M)
    assert int(port) == srv.port
    assert f"  Documentation and source: {PROJECT_URL}\n" in text


def _startup_log(srv, log):
    """Return the startup log `log` of server `srv`, complete once a worker answers a request,
    since the master forks workers only after logging."""
    overview(srv)
    return log.read_text()


def test_startup_logs_capsules_not_matching_their_checksum(git_env, work_repo, repos, make_server,
                                                         tmp_path):
    with make_server() as srv:
        for name in ("intact", "work/rotten"):
            client_git(git_env, "push", repo_url(srv, f"{name}.git"), "main", cwd=work_repo)
    capsule = sole_capsule(repos, "work/rotten")
    damage(capsule)

    log = tmp_path / "server.log"
    with make_server("--error-logfile", str(log)) as srv:
        text = _startup_log(srv, log)
    assert (f"[WARNING] \n{'=' * 72}\n"
            "  Integrity check: 1 capsule(s) don't match the checksum in their name\n") in text
    assert f"\n    work/{capsule.name}\n" in text
    assert text.index("Integrity check:") < text.index(f"repocapsule {__version__} is ready")


def test_startup_logs_that_there_are_no_capsules(repos, make_server, tmp_path):
    log = tmp_path / "server.log"
    with make_server("--error-logfile", str(log)) as srv:
        text = _startup_log(srv, log)
    assert "[INFO] Integrity check: there are no capsules yet" in text


def test_startup_logs_how_many_capsules_match(git_env, work_repo, repos, make_server, tmp_path):
    with make_server() as srv:
        for name in ("one", "work/two"):
            client_git(git_env, "push", repo_url(srv, f"{name}.git"), "main", cwd=work_repo)

    log = tmp_path / "server.log"
    with make_server("--error-logfile", str(log)) as srv:
        text = _startup_log(srv, log)
    assert "[INFO] Integrity check: all 2 capsule(s) match the checksum in their name" in text


@pytest.mark.parametrize("path, query, expected", [
    ("/a/b.git/info/refs", "service=git-upload-pack", ("a/b", "info/refs", False)),
    ("/a.git/info/refs", "service=git-receive-pack", ("a", "info/refs", True)),
    ("/a.git/git-upload-pack", "", ("a", "git-upload-pack", False)),
    ("/a.git/git-receive-pack", "", ("a", "git-receive-pack", True)),
    ("/git-receive-pack.git/info/refs", "service=git-upload-pack",
     ("git-receive-pack", "info/refs", False)),
    ("/a.git/info/refs", "", None),
    ("/a.git/info/refs", "service=git-other", None),
    ("/a.git/config", "", None),
    ("/a/info/refs", "service=git-upload-pack", ("a", "info/refs", False)),
    ("/a/b/git-receive-pack", "", ("a/b", "git-receive-pack", True)),
    ("/a.git.git/info/refs", "service=git-upload-pack", ("a.git", "info/refs", False)),
    ("/a.git/b/info/refs", "service=git-upload-pack", ("a.git/b", "info/refs", False)),
])
def test_route(path, query, expected):
    assert app._route({"PATH_INFO": path, "QUERY_STRING": query}) == expected


def test_parse_cgi():
    output = io.BytesIO(b"Status: 404 Not Found\r\nContent-Type: text/plain\r\n\r\n"
                        b"body\r\n\r\nmore")
    assert app._parse_cgi(output) == ("404 Not Found", [("Content-Type", "text/plain")])
    assert output.read() == b"body\r\n\r\nmore"


def test_parse_cgi_without_status_is_200():
    output = io.BytesIO(b"Content-Type: text/plain\r\n\r\nbody")
    assert app._parse_cgi(output) == ("200 OK", [("Content-Type", "text/plain")])


@pytest.mark.parametrize("credentials, expected", [
    ("git:pass:with:colons", ("git", "pass:with:colons")),
    ("git:", None),
    ("git", None),
    ("bob:pass", ("bob", "pass")),
    (":pass", ("", "pass")),
])
def test_credentials(credentials, expected):
    header = "Basic " + base64.b64encode(credentials.encode()).decode()
    assert app._credentials({"HTTP_AUTHORIZATION": header}) == expected


@pytest.mark.parametrize("header", [None, "Bearer abc", "Basic !!!",
                                    "Basic " + base64.b64encode(b"git:\xff").decode()])
def test_malformed_credentials_are_none(header):
    environ = {"HTTP_AUTHORIZATION": header} if header else {}
    assert app._credentials(environ) is None


@pytest.mark.parametrize("environ, expected", [
    ({"HTTP_HOST": "example.com:8080"}, "http://example.com:8080"),
    ({"HTTP_HOST": "", "SERVER_NAME": "host", "SERVER_PORT": "8000"}, "http://host:8000"),
    ({"SERVER_NAME": "host", "SERVER_PORT": "8000"}, "http://host:8000"),
    ({"HTTP_HOST": "example.com", "SCRIPT_NAME": "/git", "wsgi.url_scheme": "https"},
     "https://example.com/git"),
])
def test_base_url(environ, expected):
    assert app._base_url({"wsgi.url_scheme": "http", **environ}) == expected


@pytest.mark.parametrize("value", [None, ""])
def test_create_app_needs_a_repo_dir(monkeypatch, value):
    if value is None:
        monkeypatch.delenv("REPOCAPSULE_DIR", raising=False)
    else:
        monkeypatch.setenv("REPOCAPSULE_DIR", value)
    with pytest.raises(RuntimeError, match="REPOCAPSULE_DIR must be set"):
        app.create_app()


def test_gunicorn_needs_a_repo_dir():
    env = {k: v for k, v in os.environ.items()
           if k not in ("REPOCAPSULE_DIR", "GUNICORN_CMD_ARGS")}
    result = subprocess.run(
        [sys.executable, "-m", "gunicorn", "--bind", "127.0.0.1:0"],
        cwd=PROJECT_DIR, env=env, capture_output=True, text=True, timeout=30, check=False,
    )
    assert result.returncode != 0
    assert "REPOCAPSULE_DIR must be set" in result.stderr
