"""Why a request for a repository fails, and what the client is told: each error's HTTP status,
headers and text. storage raises them and app sends them.
"""

import textwrap

from repocapsule import CONFLICT_URL, names

# git prints an error's text with each line after "remote: ", so a line this long still fits an
# 80-column terminal.
WIDTH = 70
# Marks where the server's text starts and ends among git's own output. git drops blank lines
# at either end of the text, so a blank line can't do it.
RULE = "=" * WIDTH


def _wrap(text):
    """Wrap each line of `text` to WIDTH, except indented ones, such as a list of URLs."""
    lines = []
    for line in text.splitlines():
        if not line or line[0].isspace():
            lines.append(line)
        else:
            lines += textwrap.wrap(line, WIDTH, break_long_words=False, break_on_hyphens=False)
    return lines


def frame(summary, detail=""):
    """Format an error for a git client and the server's log: `summary`, a lowercase phrase as
    in git's own "error: ..." lines, then `detail`, between two rules."""
    text = f"error: {summary}" + (f"\n\n{detail}" if detail else "")
    return "\n".join([RULE, *_wrap(text), RULE]) + "\n"


class StorageError(Exception):
    """A request for storage.Name `name` that the store can't serve, for a reason the client can
    act on."""

    # Set by each subclass: the response's status, and the error's summary, which message()
    # formats with what fields() returns. `detail`, formatted the same way, explains it.
    status: str
    summary: str
    detail = ""
    headers = ()
    # Whether an operator must act too, as on a conflict, so that the server logs it.
    alert = False

    def __init_subclass__(cls, **kwargs):
        super().__init_subclass__(**kwargs)
        missing = [attr for attr in ("status", "summary") if not hasattr(cls, attr)]
        if missing:
            raise TypeError(f"{cls.__name__} must set {' and '.join(missing)}")

    def __init__(self, name):
        super().__init__(name.text)
        self.name = name

    def fields(self, base_url):
        return {"name": self.name.text, "path": self.name.path}

    def message(self, base_url):
        """Describe the error to a client reaching the server at `base_url`."""
        fields = self.fields(base_url)
        return frame(self.summary.format(**fields), self.detail.format(**fields))

    def __str__(self):
        return self.message("<server>").rstrip("\n")


class WrongPassword(StorageError):
    status = "401 Unauthorized"
    headers = (("WWW-Authenticate", 'Basic realm="git"'),)
    summary = "wrong password for {name}.git"


class WeakPassword(StorageError):
    status = "403 Forbidden"
    summary = "cannot create {name}.git: the password is too weak"
    detail = ("A new repository's password must be at least {minimum} characters, without "
              "control characters. Generate one with: openssl rand -hex 32")

    def __init__(self, name, minimum):
        super().__init__(name)
        self.minimum = minimum

    def fields(self, base_url):
        return super().fields(base_url) | {"minimum": self.minimum}


class InvalidName(StorageError):
    status = "400 Bad Request"
    summary = "{name!r} is not a valid repository path"
    detail = ("Each part of it must be 1 to 100 letters, digits, '.', '-' or '_', not start "
              "with a dot and not end in '.git'.")

    def __init__(self, text):
        """`text` didn't parse, so unlike other errors this one has no Name."""
        Exception.__init__(self, text)
        self.text = text

    def fields(self, base_url):
        return {"name": self.text}


class NotFound(StorageError):
    status = "404 Not Found"
    summary = "repository {name}.git not found"


class InvalidUser(StorageError):
    status = "403 Forbidden"
    summary = "cannot push to {name}.git: invalid username"
    detail = ("A push needs a username of 1 to 32 letters, digits, \"_\" or \"-\", which names "
              "the capsule it writes.")


class ReadOnly(StorageError):
    status = "403 Forbidden"
    summary = "{name}.git is a single capsule, which is read-only"


class PushOnly(StorageError):
    status = "403 Forbidden"
    summary = "{name}.git can only be pushed to"
    detail = "It lists capsules to replace. Fetch each capsule from its own URL."


class NotWritable(StorageError):
    status = "500 Internal Server Error"
    summary = "cannot push to {name}.git: the server can't write to its folder"
    detail = ("On the host, make the folder you mounted yours (one Docker created belongs to "
              "root) and restart the server.")
    alert = True


class Unreadable(StorageError):
    """The capsule whose file is at `capsule` doesn't decrypt although the password is right:
    most likely the sync app hasn't finished downloading it."""

    status = "503 Service Unavailable"
    headers = (("Retry-After", "30"),)
    summary = "a capsule of {name}.git can't be read yet"
    detail = ("The sync app probably hasn't finished downloading it. Try again shortly.\n"
              "On macOS or Windows, keep the folder on this device: \"Make available offline\" "
              "in Dropbox or Google Drive, \"Always keep on this device\" in OneDrive, "
              "\"Keep Downloaded\" in iCloud Drive.\n"
              "The capsule:\n"
              "  {capsule}")
    alert = True

    def __init__(self, name, capsule):
        super().__init__(name)
        self.capsule = capsule

    def fields(self, base_url):
        return super().fields(base_url) | {"capsule": self.capsule}


class Conflict(StorageError):
    """The repository has more than one capsule: `capsules`."""

    status = "409 Conflict"
    summary = "{path}.git has more than one capsule"
    # The capsules and how to resolve their conflict, which WrongCapsules repeats.
    resolve = ("Each capsule is served read-only:\n{capsules}See \"Resolving a conflict\": "
               + CONFLICT_URL)
    detail = ("Cloud storage may still be syncing a push, which clears by itself: try again "
              "shortly. If this lasts, it is a conflict: servers on different machines pushed "
              "to it before their storage synced. " + resolve)
    alert = True

    def __init__(self, name, capsules):
        super().__init__(name)
        self.capsules = capsules

    def fields(self, base_url):
        path = self.name.path
        lines = (f"  {names.url(base_url, names.snapshot_name(path, c.id))}  ({c.path})\n"
                 for c in self.capsules)
        return super().fields(base_url) | {"capsules": "".join(lines)}


class WrongCapsules(Conflict):
    """A resolving push listed other ids than those of the repository's `capsules`, as when one
    synced in meanwhile."""

    summary = "the URL must list exactly the capsules of {path}.git"
    detail = "{missing}{unknown}" + Conflict.summary + ". " + Conflict.resolve

    def fields(self, base_url):
        expected = {c.id for c in self.capsules}
        missing = sorted(expected - self.name.ids)
        unknown = sorted(self.name.ids - expected)
        return super().fields(base_url) | {
            "missing": (f"Not listed: {', '.join(missing)}. Resolve the conflict again, starting "
                        "from every capsule below.\n" if missing else ""),
            "unknown": (f"Not a capsule of {self.name.path}.git: {', '.join(unknown)}.\n"
                        if unknown else ""),
        }


class NotInConflict(StorageError):
    """A push listed capsules to resolve, but the repository has only one: there is no
    conflict, as when another push resolved it."""

    status = "409 Conflict"
    summary = "{path}.git is not in conflict, so there is nothing to resolve"
    detail = "It is at {url}"

    def fields(self, base_url):
        return super().fields(base_url) | {"url": names.url(base_url, self.name.path)}
