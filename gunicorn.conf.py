"""gunicorn's settings for repocapsule, which gunicorn reads from the folder it starts in."""

import socket

from repocapsule import PROJECT_URL, __version__, storage

wsgi_app = "repocapsule.app:create_app()"
# Only this machine can connect unless --bind says otherwise, as the container's command does.
bind = "127.0.0.1:8248"
threads = 4
timeout = 0
accesslog = "-"

# No control socket: nothing uses it, and its default folder, $HOME/.gunicorn, is /.gunicorn in
# the container, which only root can create.
control_socket_disable = True

# Each block starts on the line after the log prefix.
RULE = "=" * 72


def _log_url(server):
    """Log the URL that opens the overview page, set off so that it stands out, with the
    version and where the documentation is. The address is the container's, which the browser
    doesn't use, so it says localhost."""
    urls = [f"http://localhost:{listener.sock.getsockname()[1]}/"
            for listener in server.LISTENERS
            if listener.sock.family in (socket.AF_INET, socket.AF_INET6)]
    if urls:
        lines = "\n".join(f"    {url}" for url in urls)
        server.log.info(f"\n{RULE}\n  repocapsule {__version__} is ready\n\n"
                        "  To see an overview of your repos, open this URL in a browser:\n\n"
                        f"{lines}\n\n"
                        "  If Docker publishes the port as another, use that one.\n\n"
                        f"  Documentation and source: {PROJECT_URL}\n{RULE}")


def _check_capsules(log):
    """Log how many capsules match the checksum in their name, or which don't, so that bit rot in
    one no request reads is reported too."""
    infos = storage.CapsuleStore.from_env().listing()
    if not infos:
        log.info("Integrity check: there are no capsules yet")
        return
    damaged = [info.capsule.path for info in infos if not info.intact]
    if not damaged:
        log.info(f"Integrity check: all {len(infos)} capsule(s) match the checksum in their "
                 "name")
        return
    lines = "\n".join(f"    {path}" for path in damaged)
    log.warning(f"\n{RULE}\n  Integrity check: {len(damaged)} capsule(s) don't match the checksum "
                "in their name\n\n"
                f"{lines}\n\n"
                "  It may still be syncing in. If this lasts, make sure the folder is\n"
                "  kept on this device (macOS, Windows). If it is, the capsule is\n"
                "  damaged: restore it from a backup. See \"Renaming, deleting, and\n"
                '  backing up a repo":\n'
                f"  {PROJECT_URL}#renaming-deleting-and-backing-up-a-repo"
                f"\n{RULE}")


def when_ready(server):
    """Check the capsules, then log the overview's URL, once the server has bound its sockets
    and before it forks any worker, so that it serves requests only once both are logged."""
    _check_capsules(server.log)
    _log_url(server)
