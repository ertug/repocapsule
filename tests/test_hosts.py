"""Tests of the server's defense against DNS rebinding: it answers only requests whose Host header
names it, as local hostnames and REPOCAPSULE_HOSTS do."""

import pytest

from e2e import PASSWORD, USERNAME, request
from repocapsule import hosts


@pytest.mark.parametrize("path, auth", [
    ("/", None),
    ("/any.git/info/refs?service=git-upload-pack", None),
    ("/any.git/info/refs?service=git-upload-pack", (USERNAME, PASSWORD)),
])
def test_a_rebound_host_is_rejected(server, path, auth):
    resp = request(server, path, auth=auth, headers={"Host": f"evil.example:{server.port}"})
    assert resp.status == 403
    assert b"doesn't answer to the hostname 'evil.example'" in resp.body
    assert resp.headers["WWW-Authenticate"] is None


def test_a_rebound_host_is_logged(make_server, capfd):
    with make_server() as srv:
        resp = request(srv, "/", auth=None, headers={"Host": "evil.example"})
        assert resp.body.decode() in capfd.readouterr().err


@pytest.mark.parametrize("host", ["localhost", "127.0.0.1", "[::1]", "host.docker.internal",
                                  "repocapsule", "git.localhost", "localhost.", "mybox.local",
                                  "nas.home.arpa", "mybox.lan"])
def test_a_local_host_is_served(server, host):
    resp = request(server, "/", auth=None, headers={"Host": f"{host}:{server.port}"})
    assert resp.status == 200


def test_hosts_listed_in_the_environment_are_served(make_server):
    with make_server(REPOCAPSULE_HOSTS="git.example.com, MyBox.Example.,port.example:8248") as srv:
        for host, status in [("git.example.com:8248", 200), ("mybox.example", 200),
                             ("port.example", 200), ("port.example:9000", 200),
                             ("evil.example", 403)]:
            assert request(srv, "/", auth=None, headers={"Host": host}).status == status


@pytest.mark.parametrize("header, expected", [
    ("localhost", "localhost"),
    ("LocalHost:8248", "localhost"),
    ("127.0.0.1:8248", "127.0.0.1"),
    ("[::1]:8248", "::1"),
    ("[::1]", "::1"),
    ("localhost.", "localhost"),
    ("Host.Docker.Internal.:8248", "host.docker.internal"),
    ("evil.example.", "evil.example"),
    ("", ""),
])
def test_hostname(header, expected):
    assert hosts.hostname(header) == expected


@pytest.mark.parametrize("host, rebound", [
    ("localhost", False),
    ("git.localhost", False),
    ("a.b.localhost", False),
    ("repocapsule", False),
    ("git-server", False),
    ("host.docker.internal", False),
    ("host.containers.internal", False),
    ("host.lima.internal", False),
    ("mybox.local", False),
    ("nas.home.arpa", False),
    ("mybox.lan", False),
    ("git.example.com", False),
    ("127.0.0.1", False),
    ("192.168.1.20", False),
    ("::1", False),
    ("", False),
    ("evil.example", True),
    ("localhost.evil.example", True),
    ("evil.example.localhost.com", True),
    ("internal.evil.example", True),
    ("evilinternal.example", True),
    ("sub.git.example.com", True),
    ("127.0.0.1.evil.example", True),
    ("local.evil.example", True),
    ("evillocal.example", True),
    ("evil.arpa", True),
    ("lan.evil.example", True),
    ("evillan.example", True),
])
def test_is_rebound(host, rebound):
    assert hosts.is_rebound(host, {"git.example.com"}) is rebound
