"""WSGI front-end for `git http-backend`, serving repos from storage.CapsuleStore.

Run it with `gunicorn 'repocapsule.app:create_app()'`.
"""

import base64
import binascii
import contextlib
import functools
import os
import re
import shutil
import subprocess
import sys
import tempfile
import urllib.parse
from typing import NamedTuple

from repocapsule import errors, hosts, storage, ui

# The user git http-backend sees (it names the reflog author).
USERNAME = "git"
SERVICES = ("git-upload-pack", "git-receive-pack")
# The ".git" is optional, as on GitHub: "/app.git/info/refs" and "/app/info/refs" are both "app".
REPO = re.compile(rf"^/(.+?)(?:\.git)?/(info/refs|{'|'.join(SERVICES)})$")
CGI_VARS = ("REQUEST_METHOD", "QUERY_STRING", "CONTENT_TYPE",
            "REMOTE_ADDR", "HTTP_CONTENT_ENCODING", "HTTP_GIT_PROTOCOL")


class Route(NamedTuple):
    name: str  # of the repo, as requested
    endpoint: str
    push: bool


def _credentials(environ):
    """Return the (username, password) of the request's Basic auth, or None if it has no
    password. Neither is checked here."""
    scheme, _, credentials = environ.get("HTTP_AUTHORIZATION", "").partition(" ")
    if scheme.lower() != "basic":
        return None
    try:
        decoded = base64.b64decode(credentials.strip(), validate=True).decode()
    except (binascii.Error, UnicodeDecodeError):
        return None
    user, _, password = decoded.partition(":")
    return (user, password) if password else None


def _respond(start_response, status, body, headers=()):
    start_response(status, [("Content-Type", "text/plain"), *headers])
    return [body]


def _route(environ):
    """Return the Route of a smart-HTTP request, or None.

    A push's ref advertisement counts as a push, so that a failing push check is reported on it
    rather than on the upload, whose error git doesn't show; and so that a repo's first push
    doesn't get a 404.
    """
    match = REPO.match(environ.get("PATH_INFO", ""))
    if not match:
        return None
    name, endpoint = match.groups()
    service = endpoint
    if endpoint == "info/refs":
        service = urllib.parse.parse_qs(environ.get("QUERY_STRING", "")).get("service", [""])[0]
        if service not in SERVICES:
            return None
    return Route(name, endpoint, service == "git-receive-pack")


@contextlib.contextmanager
def _spool(stream):
    """Yield `stream` as a rewound temporary file with its length, since chunked uploads
    arrive without CONTENT_LENGTH."""
    with tempfile.TemporaryFile() as body:
        shutil.copyfileobj(stream, body)
        length = body.tell()
        body.seek(0)
        yield body, length


def _parse_cgi(output):
    """Read the CGI headers from file `output`, leaving it at the body; return (status, headers)."""
    status, headers = "200 OK", []
    while line := output.readline().rstrip(b"\r\n"):
        name, _, value = line.decode("latin-1").partition(":")
        if name.lower() == "status":
            status = value.strip()
        else:
            headers.append((name, value.strip()))
    return status, headers


def _http_backend(environ, repo, endpoint):
    """Run http-backend on `repo` with the request's upload and return its response as
    (status, headers, body file). Opening `repo` checks the password, so the upload is read
    only from a client that has it.

    The returned file is unbuffered so that its OS-level offset, where gunicorn's sendfile
    starts, is the start of the body.
    """
    cgi_env = {key: environ[key] for key in CGI_VARS if key in environ}
    cgi_env.update(
        PATH=os.environ.get("PATH", "/usr/bin:/bin"),
        PATH_TRANSLATED=f"{repo}/{endpoint}",
        GIT_HTTP_EXPORT_ALL="1",
        REMOTE_USER=USERNAME,
    )
    # The next load re-points HEAD, so deleting its branch is fine. The repo is temporary and
    # saving repacks it, so gc would be wasted work. A non-zero exit means it failed partway:
    # raise, so a push isn't saved.
    output = tempfile.TemporaryFile(buffering=0)  # noqa: SIM115 (returned as the body)
    try:
        with _spool(environ["wsgi.input"]) as (body, length):
            cgi_env["CONTENT_LENGTH"] = str(length)
            subprocess.run(
                ["git", "-c", "http.receivepack=true", "-c", "receive.denyDeleteCurrent=ignore",
                 "-c", "receive.autogc=false", "http-backend"],
                env=cgi_env, stdin=body, stdout=output, check=True,
            )
        output.seek(0)
        status, headers = _parse_cgi(output)
    except BaseException:
        output.close()
        raise
    output_length = os.fstat(output.fileno()).st_size - output.tell()
    return status, [*headers, ("Content-Length", str(output_length))], output


def _base_url(environ):
    """Return the URL the client reached the server at. gunicorn sets the scheme from
    X-Forwarded-Proto for trusted proxies."""
    host = environ.get("HTTP_HOST") or f"{environ['SERVER_NAME']}:{environ['SERVER_PORT']}"
    return f"{environ['wsgi.url_scheme']}://{host}{environ.get('SCRIPT_NAME', '')}"


def _overview(environ, start_response, store):
    """Serve the page listing the store's repositories."""
    body = ui.page(store.listing(), _base_url(environ))
    start_response("200 OK", [("Content-Type", ui.CONTENT_TYPE),
                              ("Content-Length", str(len(body))),
                              ("Content-Security-Policy", ui.CSP)])
    return [body]


def create_app():
    store = storage.CapsuleStore.from_env()
    names = os.environ.get("REPOCAPSULE_HOSTS", "").replace(",", " ").split()
    allowed = {hosts.hostname(name) for name in names}

    def application(environ, start_response):
        # Before anything else, so that a rebound page learns nothing, not even from the
        # overview or whether a password is needed.
        host = hosts.hostname(environ.get("HTTP_HOST", ""))
        if hosts.is_rebound(host, allowed):
            message = errors.frame(hosts.REBOUND_SUMMARY.format(host=host), hosts.REBOUND_DETAIL)
            print(message, end="", file=sys.stderr)
            return _respond(start_response, "403 Forbidden", message.encode())

        # The overview is open to anyone who can reach the server: it shows repo names, sizes,
        # push times and usernames, but no contents. So it comes before the password check.
        if environ.get("PATH_INFO") == "/" and environ.get("REQUEST_METHOD") == "GET":
            return _overview(environ, start_response, store)

        credentials = _credentials(environ)
        if credentials is None:
            return _respond(start_response, errors.WrongPassword.status,
                            errors.frame("authentication required").encode(),
                            errors.WrongPassword.headers)

        route = _route(environ)
        if route is None:
            return _respond(start_response, "404 Not Found", errors.frame("not found").encode())
        user, password = credentials
        open_repo = functools.partial(store.push, user=user) if route.push else store.read
        try:
            # The response is only sent once the repo is closed, so a client sees a push
            # succeed only after the new capsule is on disk, and a failure is a 500.
            with open_repo(route.name, password) as repo:
                status, headers, output = _http_backend(environ, repo, route.endpoint)
        except errors.StorageError as e:
            message = e.message(_base_url(environ))
            if e.alert:
                print(message, end="", file=sys.stderr)
            return _respond(start_response, e.status, message.encode(), e.headers)
        start_response(status, headers)
        return environ["wsgi.file_wrapper"](output)

    return application
