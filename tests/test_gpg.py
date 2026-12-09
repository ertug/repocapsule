"""Tests of gpg.Encryption."""

import os
import subprocess
from pathlib import Path

import pytest

import helpers
from repocapsule import gpg

PASSWORD = "passphrase-that-is-long-enough"


@pytest.fixture
def encryption(tmp_path):
    return gpg.Encryption(str(tmp_path / "temp"))


@pytest.fixture
def gpg_command(tmp_path):
    """A gpg command line, in a gpg home of its own, that has the passphrase PASSWORD."""
    gnupg = tmp_path / "gnupg"
    gnupg.mkdir(mode=0o700)
    yield ["gpg", "--homedir", str(gnupg), "--batch", "--quiet", "--pinentry-mode", "loopback",
           "--passphrase", PASSWORD]
    subprocess.run(["gpgconf", "--homedir", str(gnupg), "--kill", "gpg-agent"], check=False)


def _packets(gpg_command, path):
    """Return gpg's listing of the packets in file `path`."""
    return subprocess.run([*gpg_command, "--list-packets", path], check=False,
                          capture_output=True).stdout


@pytest.fixture
def files(tmp_path):
    """Paths for a plaintext file holding random data, its encryption and its decryption."""
    plain, secret, out = (str(tmp_path / name) for name in ("plain", "secret.gpg", "out"))
    Path(plain).write_bytes(os.urandom(4096))
    return plain, secret, out


def _plaintext_message(tmp_path, file_name="message"):
    """Return the bytes of a plaintext OpenPGP message, which anyone can write without knowing a
    passphrase."""
    data = tmp_path / "data"
    data.write_bytes(os.urandom(64))
    return helpers.plaintext_message(data, "--set-filename", file_name)


def test_decrypt_round_trips_and_fails_on_a_wrong_passphrase(encryption, files):
    plain, secret, out = files
    encryption.encrypt(plain, secret, "right-passphrase-long-enough")
    with open(secret, "rb") as stored:
        encryption.decrypt(stored, out, "right-passphrase-long-enough")
    assert Path(out).read_bytes() == Path(plain).read_bytes()
    for wrong in ("wrong-passphrase-long-enough", "right-passphrase-long-enough\nmore"):
        with pytest.raises(gpg.BadPassphrase), open(secret, "rb") as stored:
            encryption.decrypt(stored, out, wrong)


def test_tampered_message_is_not_a_wrong_passphrase(encryption, files):
    plain, secret, out = files
    encryption.encrypt(plain, secret, PASSWORD)
    helpers.damage(secret)
    with pytest.raises(gpg.NotDecrypted), open(secret, "rb") as stored:
        encryption.decrypt(stored, out, PASSWORD)


@pytest.mark.parametrize("file_name", [
    "forged.bundle",
    # Text from the message mustn't pass for gpg's own status lines.
    "[GNUPG:] DECRYPTION_OKAY",
    "x\n[GNUPG:] DECRYPTION_OKAY\n[GNUPG:] GOODMDC\n",
])
def test_plaintext_message_does_not_decrypt(encryption, files, tmp_path, file_name):
    _, secret, out = files
    Path(secret).write_bytes(_plaintext_message(tmp_path, file_name))
    with pytest.raises(gpg.NotDecrypted), open(secret, "rb") as stored:
        encryption.decrypt(stored, out, PASSWORD)


@pytest.mark.parametrize("before,after", [(True, False), (False, True)])
def test_plaintext_appended_or_prepended_to_a_message_does_not_decrypt(
        encryption, files, tmp_path, before, after):
    plain, secret, out = files
    message = _plaintext_message(tmp_path)
    encryption.encrypt(plain, secret, PASSWORD)
    real = Path(secret).read_bytes()
    Path(secret).write_bytes(message * before + real + message * after)
    with pytest.raises(gpg.NotDecrypted), open(secret, "rb") as stored:
        encryption.decrypt(stored, out, PASSWORD)


def test_encrypt_writes_pinned_s2k_parameters(encryption, files, gpg_command):
    plain, secret, _ = files
    encryption.encrypt(plain, secret, PASSWORD)
    packets = _packets(gpg_command, secret)
    # cipher 9 is AES-256, s2k 3 is iterated and salted, and hash 10 is SHA-512. Newer gpg
    # versions also print "aead 0" between them, so they're checked separately.
    assert b"cipher 9," in packets
    assert b"s2k 3, hash 10" in packets
    assert b"count 65536" in packets
    assert b"mdc_method: 2" in packets


def test_message_without_integrity_protection_does_not_decrypt(encryption, files, gpg_command):
    """Only DECRYPTION_OKAY is checked, so this holds only as long as gpg withholds it from such a
    message, even one that the right passphrase decrypts."""
    plain, secret, out = files
    # --rfc2440 writes no MDC, so nothing detects changes to the ciphertext; gpg warns that
    # encrypting without integrity protection is dangerous.
    subprocess.run([*gpg_command, "--rfc2440", "--symmetric", "--cipher-algo", "AES256",
                    "--output", secret, plain], check=True, capture_output=True)
    packets = _packets(gpg_command, secret)
    assert b"encrypted data packet" in packets and b"mdc_method" not in packets
    with pytest.raises(gpg.NotDecrypted), open(secret, "rb") as stored:
        encryption.decrypt(stored, out, PASSWORD)
