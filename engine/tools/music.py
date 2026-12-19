#!/usr/bin/env python3
"""Background music: the user's own files, or music composed here, kept under the voice.

engine/run music                       # list everything that can be used
engine/run music make lofi-2 --length 60 # save one as MP3 (or --everyone)
engine/run music like song.mp3 --as lofi-90s  # learn the feel of a track

A learned feel is used like a mood: lofi-90s, lofi-90s-2 and so on are new music with its tempo,
tone and flow. Only those numbers are kept, never its melody, chords or sound.

Choose it per video with edit.py: --set music.track=lofi. A track is looked up by name in the
creator's resources/music, then the shared one, then the moods made here. Each mood has endless
versions: lofi, lofi-2, lofi-3. Nothing in them is sampled or copied from a recording.

music.level  loudness against the speaker in dB
music.hook   true starts with drums and tune at once, a little louder for the first seconds
music.duck   false keeps that level throughout; true lets the music rise by music.rise dB
             wherever nobody speaks, for cinematic moments
"""
import argparse
import json
import re
import sys
from pathlib import Path

import numpy as np

import paths
import sounds
import vibe
from cut_dead_air import auto_threshold
from sounds import RATE

LONGEST = 180  # seconds composed in one go; longer videos repeat it
PAUSE = 0.7    # shorter gaps in speech do not make the music rise
CHORDS = {"maj7": (0, 4, 7, 11), "m7": (0, 3, 7, 10), "m9": (0, 3, 10, 14), "7": (0, 4, 7, 10),
          "maj9": (0, 4, 11, 14), "maj": (0, 4, 7, 12), "m": (0, 3, 7, 12), "add9": (0, 4, 7, 14)}
# tempo, key (MIDI note), scale for the melody, and chord loops as (steps above the key, chord)
MOODS = {
    "lofi": dict(bpm=78, key=53, scale=(0, 2, 4, 7, 9), bright=6500, loops=[
        [(2, "m9"), (7, "7"), (0, "maj9"), (9, "m7")],
        [(0, "maj9"), (9, "m9"), (2, "m9"), (7, "7")],
        [(5, "maj7"), (4, "m7"), (2, "m9"), (0, "maj9")]]),
    "calm": dict(bpm=68, key=50, scale=(0, 2, 4, 7, 9), bright=9000, loops=[
        [(0, "maj9"), (5, "maj7"), (9, "m7"), (5, "maj9")],
        [(0, "add9"), (4, "m7"), (5, "maj7"), (7, "add9")]]),
    "upbeat": dict(bpm=112, key=55, scale=(0, 2, 4, 7, 9), bright=13000, loops=[
        [(0, "add9"), (7, "maj"), (9, "m7"), (5, "maj7")],
        [(5, "maj7"), (0, "add9"), (7, "maj"), (9, "m7")]]),
    "cinematic": dict(bpm=84, key=50, scale=(0, 2, 3, 7, 10), bright=11000, loops=[
        [(0, "m"), (8, "maj"), (3, "maj"), (10, "maj")],
        [(0, "m"), (5, "m"), (8, "maj"), (10, "maj")]]),
}
# Chord loops and scale for a lofi feel in minor. Common progressions, not taken from a song.
MINOR = dict(scale=(0, 3, 5, 7, 10), loops=[
    [(0, "m9"), (8, "maj7"), (5, "m7"), (7, "m7")],
    [(5, "m9"), (10, "7"), (3, "maj9"), (0, "m7")],
    [(0, "m9"), (5, "m7"), (10, "7"), (3, "maj7")]])


# ---------- instruments ----------

def hertz(midi):
    return 440 * 2 ** ((midi - 69) / 12)


def tone(kind, midi, seconds):
    """One note, as loud as 1."""
    t = np.arange(int(seconds * RATE)) / RATE
    f = hertz(midi)
    if kind == "keys":  # electric piano
        bend = 0.9 * np.exp(-3.5 * t) * np.sin(2 * np.pi * f * t)
        y = np.sin(2 * np.pi * f * t + bend) + 0.35 * np.exp(-3 * t) * np.sin(4 * np.pi * f * t)
        y += 0.12 * np.exp(-6 * t) * np.sin(8 * np.pi * f * t)  # the bell in the attack
        y *= np.exp(-1.3 * t)
        attack, release = 0.006, 0.12
    elif kind == "pad":
        y = sum(np.sin(2 * np.pi * f * k * (1 + d) * t + k + 900 * d) / k ** 1.6
                for k in range(1, 6) for d in (-0.0018, 0, 0.0018))
        attack, release = 0.35 * seconds, 0.35 * seconds
    elif kind == "strings":  # short bowed notes
        y = sum(np.sin(2 * np.pi * f * k * t) / k ** 1.2 for k in range(1, 8))
        y *= np.exp(-3 * t)
        attack, release = 0.03, 0.08
    elif kind == "pluck":
        y = sum(np.sin(2 * np.pi * f * k * t) * np.exp(-(2.5 + 1.5 * k) * t) / k
                for k in range(1, 8))
        attack, release = 0.003, 0.05
    else:  # bass
        y = (np.sin(2 * np.pi * f * t) + 0.4 * np.sin(4 * np.pi * f * t)
             + 0.15 * np.sin(6 * np.pi * f * t)) * np.exp(-0.9 * t)
        attack, release = 0.01, 0.06
    y = y * np.minimum(1, t / attack) * np.minimum(1, (seconds - t) / release)
    return y / np.abs(y).max()


def drum(kind, rng):
    seconds = {"kick": 0.35, "snare": 0.22, "clap": 0.2, "hat": 0.06, "boom": 1.4}[kind]
    t = np.arange(int(seconds * RATE)) / RATE
    hiss = np.diff(rng.standard_normal(len(t) + 1))
    if kind in ("kick", "boom"):
        low, drop, fade = (48, 25, 11) if kind == "kick" else (42, 12, 3.2)
        y = np.sin(2 * np.pi * (low * t + 70 / drop * (1 - np.exp(-drop * t)))) * np.exp(-fade * t)
    elif kind == "snare":
        y = 0.6 * hiss * np.exp(-22 * t) + 0.7 * np.sin(2 * np.pi * 185 * t) * np.exp(-28 * t)
    elif kind == "clap":
        y = hiss * sum(np.exp(-45 * np.abs(t - d)) * (t >= d) for d in (0, 0.011, 0.024))
    else:
        y = np.diff(hiss, append=0) * np.exp(-70 * t)
    y = y * np.minimum(1, t / 0.001) * np.minimum(1, (seconds - t) / 0.01)
    return y / np.abs(y).max()


# ---------- composing ----------

def voicing(root, chord, low):
    """The chord's notes, each moved into the octave that starts at low."""
    return sorted(low + (root + step - low) % 12 for step in CHORDS[chord])


def compose(mood, version, seconds, style=None, hook=False):
    """A piece of exactly this length that starts at once and ends on its home chord.

    style is a feel measured from a reference by vibe.py. hook opens with everything playing.
    """
    m, rng = MOODS[mood], np.random.default_rng([version, *map(ord, mood)])
    if style:
        m = m | {"bpm": style["bpm"], "bright": 16000} | (MINOR if style["minor"] else {})
        rng = np.random.default_rng([version, *map(ord, style["name"])])
    loop = m["loops"][(version - 1) % len(m["loops"])]
    key = m["key"] + [0, 2, -2, 3, -3][(version - 1) // len(m["loops"]) % 5]
    late = 4 * style["swing"] - 2 if style else 0.5  # sixteenths the second hi-hat waits
    # Nudge the tempo so the last bar ends with the video.
    bars = max(1, round(seconds * m["bpm"] / 240))
    bar = seconds / bars
    step = bar / 16
    n = int(seconds * RATE)
    tail = 3 * RATE
    dry, wet = np.zeros((n + tail, 2)), np.zeros((n + tail, 2))
    made, kit = {}, {k: drum(k, rng) for k in ("kick", "snare", "clap", "hat", "boom")}

    def put(sound, at, gain, pan=0.0, echo=0.0, part=2):
        if style:  # parts step back and return as full or empty as in the reference
            flow = style["flow"][min(int(at / bar + 0.01), bars - 1) // 4 % len(style["flow"])]
            # With a hook it never sinks far.
            gain *= 10 ** (flow[part] / (40 if hook else 20))
        begin = max(0, int(at * RATE))
        cut = sound[:max(0, n + tail - begin)]
        sides = np.array([np.cos((pan + 1) * np.pi / 4), np.sin((pan + 1) * np.pi / 4)])
        block = cut[:, None] * sides * gain
        dry[begin:begin + len(cut)] += block
        if echo:
            wet[begin:begin + len(cut)] += block * echo

    def play(kind, midi, at, length, gain, pan=0.0, echo=0.0):
        length = round(length, 3)
        if (kind, midi, length) not in made:
            made[kind, midi, length] = tone(kind, midi, length)
        # Small differences in time and force, as a person would play it.
        put(made[kind, midi, length], at + rng.normal(0, 0.004),
            gain * rng.uniform(0.85, 1.05), pan, echo, 0 if kind == "bass" else 1)

    # A short tune that comes back, with room in it, instead of notes that wander.
    spots = sorted(rng.choice([0, 3, 4, 6, 8, 10, 11, 14, 16, 19, 22, 24], 6, replace=False))
    walk = np.clip(np.cumsum(rng.integers(-2, 3, 6)) + 2, 0, 6)
    scale = [12 * octave + s for octave in (0, 1) for s in m["scale"]]
    tune = [(spot, scale[w]) for spot, w in zip(spots, walk)]
    kicks = (0, 7, 10)
    if style:
        kicks = [(0, 7, 10), (0, 6, 8), (0, 8, 11), (0, 3, 10), (0, 8, 14)][rng.integers(5)]

    for b in range(bars):
        last = b == bars - 1
        home = (0, "m" if mood == "cinematic" else "m9" if style and style["minor"]
                else "maj9")
        root, chord = home if last and bars > 1 else loop[b % len(loop)]
        at, notes = b * bar, voicing(key + root, chord, key + 2)
        low = key + root - 12 - (12 if root > 6 else 0)
        rest = last or (b % 8 == 7)  # the drums breathe now and then
        if mood == "lofi":
            for start, length in ((0, 7), (7, 8)) if not last else ((0, 16),):
                for i, note in enumerate(notes):
                    play("keys", note, at + step * start + 0.012 * i, step * length * 1.1,
                         0.2, (-0.3, 0.1, -0.1, 0.3)[i], 0.35)
            for start, length in ((0, 6), (10, 5)):
                play("bass", low, at + step * start, step * length, 0.26)
            if (b > 0 or hook) and not rest:
                for s in kicks:
                    put(kit["kick"], at + step * s, 0.36)
                for s in (4, 12):
                    put(kit["snare"], at + step * s + 0.012, 0.2, 0.05, 0.25)
                for s in range(0, 16, 2):  # swung: every second one comes late
                    put(kit["hat"], at + step * (s + (late if s % 4 else 0)),
                        rng.uniform(0.07, 0.12), 0.25)
        elif mood == "calm":
            for i, note in enumerate(notes):
                play("pad", note, at - 0.1 * bar, bar * 1.35, 0.11, (-0.6, -0.2, 0.2, 0.6)[i], 0.6)
            play("bass", low, at, bar * 0.95, 0.22)
            for i, s in enumerate((0, 4, 6, 10) if not last else (0, 2, 4, 6)):
                play("keys", notes[i] + 12, at + step * s, step * 8, 0.13, 0.5 - i / 3, 0.7)
        elif mood == "upbeat":
            for s in (0, 3, 6, 10, 12) if not last else (0,):
                for i, note in enumerate(notes):
                    play("pluck", note + 12, at + step * s, step * (5 if not last else 14), 0.15,
                         (-0.5, -0.2, 0.2, 0.5)[i], 0.25)
            for s in (0, 3, 6, 10, 14) if not last else (0,):
                play("bass", low + 12 * (s == 14), at + step * s, step * 2.6, 0.2)
            if not last:
                for s in (0, 4, 8, 12):
                    put(kit["kick"], at + step * s, 0.36)
                for s in (4, 12) if not rest else (4, 12, 14, 15):
                    put(kit["clap"], at + step * s, 0.16, 0, 0.3)
                for s in range(2, 16, 4):
                    put(kit["hat"], at + step * s, 0.1, 0.3)
        else:  # cinematic: grows from a pulse into the full sound
            grow = min(1, (b + 1) / max(1, bars - 1)) ** 0.8
            grow = max(grow, 0.6) if hook else grow
            for i, note in enumerate(notes):
                play("pad", note, at - 0.05 * bar, bar * 1.25, 0.07 + 0.09 * grow,
                     (-0.7, -0.2, 0.2, 0.7)[i], 0.7)
            play("bass", low, at, bar, 0.2 + 0.2 * grow)
            for s in range(0, 16, 2) if not last else ():
                play("strings", notes[(0, 2, 1, 2)[s // 2 % 4]] + 12 * (s % 8 == 6),
                     at + step * s, step * 2.2, (0.08 + 0.1 * grow) * (1.3 if s % 8 == 0 else 1),
                     0.35, 0.5)
            if b % 2 == 0 or grow > 0.6 or last:
                put(kit["boom"], at, 0.3 + 0.35 * grow, 0, 0.3)
        # The tune plays in half of every four bars: the second, or the first with a hook.
        half = b % 4 - (0 if hook else 2)
        if half in (0, 1) and not last and mood != "cinematic":
            for spot, note in tune:
                if spot // 16 == half:
                    if hook and b < 2:  # the opening says it an octave higher as well
                        play("pluck", key + 24 + note, at + step * (spot % 16), step * 4,
                             0.12, -0.25, 0.6)
                    play("keys" if mood != "upbeat" else "pluck", key + 12 + note,
                         at + step * (spot % 16), step * 5,
                         0.24 if hook and b < 2 else 0.15, 0.2, 0.6)

    if hook:
        put(kit["boom"], 0, 0.5, 0, 0.2)

    # Room: an echo tail that differs left and right.
    t = np.arange(int(1.8 * RATE)) / RATE
    room = rng.standard_normal((len(t), 2)) * np.exp(-3.6 * t)[:, None]
    size = 2 ** int(np.ceil(np.log2(len(wet) + len(room))))
    echo = np.fft.irfft(np.fft.rfft(wet, size, 0) * np.fft.rfft(room, size, 0), size, 0)
    out = dry + 0.02 * echo[:len(dry)]
    # Tone: no rumble, a soft top, and a dip where speech is easiest to understand.
    f = np.fft.rfftfreq(size, 1 / RATE) + 1e-9
    dip = 1 - 0.4 * np.exp(-0.5 * (np.log2(f / 2500) / 0.7) ** 2)
    shape = dip / np.sqrt(1 + (35 / f) ** 6) / np.sqrt(1 + (f / m["bright"]) ** 4)
    if style:  # as dark or bright as the reference
        centres = np.sqrt(np.array(vibe.EDGES[:-1]) * vibe.EDGES[1:])
        change = np.clip(np.array(style["tone"]) - vibe.tone(out[:n]), -14, 14)
        shape *= 10 ** (np.interp(np.log(f), np.log(centres), change) / 20)
    out = np.fft.irfft(np.fft.rfft(out, size, 0) * shape[:, None], size, 0)[:n]
    out = np.tanh(1.6 * out / np.abs(out).max())
    return 0.8 * out / np.abs(out).max()


# ---------- choosing and fitting ----------

def styles(creator):
    return {f.stem: f for folder in reversed(sounds.folders(creator, "music"))
            for f in sorted(folder.glob("[!.]*.json"))}


def recipe(name, creator):
    """What compose needs for a mood or a learned feel: (mood, version, style), or None."""
    m = re.fullmatch(r"(.+?)(?:-([1-9]\d{0,2}))?", name.lower())
    learned = styles(creator)
    if m[1] in learned:
        style = json.loads(learned[m[1]].read_text()) | {"name": m[1]}
        return style["mood"], int(m[2] or 1), style
    return (m[1], int(m[2] or 1), None) if m[1] in MOODS else None


def new_music(name, creator, seconds, hook=False):
    mood, version, style = recipe(name, creator)
    return compose(mood, version, seconds, style, hook)


def source(name, creator):
    """The user's file, or None when the music is made here."""
    if f := sounds.find(name, creator, "music"):
        return f
    if recipe(name, creator):
        return None
    sys.exit(f"No music called '{name}'. Put a file in resources/music/, or use: "
             f"{', '.join([*styles(creator), *MOODS])}, none")


def join(a, b, seconds=1.0):
    """b after a, blended so the repeat cannot be heard as a cut."""
    k = min(int(seconds * RATE), len(a) // 4, len(b) // 4)
    p = np.linspace(0, np.pi / 2, k)[:, None]
    return np.concatenate([a[:-k], a[-k:] * np.cos(p) + b[:k] * np.sin(p), b[k:]])


def song(name, creator, seconds, start=0.0, hook=False):
    """Stereo music of exactly this length."""
    if f := source(name, creator):
        one = sounds.read(f, 3600, channels=2)[int(start * RATE):]
        if len(one) < RATE:
            sys.exit(f"music.start is past the end of {f.name}")
    else:
        one = new_music(name, creator, min(seconds, LONGEST), hook)
    n, out = int(seconds * RATE), one
    while len(out) < n:
        out = join(out, one)
    return out[:n]


def speech(voice, rate, words=()):
    """Per 50 ms: is somebody speaking? Short gaps between words count as speech.

    words are (start, end) from the transcript: a softly said line is too quiet to find by level.
    """
    levels = sounds.power(voice, rate, 700)
    on = levels > auto_threshold(list(levels))
    said = np.zeros(len(on), bool)
    for a, b in words:
        said[int(a * 20):int(np.ceil(b * 20))] = True
    for value, shortest in ((True, 3), (False, round(PAUSE * 20))):  # drop clicks, fill gaps
        edges = np.flatnonzero(np.diff(np.r_[-1, on, -1].astype(int)))
        for a, b in zip(edges, edges[1:]):
            if on[a] == value and b - a < shortest and (value or (a > 0 and b < len(on))):
                on[a:b] = not value
        if value:
            on |= said
    return on


def bed(song_, voice, voice_rate, style, words=()):
    """The music at its place under the voice."""
    usual = np.percentile(sounds.power(voice, voice_rate), 75)
    own = np.percentile(sounds.power(song_.mean(1), RATE), 75)
    gain = np.full(len(song_), usual + style["level"] - own)
    if style["duck"]:
        # Already low 0.15 s before the first word.
        near = np.convolve(speech(voice, voice_rate, words), np.ones(7), "same") > 0
        lift = np.where(near, 0.0, style["rise"])
        lift = np.convolve(np.pad(lift, 5, "edge"), np.ones(11) / 11, "valid")  # 0.5 s slopes
        gain += np.interp(np.arange(len(song_)) / RATE, (np.arange(len(lift)) + 0.5) / 20, lift)
    if style["hook"]:  # 3 dB more at the start, back to normal between 2 and 4 seconds
        gain += np.interp(np.arange(len(song_)) / RATE, (2, 4), (3, 0))
    out = song_ * 10 ** (gain / 20)[:, None]
    fade_in = 0.01 if style["hook"] else style["fade_in"]
    for seconds, side in ((fade_in, out), (style["fade_out"], out[::-1])):
        k = min(int(seconds * RATE), len(out))
        side[:k] *= np.linspace(0, 1, k)[:, None]
    return out


def learn(path, name, mood, creator, scale, double):
    """Save the feel of a track, then check that new music from it stays original."""
    if not re.fullmatch(r"[a-z][a-z0-9-]*[a-z]", name) or name in MOODS:
        sys.exit("--as needs a new name in small letters that ends in a letter, such as lofi-90s")
    folder = sounds.folders(creator, "music")[0]
    if name in styles(creator) or sounds.find(name, creator, "music"):
        sys.exit(f"'{name}' already exists")
    style = {"mood": mood, **vibe.measure(path)}
    if scale:
        style["minor"] = scale == "minor"
    if double:  # same stretches of time, counted twice as fast
        style["bpm"] *= 2
        style["flow"] = [parts for parts in style["flow"] for _ in range(2)]
    folder.mkdir(parents=True, exist_ok=True)
    (folder / f"{name}.json").write_text(json.dumps(style) + "\n")
    print(f"learned {name}: {style['bpm']} bpm, {'minor' if style['minor'] else 'major'}"
          f"{'' if scale else ' (a guess, set it with --scale)'}, "
          f"swing {style['swing']}, {len(style['flow'])} stretches")

    def alike(made, bpm):
        # compose nudges the tempo so that whole bars fit
        return vibe.closeness(made, path, 60 / (4 * max(1, round(60 * bpm / 240))),
                              60 / style["bpm"])
    # Simple songs resemble everything a little, so each reference gets its own yardstick.
    usual = max(alike(compose(m, 1, 60), MOODS[m]["bpm"]) for m in MOODS)
    print(f"  unrelated music is up to {usual:.2f} like the reference, a copy is close to 1")
    for version in (1, 2, 3):
        same = alike(compose(mood, version, 60, style | {"name": name}), style["bpm"])
        print(f"  {name}-{version}: {same:.2f} like the reference"
              + (" <- too close, use another version" if same > usual + 0.1 else ""))


def main():
    p = argparse.ArgumentParser(description=__doc__,
                                formatter_class=argparse.RawDescriptionHelpFormatter)
    p.add_argument("command", nargs="?", choices=["list", "make", "like"], default="list")
    p.add_argument("name", nargs="?")
    p.add_argument("--creator", help="use or save in this creator's own folder")
    p.add_argument("--everyone", action="store_true", help="save in the shared folder")
    p.add_argument("--as", dest="new", help="name for a learned feel")
    p.add_argument("--mood", choices=MOODS, default="lofi", help="instruments to play it with")
    p.add_argument("--scale", choices=["major", "minor"], help="when the guess sounds wrong")
    p.add_argument("--double", action="store_true",
                   help="count the track twice as fast, when an energetic song measures slow")
    p.add_argument("--length", type=float, default=60, help=f"seconds, 5 to {LONGEST}")
    args = p.parse_args()
    if args.creator is None:
        args.creator = "" if args.everyone else paths.PERSON
    if args.creator and not paths.creator(args.creator).is_dir():
        p.error(f"no creator called {args.creator}")
    if args.command == "list":
        for f in sounds.files(args.creator, "music"):
            print(f"{f.stem:30} {paths.shown(f)}")
        for name, f in styles(args.creator).items():
            print(f"{name:30} made here in a learned feel, also {name}-2 and so on")
        for name in MOODS:
            print(f"{name:30} made here, also {name}-2, {name}-3 and so on")
        return
    if bool(args.creator) == args.everyone:
        p.error("say who it is for: or --everyone")
    if args.command == "like":
        if not args.name or not Path(args.name).is_file() or not args.new:
            p.error("like needs a track and a name: like song.mp3 --as lofi-90s")
        return learn(args.name, args.new, args.mood, args.creator, args.scale,
                     args.double)
    if not args.name or not recipe(args.name, args.creator):
        p.error(f"make which? {', '.join([*styles(args.creator), *MOODS])}, "
                "with a number for another version")
    if not 5 <= args.length <= LONGEST:
        p.error(f"length is 5 to {LONGEST} seconds")
    path = sounds.folders(args.creator, "music")[0] / f"{args.name.lower()}.mp3"
    if path.exists():
        p.error(f"{paths.shown(path)} already exists")
    sounds.write_mp3(path, new_music(args.name, args.creator, args.length))
    print(f"saved {paths.shown(path)}")


if __name__ == "__main__":
    main()
