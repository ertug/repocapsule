"""Repositories stored as capsules, single encrypted git bundles: /work/app.git is stored as
<root>/work/app.<stamp>.bundle.gpg, where <stamp> is <UTC time>.<user>.<id> and <user> is the
username the push that wrote it authenticated with.

A push writes a new capsule and deletes the old one, never modifying a file. If two servers
push from the same capsule before syncing, both new capsules survive, which is how such a
conflict is detected.

A capsule's stamp ends in its id, the start of the SHA-256 of its contents, so that bit rot can
be detected with sha256sum alone, without the password. Each capsule is also served read-only as
repository <name>@<id>, so that both sides of a conflict can be fetched. A push to
<name>@<id>+<id>..., which must list all the capsules of a repository in conflict, starts from an
empty repository and replaces them.

Each repository has its own password: the passphrase its capsule is encrypted with, set by the
push that creates it. Opening a repository decrypts its capsule, which checks the password.

Requests use a cache instead of unpacking the capsule each time: capsule
<root>/work/app.<stamp>.bundle.gpg is unpacked once into bare repo
<cache>/<hash of "work/app">/app.<stamp>. Capsules are never modified, so entries never go stale.
"""

import contextlib
import datetime
import errno
import fcntl
import functools
import hashlib
import os
import re
import shutil
import subprocess
import tempfile
from typing import NamedTuple

from repocapsule import errors, gpg, names

SUFFIX = ".bundle.gpg"
# Safe in file names everywhere, and without the dots that separate the parts of the stamp.
USER = re.compile(r"[A-Za-z0-9_-]{1,32}")
# <repo>.<UTC time>.<user>.<id><SUFFIX>, relative to the store's root. The stamp is the last three
# dot-separated parts, since none of them has a dot, so a repository's name may have dots and
# capsules of repo "app" can't be mistaken for those of "app.x".
CAPSULE_PATH = re.compile(
    rf"(?P<repo>{names.REPO.pattern})\.(?P<time>\d{{8}}T\d{{6}}Z)\.(?P<user>{USER.pattern})"
    rf"\.(?P<id>{names.CAPSULE_ID}){re.escape(SUFFIX)}")
TIME = "%Y%m%dT%H%M%SZ"
DEFAULT_BRANCHES = ("refs/heads/main", "refs/heads/master", "refs/heads/trunk")
PLAIN = "plain.bundle"
MIN_PASSWORD = 24
# Capsules are encrypted, so anyone may read them, which lets sync apps and backups do so.
CAPSULE_MODE = 0o644
# Errors that mean the file system doesn't support an operation, as with Windows folders in a VM.
UNSUPPORTED = frozenset({errno.EINVAL, errno.ENOTSUP, errno.EOPNOTSUPP, errno.EACCES, errno.EPERM})


def _checksum(capsule):
    """Return the id of the capsule in open file `capsule`: the first 8 hex digits of the SHA-256
    of its contents, as `sha256sum | cut -c1-8` prints. gpg salts every encryption, so two
    capsules get different ids even when they hold the same repository."""
    return hashlib.file_digest(capsule, "sha256").hexdigest()[:8]


def _digest(path):
    """Return a short hash of `path`, to name a folder after it. A path read from a file name
    that isn't UTF-8 has lone surrogates, which fsencode() turns back into the name's bytes."""
    return hashlib.sha256(os.fsencode(path)).hexdigest()[:16]


def _git(repo, *args):
    return subprocess.run(["git", "-C", repo, *args], check=True, text=True,
                          stdout=subprocess.PIPE).stdout


def _refs(repo):
    out = _git(repo, "for-each-ref", "--format=%(refname) %(objectname)")
    return dict(line.split() for line in out.splitlines())


def _point_head(repo):
    """Point HEAD at main, else master, else trunk, else the first branch by name.

    A git bundle doesn't record which branch HEAD names, so it is derived from the branches alone.
    """
    branches = _git(repo, "for-each-ref", "--format=%(refname)", "refs/heads/").split()
    candidates = [b for b in DEFAULT_BRANCHES if b in branches] + branches
    if candidates:
        _git(repo, "symbolic-ref", "HEAD", candidates[0])


def _fsync(path):
    fd = os.open(path, os.O_RDONLY)
    try:
        os.fsync(fd)
    finally:
        os.close(fd)


@contextlib.contextmanager
def _unless_unsupported():
    try:
        yield
    except OSError as e:
        if e.errno not in UNSUPPORTED:
            raise


def _fsync_dir(path):
    """Flush folder `path`'s entries, if its file system can. The push has moved or deleted a
    capsule by then, so failing it would leave it half done, such as a new capsule beside the old
    one: a conflict."""
    with _unless_unsupported():
        _fsync(path)


def _fsync_dirs(root, path):
    assert path == root or path.startswith(root + os.sep), path
    while True:
        _fsync_dir(path)
        if path == root:
            return
        path = os.path.dirname(path)


def _init(repo):
    _git(repo, "init", "--bare", "--quiet", "--initial-branch=main")


def _delete(path):
    # The sync app may already have deleted it on behalf of another server.
    with contextlib.suppress(FileNotFoundError):
        os.remove(path)
        _fsync_dir(os.path.dirname(path))


class Capsule(NamedTuple):
    """A capsule file, as its name describes it: <repo>.<time>.<user>.<id><SUFFIX>."""

    repo: str  # the repository's path, matching names.REPO, as in "work/app"
    pushed: datetime.datetime  # when the push that wrote it ran, in UTC, to the second
    user: str  # who pushed it
    id: str  # a checksum of its contents that identifies it within its repository

    @classmethod
    def parse(cls, path):
        """Return the Capsule that the file at `path`, relative to the store's root, is by its
        name, or None if it isn't named like one: one of a repository a client can request, with
        a time that exists."""
        if not (match := CAPSULE_PATH.fullmatch(path)):
            return None
        try:
            pushed = datetime.datetime.strptime(match["time"], TIME).replace(tzinfo=datetime.UTC)
        except ValueError:
            return None
        capsule = cls(match["repo"], pushed, match["user"], match["id"])
        # strftime() doesn't zero-pad a year before 1000, so such a time names another file.
        return capsule if capsule.path == path else None

    @property
    def path(self):
        """Its file's path, relative to the store's root."""
        return f"{self.repo}.{self.pushed.strftime(TIME)}.{self.user}.{self.id}{SUFFIX}"

    @property
    def entry(self):
        """The name of its cache entry. It includes the time and user, not just the id, so that
        a new capsule that happens to get its predecessor's id doesn't reuse a stale entry."""
        return os.path.basename(self.path).removesuffix(SUFFIX)


class CapsuleInfo(NamedTuple):
    """What a capsule file tells without its password, as CapsuleStore.listing() returns it."""

    capsule: Capsule
    size: int
    intact: bool  # whether its contents match its id; False too if it can't be read


class Name(NamedTuple):
    """A name a client requested, "<path>[@<capsule id>[+<capsule id>...]]", as parse() returns
    it: one of the subclasses below, which say what a read serves and a push starts from. It holds
    no password, so errors carry it."""

    text: str
    path: str  # of the repository, as in "work/app"
    ids: frozenset  # of the capsules it lists

    @staticmethod
    def parse(text):
        """Return the Name that `text` is, or raise InvalidName."""
        if not (parsed := names.parse(text)):
            raise errors.InvalidName(text)
        path, ids = parsed
        kind = _RepoName if not ids else _SnapshotName if len(ids) == 1 else _ResolutionName
        return kind(text, path, ids)

    def read_base(self, repo, capsules):
        """Return which of `capsules`, those of _LockedRepo `repo`, a read serves."""
        raise NotImplementedError

    def push_base(self, repo, capsules):
        """Return which of `capsules`, those of _LockedRepo `repo`, a push starts from; None for an
        empty repository."""
        raise NotImplementedError


class _RepoName(Name):
    """The repository itself, "<path>"."""

    def read_base(self, repo, capsules):
        return repo.single(capsules)

    def push_base(self, repo, capsules):
        """A push to a new repository starts from nothing and sets its password."""
        if capsules:
            return repo.single(capsules)
        if len(repo.password) < MIN_PASSWORD or not gpg.usable(repo.password):
            raise errors.WeakPassword(self, MIN_PASSWORD)
        return None


class _SnapshotName(Name):
    """One of its capsules, "<path>@<id>": served even while the repository is in conflict,
    which is how each side of the conflict is fetched, and read-only."""

    def read_base(self, repo, capsules):
        return repo.single([capsule for capsule in capsules if capsule.id in self.ids])

    def push_base(self, repo, capsules):
        raise errors.ReadOnly(self)


class _ResolutionName(Name):
    """All of its capsules while it is in conflict, "<path>@<id>+<id>...": a push starts from
    nothing and replaces them. It has no single capsule to read, since they have diverged."""

    def read_base(self, repo, capsules):
        raise errors.PushOnly(self)

    def push_base(self, repo, capsules):
        """The password is checked before anything about the capsules is revealed."""
        if not capsules:
            raise errors.NotFound(self)
        repo.verify(capsules)
        if len(capsules) == 1:
            raise errors.NotInConflict(self)
        if self.ids != {capsule.id for capsule in capsules}:
            raise errors.WrongCapsules(self, capsules)
        return None


class _LockedRepo:
    """The repository that Name `name` names, on disk, with its lock held, for a request that
    gave `password`: only CapsuleStore._locked() creates one."""

    def __init__(self, store, name, password):
        self.store, self.name, self.password = store, name, password
        self.folder = store.folder(name.path)
        self.cache = store.cache_folder(name.path)

    def capsules(self):
        return self.store.capsules(self.name.path)

    def decrypt(self, capsule, source, dest):
        """Decrypt `capsule`, read from file `source`, into file `dest`. Raise NotFound if it's
        gone, Unreadable if its contents don't match its id or don't decrypt, and WrongPassword
        unless the password decrypts it. A capsule still syncing in (sync apps and VM file
        sharing may not write atomically) can appear under its final name before its contents
        do, and reading it can then fail outright, as with EIO through Docker Desktop's file
        sharing on macOS."""
        try:
            stored = open(source, "rb")  # noqa: SIM115 (closed below)
        except FileNotFoundError:
            raise errors.NotFound(self.name) from None
        except PermissionError:  # the server's to fix, not a capsule still syncing in
            raise
        except OSError as e:
            raise errors.Unreadable(self.name, capsule.path) from e
        with stored:
            # Checked before decrypting, so that damage gpg would blame on the passphrase isn't
            # taken for a wrong password.
            try:
                intact = _checksum(stored) == capsule.id
            except OSError:
                intact = False
            if not intact:
                raise errors.Unreadable(self.name, capsule.path)
            stored.seek(0)
            try:
                self.store.encryption.decrypt(stored, dest, self.password)
            except gpg.BadPassphrase:
                raise errors.WrongPassword(self.name) from None
            except gpg.NotDecrypted as e:
                raise errors.Unreadable(self.name, capsule.path) from e

    def single(self, capsules):
        """Return the one capsule in `capsules`. Raise NotFound if there is none, and if there are
        several, WrongPassword unless the password decrypts every one, then Conflict."""
        if not capsules:
            raise errors.NotFound(self.name)
        if len(capsules) > 1:
            self.verify(capsules)
            raise errors.Conflict(self.name, capsules)
        [capsule] = capsules
        return capsule

    def verify(self, capsules):
        """Raise WrongPassword unless the password decrypts every one of `capsules`."""
        for capsule in capsules:
            self.decrypt(capsule, self.store.file(capsule), os.devnull)

    def entry_path(self, capsule):
        return os.path.join(self.cache, capsule.entry)

    def open(self, capsule):
        """Return the cache entry of `capsule`, unpacking the capsule if there is none. Raise
        WrongPassword unless the password decrypts it."""
        entry = self.entry_path(capsule)
        if os.path.isdir(entry):
            self.verify([capsule])
        else:
            self.unpack(capsule, self.store.file(capsule))
            self.prune()
        return entry

    def unpack(self, capsule, source):
        """Unpack `capsule`, read from file `source`, into its cache entry, and return the entry.
        `source` is the capsule's own file unless it isn't in place yet.

        It is unpacked aside and moved into place, so that an entry appears whole or not at all.
        Cache names are hex, so the temporary folder's name clashes with none.
        """
        entry = self.entry_path(capsule)
        with tempfile.TemporaryDirectory(dir=self.store.cache, ignore_cleanup_errors=True) as temp:
            _init(temp)
            plain = os.path.join(temp, PLAIN)
            self.decrypt(capsule, source, plain)
            # Background maintenance could outlive the lock.
            _git(temp, "-c", "maintenance.auto=false", "fetch", "--quiet", plain,
                 "refs/*:refs/*")
            _point_head(temp)
            os.remove(plain)
            os.makedirs(self.cache, exist_ok=True)
            os.rename(temp, entry)
        return entry

    def prune(self):
        """Delete the repository's cache entries that belong to no capsule."""
        live = {capsule.entry for capsule in self.capsules()}
        with contextlib.suppress(FileNotFoundError):
            for name in set(os.listdir(self.cache)) - live:
                shutil.rmtree(os.path.join(self.cache, name), ignore_errors=True)
        with contextlib.suppress(OSError):  # not empty, or none
            os.rmdir(self.cache)

    def temp_capsule(self):
        """Open the temporary file a push saves its capsule to before moving it into place;
        closing it deletes it unless it was moved. It is in the nearest existing folder on the
        way to the capsule's, so that the move is atomic; ".~" and ".tmp" keep sync apps
        from uploading it. Raise NotWritable if it can't be created."""
        folder = self.folder
        while not os.path.isdir(folder):
            folder = os.path.dirname(folder)
        try:
            return tempfile.NamedTemporaryFile(dir=folder, prefix=".~push",
                                               suffix=SUFFIX + ".tmp", delete_on_close=False)
        except OSError as e:
            raise errors.NotWritable(self.name) from e

    def replace(self, old, temp, path, user):
        """Replace capsules `old` with repo `temp`, as a capsule encrypted with the password and
        pushed by `user`, written to `path`, the file temp_capsule() opened. git refuses to
        create an empty capsule, so a `temp` without refs leaves none. Only `old`, the capsules
        the push was checked against, are deleted: one that synced in meanwhile stays, and keeps
        the repository in conflict."""
        refs = _refs(temp)
        if refs:
            self._write(temp, refs, path, user)
        for capsule in old:
            _delete(self.store.file(capsule))
        self.prune()

    def _write(self, temp, refs, path, user):
        """Save repo `temp`, which has `refs`, as a new capsule, with its cache entry, writing it
        to `path` and moving that into place. Raise, leaving no capsule, if the capsule doesn't
        unpack to `refs`."""
        plain = os.path.join(temp, PLAIN)
        _git(temp, "bundle", "create", "--quiet", plain, "--all")
        # Flush the capsule before creating its folders and moving it into place, so neither a
        # crash nor a failed write leaves a partial capsule or empty folders.
        self.store.encryption.encrypt(plain, path, self.password)
        # mkstemp() creates it 0600.
        with _unless_unsupported():
            os.chmod(path, CAPSULE_MODE)
        _fsync(path)
        with open(path, "rb") as written:
            capsule = Capsule(self.name.path,
                              datetime.datetime.now(datetime.UTC).replace(microsecond=0), user,
                              _checksum(written))
        # The old capsules are deleted next, so this is the last chance to catch a bad one. The
        # entry goes first so that failing to make it can't leave two capsules; if the capsule
        # then isn't put in place, the next prune() deletes the entry.
        try:
            entry = self.unpack(capsule, path)
        except errors.Unreadable as e:  # not syncing, but written wrong: a server error
            raise RuntimeError(f"the new capsule of {self.name.path} doesn't decrypt") from e
        if _refs(entry) != refs:
            raise RuntimeError(f"the new capsule of {self.name.path} lacks the refs pushed to it")
        os.makedirs(self.folder, exist_ok=True)
        os.replace(path, self.store.file(capsule))
        _fsync_dirs(self.store.root, self.folder)


class CapsuleStore:
    """The repositories in folder `root`. Its cache and gpg homes are in `work_dir`, outside the
    root so that sync apps don't upload them."""

    def __init__(self, root, work_dir=None):
        self.root = os.path.realpath(root)
        if not os.path.isdir(self.root):
            raise ValueError(f"{root!r} is not a directory")
        if work_dir is None:
            work_dir = os.path.join(tempfile.gettempdir(), "repocapsule", _digest(self.root))
        self._work_dir = work_dir
        self.cache = os.path.join(work_dir, "cache")

    @classmethod
    def from_env(cls):
        """Return the store in folder $REPOCAPSULE_DIR."""
        root = os.environ.get("REPOCAPSULE_DIR")
        if not root:
            raise RuntimeError("REPOCAPSULE_DIR must be set")
        return cls(root)

    @functools.cached_property
    def encryption(self):
        # Created on first use, so that each worker process gets its own gpg home, even one
        # forked from a preloaded app.
        return gpg.Encryption(self._work_dir)

    def file(self, capsule):
        return os.path.join(self.root, capsule.path)

    def folder(self, path):
        """Return the folder that holds the capsules of repository `path`."""
        # normpath() drops the trailing "/" that a top-level repository's empty dirname leaves.
        return os.path.normpath(os.path.join(self.root, os.path.dirname(path)))

    def cache_folder(self, path):
        """Return the folder of repository `path`'s cache entries. Named by hash, so it is the
        repository's alone and needs no parent folders. Its lock file is this plus ".lock"."""
        return os.path.join(self.cache, _digest(path))

    def capsules(self, path):
        """Return the capsules of repository `path`, sorted by their paths. It needs neither the
        lock nor a password: it only lists files."""
        try:
            files = os.listdir(self.folder(path))
        except (FileNotFoundError, NotADirectoryError):
            return []
        return sorted((capsule for capsule in self.capsules_in(os.path.dirname(path), files)
                       if capsule.repo == path), key=lambda capsule: capsule.path)

    def capsules_in(self, folder, files):
        """Return the capsules, of any repository, among `files`, the entries of `folder`,
        relative to the root ("" for the root itself).

        Only files: repository "app.<stamp>.bundle.gpg/x" has a folder named like a capsule of
        "app", and opening anything else, such as a FIFO, could hang.
        """
        return [capsule for name in files
                if (capsule := Capsule.parse(os.path.join(folder, name)))
                and os.path.isfile(self.file(capsule))]

    @contextlib.contextmanager
    def _locked(self, name, password):
        """Lock the repository Name `name` names and yield its _LockedRepo. The lock file is never
        deleted, since a deleted lock file locks nothing."""
        os.makedirs(self.cache, exist_ok=True)
        # flock conflicts between separate open() calls, so this covers threads too.
        with open(self.cache_folder(name.path) + ".lock", "a") as lock:
            fcntl.flock(lock, fcntl.LOCK_EX)
            yield _LockedRepo(self, name, password)

    @contextlib.contextmanager
    def read(self, name, password):
        """Yield a bare repo holding repository `name`, or the single capsule
        "<repository>@<capsule id>"; raise NotFound if there is none, WrongPassword unless
        `password` decrypts every capsule, and then Conflict if there are several. Raise PushOnly
        if `name` lists several capsules.

        The repo is the capsule's cache entry and must not be modified. The repository's lock
        is held throughout, so that no push deletes the entry in use.
        """
        requested = Name.parse(name)
        with self._locked(requested, password) as repo:
            yield repo.open(requested.read_base(repo, repo.capsules()))

    @contextlib.contextmanager
    def push(self, name, password, user):
        """Like read(), but yield a temporary repo, and save it afterwards, encrypted
        with `password` and named after username `user`, replacing the capsules it was loaded
        from. Nothing is saved if the block raises. Raise InvalidUser unless `user` can name a
        capsule, ReadOnly if `name` names a single capsule, and NotWritable before yielding if
        the capsule couldn't be saved.
        """
        requested = Name.parse(name)
        if not USER.fullmatch(user):
            raise errors.InvalidUser(requested)
        # In the cache, so that it can share files with entries.
        with (self._locked(requested, password) as repo,
              tempfile.TemporaryDirectory(dir=self.cache, ignore_cleanup_errors=True) as temp):
            old = repo.capsules()
            base = requested.push_base(repo, old)
            if base is None:
                _init(temp)
            else:
                # Objects are never modified, so sharing them with the entry is safe. --mirror
                # copies every ref; the remote it records is no use.
                entry = repo.open(base)
                _git(temp, "clone", "--quiet", "--mirror", "--local", entry, ".")
                _git(temp, "config", "--remove-section", "remote.origin")
            # Opened before yielding, so that an unwritable folder fails the push now rather than
            # when saving, in a request whose error text git doesn't show the client; but only
            # now, since loading the base is what checks the password.
            with repo.temp_capsule() as new:
                loaded = _refs(temp)
                yield temp
                if _refs(temp) != loaded:  # rejected or no-op push: don't touch (synced) storage
                    repo.replace(old, temp, new.name, user)

    def listing(self):
        """Return a CapsuleInfo for every capsule in the store, sorted by path. It needs no
        password: everything comes from the file's name, size and checksum. A capsule that vanishes
        meanwhile is left out."""
        infos = []
        for folder, folders, files in os.walk(self.root):
            # Only folders that can be part of a repository's path, which skips sync apps'.
            folders[:] = [name for name in folders if re.fullmatch(names.PART, name)]
            relative = "" if folder == self.root else os.path.relpath(folder, self.root)
            for capsule in self.capsules_in(relative, files):
                path = self.file(capsule)
                try:
                    size = os.stat(path).st_size
                except FileNotFoundError:  # deleted by a push or the sync app
                    continue
                try:
                    with open(path, "rb") as stored:
                        intact = _checksum(stored) == capsule.id
                except FileNotFoundError:
                    continue
                except OSError:  # as bit rot can cause too
                    intact = False
                infos.append(CapsuleInfo(capsule, size, intact))
        return sorted(infos, key=lambda info: info.capsule.path)
