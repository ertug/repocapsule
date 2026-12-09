"""Tests of ui.py: the overview page, as the server serves it, and unit tests of its parts."""

import base64
import datetime
import hashlib
import re
import types

import pytest

from e2e import (
    USERNAME,
    capsule_id,
    capsule_paths,
    client_git,
    make_conflict,
    new_capsule,
    overview,
    repo_url,
    sole_capsule,
)
from helpers import capsule_fields, damage
from repocapsule import CONFLICT_URL, PROJECT_URL, __version__, storage, ui


def test_overview_lists_repos_without_a_password(git_env, work_repo, repos, make_server):
    with make_server() as srv:
        empty = overview(srv)
        client_git(git_env, "push", repo_url(srv, "work/app.git"), "main", cwd=work_repo)
        resp = overview(srv)

    assert empty.status == 200 and b"No repositories yet" in empty.body
    assert resp.status == 200
    assert resp.headers["Content-Type"] == "text/html; charset=utf-8"
    csp = resp.headers["Content-Security-Policy"]
    assert csp.startswith("default-src 'none'; img-src data:; style-src 'unsafe-inline'; "
                          "script-src 'sha256-")
    capsule = sole_capsule(repos, "work/app")
    pushed = capsule_fields(capsule.name).pushed
    page = resp.body.decode()
    for text in (">work/app<", f'data-copy="{capsule.name}"',
                 f">{ui._size(capsule.stat().st_size)}<",
                 f'title="{pushed:%Y-%m-%d %H:%M:%S} UTC">just now<',
                 f"<td>{USERNAME}</td>",
                 f'data-copy="http://127.0.0.1:{srv.port}/work/app.git"',
                 ">checksum matches<",
                 "</svg>Healthy: no conflicts, every checksum matches<",
                 '<meta name="referrer" content="no-referrer">',
                 f'<link rel="icon" href="{ui.FAVICON}">',
                 f'<span class="about muted">v{__version__} <span aria-hidden="true">·</span>',
                 f'<a href="{PROJECT_URL}"><span aria-hidden="true">★</span> repocapsule on '
                 "GitHub</a>"):
        assert text in page
    assert "In conflict" not in page and "mismatch" not in page
    assert page.count("<svg ") == 4  # two copy buttons, one status, the health line


def test_overview_shows_a_conflict_with_its_urls(git_env, work_repo, repos, make_server, tmp_path):
    with make_server() as srv:
        make_conflict(srv, git_env, work_repo, tmp_path, "team/app")
        page = overview(srv).body.decode()

    url = f"http://127.0.0.1:{srv.port}/team/app"
    ids = [capsule_id(capsule) for capsule in capsule_paths(repos, "team/app")]
    assert page.count("In conflict: 2 capsules") == 1 and "may still be syncing a push" in page
    assert '<tbody class="conflict"><tr><th rowspan="2" scope="rowgroup">' in page
    for id_ in ids:
        assert f">@{id_}</code>" in page and f'data-copy="{url}@{id_}.git"' in page
    assert f"<code>{url}@{ids[0]}+{ids[1]}.git</code>" in page
    assert f'data-copy="{url}@{ids[0]}+{ids[1]}.git"' in page
    assert f'<a href="{CONFLICT_URL}">' in page
    assert f'"{url}.git"' not in page  # no clone URL: it can't be cloned
    assert '<p class="health"><span class="bad"><svg' in page
    assert "</svg>1 repository in conflict<" in page
    assert "Healthy" not in page and "mismatch" not in page


def test_overview_shows_a_checksum_mismatch(git_env, work_repo, repos, make_server):
    with make_server() as srv:
        client_git(git_env, "push", repo_url(srv, "rotten.git"), "main", cwd=work_repo)
        capsule = sole_capsule(repos, "rotten")
        damage(capsule)
        page = overview(srv).body.decode()

    assert ">checksum mismatch: still syncing in, or damaged<" in page
    assert ">checksum matches<" not in page
    assert '<p class="health"><span class="warn"><svg' in page
    assert "</svg>1 checksum mismatch<" in page
    assert "Healthy" not in page and "in conflict<" not in page


def test_overview_runs_only_its_own_script(repos, make_server):
    with make_server() as srv:
        resp = overview(srv)
    page = resp.body.decode()
    [script] = re.findall(r"<script>(.*?)</script>", page, re.DOTALL)
    digest = base64.b64encode(hashlib.sha256(script.encode()).digest()).decode()
    assert resp.headers["Content-Security-Policy"].endswith(f"script-src 'sha256-{digest}'")


def test_overview_leaves_out_files_naming_no_servable_capsule(repos, make_server):
    """Collaborators name the files in a shared folder."""
    new_capsule(repos, """<img src=x onerror="alert('&')">""").write_bytes(b"junk")
    # As Python names the Latin-1 byte 0xe9 in a file name that isn't UTF-8.
    new_capsule(repos, "caf\udce9").write_bytes(b"junk")
    new_capsule(repos, "app", "20261399T999999Z.alice.00000000").write_bytes(b"junk")
    with make_server() as srv:
        resp = overview(srv)
    assert resp.status == 200 and b"No repositories yet" in resp.body
    assert b"<img" not in resp.body and b"caf" not in resp.body


@pytest.mark.parametrize("intact, expected", [
    ([[True], [True]], ["Healthy: no conflicts, every checksum matches"]),
    ([[True, True], [True]], ["1 repository in conflict"]),
    ([[True, False], [False, True, False]],
     ["2 repositories in conflict", "3 checksum mismatches"]),
])
def test_health(intact, expected):
    """`intact` lists, for each repository, whether each of its capsules is intact."""
    repos = {i: [types.SimpleNamespace(intact=flag) for flag in flags]
             for i, flags in enumerate(intact)}
    assert re.findall(r"</svg>(.*?)</span>", ui._health(repos)) == expected


def test_escape():
    assert ui._e("""<img src=x onerror="alert('&')">""") == (
        "&lt;img src=x onerror=&quot;alert(&#x27;&amp;&#x27;)&quot;&gt;")


@pytest.mark.parametrize("stamp, expected", [
    ("20261113T115930Z", "just now"),
    ("20261113T120100Z", "just now"),  # from a server whose clock runs ahead
    ("20261113T115800Z", "2 minutes ago"),
    ("20261113T110000Z", "1 hour ago"),
    ("20261110T100000Z", "3 days ago"),
    ("20260801T000000Z", "3 months ago"),
    ("20251118T120000Z", "11 months ago"),
    ("20251113T120000Z", "1 year ago"),
    ("20241113T000000Z", "2 years ago"),
])
def test_ago(stamp, expected):
    now = datetime.datetime(2026, 11, 13, 12, 0, tzinfo=datetime.UTC)
    pushed = datetime.datetime.strptime(stamp, storage.TIME).replace(tzinfo=datetime.UTC)
    assert f">{expected}<" in ui._ago(pushed, now)


def test_ago_gives_the_time_as_a_tooltip():
    now = datetime.datetime(2026, 11, 13, 12, 0, tzinfo=datetime.UTC)
    pushed = datetime.datetime(2026, 11, 10, 10, 0, tzinfo=datetime.UTC)
    assert ui._ago(pushed, now) == (
        '<time datetime="2026-11-10T10:00:00Z" title="2026-11-10 10:00:00 UTC">3 days ago</time>')
