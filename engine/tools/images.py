#!/usr/bin/env python3
"""Logos and images placed over the video, under the captions.

engine/run images     # list every logo and image that can be used

A logo stays for the whole video: edit.py --set logo.file=my-logo
An image appears for a moment, in the project's "images" (times are raw-video seconds):
  {"file": "screenshot", "at": 4.2, "end": 7.0, "position": "top", "width": 0.6}
position is top-left, top, top-right, left, center, right, bottom-left, bottom, bottom-right,
or full to fill the screen. Optional: width, opacity, edge, fade (seconds).
Files are found by how their name begins, the creator's own folder first.
"""
import argparse
import subprocess
import sys

import numpy as np

import paths
from cut_dead_air import FFMPEG, FFPROBE, ROOT

KINDS = {".png", ".jpg", ".jpeg", ".webp"}
POSITIONS = [f"{v}-{h}".strip("-") for v in ("top", "", "bottom") for h in ("left", "", "right")]
POSITIONS[4] = "center"
TALLEST = 0.8  # of the frame, so a tall picture never runs off it
IMAGE = {"position": "center", "width": 0.6, "opacity": 1, "edge": 0, "fade": 0.2}


def folders(creator, kinds):
    own = [paths.creator(creator) / "resources" / k for k in kinds] if creator else []
    return [*own, *(ROOT / "resources" / k for k in kinds)]


def files(creator, kinds=("logos", "images")):
    return [f for folder in folders(creator, kinds) if folder.is_dir()
            for f in sorted(folder.iterdir()) if f.suffix.lower() in KINDS and f.name[0] != "."]


def find(name, creator, kinds):
    found = files(creator, kinds)
    for match in (lambda s: s == name.lower(), lambda s: s.startswith(name.lower())):
        for f in found:
            if match(f.stem.lower()):
                return f
    names = ", ".join(f.stem for f in found) or "none yet"
    sys.exit(f"No picture called '{name}' ({', '.join(KINDS)}). Available: {names}")


def scale(pixels, w, h):
    """Resize RGBA from 0 to 1, with colours weighted by alpha so edges stay clean."""
    solid = pixels.copy()
    solid[..., :3] *= solid[..., 3:]
    raw = subprocess.run(
        [FFMPEG, "-v", "error", "-f", "rawvideo", "-pix_fmt", "rgba64le", "-s",
         f"{pixels.shape[1]}x{pixels.shape[0]}", "-i", "-", "-vf", f"scale={w}:{h}:flags=area",
         "-f", "rawvideo", "-pix_fmt", "rgba64le", "-"],
        input=(solid * 65535).round().astype("<u2").tobytes(), capture_output=True, check=True)
    out = np.frombuffer(raw.stdout, "<u2").reshape(h, w, 4) / 65535
    out[..., :3] = np.clip(out[..., :3] / np.maximum(out[..., 3:], 1e-4), 0, 1)
    return out


def load(path):
    """RGBA from 0 to 1, without the empty margin many logo files have."""
    size = subprocess.run([FFMPEG, "-v", "error", "-i", str(path), "-frames:v", "1", "-f",
                           "image2pipe", "-c:v", "png", "-pix_fmt", "rgba", "-"],
                          capture_output=True)
    if size.returncode or not size.stdout:
        sys.exit(f"Could not read a picture from {path}")
    w, h = (int.from_bytes(size.stdout[i:i + 4], "big") for i in (16, 20))  # the PNG header
    raw = subprocess.run([FFMPEG, "-v", "error", "-i", "-", "-f", "rawvideo", "-pix_fmt", "rgba",
                          "-"], input=size.stdout, capture_output=True, check=True).stdout
    pixels = np.frombuffer(raw, np.uint8).reshape(h, w, 4) / 255
    rows, columns = (np.flatnonzero((pixels[..., 3] > 0.03).any(axis)) for axis in (1, 0))
    if not len(rows):
        sys.exit(f"{path.name} is completely transparent")
    return pixels[rows[0]:rows[-1] + 1, columns[0]:columns[-1] + 1]


def outline(pixels, radius):
    """A white edge around the shape, so it stays visible on any background."""
    if radius < 1:
        return pixels
    pixels = np.pad(pixels, ((radius, radius), (radius, radius), (0, 0)))
    alpha, wide = pixels[..., 3], np.zeros(pixels.shape[:2])
    for dy in range(-radius, radius + 1):
        dx = int((radius ** 2 - dy ** 2) ** 0.5)
        row = np.roll(alpha, dy, 0)
        total = np.cumsum(np.pad(row, ((0, 0), (dx + 1, dx))), 1)  # anything within dx?
        wide = np.maximum(wide, np.minimum(1, total[:, 2 * dx + 1:] - total[:, :-2 * dx - 1]))
    out = np.empty_like(pixels)
    out[..., 3] = np.maximum(wide, alpha)
    out[..., :3] = pixels[..., :3] * alpha[..., None] + (1 - alpha[..., None])
    return out


def prepare(path, look, frame_w, frame_h, dst):
    """Write the picture at its final size as a PNG. Returns its width and height."""
    pixels = load(path)
    h, w = pixels.shape[:2]
    if look["position"] == "full":  # fill the frame, cutting what sticks out
        keep_w, keep_h = min(w, h * frame_w / frame_h), min(h, w * frame_h / frame_w)
        x, y = int((w - keep_w) / 2), int((h - keep_h) / 2)
        pixels = scale(pixels[y:y + int(keep_h), x:x + int(keep_w)], frame_w, frame_h)
    else:
        width = min(look["width"] * frame_w, TALLEST * frame_h * w / h)
        wide = max(2, round(width))
        tall = max(2, round(width * h / w))
        # The edge is drawn at three times the size, then shrunk, so it comes out smooth.
        edge = round(3 * look["edge"] * wide)
        if edge:
            pixels = outline(scale(pixels, 3 * wide, 3 * tall), edge)
            wide, tall = round(pixels.shape[1] / 3), round(pixels.shape[0] / 3)
        pixels = scale(pixels, wide, tall)
    pixels[..., 3] *= look["opacity"]
    h, w = pixels.shape[:2]
    subprocess.run([FFMPEG, "-v", "error", "-y", "-f", "rawvideo", "-pix_fmt", "rgba", "-s",
                    f"{w}x{h}", "-i", "-", "-frames:v", "1", str(dst)],
                   input=(pixels * 255).round().astype(np.uint8).tobytes(), check=True)
    return w, h


def place(position, w, h, frame_w, frame_h, margin_x, margin_y):
    left, top = margin_x * frame_w, margin_y * frame_h
    x = left if "left" in position else frame_w - w - left if "right" in position \
        else (frame_w - w) / 2
    y = top if "top" in position else frame_h - h - top if "bottom" in position \
        else (frame_h - h) / 2
    return round(x), round(y)


def check(look, where):
    """Stop on values that cannot work, before anything is rendered."""
    allowed = [*POSITIONS, "full"]
    if look["position"] not in allowed:
        sys.exit(f"{where}: position is one of {', '.join(allowed)}")
    for name, low, high in (("width", 0.02, 1), ("opacity", 0, 1), ("edge", 0, 0.1)):
        if not isinstance(look[name], (int, float)) or not low <= look[name] <= high:
            sys.exit(f"{where}: {name} is a number from {low} to {high}")


def plan(project, logo):
    """Every picture of this edit, checked: (file, look, at, end), times still in the raw video."""
    out = []
    for i, item in enumerate(project.get("images", []), 1):
        where = f"image {i}"
        if unknown := item.keys() - IMAGE.keys() - {"file", "at", "end"}:
            sys.exit(f"{where}: unknown setting {', '.join(sorted(unknown))}")
        if not {"file", "at", "end"} <= item.keys() or item["at"] >= item["end"]:
            sys.exit(f"{where}: needs file, at and end, with at before end")
        look = IMAGE | item
        check(look, where)
        out.append((find(item["file"], project["creator"], ("images", "logos", "broll")), look,
                    item["at"], item["end"]))
    if logo["file"] != "none":
        check(logo, "logo")
        out.append((find(logo["file"], project["creator"], ("logos",)), logo | {"fade": 0},
                    None, None))
    return out


def build(pictures, logo, frame_w, frame_h, folder):
    """Make the PNG files. Returns the layers render puts over the video."""
    layers = []
    for i, (path, look, at, end) in enumerate(pictures):
        dst = folder / f"picture{i}.png"
        w, h = prepare(path, look, frame_w, frame_h, dst)
        x, y = (0, 0) if look["position"] == "full" else place(
            look["position"], w, h, frame_w, frame_h, logo["margin_x"], logo["margin_y"])
        layers.append({"path": dst, "x": x, "y": y, "at": at, "end": end, "fade": look["fade"]})
    return layers


def main():
    p = argparse.ArgumentParser(description=__doc__,
                                formatter_class=argparse.RawDescriptionHelpFormatter)
    p.add_argument("--creator", default=paths.PERSON)
    args = p.parse_args()
    for f in files(args.creator):
        size = subprocess.run([FFPROBE, "-v", "error", "-show_entries", "stream=width,height",
                               "-of", "csv=p=0:s=x", str(f)], capture_output=True, text=True)
        print(f"{f.stem:30} {size.stdout.strip():12} {paths.shown(f)}")


if __name__ == "__main__":
    main()
