"""Passphrase encryption of files with gpg, as standard OpenPGP messages that gpg alone can
decrypt."""

import atexit
import os
import re
import shutil
import subprocess
import tempfile

_CONTROL_CHARACTER = re.compile(r"[\x00-\x1f\x7f]")


def usable(passphrase):
    """Return whether gpg would read all of `passphrase`: it stops at the end of the first line,
    so what follows a control character wouldn't count."""
    return not _CONTROL_CHARACTER.search(passphrase)


class BadPassphrase(Exception):
    """gpg rejected the passphrase."""


class NotDecrypted(Exception):
    """The message didn't decrypt as an encrypted, integrity-protected one: it is damaged, or gpg
    read it without decrypting and integrity-checking it, as with a plaintext one."""


class Encryption:
    """gpg symmetric encryption with a passphrase given per call. It owns a gpg home in folder
    `parent`, shared by every passphrase since --no-symkey-cache keeps gpg from remembering them."""

    def __init__(self, parent):
        # gpg needs a writable home even for symmetric encryption.
        os.makedirs(parent, exist_ok=True)
        self._home = tempfile.mkdtemp(prefix="gnupg-", dir=parent)
        atexit.register(self._close)

    def _close(self):
        subprocess.run(["gpgconf", "--homedir", self._home, "--kill", "gpg-agent"], check=False)
        shutil.rmtree(self._home, ignore_errors=True)

    def _gpg(self, passphrase, *args, stdin=None, failure):
        if not usable(passphrase):
            raise BadPassphrase
        # A pipe keeps the passphrase out of `ps` and stdin free for data. It fits in the pipe
        # buffer, so the write can't block. Data goes to files, so stdout carries the status.
        read_end, write_end = os.pipe()
        with os.fdopen(write_end, "wb") as pipe:
            pipe.write(passphrase.encode())
        try:
            result = subprocess.run(
                ["gpg", "--homedir", self._home, "--batch", "--quiet", "--yes",
                 "--no-symkey-cache", "--pinentry-mode", "loopback",
                 "--passphrase-fd", str(read_end), "--status-fd", "1", *args],
                stdin=stdin, stdout=subprocess.PIPE, pass_fds=[read_end], check=False)
        finally:
            os.close(read_end)
        if result.returncode:
            # A wrong passphrase rarely passes gpg's quick check, and then fails as tampered.
            if b"BAD_PASSPHRASE" in result.stdout:
                raise BadPassphrase
            raise failure(f"gpg exited with status {result.returncode}")
        return result.stdout

    def decrypt(self, stored, dest, passphrase):
        """Decrypt open file `stored` into path `dest`. Raise BadPassphrase if `passphrase` is
        wrong, and NotDecrypted unless the file decrypts as an encrypted, integrity-protected
        message: gpg "decrypts" plaintext too, with exit status 0, so only its status tells them
        apart. Whole lines are compared, since other lines can hold message text such as the file
        name. `stored` is open already, so that the caller can tell a missing file from a failed
        one."""
        status = self._gpg(passphrase, "--output", dest, "--decrypt", stdin=stored,
                           failure=NotDecrypted).split(b"\n")
        if b"[GNUPG:] DECRYPTION_OKAY" not in status:
            raise NotDecrypted

    def encrypt(self, src, dest, passphrase):
        # Git bundles are already compressed. The passphrase is long, so key stretching would only
        # slow down every request. The S2K mode (3: iterated and salted) and digest are pinned,
        # since gpg's defaults have changed between versions (older ones used SHA-1).
        self._gpg(passphrase, "--symmetric", "--cipher-algo", "AES256", "--compress-algo", "none",
                  "--s2k-mode", "3", "--s2k-digest-algo", "SHA512", "--s2k-count", "65536",
                  "--output", dest, src, failure=RuntimeError)
