"""Decide where a slow zoom helps, and where the picture is better left alone. Used by edit.py.

zoom.mode=smart follows these rules:
- no zoom on hand-held footage; if much of the video is hand-held, none at all
- zoom in slowly towards an emphasised line, hold it there, and start wide again after the cut
- in a long shot, ease back out once the point has landed
- without emphasised lines, only long shots move, and never two shots in a row
- always slow: at most zoom.rate per second and zoom.max in total, easing in and out

To choose the moments by hand, give the project "zooms", in raw-video seconds. It replaces the
automatic choice: [{"move": "in", "at": 4.0, "end": 8.5, "to": 1.07}, {"move": "out", ...}]
"""
import sys

import steady

SHORTEST = 2.5  # seconds; a shorter move would look like a jump
HOLD = 1.5      # seconds the picture rests before it eases back out
FASTEST = 0.03  # per second, the limit for moves chosen by hand


def camera(project, source):
    """Shake per kept piece. Stored in the project, measured again only when the cuts change."""
    known = project.get("camera") or {}
    if known.get("keep") != project["keep"]:
        known = {"keep": [list(x) for x in project["keep"]],
                 "shake": [round(steady.shake(source, [piece]), 2) for piece in project["keep"]]}
        project["camera"] = known
    return known["shake"]


def size_for(seconds, style):
    return round(1 + min(style["rate"] * seconds, style["max"]), 4)


def towards(length, moment, style):
    """Zoom in so that it arrives at the moment, then ease out if the shot goes on."""
    moment = min(moment, length)
    if moment < SHORTEST:  # said too early to build up to it: keep moving under the words
        moment = min(length, SHORTEST + 1)
        if moment < SHORTEST:
            return None
    start = max(0, moment - style["max"] / style["rate"])
    size = size_for(moment - start, style)
    path = [(start, 1), (moment, size)]
    back = (size - 1) / style["rate"]
    if length - moment - HOLD >= max(back, SHORTEST):
        path += [(moment + HOLD, size), (moment + HOLD + max(back, SHORTEST), 1)]
    return path


def choose(keep, shakes, moments, style):
    """One path of (second, size) per piece, or None. moments are raw-video seconds."""
    total = sum(b - a for a, b in keep)
    held = [s > style["shake"] for s in shakes]
    if sum(b - a for (a, b), h in zip(keep, held) if h) > 0.4 * total:
        return [None] * len(keep), "camera is hand-held, a zoom on top would be dizzying"
    paths = [None] * len(keep)
    for i, (a, b) in enumerate(keep):
        if held[i] or (i and paths[i - 1]):
            continue
        here = [t - a for t in moments if a <= t < b]
        if here:
            paths[i] = towards(b - a, here[-1] if here[-1] <= 8 else here[0], style)
        elif not moments and b - a >= 4:
            size = size_for(b - a, style)
            outward = sum(p is not None for p in paths) % 2
            paths[i] = [(0, size), (b - a, 1)] if outward else [(0, 1), (b - a, size)]
    last = len(keep) - 1  # a slow zoom out closes the video, unless a zoom is already there
    if moments and last and not any(paths[-2:]) and not held[last] \
            and keep[last][1] - keep[last][0] >= 4:
        paths[last] = [(0, size_for(keep[last][1] - keep[last][0], style)),
                       (keep[last][1] - keep[last][0], 1)]
    return paths, "" if any(paths) else "no shot is long and steady enough"


def by_hand(zooms, keep):
    paths = [None] * len(keep)
    for n, z in enumerate(sorted(zooms, key=lambda z: z.get("at", 0)), 1):
        where = f"zoom {n}"
        if z.keys() - {"to"} != {"move", "at", "end"} or z["move"] not in ("in", "out"):
            sys.exit(f"{where}: needs move (in or out), at and end, and may have to")
        i = next((i for i, (a, b) in enumerate(keep) if a <= z["at"] < b), None)
        if i is None:
            sys.exit(f"{where}: starts inside a cut")
        a, b = keep[i]
        begin, end = z["at"] - a, min(z["end"], b) - a
        size = z.get("to", 1.07)
        if not 1 < size <= 1.25:
            sys.exit(f"{where}: to is a size from 1 to 1.25")
        if end - begin < SHORTEST or (size - 1) / (end - begin) > FASTEST:
            sys.exit(f"{where}: too fast for the eyes. Give it at least "
                     f"{max(SHORTEST, (size - 1) / FASTEST):.1f}s within one shot")
        path = paths[i] or []
        if path and path[-1][0] > begin:
            sys.exit(f"{where}: overlaps the zoom before it")
        before = path[-1][1] if path else (1 if z["move"] == "in" else size)
        paths[i] = path + [(begin, before), (end, size if z["move"] == "in" else 1)]
    return paths


def plan(project, source, moments, style):
    """(paths, reason) for render. reason says why nothing moves."""
    if style["mode"] not in ("none", "smart"):
        sys.exit("zoom.mode is none or smart")
    if style["mode"] == "none":
        return [None] * len(project["keep"]), ""
    shakes = camera(project, source)
    if project.get("zooms"):
        paths = by_hand(project["zooms"], project["keep"])
        if any(p and s > style["shake"] for p, s in zip(paths, shakes)):
            print("note: a zoom sits on hand-held footage, check that it is not dizzying")
        return paths, ""
    return choose(project["keep"], shakes, moments, style)


def describe(paths, keep):
    """Lines for the plan, with times in the edited video."""
    out, start = [], 0.0
    for path, (a, b) in zip(paths, keep):
        for (t0, s0), (t1, s1) in zip(path or [], (path or [])[1:]):
            if s0 != s1:
                out.append(f"  {start + t0:7.2f}  zoom {'in' if s1 > s0 else 'out'} until "
                           f"{start + t1:.2f}, {s0:g} to {s1:g}")
        start += b - a
    return out
