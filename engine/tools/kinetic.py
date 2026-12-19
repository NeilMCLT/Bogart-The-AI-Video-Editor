"""Kinetic text: big words that move in as they are spoken, for the few moments that matter.

Used by edit.py. A caption in project.json marks its moments like this, where everything except
"text" is optional and overrides the theme's "emphasis" settings for that moment:

    "emphasis": [{"text": "best top AIs", "key": "AIs", "y": 0.2}]

While it plays, its words are left out of the normal captions, so only one text is on screen.
"""
import re
import subprocess
import sys
import tempfile
from pathlib import Path

from captions import LEADING, ass_colour, ass_time, build_ass, clean
from cut_dead_air import FFMPEG, ROOT

MAX_WORDS = 4
READ = 0.6  # the last word stays at least this long
MOVES = {
    "pop": r"\fscx60\fscy60\t(0,90,\fscx110\fscy110)\t(90,170,\fscx100\fscy100)\fad(50,80)",
    "slam": r"\fscx170\fscy170\t(0,120,\fscx100\fscy100)\fad(60,80)",
    "rise": r"\fad(120,80)",
}


def plain(word):
    return re.sub(r"[^\w'-]", "", word).lower()


def find(words, text):
    """Where text starts in a list of words, as a list of positions."""
    want = [plain(w) for w in text.split()]
    have = [plain(w) for w in words]
    return [i for i in range(len(have) - len(want) + 1) if want and have[i:i + len(want)] == want]


def mark(captions, text):
    """Add an emphasis to the one caption that contains text. *Stars* mark the key word."""
    key = re.search(r"\*(\S+?)\*", text)
    text = text.replace("*", "")
    if not 1 <= len(text.split()) <= MAX_WORDS:
        sys.exit(f"Emphasize 1 to {MAX_WORDS} words, got: {text}")
    places = [c for c in captions for _ in find(c["text"].split(), text)]
    if len(places) != 1:
        sys.exit(f"'{text}' is in the captions {len(places)} times. Use words that appear once, "
                 "within one sentence.")
    items = places[0].setdefault("emphasis", [])
    if all(plain(i["text"].replace(" ", "")) != plain(text.replace(" ", "")) for i in items):
        items.append({"text": text} | ({"key": key[1]} if key else {}))


def split(words, items):
    """Split a caption's words into (words, None) for captions and (words, item) for emphasis."""
    spots = []
    for item in items:
        n = len(item["text"].split())
        at = find([w["word"] for w in words], item["text"])
        if not at or n > MAX_WORDS:
            print(f"note: emphasis '{item['text']}' skipped, "
                  + ("it is too long" if at else "its words were cut or changed"))
            continue
        spots.append((at[0], at[0] + n, item))
    out, pos = [], 0
    for a, b, item in sorted(spots, key=lambda s: s[0]):
        if a < pos:
            sys.exit(f"Emphasis '{item['text']}' overlaps another one")
        out += [(words[pos:a], None), (words[a:b], item)]
        pos = b
    return [x for x in [*out, (words[pos:], None)] if x[0]]


def hold(lines):
    """Keep an emphasis up long enough to read, by delaying the caption after it a little."""
    lines = list(lines)
    for i, (start, end, text, unsure, big) in enumerate(lines):
        if not big:
            continue
        wanted = big["words"][-1]["start"] + READ
        if end < wanted and i + 1 < len(lines) and not lines[i + 1][4]:
            a, b, *rest = lines[i + 1]
            a = max(a, min(wanted, b - 0.4))
            lines[i + 1] = (a, b, *rest)
            end = max(end, min(wanted, a))
        lines[i] = (start, end, text, unsure, big)
    return lines


def measure(words, style):
    """Ink box of each word at size 100, as (left, top, right, bottom) from its centre."""
    w, h = 3000, 400
    flat = style | {"size": 100 / h, "outline": 0, "shadow": 0, "color": "#FFFFFF"}
    events = [f"Dialogue: 0,{ass_time(i)},{ass_time(i + 1)},Default,"
              f"{{\\an5\\pos({w // 2},{h // 2})}}{word}" for i, word in enumerate(words)]
    with tempfile.TemporaryDirectory() as tmp:
        Path(tmp, "words.ass").write_text(build_ass([], flat, w, h, events), encoding="utf-8")
        Path(tmp, "fonts").symlink_to(ROOT / "resources/fonts")
        log = subprocess.run(
            [FFMPEG, "-hide_banner", "-f", "lavfi", "-i", f"color=s={w}x{h}:r=1:d={len(words)}",
             "-vf", "ass=words.ass:fontsdir=fonts,bbox=min_val=60", "-f", "null", "-"],
            cwd=tmp, capture_output=True, text=True).stderr
    boxes = {int(n): tuple(map(int, b)) for n, *b in re.findall(
        r"n:(\d+) pts:\S+ pts_time:\S+ x1:(\d+) x2:(\d+) y1:(\d+) y2:(\d+)", log)}
    if len(boxes) != len(words):
        sys.exit(f"Could not measure these words in {style['font']}: {' '.join(words)}")
    return [(x1 - w / 2, y1 - h / 2, x2 + 1 - w / 2, y2 + 1 - h / 2)
            for x1, x2, y1, y2 in (boxes[i] for i in range(len(words)))]


def rows_of(texts):
    """One word per row; small words such as "sa" or "the" share a row with the next one."""
    rows, row = [], []
    for i, t in enumerate(texts):
        row.append(i)
        if plain(t) not in LEADING or i == len(texts) - 1:
            rows.append(row)
            row = []
    return rows


def layout(boxes, rows, key, look, outline, width, height):
    """Stack the rows into one block, the key word's row the biggest.

    outline is its width as a share of the font size. Returns (x, y, font size) per word.
    """
    gap, space = 0.018 * min(width, height), 25
    tallest = look["height"] * max(width, height)
    sized = []
    for row in rows:
        wide = sum(boxes[i][2] - boxes[i][0] for i in row) + space * (len(row) - 1)
        top, bottom = min(boxes[i][1] for i in row), max(boxes[i][3] for i in row)
        scale = min(look["width"] * width / wide,
                    tallest * (1 if len(rows) == 1 else 0.6) / (bottom - top))
        sized.append([row, wide, top, bottom, scale])
    biggest = next(s[4] for s in sized if key in s[0])
    for s in sized:
        if key not in s[0]:
            s[4] = min(s[4], 0.75 * biggest)
    gap += outline * 100 * biggest  # or a thick outline covers the row above
    room = tallest - gap * (len(rows) - 1)
    shrink = min(1, room / sum((b - t) * s for _, _, t, b, s in sized))
    total = sum((b - t) * s * shrink for _, _, t, b, s in sized) + gap * (len(rows) - 1)
    y = look["y"] * height - total / 2
    y = min(max(y, 0.04 * height), 0.96 * height - total)
    spots = {}
    for row, wide, top, bottom, scale in sized:
        scale *= shrink
        x = width / 2 - wide * scale / 2
        for i in row:
            left, _, right, _ = boxes[i]
            spots[i] = (x - left * scale, y - top * scale, 100 * scale)
            x += (right - left + space) * scale
        y += (bottom - top) * scale + gap
    return [spots[i] for i in range(len(boxes))]


def look_for(item, settings):
    look = settings | {k: v for k, v in item.items() if k not in ("text", "key", "sound", "length")}
    if unknown := look.keys() - settings.keys():
        sys.exit(f"Unknown emphasis setting for '{item['text']}': {', '.join(sorted(unknown))}")
    if look["move"] not in MOVES:
        sys.exit(f"emphasis.move takes {', '.join(MOVES)}, got {look['move']}")
    return look


def font_style(style, settings):
    """The captions' style, with the emphasis font and capitals."""
    return style | {"font": settings["font"] or style["font"], "case": settings["case"],
                    "punctuation": False}


def build_events(lines, style, settings, width, height):
    """ASS events for the lines that carry an emphasis."""
    style = font_style(style, settings)
    big = [(end, line["words"], line["item"]) for _, end, _, _, line in lines if line]
    if not big:
        return []
    texts = [[clean(w["word"], style) for w in words] for _, words, _ in big]
    boxes = iter(measure([t for group in texts for t in group], style))
    events = []
    for (end, words, item), group in zip(big, texts):
        look = look_for(item, settings)
        rows = rows_of(group)
        key = plain(item.get("key", words[-1]["word"]))
        if key not in map(plain, group):
            sys.exit(f"The key word '{item['key']}' is not in the emphasis '{item['text']}'")
        key = max(i for i, text in enumerate(group) if plain(text) == key)
        spots = layout([next(boxes) for _ in group], rows, key, look,
                       style["outline"] / style["size"], width, height)
        for i, (word, text, (x, y, size)) in enumerate(zip(words, group, spots)):
            ratio = size / style["size"]  # outline and shadow grow with the word
            place = (rf"\move({x:.1f},{y + size * 0.35:.1f},{x:.1f},{y:.1f},0,160)"
                     if look["move"] == "rise" else rf"\pos({x:.1f},{y:.1f})")
            colour = ass_colour(look["color"] if i == key else style["color"])
            events.append(
                f"Dialogue: 1,{ass_time(word['start'])},{ass_time(end)},Default,"
                f"{{\\an5{place}\\fn{style['font']}\\fs{size:.1f}\\1c{colour[:2]}{colour[4:]}&"
                f"\\bord{style['outline'] * ratio:.1f}\\shad{style['shadow'] * ratio:.1f}"
                f"{MOVES[look['move']]}}}{text}")
    return events
