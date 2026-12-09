"""The overview page served at /: every repository in the store, with its capsules' sizes, push
times, checksums and conflicts, and a line summing up their health, all read without a
password.

Collaborators choose the names of the files in a shared folder, so everything taken from a file
name is escaped, and the page's Content-Security-Policy lets it load nothing but data: URI
images, for its favicon, and run only its own script, pinned by hash, in case an escape is ever
missed.
"""

import base64
import datetime
import hashlib
import html
import os

from repocapsule import CONFLICT_URL, PROJECT_URL, __version__, names

CONTENT_TYPE = "text/html; charset=utf-8"
UNITS = ("B", "KiB", "MiB", "GiB", "TiB")
AGES = (("year", 365 * 86400), ("month", 365 * 86400 // 12), ("day", 86400), ("hour", 3600),
        ("minute", 60))
COLUMNS = ("Repository", "Clone URL", "Capsule file", "Size", "Pushed", "Pushed by",
           "Integrity")

STYLE = """
:root {
  color-scheme: light dark;
  --bg: #fff; --fg: #1f2328; --muted: #59636e; --line: #d1d9e0; --band: #f6f8fa;
  --ok: #1a7f37; --warn: #9a6700; --bad: #cf222e; --link: #0969da;
  --hover: color-mix(in srgb, var(--fg) 4%, transparent);
}
@media (prefers-color-scheme: dark) {
  :root {
    --bg: #0d1117; --fg: #e6edf3; --muted: #9198a1; --line: #3d444d; --band: #151b23;
    --ok: #3fb950; --warn: #d29922; --bad: #f85149; --link: #4493f8;
  }
}
body {
  margin: 0 auto; max-width: 72rem; padding: 1.5rem 1rem;
  background: var(--bg); color: var(--fg); font: 15px/1.5 system-ui, sans-serif;
}
h1 { font-size: 1.4rem; margin: 0; }
a { color: var(--link); }
header { display: flex; flex-wrap: wrap; align-items: baseline; gap: 0 1rem; }
.about { margin-left: auto; font-size: .9rem; }
p { margin: .25rem 0; }
.muted, thead th { color: var(--muted); }
.health { margin-top: .5rem; }
.health > span { display: inline-block; margin-right: 1rem; }
.health svg { margin-right: .3rem; }
.scroll { overflow-x: auto; margin-top: 1rem; }
table { width: 100%; min-width: 40rem; border-collapse: collapse; }
th, td { text-align: left; vertical-align: top; padding: .4rem .6rem; }
thead th { font-size: .85rem; font-weight: 600; border-bottom: 1px solid var(--line); }
tbody th { font-weight: normal; border-top: 1px solid var(--line); }
td { border-top: 1px solid var(--line); }
/* The last column, Integrity, holds only an icon, which looks lost at the left of its wider
   header, so it is centered under it. */
thead th:last-child, td:last-child { text-align: center; }
/* Separate rules, so a browser without :has() still keeps the first. */
@media (hover: hover) {
  tbody tr:hover > :not([rowspan]) { background: var(--hover); }
  .conflict:has(th[rowspan]:hover) td { background: var(--hover); }
}
.repo { font-weight: 600; margin-right: .5rem; overflow-wrap: anywhere; }
/* A conflict: its message, marked by a bar on the left, spans the rows of its capsules. */
.conflict th[rowspan] { width: 20rem; background: var(--band); box-shadow: inset 3px 0 var(--bad); }
.conflict th[rowspan] .copy { vertical-align: middle; }
/* The message usually stands taller than its capsules' rows, which share out its height, so their
   cells are centered in that height rather than left at the top of it. */
.conflict td { vertical-align: middle; }
.id { margin-left: .3rem; }
.detail { display: block; font-size: .9rem; color: var(--muted); }
code {
  font: .85rem/1.4 ui-monospace, SFMono-Regular, Menlo, Consolas, monospace;
  overflow-wrap: anywhere;
}
.num { white-space: nowrap; }
.ok { color: var(--ok); }
.warn { color: var(--warn); }
.bad { color: var(--bad); }
svg {
  width: 1.1rem; height: 1.1rem; vertical-align: -.2em; fill: none;
  stroke: currentColor; stroke-width: 1.5; stroke-linecap: round; stroke-linejoin: round;
}
.solid { fill: currentColor; }
.copy {
  position: relative; padding: .1rem .2rem; margin: -.1rem -.2rem; border: 0; border-radius: 4px;
  background: none; color: var(--muted); cursor: pointer; font: inherit;
}
.copy:hover, .copy:focus-visible {
  color: var(--fg); background: color-mix(in srgb, var(--fg) 10%, transparent);
}
.copy.copied::after {
  content: "Copied"; position: absolute; left: 100%; top: 50%; transform: translateY(-50%);
  margin-left: .3rem; padding: .05rem .35rem; border-radius: 4px; white-space: nowrap;
  font-size: .8rem; color: var(--bg); background: var(--ok);
}
.offscreen { position: fixed; top: 0; left: -100vw; opacity: 0; }
.sr {
  position: absolute; width: 1px; height: 1px; overflow: hidden;
  clip-path: inset(50%); white-space: nowrap;
}
"""

# Inline, so they take the colors of the text around them. Each has its own shape, so none relies on
# color alone.
ICONS = {
    "check": '<circle cx="8" cy="8" r="6.5"/><path d="M5 8.2l2 2 4-4.2"/>',
    "warning": '<path d="M8 1.8l6.8 11.7H1.2z"/><path d="M8 6v3.5M8 11.6v.1"/>',
    "link": ('<path d="M6.8 9.2a2.8 2.8 0 0 0 4 0l2.2-2.2a2.8 2.8 0 0 0-4-4l-.8.8"/>'
             '<path d="M9.2 6.8a2.8 2.8 0 0 0-4 0L3 9a2.8 2.8 0 0 0 4 4l.8-.8"/>'),
    "capsule": ('<g transform="rotate(-40 8 8)"><path class="solid" d="M8 4.25H4.75a3.75 3.75 0 '
                '0 0 0 7.5H8z"/><rect x="1" y="4.25" width="14" height="7.5" rx="3.75"/></g>'),
}

# Copies the text of the copy button clicked. The Clipboard API needs HTTPS or localhost, so over
# plain HTTP from another machine it falls back to copying a selection.
SCRIPT = """
document.addEventListener("click", function (event) {
  var button = event.target.closest("button.copy");
  if (!button) return;
  var text = button.dataset.copy;
  function done() {
    button.classList.add("copied");
    setTimeout(function () { button.classList.remove("copied"); }, 1500);
  }
  function fallback() {
    var area = document.createElement("textarea");
    area.value = text;
    area.readOnly = true;
    area.className = "offscreen";
    document.body.appendChild(area);
    area.select();
    var copied = document.execCommand("copy");
    area.remove();
    button.focus();
    if (copied) done();
  }
  if (navigator.clipboard && window.isSecureContext) {
    navigator.clipboard.writeText(text).then(done, fallback);
  } else {
    fallback();
  }
});
"""
FAVICON = ("data:image/svg+xml;base64," + base64.b64encode(
    '<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 16 16"><style>'
    "svg { color: #1f2328; fill: none; stroke: currentColor; stroke-width: 1.5; "
    "stroke-linecap: round; stroke-linejoin: round; } .solid { fill: currentColor; } "
    "@media (prefers-color-scheme: dark) { svg { color: #e6edf3; } }"
    f'</style>{ICONS["capsule"]}</svg>'.encode()).decode())
CSP = ("default-src 'none'; img-src data:; style-src 'unsafe-inline'; script-src "
       f"'sha256-{base64.b64encode(hashlib.sha256(SCRIPT.encode()).digest()).decode()}'")


def _e(text):
    return html.escape(str(text))


def _icon(name):
    return f'<svg viewBox="0 0 16 16" aria-hidden="true">{ICONS[name]}</svg>'


def _status(tone, icon, label):
    """Return icon `icon` in color class `tone`, labelled `label` for screen readers and as a
    tooltip."""
    return (f'<span class="{tone}" title="{_e(label)}">{_icon(icon)}'
            f'<span class="sr">{_e(label)}</span></span>')


def _copy(icon, what, text):
    """Return a button showing icon `icon` that copies `text`, `what` it is, showing it as a
    tooltip."""
    return (f'<button type="button" class="copy" data-copy="{_e(text)}" '
            f'title="Click to copy:&#10;{_e(text)}" aria-label="Copy {what}: {_e(text)}">'
            f'{_icon(icon)}</button>')


def _plural(count, one, many):
    """Return `count` followed by noun `one` if it is 1, or by `many`, e.g. "3 days"."""
    return f"{count} {one if count == 1 else many}"


def _health(repos):
    """Return a line saying what needs attention across repositories `repos`, which maps each
    path to its capsules' infos, or that nothing does."""
    conflicts = sum(len(infos) > 1 for infos in repos.values())
    mismatches = sum(not info.intact for infos in repos.values() for info in infos)
    if not conflicts and not mismatches:
        parts = [("ok", "check", "Healthy: no conflicts, every checksum matches")]
    else:
        parts = []
        if conflicts:
            parts.append(("bad", "warning",
                          f"{_plural(conflicts, 'repository', 'repositories')} in conflict"))
        if mismatches:
            parts.append(("warn", "warning",
                          _plural(mismatches, "checksum mismatch", "checksum mismatches")))
    spans = "".join(f'<span class="{tone}">{_icon(icon)}{text}</span>'
                    for tone, icon, text in parts)
    return f'<p class="health">{spans}</p>'


def _size(size):
    """Return byte count `size` in the largest binary unit it reaches, e.g. "1.5 MiB"."""
    value = size
    for unit in UNITS:
        if value < 1024 or unit == UNITS[-1]:
            return f"{size} B" if unit == "B" else f"{value:.1f} {unit}"
        value /= 1024


def _ago(pushed, now):
    """Return how long before datetime `now` UTC datetime `pushed` is, as in "3 days ago", in an
    element giving the time itself as its tooltip."""
    # A stamp from a server whose clock runs ahead can be in the future; it counts as just now.
    seconds = (now - pushed).total_seconds()
    age = "just now"
    for unit, length in AGES:
        if seconds >= length:
            age = f"{_plural(int(seconds // length), unit, unit + 's')} ago"
            break
    return (f'<time datetime="{pushed:%Y-%m-%dT%H:%M:%SZ}" '
            f'title="{pushed:%Y-%m-%d %H:%M:%S} UTC">{age}</time>')


def _repo(path, infos, base_url, now):
    """Return the rows of repository `path`, whose capsules `infos` describe: one, unless it is in
    conflict, when there is one per capsule, with its read-only URL, and a first cell spanning
    them says how to resolve it. Ages are as of datetime `now`."""
    conflict = len(infos) > 1
    if conflict:
        ids = [info.capsule.id for info in infos]
        resolution = names.url(base_url, names.resolution_name(path, ids))
        heading = (f'<th rowspan="{len(infos)}" scope="rowgroup"><span class="repo">'
                   f'{_e(path)}</span><span class="bad">In conflict: {len(infos)} capsules'
                   '</span><span class="detail">Cloud storage may still be syncing a push, which '
                   "clears by itself. If the conflict lasts, servers on different machines "
                   "pushed before their storage synced: fetch each capsule from its read-only "
                   "URL in the Clone URL column, merge them, and push the result to "
                   f"<code>{_e(resolution)}</code> "
                   f'{_copy("link", "resolving push URL", resolution)} '
                   f'(see <a href="{CONFLICT_URL}">Resolving a conflict</a>).</span></th>')
    else:
        heading = f'<th scope="row"><span class="repo">{_e(path)}</span></th>'
    rows = ""
    for i, info in enumerate(infos):
        capsule = info.capsule
        name = names.snapshot_name(path, capsule.id) if conflict else path
        clone = _copy("link", "clone URL", names.url(base_url, name))
        if conflict:
            clone += f'<code class="id">@{_e(capsule.id)}</code>'
        file = _copy("capsule", "capsule file", os.path.basename(capsule.path))
        checksum = (_status("ok", "check", "checksum matches") if info.intact else
                    _status("warn", "warning", "checksum mismatch: still syncing in, or damaged"))
        rows += (f'<tr>{heading if i == 0 else ""}<td class="num">{clone}</td><td>{file}</td>'
                 f'<td class="num">{_size(info.size)}</td>'
                 f'<td class="num">{_ago(capsule.pushed, now)}</td><td>{_e(capsule.user)}</td>'
                 f'<td>{checksum}</td></tr>')
    tbody = '<tbody class="conflict">' if conflict else "<tbody>"
    return f"{tbody}{rows}</tbody>"


def page(infos, base_url):
    """Return the overview of the capsules `infos` describe, as CapsuleStore.listing() returns
    them, for a client reaching the server at `base_url`, as UTF-8 HTML."""
    now = datetime.datetime.now(datetime.UTC)
    repos = {}
    for info in infos:
        repos.setdefault(info.capsule.repo, []).append(info)
    count = _plural(len(repos), "repository", "repositories")
    if repos:
        # Every capsule counts, a conflict's included, since each takes up storage.
        count += f", {_size(sum(info.size for info in infos))} in total"
        head = "".join(f'<th scope="col">{column}</th>' for column in COLUMNS)
        rows = "".join(_repo(path, repos[path], base_url, now) for path in sorted(repos))
        content = (f'{_health(repos)}<div class="scroll"><table><thead><tr>{head}</tr></thead>'
                   f'{rows}</table></div>')
    else:
        content = (f"<p>No repositories yet. The first push to "
                   f"<code>{_e(names.url(base_url, '<name>'))}</code> creates one.</p>")
    document = f"""<!doctype html>
<html lang="en">
<head>
<meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<meta name="referrer" content="no-referrer">
<title>repocapsule</title>
<link rel="icon" href="{FAVICON}">
<style>{STYLE}</style>
</head>
<body>
<header>
<h1>repocapsule</h1>
<span class="about muted">v{__version__} <span aria-hidden="true">·</span>
<a href="{PROJECT_URL}"><span aria-hidden="true">★</span> repocapsule on GitHub</a></span>
</header>
<p class="muted">{count}</p>
{content}
<script>{SCRIPT}</script>
</body>
</html>
"""
    return document.encode()
