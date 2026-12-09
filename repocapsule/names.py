"""The names clients request repositories by, as parse() reads them, and the URLs they are served
at: "<path>" for a repository, "<path>@<id>" for one of its capsules, "<path>@<id>+<id>..." for
the capsules a push resolving a conflict replaces.
"""

import re

CAPSULE_ID = r"[0-9a-f]{8}"
# A part of a repository's path: a name GitHub would allow for a repository, but without a leading
# dot, which rules out ".." and names sync apps skip. It is ASCII, since a WSGI server hands
# other bytes over as latin-1, which would garble them on disk. It doesn't end in ".git", so that
# a URL with or without that suffix names the same repository.
PART = r"[A-Za-z0-9_-][A-Za-z0-9._-]{0,99}(?<!\.git)"
REPO = re.compile(rf"{PART}(?:/{PART})*")
_NAME = re.compile(rf"(?P<repo>{REPO.pattern})"
                   rf"(?:@(?P<capsules>{CAPSULE_ID}(?:\+{CAPSULE_ID})*))?")


def parse(text):
    """Return the path of the repository that name `text` names and the frozenset of the capsule
    ids it lists, or None if `text` isn't a name."""
    if not (match := _NAME.fullmatch(text)):
        return None
    # An id listed twice names one capsule.
    ids = frozenset(match["capsules"].split("+")) if match["capsules"] else frozenset()
    return match["repo"], ids


def snapshot_name(path, id_):
    """Return the name, as parse() reads it, of the capsule with id `id_` of repository `path`."""
    return f"{path}@{id_}"


def resolution_name(path, ids):
    """Return the name, as parse() reads it, of the capsules with ids `ids` of repository `path`,
    which a push resolving their conflict replaces."""
    return f"{path}@{'+'.join(ids)}"


def url(base_url, name):
    """Return the URL of `name`, as parse() reads it, on the server reached at `base_url`; app.REPO
    parses it back."""
    return f"{base_url}/{name}.git"
