#!/usr/bin/env python3
"""Edit a video from start to finish: cut dead air, caption, render.

engine/run edit "Videos/My video/raw/clip.mp4" --theme basic   # new project, then render
engine/run edit "Videos/My video/raw/clip.mp4" --plan          # show the edit, no render
engine/run edit "My video"                                         # render the project again
engine/run edit "My video" --theme bold                            # same edit, another look
engine/run edit "My video" --set captions.size=0.08                # change one setting
engine/run edit "My video" --emphasize "best top AIs"              # make these words kinetic

Everything about an edit lives in projects/<name>/project.json. Change that file (by hand, by
Claude or by an app) and run again. Cuts and captions are only worked out once, so corrections
survive; --recut and --retext redo them. All times in it are seconds in the raw video, so
captions stay in place when the cuts change.

Settings, later ones win: themes/basic, the chosen theme, creators/<creator>/profile.json,
the project's own "overrides".
"""
import argparse
import json
import re
import sys
import tempfile
from pathlib import Path

import captions as cap
import color
import corrections
import images
import jobs
import kinetic
import music
import paths
import shapes
import sounds
import zoom
from cut_dead_air import ROOT, channels, find_keep, frame_rate, free_path, probe, render

VERSION = 1


def read_json(path, what):
    if not path.is_file():
        sys.exit(f"No {what}: {paths.shown(path)}")
    try:
        return json.loads(path.read_text(encoding="utf-8"))
    except json.JSONDecodeError as e:
        sys.exit(f"{paths.shown(path)} is not valid JSON: {e}")


def write_json(path, data):
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_name(path.name + ".tmp")
    tmp.write_text(json.dumps(data, ensure_ascii=False, indent=1) + "\n", encoding="utf-8")
    tmp.replace(path)  # never leaves a half-written project behind


# ---------- settings ----------

def merge(base, changes, where):
    out = {group: dict(values) for group, values in base.items()}
    for group, values in changes.items():
        if group not in out or not isinstance(values, dict):
            sys.exit(f"Unknown setting '{group}' in {where}")
        if unknown := values.keys() - out[group].keys():
            sys.exit(f"Unknown setting in {where}: {group}.{', '.join(sorted(unknown))}")
        for key, value in values.items():
            usual = out[group][key]
            if isinstance(usual, bool) != isinstance(value, bool) and usual is not None:
                sys.exit(f"{group}.{key} in {where} "
                         + ("is true or false" if isinstance(usual, bool) else "is not an on/off"))
            if isinstance(usual, (int, float)) and not isinstance(value, (int, float)):
                sys.exit(f"{group}.{key} in {where} needs a number, got {value!r}")
        out[group].update(values)
    return out


def load_theme(name):
    themes = sorted(p.parent.name for p in (ROOT / "themes").glob("[!.]*/theme.json"))
    if name not in themes:
        sys.exit(f"No theme '{name}'. Available: {', '.join(themes)}")
    theme = read_json(ROOT / "themes" / name / "theme.json", "theme")
    theme.pop("description", None)
    return theme


def settings_for(project):
    settings = merge(load_theme("basic"), load_theme(project["theme"]), project["theme"])
    if project["creator"]:
        path = paths.creator(project["creator"]) / "profile.json"
        settings = merge(settings, read_json(path, "creator").get("settings", {}), str(path))
    return merge(settings, project["overrides"], "overrides")


def parse_set(text):
    m = re.fullmatch(r"(\w+)\.(\w+)=(.+)", text)
    if not m:
        sys.exit(f"--set needs group.name=value, got {text}")
    try:
        value = json.loads(m[3])
    except json.JSONDecodeError:
        value = m[3]  # plain text such as a font name or #FFE600
    return m[1], m[2], value


# ---------- raw time <-> edited time ----------

def to_output(t, keep):
    pos = 0.0
    for a, b in keep:
        if t <= b:
            return pos + max(0.0, t - a)
        pos += b - a
    return pos


def to_source(t, keep, is_end=False):
    """A start on a join belongs to the next piece, an end to the one before."""
    for a, b in keep:
        if t < b - a - 1e-6 or (is_end and t <= b - a + 1e-6):
            return a + t
        t -= b - a
    return keep[-1][1]


# ---------- steps ----------

def open_project(args):
    given = Path(args.target)
    name = args.name or (paths.title(given) if given.is_file() else args.target)
    if not re.fullmatch(r"[\w][\w .-]*", name):
        sys.exit(f"Project name may only use letters, numbers, spaces, dots and dashes: {name}")
    path = paths.project(name) / "project.json"
    if path.exists():
        project = read_json(path, "project")
        if project["version"] != VERSION:
            sys.exit(f"{path} is version {project['version']}, this engine reads {VERSION}")
        if given.is_file() and given.resolve() != (paths.HOME / project["source"]).resolve():
            sys.exit(f"Project '{name}' already uses {project['source']}. Pick another --name.")
    elif given.is_file():
        source = given.resolve()
        source = paths.shown(source)
        project = {"version": VERSION, "name": name, "creator": paths.PERSON, "theme": "basic",
                   "language": paths.LANGUAGE, "source": str(source), "overrides": {},
                   "cut_settings": None, "keep": None, "captions": None, "graphics": [],
                   "images": [], "sounds": []}
    else:
        sys.exit(f"No video or project called '{args.target}'")
    for field in ("creator", "theme", "language"):
        if getattr(args, field) is not None:
            project[field] = getattr(args, field)
    for text in args.set:
        group, key, value = parse_set(text)
        project["overrides"].setdefault(group, {})[key] = value
    return path, project


def plan_cuts(project, source, video, duration, settings):
    keep, threshold = find_keep(source, video, duration, **settings["cuts"])
    if not keep:
        sys.exit("Everything counted as silence. Try a lower cuts.threshold.")
    fps = frame_rate(video)
    project["keep"] = [[round(float(a / fps), 4), round(float(b / fps), 4)] for a, b in keep]
    project["cut_settings"] = settings["cuts"]
    print(f"cuts worked out (silence below {threshold:.1f} dBFS)")


def plan_captions(path, project, source):
    """Transcribe the edited sound, then store everything in raw time."""
    import numpy as np
    from transcribe import load_audio, transcribe
    audio, keep = load_audio(source), project["keep"]
    heard = transcribe(np.concatenate([audio[int(a * 16000):int(b * 16000)] for a, b in keep]),
                       project["language"])
    write_json(path.with_name("transcript.json"), [
        {**w, "start": round(to_source(w["start"], keep), 2),
         "end": round(to_source(w["end"], keep, True), 2)} for w in heard])
    words, used = corrections.apply(cap.join_hyphens(heard))
    for change in used:
        print(f"corrected: {change}")
    project["captions"] = []
    for phrase in cap.phrases(words):
        times = [[round(to_source(w["start"], keep), 3), round(to_source(w["end"], keep, True), 3)]
                 for w in phrase]
        project["captions"].append({
            "start": times[0][0], "end": times[-1][1],
            "text": " ".join(w["word"] for w in phrase), "times": times,
            "unsure": [w["word"] for w in phrase if w["confidence"] < cap.UNSURE]})


def spoken_words(caption, keep):
    """The caption's words in output time, without words that were cut out."""
    texts, times = caption["text"].split(), caption.get("times", [])
    if len(texts) != len(times):
        # The text was edited, so spread it over the phrase by word length.
        total, done, times = sum(map(len, texts)) or 1, 0, []
        span = caption["end"] - caption["start"]
        for t in texts:
            a, done = done, done + len(t)
            times.append([caption["start"] + span * x / total for x in (a, done)])
    words = [{"word": t, "start": to_output(a, keep), "end": to_output(b, keep),
              "unsure": t in caption["unsure"]} for t, (a, b) in zip(texts, times)]
    return [w for w in words if w["end"] - w["start"] > 0.01]


def place_graphics(graphics, keep):
    """The same graphics with their times in the edited video."""
    def move(values):
        return values | {k: to_output(values[k], keep) for k in ("at", "morph", "end")
                         if k in values}
    return [move(g) | {"items": [move(i) for i in g["items"]]} for g in graphics]


def sound_track(path, source, found, keep, project, settings):
    """Write the effects and music as one WAV file as long as the edit."""
    import numpy as np
    from transcribe import load_audio
    audio = load_audio(source)
    voice = np.concatenate([audio[int(a * 16000):int(b * 16000)] for a, b in keep])
    length, style = sum(b - a for a, b in keep), settings["music"]
    out = sounds.track(found, voice, 16000, length, project["creator"],
                       settings["sounds"]["level"])
    if style["track"] != "none":
        under = music.bed(music.song(style["track"], project["creator"], length, style["start"],
                                     style["hook"]),
                          voice, 16000, style,
                          [(w["start"], w["end"]) for c in project["captions"] or []
                           for w in spoken_words(c, keep)])
        out = np.repeat(out[:len(under), None], 2, 1) + under
    sounds.write_wav(path, np.clip(out, -0.9, 0.9), channels(source))


def show(project, lines, graphics, pictures, found, style, duration):
    keep = project["keep"]
    print(f"\n{project['name']} | theme {project['theme']} | creator {project['creator'] or '-'}"
          f" | {duration:.2f}s -> {sum(b - a for a, b in keep):.2f}s")
    pos = 0.0
    for a, b in [*keep, [duration, duration]]:
        if a - pos > 0.05:
            print(f"  cut {pos:7.2f} - {a:7.2f}  ({a - pos:.2f}s)")
        pos = b
    for start, _, text, unsure, big in lines:
        print(f"  {start:7.2f}  {text}" + ("   ** kinetic **" if big else "")
              + (f"   <- check: {', '.join(unsure)}" if unsure else ""))
    for g in graphics:
        print(f"  {g['items'][0]['at']:7.2f}  ** {len(g['items'])} circles **, {g['type']} at "
              f"{g['morph']:.2f}, gone at {g['end']:.2f}")
    for file, look, at, end in pictures:
        when = "  whole video" if at is None else f"  {at:7.2f}  until {end:.2f}"
        print(f"{when}  picture: {paths.shown(file)}, {look['position']}")
    for at, name, _, _, longest in found:
        sound, origin = sounds.load(name, project["creator"], longest)
        print(f"  {at:7.2f}  sound: {name}, {len(sound) / sounds.RATE:.1f}s ({origin})")
    if style["track"] != "none":
        file = music.source(style["track"], project["creator"])
        print(f"  music: {style['track']} ({paths.shown(file) if file else 'made here'}), "
              f"{style['level']} dB against the voice, ducking {'on' if style['duck'] else 'off'}")


def main():
    p = argparse.ArgumentParser(description=__doc__,
                                formatter_class=argparse.RawDescriptionHelpFormatter)
    p.add_argument("target", help="a raw video, or the name of an existing project")
    p.add_argument("--name", help="project name (default: the video's file name)")
    p.add_argument("--creator")
    p.add_argument("--theme")
    p.add_argument("--language", help=f"tl (Tagalog/Taglish), en or auto, default {paths.LANGUAGE}")
    p.add_argument("--set", action="append", default=[], metavar="GROUP.NAME=VALUE")
    p.add_argument("--emphasize", action="append", default=[], metavar="WORDS",
                   help="show these words as big kinetic text while they are spoken; "
                   "stars pick the coloured word: \"business *system* nyo\"")
    p.add_argument("--recut", action="store_true", help="work the cuts out again")
    p.add_argument("--retext", action="store_true", help="write the captions again")
    p.add_argument("--plan", action="store_true", help="show the edit without rendering")
    args = p.parse_args()

    path, project = open_project(args)
    settings = settings_for(project)
    style, emphasis = settings["captions"], settings["emphasis"]
    if style["show"]:
        cap.check_font(style)
    for group in ("emphasis", "graphics"):
        if settings[group]["show"]:
            cap.check_font(kinetic.font_style(style, settings[group]))
    source = paths.HOME / project["source"]
    if not source.is_file():
        sys.exit(f"The raw video is missing: {project['source']}")
    video, duration = probe(source)

    if project["keep"] is None or args.recut:
        plan_cuts(project, source, video, duration, settings)
    elif project["cut_settings"] != settings["cuts"]:
        print("note: cut settings changed since these cuts were made, add --recut to use them")
    keep = project["keep"]
    if any(a >= b for a, b in keep) or any(x[1] > y[0] for x, y in zip(keep, keep[1:])) \
            or keep[-1][1] > duration + 0.1:
        sys.exit("The cuts in project.json overlap or run past the end of the video.")
    if (style["show"] or emphasis["show"]) and (project["captions"] is None or args.retext):
        plan_captions(path, project, source)
    for text in args.emphasize:
        kinetic.mark(project["captions"] or [], text)
    write_json(path, project)

    groups = [part for c in project["captions"] or [] for part in
              kinetic.split(spoken_words(c, keep),
                            c.get("emphasis", []) if emphasis["show"] else [])]
    lines = [x for x in kinetic.hold(cap.build_lines(groups, style["max_chars"], style["linger"]))
             if style["show"] or x[4]]
    moments = [to_source(words[0]["start"], keep) for words, item in groups if item]
    zooms, still = zoom.plan(project, source, moments, settings["zoom"])
    write_json(path, project)
    if any(zooms) and "10" in video.get("pix_fmt", ""):
        print("note: zoom skipped, it does not support 10-bit (HDR) video yet")
        zooms = [None] * len(keep)
    graphics = project.get("graphics", []) if settings["graphics"]["show"] else []
    for g in graphics:
        shapes.check(g, settings["graphics"])
    graphics = place_graphics(graphics, keep)
    pictures = [(f, look, at, end) if at is None else
                (f, look, to_output(at, keep), to_output(end, keep))
                for f, look, at, end in images.plan(project, settings["logo"])]
    pictures = [x for x in pictures if x[2] is None or x[3] - x[2] > 0.05]  # inside a cut
    if pictures and "10" in video.get("pix_fmt", ""):
        print("note: HDR video, check the colours of logos and images")
    grade = color.resolve(settings["color"], project["creator"])
    if grade and "10" in video.get("pix_fmt", ""):
        print("note: colour grading skipped, it does not support 10-bit (HDR) video yet")
        grade = None
    extras = [x | {"at": to_output(x["at"], keep)} for x in project.get("sounds", [])]
    found = sounds.cues(lines, graphics, extras, settings["sounds"]) \
        if settings["sounds"]["on"] else []
    show(project, lines, graphics, pictures, found, settings["music"], duration)
    if settings["zoom"]["mode"] == "smart":
        print("\n".join(zoom.describe(zooms, keep)) or f"  no zoom: {still or 'HDR video'}")
    if grade:
        print(f"  colour: {settings['color']['look']}, "
              + ", ".join(f"{k} {v:g}" for k, v in grade.items() if v))
    if args.plan:
        return

    fps = frame_rate(video)
    timed, size = [x[:3] for x in lines], cap.display_size(video)
    events = (kinetic.build_events(lines, style, emphasis, *size)
              + shapes.build_events(graphics, style, settings["graphics"], fps, *size))
    ass = cap.build_ass([x[:3] for x in lines if not x[4]], style, *size,
                        events) if lines or events else None
    folder = paths.final(project["name"])
    folder.mkdir(parents=True, exist_ok=True)
    dst = free_path(folder / f"{project['name']}.mp4")
    with tempfile.TemporaryDirectory() as tmp:
        extra = Path(tmp, "extra.wav") if found or settings["music"]["track"] != "none" else None
        if extra:
            sound_track(extra, source, found, keep, project, settings)
        render(source, dst, [(round(a * fps), round(b * fps)) for a, b in keep], fps, video,
               ass, zooms, extra,
               images.build(pictures, settings["logo"], *size, Path(tmp)),
               (lambda file: color.write_table(file, grade), color.filters(grade))
               if grade else None)
    if timed:
        cap.write_srt(dst.with_suffix(".srt"), timed)
    # What this version was made from, so later changes can be compared with it.
    write_json(path.parent / "history" / f"{dst.stem}.json", project)
    print(f"saved {dst}")


if __name__ == "__main__":
    jobs.run(main)
