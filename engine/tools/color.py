#!/usr/bin/env python3
"""Colour grading: turns a described look into numbers, then into a colour table for FFmpeg.

engine/run color                    # list the saved looks
engine/run color "My video"           # before and after picture of a project's grade

Choose a look with edit.py --set color.look=cinematic, then change any part of it, for example
--set color.warmth=0.3. Parts left at null come from the look. Looks are JSON files in looks/
and creators/NAME/looks/. Every part is 0 for no change:

exposure    brightness in stops, -2 to 2        contrast    -1 to 1, around the middle greys
saturation  -1 (black and white) to 1           warmth      -1 cold blue to 1 warm orange
tint        -1 green to 1 magenta               fade        0 to 1, lifts black for a film look
shadows     -1 orange to 1 teal                 highlights  -1 teal to 1 orange
rolloff     0 to 1, softens bright whites       skin        0 to 1, keeps skin out of the tinting
vignette    0 to 1, darker corners
"""
import argparse
import json
import subprocess
import sys
from pathlib import Path

import numpy as np

import paths
from cut_dead_air import FFMPEG, ROOT

LIMITS = {"exposure": (-2, 2), "contrast": (-1, 1), "saturation": (-1, 1), "warmth": (-1, 1),
          "tint": (-1, 1), "fade": (0, 1), "shadows": (-1, 1), "highlights": (-1, 1),
          "rolloff": (0, 1), "skin": (0, 1), "vignette": (0, 1)}
SIZE = 33  # points per side of the colour table
LUMA = np.array([0.2126, 0.7152, 0.0722])
TEAL = np.array([-0.075, 0.012, 0.045])  # added at full strength; the opposite is orange


def looks(creator):
    folders = [ROOT / "looks"] + ([paths.creator(creator) / "looks"] if creator else [])
    return {f.stem: f for folder in folders for f in sorted(folder.glob("[!.]*.json"))}


def resolve(settings, creator):
    """The full list of numbers for this video, or None when it is not graded."""
    parts = dict.fromkeys(LIMITS, 0) | {"skin": 0.7}
    if settings["look"] != "none":
        known = looks(creator)
        if settings["look"] not in known:
            sys.exit(f"No colour look '{settings['look']}'. Available: none, {', '.join(known)}")
        saved = json.loads(known[settings["look"]].read_text())
        saved.pop("description", None)
        if unknown := saved.keys() - LIMITS.keys():
            sys.exit(f"Unknown part in look {settings['look']}: {', '.join(sorted(unknown))}")
        parts |= saved
    parts |= {k: settings[k] for k in LIMITS if settings[k] is not None}
    for name, (low, high) in LIMITS.items():
        if isinstance(parts[name], bool) or not isinstance(parts[name], (int, float)) \
                or not low <= parts[name] <= high:
            sys.exit(f"color.{name} is a number from {low} to {high}")
    return parts if any(v for k, v in parts.items() if k != "skin") else None


def skin_weight(rgb):
    """1 for the hues and strengths of skin, of any lightness, falling smoothly to 0."""
    blue = (rgb[..., 2] - rgb @ LUMA) / 1.8556
    red = (rgb[..., 0] - rgb @ LUMA) / 1.5748
    angle = np.degrees(np.arctan2(red, blue))  # skin sits near 125 degrees
    colourful = np.hypot(red, blue)
    return np.exp(-0.5 * ((angle - 125) / 22) ** 2) * np.clip((colourful - 0.015) / 0.04, 0, 1)


def grade(rgb, p):
    """rgb from 0 to 1 as it is stored in the video."""
    skin = (skin_weight(rgb) * p["skin"])[..., None]
    light = np.maximum(rgb, 0) ** 2.4
    light = light * 2 ** p["exposure"]
    balance = np.array([1 + 0.22 * p["warmth"] + 0.08 * p["tint"], 1 - 0.10 * p["tint"],
                        1 - 0.28 * p["warmth"] + 0.08 * p["tint"]])
    light = light * balance / (balance @ LUMA)
    out = light ** (1 / 2.4)

    # Contrast bends brightness around 0.42, and keeps black at black and white at white.
    y = np.clip(out @ LUMA, 1e-4, None)[..., None]
    pivot, power = 0.42, 1 + 0.6 * p["contrast"]
    low = pivot * (np.minimum(y, pivot) / pivot) ** power
    high = 1 - (1 - pivot) * np.clip((1 - y) / (1 - pivot), 0, 1) ** power
    bent = np.where(y < pivot, low, high)
    if p["rolloff"]:  # squeeze everything above 0.6 so windows and foreheads stay soft
        over = np.maximum(bent - 0.6, 0)
        bent = np.where(bent > 0.6, 0.6 + over / (1 + 0.8 * p["rolloff"] * over / 0.4), bent)
    # Brightness moves partly by scaling, which would oversaturate on its own, partly by adding.
    out = 0.5 * out * bent / y + 0.5 * (out + bent - y)

    y = (out @ LUMA)[..., None]
    out = y + (out - y) * (1 + p["saturation"])
    dark = np.clip(1 - y / 0.55, 0, 1)
    # Strongest around faces and lit walls; a white sky stays white instead of turning muddy.
    bright = np.clip((y - 0.35) / 0.3, 0, 1) * np.clip((0.95 - y) / 0.2, 0, 1)
    shade = np.clip(y / 0.06, 0, 1)  # pure black stays neutral
    out = out + TEAL * p["shadows"] * dark * shade * (1 - skin)
    out = out - TEAL * 0.8 * p["highlights"] * bright * (1 - 0.5 * skin)
    out = out + 0.07 * p["fade"] * np.clip(1 - y, 0, 1) ** 2
    return np.clip(out, 0, 1)


def write_table(path, p):
    """A .cube file. Red changes fastest, as the format asks."""
    steps = np.linspace(0, 1, SIZE)
    b, g, r = np.meshgrid(steps, steps, steps, indexing="ij")
    table = grade(np.stack([r, g, b], -1), p).reshape(-1, 3)
    path.write_text(f"LUT_3D_SIZE {SIZE}\n" + "\n".join(
        "%.6f %.6f %.6f" % tuple(x) for x in table) + "\n")


def filters(p):
    """FFmpeg filters that apply grade.cube from the working folder, for 8-bit bt709 video."""
    out = ("scale=in_color_matrix=bt709:in_range=tv:out_range=pc:flags=bicubic+accurate_rnd"
           "+full_chroma_int,format=gbrp16le,lut3d=grade.cube:interp=tetrahedral,"
           "scale=out_color_matrix=bt709:in_range=pc:out_range=tv:sws_dither=ed"
           ":flags=bicubic+accurate_rnd+full_chroma_int,format=yuv420p")
    if p["vignette"]:
        out += f",vignette=angle={0.62 * p['vignette']:.4f}:dither=1"
    return out


def compare(name, dst):
    """Raw frames above, graded ones below, from six places in the edit."""
    import edit
    import tempfile
    project = edit.read_json(paths.project(name) / "project.json", "project")
    p = resolve(edit.settings_for(project)["color"], project["creator"])
    if not p:
        sys.exit("This project has no grade yet, see --help")
    total = sum(b - a for a, b in project["keep"])
    with tempfile.TemporaryDirectory() as tmp:
        write_table(Path(tmp, "grade.cube"), p)
        for i in range(6):
            at = edit.to_source((i + 0.5) * total / 6, project["keep"])
            subprocess.run([FFMPEG, "-v", "error", "-ss", f"{at:.3f}", "-i",
                            str(paths.HOME / project["source"]), "-filter_complex",
                            f"[0:v]split[a][b];[b]{filters(p)}[c];[a][c]vstack,scale=360:-2",
                            "-frames:v", "1", f"{i}.png"], cwd=tmp, check=True)
        subprocess.run([FFMPEG, "-v", "error", "-y", "-i", "%d.png", "-vf", "tile=6x1",
                        "-frames:v", "1", str(dst)], cwd=tmp, check=True)


def main():
    a = argparse.ArgumentParser(description=__doc__,
                                formatter_class=argparse.RawDescriptionHelpFormatter)
    a.add_argument("project", nargs="?")
    a.add_argument("--creator", default=paths.PERSON)
    args = a.parse_args()
    if not args.project:
        for name, f in looks(args.creator).items():
            print(f"{name:16} {json.loads(f.read_text()).get('description', '')}")
        return
    folder = paths.final(args.project)
    folder.mkdir(parents=True, exist_ok=True)
    compare(args.project, folder / "color-before-after.png")
    print(f"saved {folder / 'color-before-after.png'}")


if __name__ == "__main__":
    main()
