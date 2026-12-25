#!/usr/bin/env python3
"""Cut dead air (silent stretches) out of a video. Never modifies the source.

engine/run cut_dead_air "Videos/My video/raw/clip.mp4" [--dry-run] [--min-silence 0.6]
                             [--pad 0.03] [--threshold -38] [-o output/name.mp4]
"""
import argparse
import array
import json
import math
import subprocess
import sys
import tempfile
from fractions import Fraction
from pathlib import Path

import jobs
import paths

ROOT = paths.ROOT
FFMPEG, FFPROBE = str(ROOT / "bin/ffmpeg"), str(ROOT / "bin/ffprobe")
RATE, WIN = 16000, 320  # 20 ms loudness windows
# Used only to find silence, never on the output: drops engine, road and wind rumble,
# which reaches ~700 Hz, while speech harmonics above it still register.
DETECT = "highpass=f=700,highpass=f=700,highpass=f=700,lowpass=f=4000"
HISS = "highpass=f=4000,highpass=f=4000,lowpass=f=7800"  # soft S/T/F sounds
EDGE_PAD = 0.15  # breathing room at the very start and end of the video
XFADE = 0.02     # audio crossfade at each join, so room noise never drops out


def probe(src):
    out = subprocess.run([FFPROBE, "-v", "error", "-show_streams", "-show_format",
                          "-of", "json", str(src)], capture_output=True, text=True, check=True)
    info = json.loads(out.stdout)
    video = next((s for s in info["streams"] if s["codec_type"] == "video"), None)
    audio = next((s for s in info["streams"] if s["codec_type"] == "audio"), None)
    if not video or not audio:
        sys.exit("Need a file with both video and audio.")
    return video, float(info["format"]["duration"])


def channels(src):
    """1 or 2, so a track mixed in keeps the source's own layout and loudness."""
    out = subprocess.run([FFPROBE, "-v", "error", "-select_streams", "a:0", "-show_entries",
                          "stream=channels", "-of", "csv=p=0", str(src)],
                         capture_output=True, text=True, check=True).stdout
    return 1 if out.strip().strip(",") == "1" else 2


def loudness(src, band=DETECT):
    """Speech-band dBFS per 20 ms window, aligned to the start of the file."""
    proc = subprocess.Popen([FFMPEG, "-v", "error", "-i", str(src), "-map", "0:a:0",
                             "-af", f"{band},aresample={RATE}:async=1:first_pts=0", "-ac", "1",
                             "-f", "s16le", "-"], stdout=subprocess.PIPE)
    levels = []
    while len(chunk := proc.stdout.read(WIN * 2)) == WIN * 2:
        samples = array.array("h", chunk)
        rms = math.sqrt(sum(s * s for s in samples) / WIN)
        levels.append(max(-80.0, 20 * math.log10(rms / 32768)) if rms else -80.0)
    if proc.wait() or not levels:
        sys.exit("Could not read the audio.")
    return levels


def auto_threshold(levels):
    """Sit above the room noise but well below the speech level."""
    ranked = sorted(levels)
    floor, speech = ranked[len(ranked) // 10], ranked[int(len(ranked) * 0.95)]
    return min(max(floor + 6, speech - 25), speech - 12)


def segments_to_keep(levels, hiss, threshold, min_silence, pad, duration, fps):
    win = WIN / RATE
    silences, start = [], None
    for i, level in enumerate(levels + [0.0]):
        if level < threshold:
            start = i if start is None else start
        elif start is not None:
            if (i - start) * win >= min_silence:
                silences.append((start * win, i * win))
            start = None
    end_of_audio = len(levels) * win
    if silences and silences[-1][1] >= end_of_audio - win:
        silences[-1] = (silences[-1][0], duration)

    keep, pos = [], 0.0
    for s, e in silences:
        # A soft consonant at the edge of a word is too quiet for the voice band.
        i, j = round(s / win), min(round(e / win), len(hiss))
        while s > 0 and i < j and hiss[i] > threshold:
            i, s = i + 1, s + win
        while e < duration and j > i and hiss[j - 1] > threshold:
            j, e = j - 1, e - win
        cut_from = 0.0 if s == 0 else s + (EDGE_PAD if e >= duration else pad)
        cut_to = duration if e >= duration else e - (EDGE_PAD if s == 0 else pad)
        if cut_to <= cut_from:
            continue
        keep.append((pos, cut_from))
        pos = cut_to
    keep.append((pos, duration))
    # Snap to frames so picture and sound are cut at the same instant.
    # Round outwards so a word never loses its edge.
    last = round(duration * fps)
    frames = [(math.floor(a * fps), min(math.ceil(b * fps), last)) for a, b in keep]
    return [(a, b) for a, b in frames if b - a >= 2]


def free_path(path):
    n, candidate = 2, path
    while candidate.exists():
        candidate = path.with_stem(f"{path.stem}-v{n}")
        n += 1
    return candidate


def encoder_args(video):
    """High quality video settings that keep the source's bit depth and colour."""
    ten_bit = "10" in video.get("pix_fmt", "")
    codec = (["-c:v", "libx265", "-crf", "18", "-preset", "medium", "-tag:v", "hvc1",
              "-pix_fmt", "yuv420p10le"]
             if ten_bit else ["-c:v", "libx264", "-crf", "17", "-preset", "medium",
                              "-pix_fmt", "yuv420p"])
    for flag, key in (("-color_primaries", "color_primaries"), ("-color_trc", "color_transfer"),
                      ("-colorspace", "color_space"), ("-color_range", "color_range")):
        if video.get(key, "unknown") not in ("unknown", "reserved"):
            codec += [flag, video[key]]
    return codec


def frame_rate(video):
    fps, nominal = Fraction(video["avg_frame_rate"]), Fraction(video["r_frame_rate"])
    # Phone footage wobbles around its nominal rate.
    return nominal if abs(fps - nominal) / nominal < Fraction(1, 20) else fps


def find_keep(src, video, duration, min_silence=0.6, pad=0.03, threshold=None):
    """Frame ranges worth keeping, and the silence level used."""
    levels = loudness(src)
    if threshold is None:
        threshold = auto_threshold(levels)
    return segments_to_keep(levels, loudness(src, HISS), threshold, min_silence, pad, duration,
                            frame_rate(video)), threshold


def zoom_filter(path, fps):
    """Slow zoom through (second, size) points, easing at each one. Size 1 is the full frame.

    It is centred a little above the middle, where a face usually is.
    """
    size = f"{path[0][1]}"
    for (t0, s0), (t1, s1) in zip(path, path[1:]):
        if s0 != s1:
            done = f"clip((in-{t0 * float(fps):.2f})/{(t1 - t0) * float(fps):.2f}\\,0\\,1)"
            size += f"+({s1 - s0:.5f})*{done}*{done}*(3-2*{done})"
    # perspective moves by fractions of a pixel; scale and crop would visibly shake.
    lost = f"(1-1/({size}))"
    x0, x1 = f"W*{lost}*0.5", f"W-W*{lost}*0.5"
    y0, y1 = f"H*{lost}*0.4", f"H-H*{lost}*0.6"
    return (f",perspective=x0={x0}:y0={y0}:x1={x1}:y1={y0}:x2={x0}:y2={y1}:x3={x1}:y3={y1}"
            ":interpolation=cubic:eval=frame")


def render(src, dst, keep, fps, video, ass=None, zooms=None, effects=None,
           layers=(), color=None):
    """Cut, join and (optionally) zoom and caption in a single encode.

    zooms: one path per kept piece, see zoom_filter, or None for no zoom on that piece.
    effects: a WAV file as long as the result, mixed under its sound.
    layers: pictures over the video and under the captions, see images.build.
    color: (function that writes the colour table to a path, its filters), see color.py.
    """
    n = len(keep)
    ten_bit = "10" in video.get("pix_fmt", "")
    pix = "yuv420p10le" if ten_bit else "yuv420p"
    graph = [f"[0:v:0]fps={fps},split={n}" + "".join(f"[v{i}]" for i in range(n)),
             f"[0:a:0]aresample=48000:async=1:first_pts=0,asplit={n}"
             + "".join(f"[a{i}]" for i in range(n))]
    for i, (a, b) in enumerate(keep):
        t0, t1 = float(a / fps), float(b / fps)
        # Frame numbers, not seconds: trim rounds seconds and can land a frame early.
        graph.append(f"[v{i}]trim=start_frame={a}:end_frame={b},setpts=PTS-STARTPTS"
                     + (zoom_filter(zooms[i], fps) if zooms and zooms[i] else "") + f"[vo{i}]")
        # Each side of a join runs over by half a crossfade, which keeps total length exact.
        t0 -= XFADE / 2 if i else 0
        t1 += XFADE / 2 if i < n - 1 else 0
        graph.append(f"[a{i}]atrim=start={t0:.6f}:end={t1:.6f},asetpts=PTS-STARTPTS[ao{i}]")
    graph.append("".join(f"[vo{i}]" for i in range(n)) + f"concat=n={n}:v=1:a=0"
                 + (f",{color[1]}" if color else "")
                 + ("[base0]" if layers else ""))
    pictures, first = [], 2 if effects else 1
    for i, p in enumerate(layers):
        timed = p["at"] is not None
        pictures += [*(["-loop", "1", "-framerate", str(fps), "-t",
                        f"{p['end'] - p['at']:.4f}"] if timed else []), "-i", str(p["path"])]
        # Colours are converted the way the video is, or a red logo would come out orange.
        matrix = "bt2020" if "2020" in video.get("color_space", "") else "bt709"
        look = f"scale=out_color_matrix={matrix}:out_range=tv,format=yuva444p"
        if timed:
            fade = min(p["fade"], (p["end"] - p["at"]) / 2)
            look += (f",fade=in:st=0:d={fade:.3f}:alpha=1,"
                     f"fade=out:st={p['end'] - p['at'] - fade:.3f}:d={fade:.3f}:alpha=1"
                     if fade else "") + f",setpts=PTS+{p['at']:.4f}/TB"
        graph.append(f"[{first + i}:v:0]{look}[pic{i}]")
        graph.append(f"[base{i}][pic{i}]overlay={p['x']}:{p['y']}:"
                     f"eof_action={'pass' if timed else 'repeat'}:"
                     f"format={'yuv420p10' if ten_bit else 'yuv420'}"
                     + (f"[base{i + 1}]" if i < len(layers) - 1 else ""))
    graph[-1] += (",ass=captions.ass:fontsdir=fonts" if ass else "") + f",format={pix}[v]"
    joined = "ao0"
    for i in range(1, n):
        graph.append(f"[{joined}][ao{i}]acrossfade=d={XFADE}:c1=qsin:c2=qsin[x{i}]")
        joined = f"x{i}"
    # The limiter only acts where voice and effect together would distort.
    graph.append(f"[{joined}][1:a:0]amix=inputs=2:duration=first:normalize=0,"
                 "alimiter=limit=0.97:level=false:latency=true[a]" if effects
                 else f"[{joined}]anull[a]")

    with tempfile.TemporaryDirectory() as tmp:
        # Run from the temp folder: filter paths break on spaces and quotes.
        Path(tmp, "graph.txt").write_text(";\n".join(graph))
        if color:
            color[0](Path(tmp, "grade.cube"))
        if ass:
            Path(tmp, "captions.ass").write_text(ass, encoding="utf-8")
            Path(tmp, "fonts").symlink_to(ROOT / "resources/fonts")
        subprocess.run([FFMPEG, "-v", "error", "-stats", "-n", "-i", str(Path(src).resolve()),
                        *(["-i", str(Path(effects).resolve())] if effects else []),
                        *pictures, "-filter_complex_script", "graph.txt",
                        "-map", "[v]", "-map", "[a]",
                        *encoder_args(video), "-c:a", "aac", "-b:a", "256k",
                        "-movflags", "+faststart", str(Path(dst).resolve())], cwd=tmp, check=True)


def main():
    p = argparse.ArgumentParser(description=__doc__,
                                formatter_class=argparse.RawDescriptionHelpFormatter)
    p.add_argument("source", type=Path)
    p.add_argument("-o", "--output", type=Path)
    p.add_argument("--min-silence", type=float, default=0.6, help="shortest pause to cut, seconds")
    p.add_argument("--pad", type=float, default=0.03, help="silence kept beside speech, seconds")
    p.add_argument("--threshold", type=float, help="silence level in dBFS (default: auto)")
    p.add_argument("--dry-run", action="store_true", help="list the cuts without rendering")
    args = p.parse_args()

    video, duration = probe(args.source)
    fps = frame_rate(video)
    keep, threshold = find_keep(args.source, video, duration, args.min_silence, args.pad,
                                args.threshold)
    if not keep:
        sys.exit("Everything counted as silence. Try a lower --threshold.")

    kept = float(sum(b - a for a, b in keep) / fps)
    print(f"threshold {threshold:.1f} dBFS | {duration:.2f}s -> {kept:.2f}s "
          f"| removed {duration - kept:.2f}s")
    pos = 0.0
    for a, b in [*keep, (None, None)]:
        start = duration if a is None else float(a / fps)
        if start - pos > 0.05:
            print(f"  cut {pos:8.2f}s - {start:8.2f}s  ({start - pos:.2f}s)")
        pos = pos if b is None else float(b / fps)
    if args.dry_run:
        return
    if duration - kept < 0.05:
        print("No dead air found, nothing rendered.")
        return
    dst = free_path(args.output or paths.final(paths.title(args.source))
                    / f"{args.source.stem}_no-dead-air.mp4")
    if paths.is_raw(dst):
        sys.exit("Refusing to write into the raw footage folder.")
    dst.parent.mkdir(parents=True, exist_ok=True)
    render(args.source, dst, keep, fps, video)
    print(f"saved {dst}")


if __name__ == "__main__":
    jobs.run(main)
