"""Morphing shapes: circles that pop in as things are said, then turn into a chart or a list.

Used by edit.py. They are listed in project.json, with times in seconds of the raw video:

    "graphics": [{
      "type": "bars", "morph": 11.0, "end": 14.0, "key": 1,
      "items": [{"at": 8.2, "value": 60, "text": "60%", "label": "ChatGPT"}, ...]
    }]

type   bars (circles become a bar graph) or list (circles become rows of text)
at     when this item's circle pops in. morph, end: when it all changes shape, and leaves
value  bar height compared with the other bars; text: the figure written above it, if any
label  the name under the bar, or the words in the row. mark: text in the circle (1, 2, 3...)
key    which item gets the accent colour, counted from 1

Any setting of the theme's "graphics" group can be overridden per graphic, such as "y".
"""
import math
import sys

from captions import ass_colour, clean
from kinetic import font_style, measure

TYPES = ("bars", "list")
POP, MORPH, STAGGER, LEAVE = 0.28, 0.6, 0.07, 0.25  # seconds


def ease(p):
    p = min(max(p, 0), 1)
    return 1 - (1 - p) ** 3


def spring(p, over=1.5):
    """Ends at 1 after going slightly past it."""
    p = min(max(p, 0), 1) - 1
    return 1 + (over + 1) * p ** 3 + over * p ** 2


def mix(a, b, p):
    return a + (b - a) * p


def check(graphic, settings):
    """Stop on mistakes; return the settings for this graphic."""
    kind, items = graphic.get("type"), graphic.get("items", [])
    if kind not in TYPES:
        sys.exit(f"A graphic's type is {' or '.join(TYPES)}, got {kind}")
    if not 2 <= len(items) <= 6:
        sys.exit(f"A {kind} graphic takes 2 to 6 items, got {len(items)}")
    need = "value" if kind == "bars" else "label"
    if any("at" not in i or need not in i for i in items) or not {"morph", "end"} <= graphic.keys():
        sys.exit(f"A {kind} graphic needs morph and end, and at and {need} for every item")
    if kind == "bars" and (min(i["value"] for i in items) < 0
                           or max(i["value"] for i in items) <= 0):
        sys.exit("Bar values cannot be negative or all zero")
    times = [i["at"] for i in items]
    if times != sorted(times) or not times[-1] <= graphic["morph"] < graphic["end"]:
        sys.exit("A graphic's times must go in order: every at, then morph, then end")
    if not 0 <= graphic.get("key", 0) <= len(items):
        sys.exit(f"A graphic's key is an item number, 1 to {len(items)}")
    own = {k: v for k, v in graphic.items()
           if k not in ("type", "items", "morph", "end", "key", "sound", "length")}
    if unknown := own.keys() - settings.keys():
        sys.exit(f"Unknown graphic setting: {', '.join(sorted(unknown))}")
    return settings | own


# ---------- where everything goes ----------

def places(graphic, look, width, height):
    """Per item the circle and the final shape, as (centre x, bottom, width, height, radius)."""
    items, n = graphic["items"], len(graphic["items"])
    wide, tall = look["width"] * width, look["height"] * max(width, height)
    left = (width - wide) / 2
    top = min(max(look["y"] * height - tall / 2, 0.04 * height), 0.96 * height - tall)
    slot = wide / n
    out = []
    if graphic["type"] == "bars":
        bar = min(slot * 0.74, tall * 0.5)
        slot = min(slot, bar * 1.35)
        left = (width - slot * n) / 2
        over = 0.2 * tall if any("text" in i for i in items) else 0
        under = 0.17 * tall if any("label" in i for i in items) else 0
        base, most = top + tall - under, max(i["value"] for i in items)
        for k, item in enumerate(items):
            x, high = left + slot * (k + 0.5), (tall - over - under) * item["value"] / most
            circle = (x, top + tall / 2 + bar / 2, bar, bar, bar / 2)
            out.append((circle, (x, base, bar, high, min(bar * 0.2, high / 2))))
    else:
        row = tall / n
        pill = row * 0.84
        dot = min(slot * 0.8, pill * 1.3)
        step = min(slot, dot * 1.3)
        for k in range(n):
            x = width / 2 + step * (k - (n - 1) / 2)
            bottom = top + row * k + pill
            out.append(((x, top + tall / 2 + dot / 2, dot, dot, dot / 2),
                        (width / 2, bottom, wide, pill, pill / 2)))
    return out


def moment(circle, final, at, morph, end, t):
    """The shape at time t: (x, bottom, width, height, radius, how far it has morphed)."""
    q = (t - morph) / MORPH
    x, bottom, w, r = (mix(circle[i], final[i], ease(q)) for i in (0, 1, 2, 4))
    h = mix(circle[3], final[3], spring(q))
    size = spring((t - at) / POP) * (1 - min(max((t - end + LEAVE) / LEAVE, 0), 1) ** 2)
    middle = bottom - h / 2
    w, h, r = w * size, h * size, r * size
    return x, middle + h / 2, w, h, min(r, w / 2, h / 2), min(max(q, 0), 1)


# ---------- drawing ----------

def box(x, bottom, w, h, r):
    """A rounded rectangle as an ASS drawing, in eighths of a pixel."""
    l, t, rt, b, k = x - w / 2, bottom - h, x + w / 2, bottom, r * 0.4477

    def p(*xy):
        return " ".join(str(round(v * 8)) for v in xy)
    return (f"m {p(l + r, t)} l {p(rt - r, t)} b {p(rt - k, t, rt, t + k, rt, t + r)} "
            f"l {p(rt, b - r)} b {p(rt, b - k, rt - k, b, rt - r, b)} "
            f"l {p(l + r, b)} b {p(l + k, b, l, b - k, l, b - r)} "
            f"l {p(l, t + r)} b {p(l, t + k, l + k, t, l + r, t)}")


def colour(hex_colour):
    c = ass_colour(hex_colour)
    return c[:2] + c[4:] + "&"


def words_at(text, ink, x, y, size, fill, style, flat, align="centre", seen=1.0):
    """Text with its ink centred on (x, y), or starting at x."""
    scale = size / 100
    x -= (ink[0] if align == "left" else (ink[0] + ink[2]) / 2) * scale
    y -= (ink[1] + ink[3]) / 2 * scale
    edge = 0 if flat else size / style["size"]
    return (f"{{\\an5\\pos({x:.1f},{y:.1f})\\fs{size:.1f}\\1c{colour(fill)}"
            f"\\alpha&H{round(255 * (1 - seen)):02X}&"
            f"\\bord{style['outline'] * edge:.1f}\\shad{style['shadow'] * edge:.1f}}}{text}")


def draw(graphic, look, style, inks, spots, t, short):
    """Everything on screen at time t as ASS texts, back to front."""
    out = []
    for k, (item, (circle, final)) in enumerate(zip(graphic["items"], spots), 1):
        if t < item["at"]:
            continue
        x, bottom, w, h, r, q = moment(circle, final, item["at"],
                                       graphic["morph"] + STAGGER * (k - 1), graphic["end"], t)
        if w < 2 or h < 2:
            continue
        fill = look["key_color"] if k == graphic.get("key") else look["color"]
        drop = look["shadow"] * short
        for move, tint in ((drop, look["shadow_color"]), (0, fill)):
            out.append(f"{{\\an7\\pos(0,0)\\bord0\\shad0\\1c{colour(tint)}\\p4}}"
                       + box(x + move, bottom + move, w, h, r))

        def fit(name, most_w, most_h):
            ink = inks[k, name][1]
            return min(most_w / (ink[2] - ink[0]), most_h / 72) * 100
        bars, late = graphic["type"] == "bars", ease((q - 0.6) / 0.4)
        # Words go first, so they never stick out of a shrinking shape.
        leaving = min(1, max(0, (graphic["end"] - LEAVE - t) / 0.12))
        dot = min(w, h) if not bars else w
        size = fit("mark", circle[2] * 0.5, circle[2] * 0.42) * dot / circle[2]
        if not bars:
            mark_x = x - w / 2 + dot / 2
            out.append(words_at(*inks[k, "mark"], mark_x, bottom - h / 2, size,
                                look["text_color"], style, True))
            room = final[2] - final[3] * 1.5
            if late * leaving > 0.02:
                out.append(words_at(*inks[k, "label"], mark_x + dot * 0.62, bottom - h / 2,
                                    fit("label", room, final[3] * 0.46), look["text_color"],
                                    style, True, "left", late * leaving))
            continue
        if h > dot * 0.62:  # a low bar has no room for it
            out.append(words_at(*inks[k, "mark"], x, bottom - min(h / 2, dot / 2), size,
                                look["text_color"], style, True))
        tall = look["height"] * graphic["long"]
        for name, y, high in (("text", bottom - h - 0.1 * tall, 0.12 * tall),
                              ("label", final[1] + 0.1 * tall, 0.1 * tall)):
            if name in item and late * leaving > 0.02:
                out.append(words_at(*inks[k, name], x, y, fit(name, circle[2] * 1.2, high),
                                    fill if name == "text" else look["color"], style, False,
                                    seen=late * leaving))
    return out


def build_events(graphics, style, settings, fps, width, height):
    """ASS events for all graphics. Their times must already be in output time."""
    style = font_style(style, settings)
    events = []
    for graphic in graphics:
        look = check(graphic, settings)
        graphic = graphic | {"long": max(width, height)}
        names, texts = [], []
        for k, item in enumerate(graphic["items"], 1):
            for name, text in ({"mark": k} | item).items():
                if name in ("mark", "text", "label"):
                    names.append((k, name))
                    texts.append(clean(str(text), style))
        inks = dict(zip(names, zip(texts, measure(texts, style))))
        spots = places(graphic, look, width, height)

        def stamp(frame):
            cs = int(frame * 100 / fps)  # rounded down, so every video frame gets its own drawing
            return f"{cs // 360000}:{cs // 6000 % 60:02}:{cs // 100 % 60:02}.{cs % 100:02}"
        first = math.floor(graphic["items"][0]["at"] * fps)
        last = math.ceil(graphic["end"] * fps)
        shown, since = None, first
        for frame in range(first, last + 1):
            now = draw(graphic, look, style, inks, spots, float(frame / fps),
                       min(width, height)) if frame < last else None
            if now != shown:  # nothing moved: keep the same drawing up
                events += [f"Dialogue: 2,{stamp(since)},{stamp(frame)},Default,{text}"
                           for text in shown or []]
                shown, since = now, frame
    return events
