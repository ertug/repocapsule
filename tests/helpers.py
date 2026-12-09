"""Helpers shared by the tests, including what they need beyond storage.py's public
interface: git in a bare repository, and the store's internal layout of capsules and cache. Tests
come here rather than to storage's private functions, so that reworking those means changing this
module, not every test."""

import subprocess
import tempfile
from pathlib import Path

from repocapsule import storage


def git(repo, *args):
    return subprocess.run(["git", "-C", repo, *args], check=True, text=True,
                          stdout=subprocess.PIPE).stdout


def refs(repo):
    """Return the refs of repository `repo`, as {ref name: object id}."""
    out = git(repo, "for-each-ref", "--format=%(refname) %(objectname)")
    return dict(line.split() for line in out.splitlines())


def damage(path):
    path = Path(path)
    data = bytearray(path.read_bytes())
    data[len(data) // 2] ^= 1
    path.write_bytes(data)


def capsule_fields(path):
    """Return the storage.Capsule that capsule path or file name `path` names."""
    capsule = storage.Capsule.parse(str(path))
    assert capsule, path
    return capsule


def plaintext_message(src, *gpg_args):
    """Return a plaintext OpenPGP message holding file `src`, made without a password."""
    with tempfile.TemporaryDirectory() as home:
        return subprocess.run(["gpg", "--homedir", home, "--batch", "--quiet", "--store",
                               "--compress-algo", "none", *gpg_args, "--output", "-", str(src)],
                              check=True, stdout=subprocess.PIPE).stdout


def intercept_git(monkeypatch, wrapper):
    """Make storage run each of its git commands as `wrapper(git, repo, *args)`, where `git` is
    the function it would have run it with."""
    real = storage._git
    monkeypatch.setattr(storage, "_git", lambda repo, *args: wrapper(real, repo, *args))


def record_unpacks(monkeypatch):
    unpacks = []
    unpack = storage._LockedRepo.unpack

    def recording(self, capsule, *args):
        unpacks.append(capsule.path)
        return unpack(self, capsule, *args)

    monkeypatch.setattr(storage._LockedRepo, "unpack", recording)
    return unpacks


def capsules(store, name):
    """Return the Capsules in `store` of the repository that request name `name` names, as in
    "work/app" or "work/app@<id>", sorted by path."""
    return store.capsules(storage.Name.parse(name).path)


def cache_dir(store):
    """Return the folder of `store`'s cache: a folder of entries and a lock file per repository."""
    return Path(store.cache)


def cache_folder(store, name):
    return Path(store.cache_folder(storage.Name.parse(name).path))


def cache_entries(store):
    """Return the names of the entries in `store`'s cache, of every repository, sorted."""
    return sorted(p.name for p in cache_dir(store).glob("*/*"))


def entry_name(capsule):
    return capsule.entry
