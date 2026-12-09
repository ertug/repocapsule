"""In-process tests of storage.CapsuleStore."""

import datetime
import errno
import functools
import hashlib
import os
import shutil
import stat
import subprocess
import tempfile
import threading
from pathlib import Path

import pytest

import helpers
from repocapsule import errors, gpg, storage

PASSWORD = "passphrase-that-is-long-enough"
USER = "alice"


def _store(root):
    root.mkdir(exist_ok=True)
    return storage.CapsuleStore(str(root), f"{root}.work")


@pytest.fixture
def store(tmp_path):
    return _store(tmp_path / "repos")


def _commit(repo):
    tree = helpers.git(repo, "hash-object", "-w", "-t", "tree", "/dev/null").strip()
    return helpers.git(repo, "-c", "user.name=T", "-c", "user.email=t@example.com",
                       "commit-tree", tree, "-m", "x").strip()


def _head(repo):
    return helpers.git(repo, "symbolic-ref", "HEAD").strip()


def _push_branch(store, name, branch, password=PASSWORD):
    with store.push(name, password, USER) as repo:
        commit = _commit(repo)
        helpers.git(repo, "update-ref", f"refs/heads/{branch}", commit)
    return commit


def _open(store, open_repo):
    """Return store.read, or store.push as USER, as `open_repo` names it."""
    return functools.partial(store.push, user=USER) if open_repo == "push" else store.read


def _files(root):
    return sorted(p.relative_to(root).as_posix() for p in Path(root).rglob("*") if p.is_file())


def test_capsule_is_named_after_the_user_who_pushed_it(store):
    with store.push("app", PASSWORD, "bob-2_x") as repo:
        helpers.git(repo, "update-ref", "refs/heads/main", _commit(repo))
    [capsule] = helpers.capsules(store, "app")
    assert capsule.user == "bob-2_x"


@pytest.mark.parametrize("user", ["", "a.b", "a/b", "a@b", "caf\u00e9", "x" * 33])
def test_push_needs_a_username_that_can_name_a_capsule(store, user):
    with pytest.raises(errors.InvalidUser), store.push("app", PASSWORD, user):
        pytest.fail("the push went ahead")
    assert _files(store.root) == []


def test_push_replaces_the_capsule_with_a_new_one(store):
    _push_branch(store, "work/app", "main")
    [first] = _files(store.root)
    commit = _push_branch(store, "work/app", "dev")
    [second] = _files(store.root)
    assert second != first
    assert [c.path for c in helpers.capsules(store, "work/app")] == [second]
    with store.read("work/app", PASSWORD) as repo:
        assert helpers.refs(repo)["refs/heads/dev"] == commit


def test_capsules_get_a_fixed_mode(store):
    _push_branch(store, "work/app", "main")
    [capsule] = helpers.capsules(store, "work/app")
    assert os.stat(Path(store.root, capsule.path)).st_mode & 0o777 == storage.CAPSULE_MODE


def _conflict(tmp_path, password=PASSWORD):
    """Return a store whose repo "app" is in conflict, and its capsules."""
    alpha = _store(tmp_path / "alpha")
    _push_branch(alpha, "app", "main", password)
    # beta's copy of the folder has synced alpha's first push, but not its second.
    shutil.copytree(alpha.root, tmp_path / "beta", dirs_exist_ok=True)
    beta = _store(tmp_path / "beta")
    _push_branch(alpha, "app", "from-alpha", password)
    _push_branch(beta, "app", "from-beta", password)
    # Syncing carries beta's new capsule over to alpha; both deleted the old one.
    for name in _files(beta.root):
        shutil.copy(Path(beta.root) / name, alpha.root)
    capsules = helpers.capsules(alpha, "app")
    assert [c.path for c in capsules] == _files(alpha.root)
    assert len(capsules) == 2 and _files(beta.root)[0] in _files(alpha.root)
    return alpha, capsules


def test_pushes_from_two_servers_on_one_capsule_are_a_conflict(tmp_path):
    alpha, capsules = _conflict(tmp_path)
    with pytest.raises(errors.Conflict) as e, alpha.read("app", PASSWORD):
        pass
    assert e.value.name == storage.Name("app", "app", frozenset())
    assert e.value.capsules == capsules
    assert helpers.capsules(alpha, "app") == capsules

    for capsule in capsules:
        with alpha.read(f"app@{capsule.id}", PASSWORD) as repo:
            branches = set(helpers.refs(repo))
        assert branches == {"refs/heads/main", "refs/heads/from-alpha"} or \
            branches == {"refs/heads/main", "refs/heads/from-beta"}


def test_read_of_a_conflict_needs_the_password(tmp_path):
    alpha, _ = _conflict(tmp_path)
    with pytest.raises(errors.WrongPassword), alpha.read("app", "wrong-" + PASSWORD):
        pass


def test_a_capsule_is_readable_by_its_id(store):
    commit = _push_branch(store, "work/app", "main")
    [capsule] = helpers.capsules(store, "work/app")
    with store.read(f"work/app@{capsule.id}", PASSWORD) as repo:
        assert helpers.refs(repo) == {"refs/heads/main": commit}
        assert _head(repo) == "refs/heads/main"
    with pytest.raises(errors.NotFound), store.read("work/app@00000000", PASSWORD):
        pass


def test_a_capsule_is_read_only(store):
    _push_branch(store, "app", "main")
    [capsule] = helpers.capsules(store, "app")
    with pytest.raises(errors.ReadOnly), store.push(f"app@{capsule.id}", PASSWORD, USER):
        pass
    assert helpers.capsules(store, "app") == [capsule]


def test_other_files_are_not_capsules(store):
    commit = _push_branch(store, "app", "main")
    _push_branch(store, "app.x", "main")
    for name in ("app.bundle.gpg", "app (conflicted copy).bundle.gpg",
                 ".~push1a2b3c4d.bundle.gpg.tmp"):
        (Path(store.root) / name).write_bytes(b"junk")
    with store.read("app", PASSWORD) as repo:
        assert helpers.refs(repo) == {"refs/heads/main": commit}
    with store.read("app.x", PASSWORD):
        pass


@pytest.mark.parametrize("name", ["socket.io", "app.20260101T000000Z.alice.00000000"])
def test_repo_names_may_have_dots(store, name):
    commit = _push_branch(store, name, "main")
    _push_branch(store, "app", "main")
    assert len(helpers.capsules(store, name)) == 1
    with store.read(name, PASSWORD) as repo:
        assert helpers.refs(repo) == {"refs/heads/main": commit}
    assert sorted(info.capsule.repo for info in store.listing()) == sorted(["app", name])


def test_a_folder_named_like_a_capsule_is_not_one(store):
    other = "another-passphrase-long-enough"
    commit = _push_branch(store, "app", "main")
    folder = "app.20260101T000000Z.alice.aaaaaaaa.bundle.gpg"
    nested = _push_branch(store, f"{folder}/x", "main", password=other)
    assert (Path(store.root) / folder).is_dir()
    with store.read("app", PASSWORD) as repo:
        assert helpers.refs(repo) == {"refs/heads/main": commit}
    with store.read(f"{folder}/x", other) as repo:
        assert helpers.refs(repo) == {"refs/heads/main": nested}
    with pytest.raises(errors.NotFound), store.read("app@aaaaaaaa", PASSWORD):
        pass
    _push_branch(store, "app", "dev")
    assert len(helpers.capsules(store, "app")) == 1


def test_push_tolerates_its_old_capsule_already_deleted(store):
    _push_branch(store, "app", "main")
    with store.push("app", PASSWORD, USER) as repo:
        [old] = helpers.capsules(store, "app")
        (Path(store.root) / old.path).unlink()  # by the sync app, on behalf of another server
        helpers.git(repo, "update-ref", "refs/heads/dev", _commit(repo))
    assert len(_files(store.root)) == 1


def _failing(monkeypatch, call, error, folders):
    """Make os.<call>() fail with errno `error` on folders if `folders`, else on files."""
    original = getattr(os, call)

    def failing(target, *args):
        if stat.S_ISDIR(os.stat(target).st_mode) == folders:
            raise OSError(error, os.strerror(error))
        return original(target, *args)
    monkeypatch.setattr(os, call, failing)


@pytest.mark.parametrize("error", sorted(storage.UNSUPPORTED), ids=errno.errorcode.get)
@pytest.mark.parametrize(("call", "folders"), [("fsync", True), ("chmod", False)])
def test_push_tolerates_what_a_file_system_doesnt_support(store, monkeypatch, call, folders,
                                                           error):
    _push_branch(store, "work/app", "main")
    _failing(monkeypatch, call, error, folders)
    commit = _push_branch(store, "work/app", "dev")
    [capsule] = helpers.capsules(store, "work/app")
    with store.read("work/app", PASSWORD) as repo:
        assert helpers.refs(repo)["refs/heads/dev"] == commit
    assert _files(store.root) == [capsule.path]


def test_push_fails_when_flushing_a_folder_fails_otherwise(store, monkeypatch):
    _push_branch(store, "app", "main")
    _failing(monkeypatch, "fsync", errno.EIO, folders=True)
    with pytest.raises(OSError, match="Input/output error"):
        _push_branch(store, "app", "dev")


@pytest.mark.parametrize(("call", "error"),
                         [("fsync", errno.EINVAL), ("fsync", errno.EIO), ("chmod", errno.EIO)])
def test_push_failing_to_write_its_capsule_keeps_the_old_one(store, monkeypatch, call, error):
    _push_branch(store, "app", "main")
    before = _files(store.root)
    _failing(monkeypatch, call, error, folders=False)
    with pytest.raises(OSError):
        _push_branch(store, "app", "dev")
    assert _files(store.root) == before


@pytest.mark.parametrize("name", ["../escape", "a/../../escape", "a\0b", "x/", "a/./b", "a//b",
                                  ".hidden", "work/..", "a@b", "a@1a2b3c4d/b", "a@1A2B3C4D",
                                  "a@1a2b3c4d+", "a@+1a2b3c4d", "a@1a2b3c4d++5e6f7a8b",
                                  "a@1a2b3c4d,5e6f7a8b", "caf\xc3\xa9", "my app", "a+b",
                                  "a:b", "a\\b", "x" * 101, "work/" + "x" * 101, "app.git",
                                  "app.git/sub"])
@pytest.mark.parametrize("open_repo", ["read", "push"])
def test_capsule_rejects_invalid_names(store, name, open_repo):
    with pytest.raises(errors.InvalidName), _open(store, open_repo)(name, PASSWORD):
        pass


@pytest.mark.parametrize("name", ["x" * 100, "a-b_c.d", "-app", "_app", "w" * 100 + "/app"])
def test_names_github_allows_are_valid(store, name):
    _push_branch(store, name, "main")
    assert [info.capsule.repo for info in store.listing()] == [name]


def test_push_round_trips_and_read_derives_head(store):
    with store.push("work/app", PASSWORD, USER) as repo:
        commit = _commit(repo)
        for branch in ("zzz", "master", "dev"):
            helpers.git(repo, "update-ref", f"refs/heads/{branch}", commit)
    with store.read("work/app", PASSWORD) as repo:
        assert _head(repo) == "refs/heads/master"
        assert helpers.refs(repo) == {f"refs/heads/{b}": commit for b in ("dev", "master", "zzz")}


def test_read_of_a_missing_capsule_raises_not_found(store):
    with pytest.raises(errors.NotFound), store.read("missing", PASSWORD):
        pass


def test_failed_encryption_leaves_no_files(store, monkeypatch):
    def fail(self, src, dest, passphrase):
        Path(dest).write_bytes(b"partial")
        raise RuntimeError
    monkeypatch.setattr(gpg.Encryption, "encrypt", fail)
    with pytest.raises(RuntimeError), store.push("new/app", PASSWORD, USER) as repo:
        helpers.git(repo, "update-ref", "refs/heads/main", _commit(repo))
    assert list(Path(store.root).iterdir()) == []


def test_push_that_raises_saves_nothing(store):
    with pytest.raises(RuntimeError), store.push("new/app", PASSWORD, USER) as repo:
        helpers.git(repo, "update-ref", "refs/heads/main", _commit(repo))
        raise RuntimeError
    assert list(Path(store.root).iterdir()) == []


def _forge_capsule(tmp_path):
    """Return the bytes of a plaintext OpenPGP message holding a bundle of a new commit, which
    anyone can write to the storage without knowing a password, and that commit."""
    forged = tmp_path / "forged"
    forged.mkdir()
    helpers.git(str(forged), "init", "--bare", "--quiet", "--initial-branch=main")
    commit = _commit(str(forged))
    helpers.git(str(forged), "update-ref", "refs/heads/main", commit)
    bundle = forged / "plain"
    helpers.git(str(forged), "bundle", "create", "--quiet", str(bundle), "--all")
    return helpers.plaintext_message(bundle), commit


@pytest.mark.parametrize("password", [PASSWORD, "any-other-password-long-enough"])
@pytest.mark.parametrize("open_repo", ["read", "push"])
def test_forged_capsule_replacing_a_real_one_is_not_opened(store, tmp_path, password, open_repo):
    _push_branch(store, "app", "main")
    [capsule] = helpers.capsules(store, "app")
    os.remove(Path(store.root, capsule.path))
    message, _ = _forge_capsule(tmp_path)
    checksum = hashlib.sha256(message).hexdigest()[:8]
    forged = Path(store.root) / f"app.20270101T000000Z.alice.{checksum}{storage.SUFFIX}"
    forged.write_bytes(message)
    with pytest.raises(errors.Unreadable), _open(store, open_repo)("app", password):
        pytest.fail("the forged capsule was opened")
    assert forged.read_bytes() == message


@pytest.mark.parametrize("password", [PASSWORD, "any-other-password-long-enough"])
def test_forged_capsule_under_a_real_ones_name_does_not_open_its_cache_entry(
        store, tmp_path, password):
    _push_branch(store, "app", "main")
    [capsule] = helpers.capsules(store, "app")
    message, _ = _forge_capsule(tmp_path)
    Path(store.root, capsule.path).write_bytes(message)
    with pytest.raises(errors.Unreadable), store.read("app", password):
        pytest.fail("the cache entry was opened")


def test_each_repo_has_its_own_password(store):
    other = "another-passphrase-long-enough"
    commit = _push_branch(store, "app", "main")
    _push_branch(store, "other", "main", password=other)
    with store.read("other", other):
        pass
    for name, password in (("app", other), ("other", PASSWORD)):
        for open_repo in (store.read, _open(store, "push")):
            with pytest.raises(errors.WrongPassword), open_repo(name, password):
                pass
    with store.read("app", PASSWORD) as repo:
        assert helpers.refs(repo) == {"refs/heads/main": commit}


@pytest.mark.parametrize("name", ["missing", "file"])
def test_root_must_be_a_directory(tmp_path, name):
    (tmp_path / "file").write_text("")
    with pytest.raises(ValueError, match="is not a directory"):
        storage.CapsuleStore(str(tmp_path / name), str(tmp_path / "work"))


def test_temporary_files_are_in_a_repocapsule_folder(tmp_path, monkeypatch):
    temp = tmp_path / "temp"
    temp.mkdir()
    monkeypatch.setattr(tempfile, "tempdir", str(temp))
    root = tmp_path / "repos"
    root.mkdir()
    store = storage.CapsuleStore(str(root))
    _push_branch(store, "app", "main")
    assert [p.name for p in temp.iterdir()] == ["repocapsule"]
    [work_dir] = (temp / "repocapsule").iterdir()
    assert [p.name for p in work_dir.glob("gnupg-*")] != []
    cache = helpers.cache_folder(store, "app")
    assert cache.parent.parent == work_dir
    assert cache.is_dir() and Path(f"{cache}.lock").is_file()


@pytest.mark.parametrize("password", ["short", "x" * 23, "x" * 24 + "\n", "x" * 24 + "\0",
                                      "\t" + "x" * 24])
def test_creating_a_repo_needs_a_long_password_without_control_characters(store, password):
    with pytest.raises(errors.WeakPassword), store.push("app", password, USER):
        pass
    assert list(Path(store.root).iterdir()) == []


def test_creating_a_repo_accepts_a_password_of_the_minimum_length(store):
    commit = _push_branch(store, "app", "main", password="x" * 24)
    with store.read("app", "x" * 24) as repo:
        assert helpers.refs(repo)["refs/heads/main"] == commit


@pytest.mark.parametrize("password", [PASSWORD + "\n", PASSWORD + "\nmore", PASSWORD + "\0more"])
@pytest.mark.parametrize("open_repo", ["read", "push"])
def test_only_the_whole_password_opens_a_repo(store, password, open_repo):
    _push_branch(store, "app", "main")
    with pytest.raises(errors.WrongPassword), _open(store, open_repo)("app", password):
        pass


@pytest.mark.parametrize("reverse", [False, True])
def test_push_listing_a_conflicts_capsules_starts_empty_and_replaces_them(tmp_path, reverse):
    alpha, capsules = _conflict(tmp_path)
    ids = [c.id for c in capsules]
    with alpha.push(f"app@{'+'.join(reversed(ids) if reverse else ids)}", PASSWORD, USER) as repo:
        assert helpers.refs(repo) == {}
        commit = _commit(repo)
        helpers.git(repo, "update-ref", "refs/heads/merged", commit)
    [new] = helpers.capsules(alpha, "app")
    assert new not in capsules
    with alpha.read("app", PASSWORD) as repo:
        assert helpers.refs(repo) == {"refs/heads/merged": commit}


def test_no_op_push_listing_a_conflicts_capsules_keeps_them(tmp_path):
    alpha, capsules = _conflict(tmp_path)
    with alpha.push(f"app@{capsules[0].id}+{capsules[1].id}", PASSWORD, USER):
        pass
    assert helpers.capsules(alpha, "app") == capsules


def test_ordinary_push_to_a_conflict_is_refused(tmp_path):
    alpha, capsules = _conflict(tmp_path)
    with pytest.raises(errors.Conflict) as e, alpha.push("app", PASSWORD, USER):
        pass
    assert not isinstance(e.value, errors.WrongCapsules)
    assert e.value.capsules == capsules
    assert helpers.capsules(alpha, "app") == capsules


@pytest.mark.parametrize("listed", ["{a}+00000000", "{a}+{b}+00000000", "00000000+11111111"])
def test_push_must_list_exactly_the_capsules(tmp_path, listed):
    alpha, capsules = _conflict(tmp_path)
    name = "app@" + listed.format(a=capsules[0].id, b=capsules[1].id)
    with pytest.raises(errors.WrongCapsules), alpha.push(name, PASSWORD, USER):
        pass
    assert helpers.capsules(alpha, "app") == capsules


def test_push_listing_capsules_of_a_missing_repo_creates_nothing(store):
    with pytest.raises(errors.NotFound), store.push("app@aaaaaaaa+bbbbbbbb", PASSWORD, USER):
        pass
    assert _files(store.root) == []


def test_an_id_listed_twice_names_a_single_capsule(store):
    _push_branch(store, "app", "main")
    [capsule] = helpers.capsules(store, "app")
    with pytest.raises(errors.ReadOnly), store.push(f"app@{capsule.id}+{capsule.id}", PASSWORD,
                                                     USER):
        pass
    assert helpers.capsules(store, "app") == [capsule]


def test_capsules_listed_together_cant_be_read(tmp_path):
    alpha, capsules = _conflict(tmp_path)
    with pytest.raises(errors.PushOnly), alpha.read(
            f"app@{capsules[0].id}+{capsules[1].id}", PASSWORD):
        pass


def test_push_to_a_conflict_needs_the_password_of_every_capsule(tmp_path):
    alpha, capsules = _conflict(tmp_path)
    other = "another-passphrase-long-enough"
    os.remove(Path(alpha.root) / capsules[1].path)
    _push_branch(_store(tmp_path / "gamma"), "app", "main", other)
    [gamma] = _files(tmp_path / "gamma")
    shutil.copy(tmp_path / "gamma" / gamma, alpha.root)
    gamma_id = helpers.capsule_fields(gamma).id
    # A wrong list too: nothing about the capsules is told before the password is right.
    for name in ("app", f"app@{capsules[0].id}+{gamma_id}", "app@00000000+11111111"):
        for password in (PASSWORD, other):
            with pytest.raises(errors.WrongPassword), alpha.push(name, password, USER):
                pass
    assert _files(alpha.root) == sorted([capsules[0].path, gamma])


def test_push_keeps_a_capsule_synced_in_meanwhile(store):
    _push_branch(store, "app", "main")
    [old] = helpers.capsules(store, "app")
    synced = f"app.20260101T000000Z.alice.{old.id}.bundle.gpg"  # a copy, so with the same checksum
    with store.push("app", PASSWORD, USER) as repo:
        # Another server's capsule arrives by sync while this push holds the lock.
        shutil.copy(Path(store.root) / old.path, Path(store.root) / synced)
        helpers.git(repo, "update-ref", "refs/heads/dev", _commit(repo))
    capsules = helpers.capsules(store, "app")
    assert old not in capsules
    assert len(capsules) == 2 and synced in [c.path for c in capsules]
    with pytest.raises(errors.Conflict), store.read("app", PASSWORD):
        pass


def _entries(store, *repos):
    return sorted(helpers.entry_name(c) for r in repos for c in helpers.capsules(store, r))


@pytest.fixture
def unpacks(monkeypatch):
    """Record the capsules unpacked into cache entries, by path."""
    return helpers.record_unpacks(monkeypatch)


def test_read_unpacks_a_capsule_once_and_still_checks_the_password(store, unpacks):
    commit = _push_branch(store, "work/app", "main")
    for _ in range(2):
        with store.read("work/app", PASSWORD) as repo:
            assert helpers.refs(repo) == {"refs/heads/main": commit}
            assert _head(repo) == "refs/heads/main"
    assert len(unpacks) == 1
    assert helpers.cache_entries(store) == _entries(store, "work/app")
    with pytest.raises(errors.WrongPassword), store.read("work/app", "wrong-" + PASSWORD):
        pass


@pytest.mark.parametrize(("path", "folders"), [("app", ()), ("work/deep/app", ("work", "deep"))])
def test_a_repository_folder_is_exact(store, path, folders):
    """Not the root plus "/" for a top-level repository, which would fsync the root twice."""
    assert store.folder(path) == os.path.join(store.root, *folders)


def test_push_replaces_the_cache_of_the_replaced_capsule(store):
    _push_branch(store, "work/app", "main")
    first = helpers.cache_entries(store)
    _push_branch(store, "work/app", "dev")
    assert helpers.cache_entries(store) == _entries(store, "work/app") != first


def test_push_leaves_the_next_requests_nothing_to_unpack(store, unpacks):
    _push_branch(store, "app", "main")
    assert len(unpacks) == 1  # checking the capsule it wrote
    commit = _push_branch(store, "app", "dev")
    assert len(unpacks) == 2  # only the new capsule: this push started from the cache
    with store.read("app", PASSWORD) as repo:
        assert helpers.refs(repo)["refs/heads/dev"] == commit
        assert _head(repo) == "refs/heads/main"
    assert len(unpacks) == 2


def test_push_deleting_every_ref_leaves_no_cache(store):
    _push_branch(store, "app", "main")
    with store.push("app", PASSWORD, USER) as repo:
        helpers.git(repo, "update-ref", "-d", "refs/heads/main")
    assert _files(store.root) == [] and helpers.cache_entries(store) == []
    assert not os.path.exists(helpers.cache_folder(store, "app"))


def _assert_failed_push_kept_the_repo(store, commit, capsule):
    assert _files(store.root) == [capsule]
    assert set(_entries(store, "app")) <= set(helpers.cache_entries(store))
    with store.read("app", PASSWORD) as repo:
        assert helpers.refs(repo) == {"refs/heads/main": commit}


def test_push_writing_a_corrupt_capsule_keeps_the_old_one(store, monkeypatch):
    commit = _push_branch(store, "app", "main")
    [capsule] = _files(store.root)
    encrypt = gpg.Encryption.encrypt

    def corrupting(self, src, dest, passphrase):
        encrypt(self, src, dest, passphrase)
        helpers.damage(dest)

    monkeypatch.setattr(gpg.Encryption, "encrypt", corrupting)
    with pytest.raises(RuntimeError, match="doesn't decrypt"):
        _push_branch(store, "app", "dev")
    _assert_failed_push_kept_the_repo(store, commit, capsule)


def test_push_writing_a_capsule_without_a_ref_keeps_the_old_one(store, monkeypatch):
    commit = _push_branch(store, "app", "main")
    [capsule] = _files(store.root)

    def dropping_refs(git, repo, *args):
        if args[:2] == ("bundle", "create"):
            args = (*args[:-1], "refs/heads/main")
        return git(repo, *args)

    helpers.intercept_git(monkeypatch, dropping_refs)
    with pytest.raises(RuntimeError, match="lacks the refs"):
        _push_branch(store, "app", "dev")
    monkeypatch.undo()
    _assert_failed_push_kept_the_repo(store, commit, capsule)
    _push_branch(store, "app", "dev")  # deletes the failed push's cache entry
    assert helpers.cache_entries(store) == _entries(store, "app")


def test_first_push_writing_a_corrupt_capsule_leaves_nothing(store, monkeypatch):
    def garbage(self, src, dest, passphrase):
        Path(dest).write_bytes(b"not a capsule")

    monkeypatch.setattr(gpg.Encryption, "encrypt", garbage)
    with pytest.raises(RuntimeError, match="doesn't decrypt"):
        _push_branch(store, "new/app", "main")
    assert list(Path(store.root).iterdir()) == []
    assert helpers.cache_entries(store) == []


@pytest.mark.parametrize("cut", [0, 1, 2])  # empty, half, all but the last byte
def test_capsule_still_syncing_in_is_unreadable_until_whole(store, cut):
    commit = _push_branch(store, "app", "main")
    [capsule] = _files(store.root)
    path = Path(store.root, capsule)
    whole = path.read_bytes()
    shutil.rmtree(helpers.cache_dir(store))  # as on another machine, which has no cache entry
    path.write_bytes(whole[:[0, len(whole) // 2, len(whole) - 1][cut]])
    for open_repo in (store.read, _open(store, "push")):
        with pytest.raises(errors.Unreadable) as error, open_repo("app", PASSWORD):
            pass
        assert error.value.capsule == capsule
    # Its checksum fails before the password is tried, so a wrong one isn't reported as such.
    with pytest.raises(errors.Unreadable), store.read("app", "wrong-" + PASSWORD):
        pass
    path.write_bytes(whole)
    with store.read("app", PASSWORD) as repo:
        assert helpers.refs(repo) == {"refs/heads/main": commit}


def test_push_starts_from_the_cache(store, unpacks):
    with store.push("work/app", PASSWORD, USER) as repo:
        commit = _commit(repo)
        for ref in ("refs/heads/main", "refs/heads/dev", "refs/tags/v1", "refs/notes/x"):
            helpers.git(repo, "update-ref", ref, commit)
    with store.read("work/app", PASSWORD):
        pass
    assert len(unpacks) == 1
    with store.push("work/app", PASSWORD, USER) as repo:
        assert helpers.refs(repo) == dict.fromkeys(
            ("refs/heads/main", "refs/heads/dev", "refs/tags/v1", "refs/notes/x"), commit)
        assert _head(repo) == "refs/heads/main"
        assert subprocess.run(["git", "-C", repo, "remote"], stdout=subprocess.PIPE,
                              text=True, check=True).stdout == ""
    with pytest.raises(errors.WrongPassword), store.push("work/app", "wrong-" + PASSWORD, USER):
        pass
    assert len(unpacks) == 1
    assert helpers.cache_entries(store) == _entries(store, "work/app")


def test_push_without_a_cache_entry_unpacks_the_capsule(store, unpacks):
    _push_branch(store, "app", "main")
    shutil.rmtree(helpers.cache_dir(store))  # as when the server's temporary directory is cleared
    del unpacks[:]
    commit = _push_branch(store, "app", "dev")
    assert len(unpacks) == 2  # the old capsule to start from, then the new one to check it
    assert helpers.cache_entries(store) == _entries(store, "app")
    with store.read("app", PASSWORD) as repo:
        assert helpers.refs(repo)["refs/heads/dev"] == commit
    assert len(unpacks) == 2


def test_rejected_push_keeps_the_cache(store):
    _push_branch(store, "app", "main")
    with store.read("app", PASSWORD):
        pass
    cached = helpers.cache_entries(store)
    with pytest.raises(RuntimeError), store.push("app", PASSWORD, USER) as repo:
        helpers.git(repo, "update-ref", "refs/heads/dev", _commit(repo))
        raise RuntimeError
    with store.push("app", PASSWORD, USER):
        pass  # no-op
    assert helpers.cache_entries(store) == cached == _entries(store, "app")
    folder = helpers.cache_folder(store, "app").name
    assert sorted(p.name for p in helpers.cache_dir(store).iterdir()) == [folder, f"{folder}.lock"]


def test_requests_to_a_repo_run_one_at_a_time(store):
    commit = _push_branch(store, "app", "main")
    _push_branch(store, "other", "main")
    pushed = threading.Event()

    def push():
        _push_branch(store, "app", "dev")
        pushed.set()

    pusher = threading.Thread(target=push)
    with store.read("app", PASSWORD) as entry:
        pusher.start()
        with store.read("other", PASSWORD):  # other repos aren't blocked
            pass
        assert not pushed.wait(0.5)
        assert helpers.refs(entry) == {"refs/heads/main": commit}
    pusher.join()
    assert pushed.is_set()
    with store.read("app", PASSWORD) as entry:
        assert "refs/heads/dev" in helpers.refs(entry)
    assert helpers.cache_entries(store) == _entries(store, "app", "other")


def test_reads_of_a_repo_run_one_at_a_time(store):
    _push_branch(store, "app", "main")
    read = threading.Event()

    def other_read():
        with store.read("app", PASSWORD):
            read.set()

    reader = threading.Thread(target=other_read)
    with store.read("app", PASSWORD):
        reader.start()
        assert not read.wait(0.5)
    reader.join()
    assert read.is_set()


def test_reading_a_synced_in_capsule_deletes_the_cache_of_the_replaced_one(tmp_path):
    alpha = _store(tmp_path / "alpha")
    _push_branch(alpha, "work/app", "main")
    beta = _store(tmp_path / "beta")
    shutil.copytree(alpha.root, beta.root, dirs_exist_ok=True)
    with beta.read("work/app", PASSWORD):
        pass
    _push_branch(alpha, "work/app", "dev")
    # The sync app replaces beta's capsule with alpha's new one.
    shutil.rmtree(beta.root)
    shutil.copytree(alpha.root, beta.root)
    with beta.read("work/app", PASSWORD) as entry:
        assert "refs/heads/dev" in helpers.refs(entry)
    assert helpers.cache_entries(beta) == _entries(beta, "work/app")


def test_cache_entries_of_other_repos_are_kept(store):
    _push_branch(store, "app", "main")
    _push_branch(store, "app.x", "main")
    for name in ("app", "app.x"):
        with store.read(name, PASSWORD):
            pass
    _push_branch(store, "app", "dev")
    assert helpers.cache_entries(store) == _entries(store, "app", "app.x")


def test_push_listing_capsules_of_a_repo_not_in_conflict_is_refused(store):
    _push_branch(store, "app", "main")
    [capsule] = helpers.capsules(store, "app")
    with pytest.raises(errors.NotInConflict), store.push(f"app@{capsule.id}+00000000", PASSWORD,
                                                          USER):
        pass
    with pytest.raises(errors.WrongPassword), store.push(
            f"app@{capsule.id}+00000000", "wrong-" + PASSWORD, USER):
        pass
    assert helpers.capsules(store, "app") == [capsule]


@pytest.mark.skipif(os.geteuid() == 0, reason="root ignores folder permissions")
def test_push_to_an_unwritable_repo_folder_fails_before_yielding(store):
    _push_branch(store, "shared/app", "main")
    before = _files(store.root)
    folder = Path(store.root, "shared")
    folder.chmod(0o555)
    try:
        with pytest.raises(errors.NotWritable), store.push("shared/app", PASSWORD, USER):
            pytest.fail("the push started")
    finally:
        folder.chmod(0o755)
    assert _files(store.root) == before


def test_a_capsules_id_is_the_start_of_its_sha256(store):
    _push_branch(store, "work/app", "main")
    [capsule] = helpers.capsules(store, "work/app")
    digest = hashlib.sha256(Path(store.root, capsule.path).read_bytes()).hexdigest()
    assert capsule.id == digest[:8]


def _damaged(store):
    """Return the paths of the capsules that store.listing() reports not intact."""
    return [info.capsule.path for info in store.listing() if not info.intact]


def test_listing_flags_capsules_altered_since_written(store):
    for name in ("app", "work/app", "work/deep/er/app"):
        _push_branch(store, name, "main")
    assert _damaged(store) == []
    [capsule] = helpers.capsules(store, "work/app")
    helpers.damage(Path(store.root, capsule.path))
    assert _damaged(store) == [capsule.path]


def test_listing_skips_whatever_is_not_a_capsule(store):
    assert _damaged(store) == []
    _push_branch(store, "app", "main")
    root = Path(store.root)
    for name in ("app.bundle.gpg", ".~push1a2b3c4d.bundle.gpg.tmp", "notes.txt",
                 ".dropbox.cache/app.20260101T000000Z.alice.00000000.bundle.gpg",
                 "x/.git/app.20260101T000000Z.alice.00000000.bundle.gpg",
                 "app.git.20260101T000000Z.alice.00000000.bundle.gpg"):
        (root / name).parent.mkdir(parents=True, exist_ok=True)
        (root / name).write_bytes(b"junk")
    (root / "empty/folder").mkdir(parents=True)
    (root / "app.20260101T000000Z.alice.00000000.bundle.gpg.d").mkdir()
    (root / "app.20260101T000000Z.alice.aaaaaaaa.bundle.gpg").mkdir()
    (root / "dangling.20260101T000000Z.alice.00000000.bundle.gpg").symlink_to(root / "missing")
    assert _damaged(store) == []
    (root / "x/app.20260101T000000Z.alice.00000000.bundle.gpg").write_bytes(b"junk")
    assert _damaged(store) == ["x/app.20260101T000000Z.alice.00000000.bundle.gpg"]


def test_listing_survives_capsules_vanishing_or_unreadable(store, monkeypatch):
    for name in ("gone", "unreadable", "intact"):
        _push_branch(store, name, "main")

    def failing(path, mode):
        if "/gone." in path:
            raise FileNotFoundError(path)
        if "/unreadable." in path:
            raise PermissionError(path)
        return open(path, mode)

    monkeypatch.setattr(storage, "open", failing, raising=False)
    [unreadable] = helpers.capsules(store, "unreadable")
    assert _damaged(store) == [unreadable.path]


def test_listing_describes_every_capsule(store):
    # Capsule times have whole seconds.
    start = datetime.datetime.now(datetime.UTC).replace(microsecond=0)
    for name in ("app", "work/deep/app"):
        _push_branch(store, name, "main")
    end = datetime.datetime.now(datetime.UTC)
    listing = store.listing()
    assert [info.capsule.repo for info in listing] == ["app", "work/deep/app"]
    for info in listing:
        assert helpers.capsules(store, info.capsule.repo) == [info.capsule]
        assert info.size == Path(store.root, info.capsule.path).stat().st_size
        assert info.intact
        assert start <= info.capsule.pushed <= end
        assert info.capsule.user == USER


def test_listing_shows_every_capsule_of_a_conflict(tmp_path):
    alpha, capsules = _conflict(tmp_path)
    assert [info.capsule for info in alpha.listing()] == capsules


@pytest.mark.parametrize("name", [
    "caf\udce9.20260101T000000Z",  # as Python names Latin-1 byte 0xe9 in a name that isn't UTF-8
    "\u00fcn\u00ef.20260101T000000Z", "my app.20260101T000000Z", "my docs/app.20260101T000000Z",
    "a+b.20260101T000000Z", ".app.20260101T000000Z", "caf\udce9/app.20260101T000000Z",
    "x" * 101 + ".20260101T000000Z",
    "app.20261399T999999Z",  # month 13 doesn't exist
    "app.20261231T235960Z", "app.20260229T000000Z", "app.00000101T000000Z",
    "app.00010101T000000Z",  # exists, but strftime() writes it "10101T000000Z"
])
def test_listing_leaves_out_files_naming_no_servable_capsule(store, name):
    _push_branch(store, "app", "main")
    [capsule] = helpers.capsules(store, "app")
    file = Path(store.root, f"{name}.{capsule.user}.{capsule.id}{storage.SUFFIX}")
    file.parent.mkdir(exist_ok=True)
    Path(store.root, capsule.path).rename(file)
    assert store.listing() == []


def test_work_dir_of_a_root_that_isnt_utf8(tmp_path, monkeypatch):
    monkeypatch.setattr(tempfile, "tempdir", str(tmp_path))
    root = tmp_path / "caf\udce9"
    root.mkdir()
    store = storage.CapsuleStore(str(root))
    _push_branch(store, "app", "main")
    assert [info.capsule.repo for info in store.listing()] == ["app"]


@pytest.mark.parametrize("failing", ["open", "read"])
@pytest.mark.parametrize("open_repo", ["read", "push"])
def test_capsule_failing_with_an_io_error_is_unreadable(store, monkeypatch, failing, open_repo):
    """As Docker Desktop's file sharing on macOS fails a capsule still syncing in, with EIO."""
    commit = _push_branch(store, "app", "main")
    [capsule] = _files(store.root)
    shutil.rmtree(helpers.cache_dir(store))  # as on another machine, which has no cache entry

    def fail(*args, **kwargs):
        raise OSError(errno.EIO, os.strerror(errno.EIO))

    with monkeypatch.context() as patch:
        if failing == "open":
            patch.setattr(storage, "open", _failing_open(capsule, fail), raising=False)
        else:
            patch.setattr(hashlib, "file_digest", fail)
        with pytest.raises(errors.Unreadable) as error, _open(store, open_repo)("app", PASSWORD):
            pytest.fail("the capsule was opened")
    assert error.value.capsule == capsule
    with store.read("app", PASSWORD) as repo:
        assert helpers.refs(repo) == {"refs/heads/main": commit}


def test_capsule_the_server_may_not_read_is_a_server_error(store, monkeypatch):
    _push_branch(store, "app", "main")
    [capsule] = _files(store.root)
    shutil.rmtree(helpers.cache_dir(store))

    def fail(*args, **kwargs):
        raise PermissionError(errno.EACCES, os.strerror(errno.EACCES))

    monkeypatch.setattr(storage, "open", _failing_open(capsule, fail), raising=False)
    with pytest.raises(PermissionError), store.read("app", PASSWORD):
        pass


def _failing_open(capsule, fail):
    """Return an open() that calls `fail` for capsule file `capsule`, relative to the root, and
    opens anything else, such as lock files, as usual."""
    def opener(file, *args, **kwargs):
        if os.fspath(file).endswith(os.sep + capsule):
            return fail(file, *args, **kwargs)
        return open(file, *args, **kwargs)
    return opener


def test_listing_of_odd_files(store):
    root = Path(store.root)
    (root / "app.20260101T000000Z.alice.00000000.bundle.gpg").write_bytes(b"junk")
    (root / "loop.20260101T000000Z.alice.00000000.bundle.gpg").symlink_to(
        "loop.20260101T000000Z.alice.00000000.bundle.gpg")
    os.mkfifo(root / "fifo.20260101T000000Z.alice.00000000.bundle.gpg")
    listing = store.listing()
    pushed = datetime.datetime(2026, 1, 1, tzinfo=datetime.UTC)
    assert listing == [
        storage.CapsuleInfo(storage.Capsule("app", pushed, "alice", "00000000"), 4, False),
    ]
    assert helpers.capsules(store, "loop") == helpers.capsules(store, "fifo") == []


@pytest.mark.parametrize("open_repo", ["read", "push"])
def test_capsule_not_matching_the_checksum_in_its_name_is_not_opened(store, open_repo):
    _push_branch(store, "app", "main")
    [capsule] = helpers.capsules(store, "app")
    misnamed = f"app.20260101T000000Z.alice.{'1' if capsule.id[0] == '0' else '0'}{capsule.id[1:]}"
    os.rename(Path(store.root, capsule.path), Path(store.root, misnamed + storage.SUFFIX))
    with pytest.raises(errors.Unreadable), _open(store, open_repo)("app", PASSWORD):
        pytest.fail("the capsule was opened")
