"""Generate docs/demo.svg, the README's animated demo.

One machine pushes, cloud storage syncs the new capsule, and another machine pulls. The animation is
plain CSS keyframes (GitHub strips scripts from SVGs), all on one looping timeline: each animated
element lists the times at which its opacity or position changes, and this script turns that
into keyframe percentages. Edit the timeline or the text below, then run:

    python3 docs/make_demo.py
"""

from __future__ import annotations

import itertools
import sys
from html import escape
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
from repocapsule.ui import ICONS  # for the overview page's capsule icon

OUT = Path(__file__).with_name("demo.svg")

CYCLE = 23.5  # seconds per loop
RESET = 21.9  # everything fades back to its starting state from here
STILL = 19.5  # the frame shown when animations are off (prefers-reduced-motion)
DELETE = 0.7  # from a new capsule appearing in a folder to the old one going
PULSE = 0.3  # the time a request or response takes between two panels

W = 900
FS = 14  # terminal font size
CW = 0.6 * FS  # monospace character width (0.6em), the grid for typed text
LH = 20  # terminal line height
LABEL = 16  # panel label font size
NAME = 16  # capsule name font size
CURSOR = f'<rect class="cursor" x="0" y="-13" width="{CW}" height="17"/>'

# capsules as (repo path, date, id)
OLD = ("my-app", "20261117", "7c3e91d2")
NEW = ("my-app", "20261118", "b84f0a6e")


class Timeline:
    """Collects one @keyframes rule per animated element."""

    def __init__(self) -> None:
        self.rules: list[str] = []

    def anim(self, points: list[tuple[float, dict]], still: dict | None = None) -> str:
        """Return a class name animating through points: (time, {"opacity"|"dx"|"dy": value}).

        Values are interpolated linearly between points and held before the first and after the
        last. `still` overrides the reduced-motion frame, which is otherwise the state at STILL.
        """
        name = f"a{len(self.rules)}"
        points = sorted(points, key=lambda p: p[0])
        assert points[0][0] >= 0 and points[-1][0] <= CYCLE, f"{name} runs past the loop"
        props = sorted({k for _, v in points for k in v})
        # Every keyframe sets every property, so none falls back to the element's base style.
        frames = []
        for t in sorted({0.0, CYCLE, *(t for t, _ in points)}):
            state = {k: _value_at(points, k, t) for k in props}
            frames.append(f"{t / CYCLE * 100:.3f}% {{ {_css(state)} }}")
        base = still if still is not None else {k: _value_at(points, k, STILL) for k in props}
        self.rules.append(
            f"@keyframes {name} {{ {' '.join(frames)} }}\n"
            f".{name} {{ {_css(base)} animation: {name} {CYCLE}s linear infinite; }}"
        )
        return name

    def css(self) -> str:
        return "\n".join(self.rules)


def _value_at(points: list[tuple[float, dict]], key: str, t: float) -> float:
    defined = [(pt, v[key]) for pt, v in points if key in v]
    if t <= defined[0][0]:
        return defined[0][1]
    for (t0, v0), (t1, v1) in itertools.pairwise(defined):
        if t0 <= t <= t1:
            return v0 if t1 == t0 else v0 + (v1 - v0) * (t - t0) / (t1 - t0)
    return defined[-1][1]


def _css(state: dict) -> str:
    out = []
    if "opacity" in state:
        out.append(f"opacity: {state['opacity']:.3g};")
    if "dx" in state or "dy" in state:
        out.append(f"transform: translate({state.get('dx', 0):.2f}px, {state.get('dy', 0):.2f}px);")
    return " ".join(out)


EPS = 0.001


def visible(spans: list[tuple[float, float]], fade_in: float = 0.0, fade_out: float = 0.0,
            invert: bool = False) -> list:
    """Opacity points: visible during each (on, off) span, fading in over `fade_in` from `on` and
    out over `fade_out` from `off`, and hidden otherwise; or, with `invert`, the other way round."""
    off_, on_ = (1, 0) if invert else (0, 1)
    pts = [(0, {"opacity": off_})]
    for on, off in spans:
        pts += [(on, {"opacity": off_}), (on + max(fade_in, EPS), {"opacity": on_}),
                (off, {"opacity": on_}), (off + max(fade_out, EPS), {"opacity": off_})]
    return pts


def shown(on: float, fade: float = 0.0) -> list:
    """Opacity points: visible from `on` until everything fades out at the reset."""
    return visible([(on, RESET)], fade_in=fade, fade_out=0.4)


# ---------------------------------------------------------------------------------------------
# Drawing helpers

tl = Timeline()
svg: list[str] = []


def add(s: str) -> None:
    svg.append(s)


def term_text(x: float, y: float, text: str, cls: str = "tt") -> str:
    return f'<text class="mono {cls}" x="{x}" y="{y}" font-size="{FS}">{escape(text)}</text>'


def terminal(x: float, y: float, w: float, h: float, title: str) -> None:
    add(f'<rect class="term" x="{x}" y="{y}" width="{w}" height="{h}" rx="10"/>')
    add(
        f'<path class="termbar" d="M{x} {y + 26} v-16 a10 10 0 0 1 10 -10 h{w - 20} '
        f'a10 10 0 0 1 10 10 v16 z"/>'
    )
    for i in range(3):
        add(f'<circle class="dot" cx="{x + 16 + i * 14}" cy="{y + 13}" r="4.5"/>')
    add(
        f'<text class="mono tm" x="{x + w / 2}" y="{y + 18}" font-size="13" '
        f'text-anchor="middle">{escape(title)}</text>'
    )


def typed(x: float, y: float, text: str, start: float, per: float,
          appear: float | None = None) -> float:
    """Show a prompt at (x, y) from `appear` and type `text` after it from `start`; return the
    time of Enter.

    The text is drawn whole, on the CW grid, and revealed by the cursor: a solid cursor steps
    along it, pushing ahead a cover in the terminal's background colour that hides the rest.
    """
    tx = x + 2 * CW
    if appear is not None:
        add(term_text(x, y, "$", f"tp {tl.anim(shown(appear))}"))
    else:
        add(term_text(x, y, "$", "tp"))
    grid = " ".join(f"{tx + i * CW:.1f}" for i in range(len(text)))
    add(f'<text class="mono tt {tl.anim(shown(start))}" x="{grid}" y="{y}" font-size="{FS}" '
        f'xml:space="preserve">{escape(text)}</text>')
    end = start + len(text) * per
    # A blinking cursor while idle, a solid one that follows the typing, hidden at Enter.
    if appear is not None:
        idle = tl.anim(visible([(appear, start)]), still={"opacity": 0})
    else:
        idle = tl.anim(visible([(start, RESET + 0.5)], invert=True), still={"opacity": 0})
    add(f'<g transform="translate({tx} {y})"><g class="{idle}"><g class="blink">{CURSOR}'
        f"</g></g></g>")
    pts = visible([(start, end + 0.25)])
    for i in range(1, len(text) + 1):
        t = start + i * per
        pts += [(t - EPS, {"dx": (i - 1) * CW}), (t, {"dx": i * CW})]
    solid = tl.anim(pts, still={"opacity": 0})
    cover = f'<rect class="screen" x="0" y="-14" width="{len(text) * CW:.1f}" height="19"/>'
    add(f'<g transform="translate({tx} {y})"><g class="{solid}">{cover}{CURSOR}</g></g>')
    return end + 0.25


def output(x: float, y: float, lines: list[str | tuple], start: float, gap: float = 0.06) -> float:
    """Print lines one after another from `start`; a line may be a tuple of (text, class)."""
    for i, line in enumerate(lines):
        cls = tl.anim(shown(start + i * gap))
        parts = [(line, "tt")] if isinstance(line, str) else line
        spans = "".join(f'<tspan class="{c}">{escape(s)}</tspan>' for s, c in parts)
        add(f'<text class="mono {cls}" x="{x}" y="{y + i * LH}" font-size="{FS}" '
            f'xml:space="preserve">{spans}</text>')
    return start + len(lines) * gap


def final_prompt(x: float, y: float, at: float) -> None:
    cls = tl.anim(shown(at))
    add(f'<g class="{cls}">{term_text(x, y, "$", "tp")}'
        f'<g transform="translate({x + 2 * CW} {y})"><g class="blink">{CURSOR}</g></g></g>')


def capsule_name(x: float, y: float, parts: tuple[str, str, str]) -> str:
    """The capsule's name, with … in place of the time of day and the username to fit a phone."""
    path, date, cid = parts
    segs = [(path, "path"), (".", "muted"), (date, "time"), ("…", "muted"), (cid, "id"),
            (".bundle.gpg", "format")]
    n = sum(len(s) for s, _ in segs)
    spans = "".join(f'<tspan class="{c}">{escape(s)}</tspan>' for s, c in segs)
    return (f'<text class="mono" x="{x}" y="{y}" font-size="{NAME}" '
            f'textLength="{n * 0.6 * NAME:.1f}" lengthAdjust="spacing">{spans}</text>')


def capsule_icon(x: float, y: float, size: float) -> str:
    """The overview page's capsule icon (a 16x16 viewBox), `size` wide, centred on (x, y)."""
    return (f'<g transform="translate({x - size / 2} {y - size / 2}) scale({size / 16})">'
            f'<rect class="iconbg" x="1" y="4.25" width="14" height="7.5" rx="3.75" '
            f'transform="rotate(-40 8 8)"/><g class="capsule">{ICONS["capsule"]}</g></g>')


def file_icon(x: float, y: float) -> str:
    """A capsule icon at the start of a file row whose baseline is y."""
    return capsule_icon(x + 9, y - 5, 20)


def folder(x: float, y: float, w: float, h: float, arrive: float) -> float:
    """A cloud folder whose capsule is replaced: the new one appears at `arrive`, the old one is
    deleted DELETE seconds later, and the new one moves up into its place; return when it is
    there."""
    add(f'<rect class="box folder" x="{x}" y="{y}" width="{w}" height="{h}" rx="10" '
        f'stroke-width="1.5"/>')
    add(f'<path class="iconbg folder" d="M{x + 14} {y + 13} h8 l3 3.5 h12 v12.5 h-23 z" '
        f'stroke-width="1.6" stroke-linejoin="round"/>')
    add(f'<text class="text" x="{x + 46}" y="{y + 27}" font-size="{LABEL}" font-weight="600">'
        f"Cloud folder</text>")
    row1, row2 = y + 56, y + 82
    # old capsule: deleted shortly after the new one is written, and back at the reset only once
    # the new one has faded out, so the two names never show on top of each other
    gone = arrive + DELETE
    old = tl.anim(visible([(gone, RESET + 0.4)], 0.4, 0.4, invert=True))
    add(f'<g class="{old}">{file_icon(x + 14, row1)}{capsule_name(x + 42, row1, OLD)}</g>')
    # new capsule: appears below the old one, then moves up into its place once that has faded
    placed = gone + 0.9
    new = tl.anim([*shown(arrive, fade=0.2), (gone + 0.5, {"dy": 0}),
                   (placed, {"dy": row1 - row2})])
    flash = tl.anim(visible([(arrive, placed + 0.8)], 0.2, 0.8))
    add(f'<g class="{new}">'
        f'<rect class="flash {flash}" x="{x + 8}" y="{row2 - 18}" width="{w - 16}" height="24" '
        f'rx="4"/>{file_icon(x + 14, row2)}{capsule_name(x + 42, row2, NEW)}</g>')
    return placed


def until_next[T](starts: list[tuple[float, T]]) -> list[tuple[float, float, T]]:
    """Turn (start, item) pairs into (start, end, item), each lasting until the next starts and
    the last until the reset."""
    ends = [t for t, _ in starts[1:]] + [RESET]
    return [(t, end, item) for (t, item), end in zip(starts, ends, strict=True)]


def rings(focus: list[tuple[float, tuple[float, float, float, float]]]) -> None:
    """A highlight around the panel (x, y, w, h) where the action is, moving to the next panel
    at each time in `focus`."""
    spans: dict[tuple, list[tuple[float, float]]] = {}
    for on, off, panel in until_next(focus):
        spans.setdefault(panel, []).append((on, off))
    for (x, y, w, h), panel_spans in spans.items():
        cls = tl.anim(visible(panel_spans, 0.2, 0.2), still={"opacity": 0})
        add(f'<rect class="ring {cls}" x="{x - 5}" y="{y - 5}" width="{w + 10}" '
            f'height="{h + 10}" rx="14" fill="none" stroke-width="2"/>')


def pulse(x: float, y0: float, y1: float, t0: float) -> None:
    """A dot travelling from (x, y0) to (x, y1) from t0: a request or its response."""
    t1 = t0 + PULSE
    cls = tl.anim([*visible([(t0, t1)], 0.05, 0.1), (t0, {"dy": y0}), (t1, {"dy": y1})])
    add(f'<circle class="server-fill {cls}" cx="{x}" cy="0" r="4"/>')


def server(x: float, y: float, w: float, h: float, on: float, off: float, status: str) -> None:
    """The machine's repocapsule server, its status showing what it does from `on` to `off`."""
    add(f'<rect class="box server" x="{x}" y="{y}" width="{w}" height="{h}" rx="8" '
        f'stroke-width="1.5"/>')
    ix, iy = x + 14, y + h / 2
    for dy in (-6.5, 1.5):
        add(f'<rect class="iconbg server" x="{ix}" y="{iy + dy}" width="22" height="7" rx="2" '
            f'stroke-width="1.5"/><circle class="server-fill" cx="{ix + 4}" cy="{iy + dy + 3.5}" '
            f'r="1.2"/>')
    add(f'<text class="text" x="{x + 46}" y="{iy + 5.5}" font-size="{LABEL}" font-weight="600">'
        f"repocapsule</text>")
    idle = tl.anim(visible([(on, off)], 0.15, 0.15, invert=True), still={"opacity": 1})
    add(f'<text class="mono muted {idle}" x="{x + 160}" y="{iy + 5}" font-size="{FS}">'
        f"localhost:8248</text>")
    busy = tl.anim(visible([(on, off)], 0.15, 0.15), still={"opacity": 0})
    add(f'<text class="mono server-fill {busy}" x="{x + 160}" y="{iy + 5}" font-size="{FS}" '
        f'font-weight="600">{escape(status)}</text>')


def connectors(c: float) -> None:
    """The lines from a machine's terminal to its server, and from the server to its folder."""
    for y0, y1 in ((TY + TH, SY), (SY + SH, FY)):
        add(f'<line class="link" x1="{c}" y1="{y0}" x2="{c}" y2="{y1}" stroke-width="1.5"/>')


def bezier(p0, p1, p2, p3, t):
    """The point at t on the cubic Bézier curve p0..p3."""
    u = 1 - t
    return tuple(u**3 * a + 3 * u * u * t * b + 3 * u * t * t * c + t**3 * d
                 for a, b, c, d in zip(p0, p1, p2, p3, strict=True))


def ease(t: float) -> float:
    """Ease in and out: slow at both ends of a move."""
    return t * t * (3 - 2 * t)


# ---------------------------------------------------------------------------------------------
# Layout

LX, RX, TY, TW, TH = 16, 464, 16, 420, 226
SY, SW, SH = TY + TH + 20, 292, 38  # servers, centred under the terminals
FY, FH = SY + SH + 20, 96
L0 = TY + 26 + 24  # first terminal baseline
lx, rx = LX + 14, RX + 14
LC, RC = LX + TW / 2, RX + TW / 2  # centre lines of the two machines
CX, CY = W // 2, FY + FH + 64  # the cloud
H = CY + 70  # room for the cloud's label and highlight

# ---------------------------------------------------------------------------------------------
# Timeline

INTRO_END = 2.5

# Laptop: commit, then push. The server encrypts the new capsule under a hidden temporary name,
# moves it into place, deletes the old one, and only then does git report success.
terminal(LX, TY, TW, TH, "alice-laptop: ~/my-app")
enter = typed(lx, L0, 'git commit -m "Add app"', INTRO_END, per=0.07)
committed = output(lx, L0 + LH, [
    "[main d846af8] Add app",
    " 1 file changed, 42 insertions(+)",
    " create mode 100644 app.py",
], enter + 0.3)
PUSH_KEYS = committed + 0.9
PUSH_ENTER = typed(lx, L0 + 4 * LH, "git push", PUSH_KEYS, per=0.09, appear=committed + 0.1)
PUSH_WRITE = PUSH_ENTER + 1.6  # the new capsule is moved into place
folder(LX, FY, TW, FH, arrive=PUSH_WRITE)
PUSH_DONE = PUSH_WRITE + DELETE + PULSE
connectors(LC)
server(LC - SW / 2, SY, SW, SH, PUSH_ENTER + PULSE, PUSH_WRITE, "encrypting…")
pulse(LC, TY + TH, SY, PUSH_ENTER)  # git sends the push
pulse(LC, SY + SH, FY, PUSH_WRITE - PULSE)  # the server moves the new capsule in
pulse(LC, SY, TY + TH, PUSH_DONE - PULSE)  # and, the old one deleted, reports success
output(lx, L0 + 5 * LH, ["To http://localhost:8248/my-app.git",
                         "   e874af8..d846af8  main -> main"], PUSH_DONE)
final_prompt(lx, L0 + 7 * LH, PUSH_DONE + 0.2)

# Cloud storage syncs the new capsule over
SYNC_START = PUSH_DONE + 1.0
SYNC_MID = SYNC_START + 1.2
SYNC_END = SYNC_MID + 1.2

# Desktop: the folder takes the new capsule, then the pull
terminal(RX, TY, TW, TH, "alice-desktop: ~/my-app")
SYNC_DONE = folder(RX, FY, TW, FH, arrive=SYNC_END)
PULL_KEYS = SYNC_DONE + 0.6
PULL_ENTER = typed(rx, L0, "git pull", PULL_KEYS, per=0.09)
PULL_ANSWER = PULL_ENTER + 1.9
connectors(RC)
server(RC - SW / 2, SY, SW, SH, PULL_ENTER + PULSE, PULL_ANSWER - PULSE, "decrypting…")
pulse(RC, TY + TH, SY, PULL_ENTER)  # git asks for the repo
pulse(RC, FY, SY + SH, PULL_ENTER + PULSE + 0.1)  # the server reads the new capsule
pulse(RC, SY, TY + TH, PULL_ANSWER - PULSE)  # and serves it, decrypted
done = output(rx, L0 + LH, [
    "From http://localhost:8248/my-app",
    "   e874af8..d846af8  main       -> origin/main",
    "Updating e874af8..d846af8",
    "Fast-forward",
    ((" app.py | 42 ", "tt"), ("+" * 28, "plus")),
    " 1 file changed, 42 insertions(+)",
    " create mode 100644 app.py",
], PULL_ANSWER)
PULL_DONE = done + 0.1
final_prompt(rx, L0 + 8 * LH, PULL_DONE)
assert PULL_DONE < STILL < RESET, "the pull must end before the still frame, which precedes RESET"

# Cloud storage in between: a route from folder to folder through the cloud, and the capsule on it
UP = ((LX + TW - 110, FY + FH), (LX + TW - 110, CY + 2), (CX - 90, CY + 2), (CX - 47, CY + 2))
DOWN = tuple((W - x, y) for x, y in reversed(UP))
for a, b, c, d in (UP, DOWN):
    add(f'<path class="route" d="M{a[0]} {a[1]} C {b[0]} {b[1]}, {c[0]} {c[1]}, {d[0]} {d[1]}" '
        f'fill="none" stroke-width="1.5" stroke-dasharray="4 4"/>')
add(f'<path class="iconbg folder" d="M{CX - 30} {CY + 22} a17 17 0 0 1 -1 -34 a22 22 0 0 1 '
    f'40 -9 a19 19 0 0 1 21 43 z" stroke-width="2.5" stroke-linejoin="round"/>')
syncing = tl.anim(visible([(SYNC_START - 0.1, SYNC_END + 0.1)], 0.2, 0.3))
add(f'<g transform="translate({CX} {CY + 2})"><g class="{syncing}"><g class="spin">'
    f'<path class="folder" d="M-8 -3 a8.5 8.5 0 0 1 14.5 -3.5 M8 3 a8.5 8.5 0 0 1 -14.5 3.5" '
    f'fill="none" stroke-width="2.2" stroke-linecap="round"/>'
    f'<path class="folder-fill" d="M9.5 -11 v7.5 h-7.5 z M-9.5 11 v-7.5 h7.5 z"/>'
    f"</g></g></g>")
add(f'<text class="text" x="{CX}" y="{CY + 50}" text-anchor="middle" font-size="{LABEL}" '
    f'font-weight="600">Cloud storage</text>')

# it travels along the route, hidden while it passes through the cloud
pts = visible([(SYNC_START, SYNC_MID - 0.25), (SYNC_MID + 0.15, SYNC_END - 0.1)], 0.1, 0.1)
for seg, t0, t1 in ((UP, SYNC_START, SYNC_MID - 0.15), (DOWN, SYNC_MID + 0.15, SYNC_END)):
    for i in range(13):
        f = i / 12
        px, py = bezier(*seg, ease(f))
        pts.append((t0 + (t1 - t0) * f, {"dx": px, "dy": py}))
add(f'<g class="{tl.anim(pts)}">{capsule_icon(0, 0, 30)}</g>')

# The highlight follows the action from panel to panel
LAPTOP, DESKTOP = (LX, TY, TW, TH), (RX, TY, TW, TH)
LSERVER, RSERVER = (LC - SW / 2, SY, SW, SH), (RC - SW / 2, SY, SW, SH)
LFOLDER, RFOLDER = (LX, FY, TW, FH), (RX, FY, TW, FH)
rings([
    (INTRO_END - 0.4, LAPTOP),
    (PUSH_ENTER, LSERVER),
    (PUSH_WRITE - 0.2, LFOLDER),
    (PUSH_DONE - PULSE, LAPTOP),
    (SYNC_START - 0.3, (CX - 66, CY - 44, 132, 100)),  # the cloud
    (SYNC_END - 0.2, RFOLDER),
    (PULL_KEYS - 0.5, DESKTOP),
    (PULL_ENTER, RSERVER),
    (PULL_ANSWER, DESKTOP),
])

# Captions: one per step, the current one shown in the bottom-right corner, split into lines by hand
INTRO = "Push on one, pull on another:\none encrypted file syncs"
STEPS = [
    (INTRO_END, "Commit and push\non the laptop"),
    (PUSH_ENTER, "Its server encrypts the repo\ninto a new capsule"),
    (SYNC_START - 0.3, "Cloud storage syncs\nthe new capsule"),
    (PULL_KEYS - 0.5, "Pull on the desktop:\nits server decrypts the capsule"),
]
CAP_FS, CAP_LH, CAP_PAD = 18, 24, 14  # font size, line height, padding
CAP_RIGHT, CAP_BOTTOM = W - LX, H - LX
STEP_R, STEP_FS, STEP_GAP = 12, 16, 8  # step number: circle radius, font size, gap to text

# SVG can't size a box to its text, so it's sized from Helvetica's advance widths (1/1000 em, ASCII
# 32-126), and each line is set to that width with textLength so it fits in any font.
HELVETICA = [
    278, 278, 355, 556, 556, 889, 667, 191, 333, 333, 389, 584, 278, 333, 278, 278,
    556, 556, 556, 556, 556, 556, 556, 556, 556, 556, 278, 278, 584, 584, 584, 556,
    1015, 667, 667, 722, 722, 667, 611, 778, 722, 278, 500, 667, 556, 833, 722, 778,
    667, 778, 722, 667, 611, 722, 667, 944, 667, 667, 611, 278, 278, 278, 469, 556,
    333, 556, 556, 500, 556, 556, 278, 556, 556, 222, 222, 500, 222, 833, 556, 556,
    556, 556, 333, 500, 278, 556, 500, 722, 500, 500, 500, 334, 260, 334, 584,
]


def text_width(text: str, size: float) -> float:
    return sum(HELVETICA[ord(c) - 32] for c in text) * size / 1000


def caption(cls: str, text: str, step: int | None = None) -> None:
    lines = text.split("\n")
    widths = [text_width(line, CAP_FS) for line in lines]
    badge = 2 * STEP_R + STEP_GAP if step is not None else 0
    w = max([widths[0] + badge, *widths[1:]]) + 2 * CAP_PAD
    h = (len(lines) - 1) * CAP_LH + CAP_FS + 2 * CAP_PAD
    box_x, box_y = CAP_RIGHT - w, CAP_BOTTOM - h
    assert box_y >= FY + FH + 16, f"caption box reaches the folder: {text!r}"
    assert box_x > DOWN[-1][0] + 15, f"caption box reaches the cloud's route: {text!r}"
    x = CAP_RIGHT - CAP_PAD
    # mid: the middle of the first line's letters, 0.35em above its baseline
    mid = box_y + h / 2 - (len(lines) - 1) * CAP_LH / 2
    y = mid + 0.35 * CAP_FS
    parts = [f'<rect class="box capbox" x="{box_x:.1f}" y="{box_y}" width="{w:.1f}" height="{h}" '
             f'rx="10" stroke-width="1.5"/>']
    if step is not None:
        cx = x - widths[0] - STEP_GAP - STEP_R
        parts.append(f'<circle class="step" cx="{cx:.1f}" cy="{mid:.1f}" r="{STEP_R}"/>'
                     f'<text class="iconbg" x="{cx:.1f}" y="{mid + 0.35 * STEP_FS:.1f}" '
                     f'text-anchor="middle" font-size="{STEP_FS}" font-weight="700">{step}</text>')
    for i, (line, lw) in enumerate(zip(lines, widths, strict=True)):
        parts.append(f'<text class="text" x="{x}" y="{y + i * CAP_LH:.1f}" text-anchor="end" '
                     f'font-size="{CAP_FS}" textLength="{lw:.1f}" lengthAdjust="spacing">'
                     f"{escape(line)}</text>")
    add(f'<g class="{cls}">{"".join(parts)}</g>')


# the intro is shown before the first step, after the reset, and when animations are off
caption(tl.anim(visible([(INTRO_END, RESET + 0.6)], 0.2, 0.2, invert=True),
                still={"opacity": 1}),
        INTRO)
for n, (on, off, text) in enumerate(until_next(STEPS), 1):
    # each fades in only once the one before has faded out, so they never overlap
    cls = tl.anim(visible([(on + 0.2, off)], 0.2, 0.2), still={"opacity": 0})
    caption(cls, text, n)


STYLE = """
    .card   { fill: #ffffff; stroke: #d0d7de; }
    .box    { fill: #f6f8fa; }
    .capbox { stroke: #d0d7de; }
    .iconbg { fill: #ffffff; }
    .text   { fill: #1f2328; }
    .muted  { fill: #57606a; }
    .folder { stroke: #0969da; }
    .folder-fill { fill: #0969da; }
    .route  { stroke: #0969da; opacity: 0.75; }
    .flash  { fill: #0969da; fill-opacity: 0.1; }
    .step   { fill: #0969da; }
    .server { stroke: #8250df; }
    .server-fill { fill: #8250df; }
    .link   { stroke: #8c959f; }
    .ring   { stroke: #0969da; }
    .capsule { fill: none; stroke: #0969da; stroke-width: 1.5; stroke-linecap: round;
               stroke-linejoin: round; }
    .capsule .solid { fill: #0969da; }
    .path   { fill: #0969da; }
    .time   { fill: #1a7f37; }
    .id     { fill: #bc4c00; }
    .format { fill: #57606a; }
    .term, .screen { fill: #1f2328; }
    .termbar { fill: #32383f; }
    .dot    { fill: #57606a; }
    .tt     { fill: #e6edf3; }
    .tm     { fill: #9198a1; }
    .tp, .plus { fill: #3fb950; }
    .cursor { fill: #e6edf3; }
    .mono   { font-family: ui-monospace, SFMono-Regular, Menlo, Consolas, monospace; }
    .blink  { animation: blink 1s steps(1) infinite; }
    .spin   { animation: spin 0.9s linear infinite; }
    @keyframes blink { 50% { opacity: 0; } }
    @keyframes spin { to { transform: rotate(360deg); } }
    @media (prefers-color-scheme: dark) {
      .card   { fill: #0d1117; stroke: #30363d; }
      .box    { fill: #161b22; }
      .capbox { stroke: #30363d; }
      .iconbg { fill: #0d1117; }
      .text   { fill: #e6edf3; }
      .muted  { fill: #9198a1; }
      .folder { stroke: #4493f8; }
      .folder-fill, .step { fill: #4493f8; }
      .server { stroke: #ab7df8; }
      .server-fill { fill: #ab7df8; }
      .link   { stroke: #6e7681; }
      .ring   { stroke: #4493f8; }
      .capsule { stroke: #4493f8; }
      .capsule .solid { fill: #4493f8; }
      .route  { stroke: #4493f8; }
      .flash  { fill: #4493f8; fill-opacity: 0.18; }
      .path   { fill: #4493f8; }
      .time   { fill: #3fb950; }
      .id     { fill: #db6d28; }
      .format { fill: #9198a1; }
      .term, .screen { fill: #010409; }
      .term   { stroke: #30363d; }
      .termbar { fill: #161b22; }
      .dot    { fill: #3d444d; }
    }
"""

REDUCED = """
    @media (prefers-reduced-motion: reduce) {
      * { animation: none !important; }
    }
"""

TITLE = (
    "Animated demo: git push on a laptop has its repocapsule server encrypt the repo into a new "
    "capsule in the cloud folder, replacing the old one; cloud storage syncs that one file to a "
    "desktop, where git pull has the server there decrypt the capsule"
)

doc = f"""<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 {W} {H}" width="{W}" height="{H}" \
font-family="-apple-system, BlinkMacSystemFont, 'Segoe UI', Helvetica, Arial, sans-serif">
  <!-- Generated by docs/make_demo.py: edit that and run it again rather than editing this. -->
  <title>{escape(TITLE)}</title>
  <style>{STYLE}
{tl.css()}
{REDUCED}  </style>
  <rect class="card" x="1" y="1" width="{W - 2}" height="{H - 2}" rx="14"/>
  {chr(10).join("  " + s for s in svg).lstrip()}
</svg>
"""

OUT.write_text(doc)
print(f"wrote {OUT} ({len(doc.encode()) / 1024:.1f} KB)")
