#!/usr/bin/env python3
"""Build one video from many takes: skits, vlogs, anything with more than one clip.

engine/run scenes NAME [--plan]

projects/NAME/project.json holds the whole edit. Times are seconds inside the raw take.
  footage   folder with the takes; left out, it is the project's own raw folder.
            A take is named by its file name, or any unique part of it
  size, fps, language, style (text sizes, see STYLE), music {track, level}
  room      {take, from, to}: a stretch where nobody speaks, kept softly under the whole video
  shots     a list, in order. Each shot has:
    take, from, to
    picture  {take, at}: show another camera's picture over this sound, at = its time at "from"
    crop     [size, x, y]: 1 is the full frame, x and y the centre of what stays, from 0 to 1
    punch    [size, x, y]: crop for every second piece of a tight shot, to hide the jumps
    tight    true cuts the pauses inside the take
    sound    false mutes the take
    lead     seconds its sound starts before its picture, over the shot before it (J-cut)
    trail    seconds its sound goes on under the next shot's picture (L-cut)
    slow     0.45 plays the picture at 45% speed; the sound stays normal
    zoom     {from, to, size, x, y}: slow push towards x, y of the crop, in seconds of the shot
    quiet    [[a, b]]: seconds in the take to silence, such as a voice behind the camera
    phone    true makes the voice sound like a phone line
    boost    dB to add as it is, for a shot where nobody speaks
    say      the words on screen, " | " between captions. Left out means no captions
    music    false stops the music during this shot
    hits     [{sound, at, level}]: effects, at seconds into the shot
    label    white box at the top, label_for = how many seconds it stays
    name, role   who is speaking
    freeze   seconds to hold the last frame of the shot before it, instead of take/from/to
    moving   true lets that picture play on, at the same speed, instead of holding it
    tint     colour for that picture, title and note: text on it, " | " between lines,
             note_at = seconds until the note appears
The raw takes are only read.
"""
import argparse
import difflib
import json
import subprocess
import sys
import tempfile
from pathlib import Path

import numpy as np

import captions as cap
import jobs
import kinetic
import music
import paths
import shapes
import sounds
from cut_dead_air import FFMPEG, ROOT, encoder_args, free_path, probe, zoom_filter
from sounds import RATE
from transcribe import load_audio, transcribe

STYLE = {"font": "Poppins", "caption": 0.071, "caption_y": 0.737, "label": 0.128, "label_y": 0.155,
         "name": 0.084, "role": 0.062, "name_y": 0.565, "title": 0.073, "note": 0.095,
         "title_y": 0.47}
TAIL = 0.12  # every shot's sound runs this much past its picture and fades, so no hole is left
PAUSE, PAD, SHORT = 0.20, 0.05, 0.40  # tight shots: pause to cut, air to leave, shortest piece
VOICE = -15.0  # every speaker is brought to this level, in dB


def find_take(folder, name):
    here = [f for f in sorted(folder.iterdir()) if f.name[0] != "." and name in f.name]
    exact = [f for f in here if f.name == name or f.stem == name]
    if len(exact or here) != 1:
        sys.exit(f"take '{name}': found {len(here)} files in {folder}")
    return (exact or here)[0]


def listen(path, start, seconds):
    """Mono sound of one stretch of a take."""
    raw = subprocess.run([FFMPEG, "-v", "error", "-ss", f"{start:.4f}", "-t", f"{seconds:.4f}",
                          "-i", str(path), "-map", "0:a:0", "-ac", "1", "-ar", str(RATE),
                          "-f", "f32le", "-"], capture_output=True, check=True).stdout
    out = np.zeros(round(seconds * RATE))
    got = np.frombuffer(raw, np.float32)[:len(out)]
    out[:len(got)] = got
    return out


def pieces(sound, fps):
    """Where somebody speaks, as (start, end) frames, with the pauses left out."""
    size = RATE // 100
    clear = np.fft.rfft(sound)
    clear[np.fft.rfftfreq(len(sound), 1 / RATE) < 200] = 0
    clear = np.fft.irfft(clear, len(sound))
    blocks = clear[:len(clear) // size * size].reshape(-1, size)
    level = 10 * np.log10((blocks ** 2).mean(1) + 1e-12)
    on = np.flatnonzero(level > np.percentile(level, 90) - 24)
    parts = []
    for i in on / 100:
        if parts and i - parts[-1][1] < PAUSE:
            parts[-1][1] = i + 0.01
        else:
            parts.append([i, i + 0.01])
    parts = [p for p in parts if p[1] - p[0] > 0.06]  # clicks
    out = []
    for a, b in parts:
        a, b = max(0, a - PAD), min(len(sound) / RATE, b + PAD)
        if out and (b - a < SHORT or out[-1][1] - out[-1][0] < SHORT):
            out[-1][1] = b
        else:
            out.append([a, b])
    whole = [(0, round(len(sound) / RATE * fps))]
    return [(round(a * fps), round(b * fps)) for a, b in out] or whole


def words_of(path, folder, language):
    cache = folder / "words" / f"{path.stem}.json"
    if not cache.exists():
        cache.parent.mkdir(exist_ok=True)
        cache.write_text(json.dumps(transcribe(load_audio(path), language), ensure_ascii=False))
    return json.loads(cache.read_text())


def spoken(say, words):
    """Time for each caption: the given text, matched to what was heard."""
    def key(w):
        return "".join(c for c in w.lower() if c.isalnum())
    lines = [x.split() for x in say.split("|")]
    flat = [w for line in lines for w in line]
    times = [None] * len(flat)
    match = difflib.SequenceMatcher(None, [key(w) for w in flat], [key(w["word"]) for w in words],
                                    autojunk=False)
    for tag, a, b, c, d in match.get_opcodes():
        for k in range(a, b):
            if d > c:  # a misheard word takes the time of the word in its place
                w = words[min(d - 1, c + (k - a) * (d - c) // (b - a))]
                times[k] = (w["start"], w["end"])
    if not any(times):
        sys.exit(f"None of these words were heard in the take: {say}")
    out, i = [], 0
    for line in lines:
        known = [t for t in times[i:i + len(line)] if t]
        i += len(line)
        if known:
            out.append((" ".join(line), known[0][0], known[-1][1]))
    return out


def begins(sound, start, end):
    """When a caption's voice is really heard; the transcript often starts it too early."""
    size = RATE // 50
    blocks = sound[:len(sound) // size * size].reshape(-1, size)
    level = 10 * np.log10((blocks ** 2).mean(1) + 1e-12)
    loud = np.flatnonzero(level > np.percentile(level, 90) - 20) / 50
    loud = loud[(loud >= start) & (loud < end)]
    return max(0, loud[0] - 0.04) if len(loud) else start


def lay_out(project, folder):
    """Turn the shots into pieces of picture, with their place in the finished video."""
    footage, fps, now = Path(project["footage"]), project["fps"], 0
    parts, lines = [], []
    for n, shot in enumerate(project["shots"], 1):
        shot["start"] = now
        if "freeze" in shot:
            if not parts:
                sys.exit(f"shot {n}: freeze needs a shot before it")
            last, on = parts[-1], shot.get("moving", False)
            used = last["frames"] - (0 if on else 1)
            parts.append(dict(shot=shot, file=last["file"], slow=last["slow"],
                              at=last["at"] + used / fps * last["slow"],
                              frames=round(shot["freeze"] * fps), crop=last["crop"], still=not on))
            now += parts[-1]["frames"]
            shot["end"] = now
            continue
        take = find_take(footage, shot["take"])
        a, b = shot["from"], shot["to"]
        if not 0 <= a < b <= probe(take)[1] + 0.05:
            sys.exit(f"shot {n}: {a} to {b} is outside the take")
        sound = listen(take, a, b - a)
        cuts = pieces(sound, fps) if shot.get("tight") else [(0, round((b - a) * fps))]
        shot["sound_data"] = []
        picture = shot.get("picture")
        file = find_take(footage, picture["take"]) if picture else take
        begin = picture["at"] if picture else a
        lead = round(shot.get("lead", 0) * fps)
        if lead > now or lead >= sum(y - x for x, y in cuts):
            sys.exit(f"shot {n}: lead is longer than the shot or starts before the video")
        trail = round(shot.get("trail", 0) * fps)
        left = sum(y - x for x, y in cuts) - lead - trail  # frames of its own picture still to show
        if left <= 0:
            sys.exit(f"shot {n}: lead and trail leave no picture")
        slow = shot.get("slow", 1)
        place = now - lead  # where the sound goes; the picture waits until now
        heard = spoken(shot["say"], [w for w in words_of(take, folder, project["language"])
                                     if w["end"] > a and w["start"] < b]) if shot.get("say") else []
        heard = [(text, a + begins(sound, start - a, end - a), end) for text, start, end in heard]
        for k, (x, y) in enumerate(cuts):
            crop = shot["punch"] if k % 2 and "punch" in shot else shot.get("crop", [1, .5, .5])
            hidden = min(max(0, now - place), y - x)
            seen = min(y - x - hidden, left)
            if seen > 0:
                parts.append(dict(shot=shot, file=file, at=begin + (x + hidden) / fps * slow,
                                  frames=seen, crop=crop, slow=slow))
                left -= seen
            shot["sound_data"].append((place, take, a + x / fps, (y - x) / fps))
            for text, s, e in heard:
                s, e = max(s - a, x / fps), min(e - a, y / fps)
                if e > s:
                    s, e = (place - x) / fps + s, (place - x) / fps + e
                    if lines and lines[-1][3] == (n, text):
                        lines[-1][1] = e
                    else:
                        lines.append([s, e, text, (n, text)])
            place += y - x
        now = place - trail
        shot["end"] = now
    for one, two in zip(lines, lines[1:] + [[1e9]]):  # no flicker between captions
        shot = project["shots"][one[3][0] - 1]
        shot_end = shot["end"] / fps + shot.get("trail", 0)
        one[1] = min(two[0], shot_end, one[1] + 0.35)
    return parts, [x[:3] for x in lines], now


def speaking(sound):
    """How loud the talking is, leaving the pauses out."""
    level = sounds.power(sound, RATE)
    return np.percentile(level[level > level.max() - 20], 65)


def on_phone(sound):
    """Only what a phone line carries, slightly rough."""
    wave = np.fft.rfft(sound)
    hertz = np.fft.rfftfreq(len(sound), 1 / RATE)
    wave *= 1 / (1 + (400 / np.maximum(hertz, 1)) ** 6) / (1 + (hertz / 3000) ** 8)
    sound = np.fft.irfft(wave, len(sound))
    top = np.abs(sound).max() + 1e-9
    return np.tanh(sound / top * 2) * top / 2


def mix(project, total):
    """Voices, music and effects as one stereo track."""
    fps, shots = project["fps"], project["shots"]
    voice = np.zeros(round(total / fps * RATE) + RATE)
    edge = np.linspace(0, 1, round(0.008 * RATE))
    for shot in shots:
        if not shot.get("sound", True) or "freeze" in shot:
            continue
        whole = []
        for k, (at, take, begin, length) in enumerate(shot["sound_data"]):
            ends = len(edge)
            if k == len(shot["sound_data"]) - 1:
                length, ends = length + TAIL, round(TAIL * RATE)
            one = listen(take, begin, length)
            when = begin + np.arange(len(one)) / RATE
            for x, y in shot.get("quiet", []):
                one *= 1 - np.clip((when - x) / .02, 0, 1) * np.clip((y - when) / .02, 0, 1)
            if shot.get("phone"):
                one = on_phone(one)
            whole.append((at, one, ends))
        gain = shot["boost"] if "boost" in shot else min(
            VOICE + shot.get("gain", 0) - speaking(np.concatenate([x[1] for x in whole])), 30)
        for at, s, ends in whole:
            s = s * 10 ** (gain / 20)
            s[:len(edge)] *= edge
            s[-ends:] *= np.linspace(1, 0, ends)
            i = round(at / fps * RATE)
            voice[i:i + len(s)] += s
    if room := project.get("room"):
        one = listen(find_take(Path(project["footage"]), room["take"]), room["from"],
                     room["to"] - room["from"])
        while len(one) < len(voice):
            one = music.join(one[:, None], one[:, None], 0.2)[:, 0]
        voice += one[:len(voice)] * 10 ** (room.get("boost", 6) / 20)
    out = np.repeat(voice[:, None], 2, 1)
    bed = project.get("music") or {}
    if bed.get("track", "none") != "none":
        song = music.song(bed["track"], project["creator"], len(out) / RATE,
                          bed.get("start", 0), True)
        song = song * 10 ** ((VOICE + bed["level"]
                              - np.percentile(sounds.power(song.mean(1), RATE), 75)) / 20)
        gate, t = np.zeros(len(out)), np.arange(len(out)) / RATE
        runs = []
        for s in shots:
            if s.get("music", True):
                if runs and runs[-1][1] == s["start"]:
                    runs[-1][1] = s["end"]
                else:
                    runs.append([s["start"], s["end"]])
            elif runs:  # the music stops when the next sound begins, not when its picture does
                runs[-1][1] = min(runs[-1][1], s["start"] - round(s.get("lead", 0) * fps))
        for k, (a, b) in enumerate(runs):  # comes back softly, stops dead on a punchline
            rise = 0.01 if k == 0 and a == 0 else bed.get("rise", 0.6)
            ends = 1.2 if b == total else 0.04
            gate += np.clip((t - a / fps) / rise, 0, 1) * np.clip((b / fps - t) / ends, 0, 1) * \
                ((t >= a / fps) & (t < b / fps))
        gate *= 10 ** (np.interp(t, (1.2, 2.5), (bed.get("opening", 3), 0)) / 20)
        out += song * gate[:, None]
    for s in shots:
        for hit in s.get("hits", []):
            one = sounds.load(hit["sound"], project["creator"], hit.get("longest", 3))[0]
            one = one * 10 ** ((VOICE + hit.get("level", 0) - sounds.power(one, RATE).max()) / 20)
            i = round((s["start"] / fps + hit.get("at", 0)) * RATE)
            part = one[:max(0, len(out) - i)]
            out[i:i + len(part)] += part[:, None]
    out = out[:round(total / fps * RATE)]
    out[-400:] *= np.linspace(1, 0, 400)[:, None]
    return out


def texts(project, lines, total):
    """Everything written on the screen, as ASS events."""
    (w, h), fps, look = project["size"], project["fps"], project["style"]
    style = {"font": look["font"], "bold": True, "italic": False, "case": "normal",
             "punctuation": True, "size": look["caption"], "color": "#FFFFFF",
             "outline_color": "#000000", "outline": 0, "shadow": 0.0035, "shadow_color": "#000000",
             "shadow_opacity": 0.75, "position": "bottom", "edge_margin": 0.2, "side_margin": 0.05}
    events = []

    def put(a, b, y, size, text, extra="", layer=2):
        events.append(f"Dialogue: {layer},{cap.ass_time(a)},{cap.ass_time(b)},Default,"
                      f"{{\\an5\\pos({w / 2:.0f},{y * h:.0f})\\fs{size * w:.1f}{extra}}}"
                      + cap.clean(text, style))
    for a, b, text in lines:
        put(a, b, look["caption_y"], look["caption"], text)
    for s in project["shots"]:
        a, b = s["start"] / fps, s["end"] / fps
        if "label" in s:
            rows, size = s["label"].split("|"), look["label"] * w
            inks = kinetic.measure([r.strip() for r in rows], style)
            end = min(total / fps, a + s.get("label_for", b - a))
            step, pad = size * 0.68, size * 0.24
            for i, (row, ink) in enumerate(zip(rows, inks)):
                y = look["label_y"] * h + (i - (len(rows) - 1) / 2) * step
                wide = (ink[2] - ink[0]) * size / 100 + 2 * pad
                events.append(f"Dialogue: 3,{cap.ass_time(a)},{cap.ass_time(end)},Default,"
                              f"{{\\an7\\pos(0,0)\\bord0\\shad0\\1c&HFFFFFF&\\p4}}"
                              + shapes.box(w / 2, y + size * 0.46, wide, size * 0.92, size * 0.1))
                put(a, end, y / h, look["label"], row.strip(), "\\bord0\\shad0\\1c&H000000&", 4)
        if "name" in s:
            end, fade = min(b, a + 2.9), "\\fad(120,900)"
            put(a, end, look["name_y"], look["name"], s["name"], fade)
            put(a, end, look["name_y"] + 0.029, look["role"], s["role"],
                fade + "\\b0\\fnAvenir Next")
        if "title" in s:
            y = look["title_y"]
            for key, begin in (("title", a), ("note", a + s.get("note_at", 0))):
                for row in s.get(key, "").split("|"):
                    put(begin, b, y, look[key], row.strip(), "\\fad(200,0)")
                    y += look[key] * w / h * 0.8
                y += 0.033
    return cap.build_ass([], style, w, h, events)


def tint(hex_colour):
    """Grey picture washed in one colour: black stays dark, white becomes a pale tone."""
    rgb = [int(hex_colour[i:i + 2], 16) / 255 for i in (1, 3, 5)]
    return ",hue=s=0,curves=" + ":".join(
        f"{n}='0/{c * 0.08:.3f} 0.5/{0.08 + c * 0.62:.3f} 1/{0.72 + c * 0.28:.3f}'"
        for n, c in zip("rgb", rgb)) + ",vignette=angle=0.5"


def push(zoom, fps):
    """Ease from the whole crop towards one point of it. Moves by fractions of a pixel."""
    size, begin = zoom["size"], zoom["from"] * fps
    x, y = (min(max(zoom[k] - 0.5 / size, 0), 1 - 1 / size) for k in "xy")
    t = f"clip((in-{begin:.2f})/{zoom['to'] * fps - begin:.2f}\\,0\\,1)"
    ease = f"({t}*{t}*(3-2*{t}))"
    x0, x1 = f"W*{x:.4f}*{ease}", f"W-W*{1 - x - 1 / size:.4f}*{ease}"
    y0, y1 = f"H*{y:.4f}*{ease}", f"H-H*{1 - y - 1 / size:.4f}*{ease}"
    return (f",perspective=x0={x0}:y0={y0}:x1={x1}:y1={y0}:x2={x0}:y2={y1}:x3={x1}:y3={y1}"
            ":interpolation=cubic:eval=frame")


def pictures(project, parts):
    """For each piece, the command that draws it as raw frames, and how many there are."""
    (w, h), fps = project["size"], project["fps"]
    for p in parts:
        size, x, y = p["crop"]
        x, y = (min(max(v - 0.5 / size, 0), 1 - 1 / size) for v in (x, y))
        slow, look = p["slow"], p["shot"]
        fit = (f"crop=iw/{size}:ih/{size}:iw*{x:.4f}:ih*{y:.4f},"
               f"scale={w}:{h}:flags=lanczos,setsar=1,format=yuv420p")
        chain = f"[0:v:0]setpts=PTS-STARTPTS,fps={fps},"
        if slow < 1 and not p.get("still"):  # draw the frames in between, or it would stutter
            chain = (f"[0:v:0]{fit},setpts=(PTS-STARTPTS)/{slow},minterpolate=fps={fps}"
                     ":mi_mode=mci:mc_mode=aobmc:me_mode=bidir:vsbmc=1,")
            fit = "null"
        if p.get("still"):
            chain += f"trim=end_frame=1,loop=loop={p['frames']}:size=1,setpts=N/{fps}/TB,"
        else:  # a take that ends a frame early holds its last picture
            chain += "tpad=stop_mode=clone:stop_duration=0.5,"
        chain += f"trim=end_frame={p['frames']},{fit}"
        if "zoom" in look:
            chain += push(look["zoom"], fps)
        if p.get("still"):
            chain += zoom_filter([(0, 1), (p["frames"] / fps, 1.04)], fps)
            chain += tint(look["tint"]) if "tint" in look else ""
        elif "tint" in look:  # the colour comes in over the moving picture
            chain += (f",setpts=N/{fps}/TB,split[a][b];[b]null{tint(look['tint'])},"
                      "format=yuva420p,fade=in:d=0.6:alpha=1[c];[a][c]overlay")
        yield [FFMPEG, "-v", "error", "-ss", f"{max(0, p['at']):.4f}",
               "-t", f"{p['frames'] / fps * slow + 0.5:.4f}", "-i", str(p["file"]),
               "-filter_complex", chain + f",format=yuv420p,setpts=N/{fps}/TB[v]", "-map", "[v]",
               "-fps_mode", "passthrough", "-f", "rawvideo", "-"], p["frames"]


def render(project, parts, ass, sound, dst):
    """One piece at a time goes into the final encode, so a long video needs no more memory."""
    (w, h), fps = project["size"], project["fps"]
    graph = ["[0:v:0]setpts=N/FR/TB,ass=captions.ass:fontsdir=fonts,format=yuv420p[v]",
             "[1:a:0]alimiter=limit=0.89:level=false:latency=true[a]"]
    with tempfile.TemporaryDirectory() as tmp:
        Path(tmp, "graph.txt").write_text(";\n".join(graph))
        Path(tmp, "captions.ass").write_text(ass, encoding="utf-8")
        Path(tmp, "fonts").symlink_to(ROOT / "resources/fonts")
        sounds.write_wav(Path(tmp, "mix.wav"), np.clip(sound, -1, 1), 2)
        colour = {k: "bt709" for k in ("color_primaries", "color_transfer", "color_space")}
        jobs.join(pictures(project, parts), w * h * 3 // 2,
                  [FFMPEG, "-v", "error", "-n", "-f", "rawvideo", "-pix_fmt", "yuv420p",
                   "-s", f"{w}x{h}", "-r", str(fps), "-i", "-", "-i", "mix.wav",
                   "-filter_complex_script", "graph.txt", "-map", "[v]", "-map", "[a]",
                   *encoder_args(colour), "-r", str(fps), "-c:a", "aac", "-b:a", "256k",
                   "-movflags", "+faststart", str(dst.resolve())], cwd=tmp)


def main():
    p = argparse.ArgumentParser(description=__doc__,
                                formatter_class=argparse.RawDescriptionHelpFormatter)
    p.add_argument("name")
    p.add_argument("--plan", action="store_true", help="show the edit without rendering")
    args = p.parse_args()
    folder = paths.project(args.name)
    file = folder / "project.json"
    if not file.is_file():
        sys.exit(f"No project at {paths.shown(file)}")
    text = file.read_text()
    project = json.loads(text)
    if unknown := set(project.get("style", {})) - set(STYLE):
        sys.exit(f"Unknown style settings: {', '.join(unknown)}")
    project["style"] = STYLE | project.get("style", {})
    project.setdefault("creator", paths.PERSON)
    project["footage"] = paths.HOME / project.get("footage", paths.footage(args.name))
    parts, lines, total = lay_out(project, folder)
    fps = project["fps"]
    print(f"{args.name}: {total / fps:.2f}s, {len(project['shots'])} shots, {len(parts)} pieces")
    for n, s in enumerate(project["shots"], 1):
        k = sum(p["shot"] is s for p in parts)
        print(f"  {n:2} {s['start'] / fps:6.2f} - {s['end'] / fps:6.2f}  "
              f"{s.get('take', 'freeze'):6} {f'{k} pieces' if k > 1 else '':9} "
              f"{'' if s.get('music', True) else '[no music] '}{s.get('note_to_self', '')}")
    for a, b, t in lines:
        print(f"      {a:6.2f} - {b:6.2f}  {t}")
    if args.plan:
        return
    out = paths.final(args.name)
    out.mkdir(parents=True, exist_ok=True)
    dst = free_path(out / f"{args.name}.mp4")
    render(project, parts, texts(project, lines, total), mix(project, total), dst)
    cap.write_srt(dst.with_suffix(".srt"), lines)
    (folder / "history").mkdir(exist_ok=True)
    (folder / "history" / f"{dst.stem}.json").write_text(text)
    print(f"saved {dst}")


if __name__ == "__main__":
    jobs.run(main)
