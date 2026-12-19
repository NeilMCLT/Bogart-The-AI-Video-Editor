"""Captions: group words into lines, style them, export SRT. Used by edit.py.

Captions passed to build_ass and write_srt are (start, end, text) in output time.
"""
import re
import subprocess
import sys
import tempfile
from pathlib import Path

from cut_dead_air import FFMPEG, ROOT

PAUSE = 0.5    # a longer pause starts a new caption
UNSURE = 0.6   # words Whisper was less sure of than this get flagged for review
# Words that lead into the next one, so a caption should not end on them.
LEADING = set("""sa ng mga ang si ni kay kung kapag pag para at o na yung may mas hindi
                 a an the of to in on for and or but if so is are my your after before""".split())


# ---------- words -> captions ----------

def join_hyphens(words):
    """Whisper splits "Magre-research" into "Magre" "-research"."""
    out = []
    for w in words:
        if w["word"].startswith("-") and out:
            out[-1] = {**out[-1], "word": out[-1]["word"] + w["word"], "end": w["end"]}
        elif w["word"]:
            out.append(w)
    return out


def phrases(words):
    """Group words that belong together: split at sentence ends and pauses."""
    group = []
    for w in words:
        if group and (group[-1]["word"][-1:] in ".?!" or w["start"] - group[-1]["end"] > PAUSE):
            yield group
            group = []
        group.append(w)
    if group:
        yield group


def balanced(group, max_chars):
    """Split a long phrase into even captions that break at natural places."""
    def length(a, b):
        return sum(len(w["word"]) + 1 for w in group[a:b]) - 1

    def cost(a, b):
        dangling = b < len(group) and group[b - 1]["word"].lower() in LEADING
        after_comma = b < len(group) and group[b - 1]["word"].endswith(",")
        too_quick = group[b - 1]["end"] - group[a]["start"] < 0.3  # flashes by unread
        return (length(a, b) ** 2 + (400 if dangling else 0) - (200 if after_comma else 0)
                + (150 if too_quick else 0))

    best = [(0, 0, None)]  # per prefix: (captions, total cost, previous cut)
    for b in range(1, len(group) + 1):
        options = [(best[a][0] + 1, best[a][1] + cost(a, b), a) for a in range(b)
                   if length(a, b) <= max_chars or b - a == 1]
        best.append(min(options))
    cuts, b = [], len(group)
    while b:
        a = best[b][2]
        cuts.append(group[a:b])
        b = a
    return reversed(cuts)


def build_lines(groups, max_chars, linger):
    """Split phrases into the lines shown on screen.

    groups: (words, emphasis or None). Returns (start, end, text, doubtful words, emphasis).
    """
    lines, marks = [], []
    for group, item in groups:
        for line in [group] if item else balanced(group, max_chars):
            lines.append(line)
            marks.append({"words": line, "item": item} if item else None)
    out = []
    for i, line in enumerate(lines):
        following = lines[i + 1][0]["start"] if i + 1 < len(lines) else float("inf")
        end = min(line[-1]["end"] + linger, following)
        out.append((line[0]["start"], max(end, line[0]["start"] + 0.1),
                    " ".join(w["word"] for w in line).rstrip(".,"),
                    [w["word"] for w in line if w.get("unsure")], marks[i]))
    return out


# ---------- SRT ----------

def stamp(t, sep=","):
    ms = round(t * 1000)
    return f"{ms // 3600000:02}:{ms // 60000 % 60:02}:{ms // 1000 % 60:02}{sep}{ms % 1000:03}"


def write_srt(path, captions):
    path.write_text("\n".join(f"{i}\n{stamp(a)} --> {stamp(b)}\n{text}\n"
                              for i, (a, b, text) in enumerate(captions, 1)), encoding="utf-8")


# ---------- style -> ASS ----------

def ass_colour(hex_colour):
    if not re.fullmatch(r"#[0-9A-Fa-f]{6}", hex_colour):
        sys.exit(f"Colour must look like #FFFFFF, got {hex_colour}")
    return f"&H00{hex_colour[5:7]}{hex_colour[3:5]}{hex_colour[1:3]}".upper()


def ass_time(t):
    cs = round(t * 100)
    return f"{cs // 360000}:{cs // 6000 % 60:02}:{cs // 100 % 60:02}.{cs % 100:02}"


def clean(text, style):
    if not style["punctuation"]:
        text = re.sub(r"[.,?!;:]+(?=\s|$)", "", text)
    if style["case"] == "lower":
        text = text.lower()
    elif style["case"] == "upper":  # "AIs" and "CRMs" keep their small s
        text = re.sub(r"\S+", lambda m: m[0] if re.search(r"[A-Z]{2,}s\W*$", m[0])
                      else m[0].upper(), text)
    elif style["case"] != "normal":
        sys.exit(f"case takes normal, upper or lower, got {style['case']}")
    # Braces and backslashes are ASS commands; show look-alikes instead.
    return (text.replace("\\", "\u29f5").replace("{", "(").replace("}", ")")
            .replace("\n", "\\N"))


def build_ass(captions, style, width, height, events=()):
    short = min(width, height)  # sizes scale with the frame, so one style fits every shape
    align = {"bottom": 2, "middle": 5, "top": 8}[style["position"]]
    side = round(style["side_margin"] * width)
    shadow = ass_colour(style["shadow_color"])
    shadow = f"&H{round(255 * (1 - style['shadow_opacity'])):02X}{shadow[4:]}"

    fields = ["Default", style["font"], round(style["size"] * short), ass_colour(style["color"]),
              ass_colour(style["outline_color"]), shadow, -int(style["bold"]),
              -int(style["italic"]), 1, round(style["outline"] * short, 1),
              round(style["shadow"] * short, 1), align, side, side,
              round(style["edge_margin"] * height)]
    return "\n".join([
        "[Script Info]", "ScriptType: v4.00+", f"PlayResX: {width}", f"PlayResY: {height}",
        "WrapStyle: 0", "ScaledBorderAndShadow: yes", "", "[V4+ Styles]",
        "Format: Name, Fontname, Fontsize, PrimaryColour, OutlineColour, BackColour, Bold, "
        "Italic, BorderStyle, Outline, Shadow, Alignment, MarginL, MarginR, MarginV",
        "Style: " + ",".join(map(str, fields)), "", "[Events]",
        "Format: Layer, Start, End, Style, Text",
        *(f"Dialogue: 0,{ass_time(a)},{ass_time(b)},Default,{clean(text, style)}"
          for a, b, text in captions),
        *events,
        ""])


def display_size(video):
    """Phones store vertical video sideways with a rotation flag."""
    turns = [abs(int(d["rotation"])) for d in video.get("side_data_list", []) if "rotation" in d]
    w, h = video["width"], video["height"]
    return (h, w) if turns and turns[0] % 180 == 90 else (w, h)


def check_font(style):
    """Stop if the font is missing; libass would quietly use another one."""
    with tempfile.TemporaryDirectory() as tmp:
        Path(tmp, "captions.ass").write_text(build_ass([(0, 5, "Aa")], style, 320, 320))
        Path(tmp, "fonts").symlink_to(ROOT / "resources/fonts")
        log = subprocess.run([FFMPEG, "-hide_banner", "-v", "verbose", "-f", "lavfi", "-i",
                              "color=s=320x320:d=1", "-vf", "ass=captions.ass:fontsdir=fonts",
                              "-frames:v", "1", "-f", "null", "-"],
                             cwd=tmp, capture_output=True, text=True).stderr
    used = re.findall(r"fontselect: \(.*?\) -> ([^,\n]+)", log)
    # File names shorten the family name ("Arial Rounded MT Bold" is "Arial Rounded Bold.ttf").
    words = style["font"].lower().split()
    found = sum(w in Path(used[0]).name.lower() for w in words) if used else 0
    if found < len(words) * 2 / 3:
        sys.exit(f"Font '{style['font']}' not found (got {used[0] if used else 'nothing'}). "
                 "Put the font file in resources/fonts/.")
