#!/usr/bin/env python3
"""Sound effects for kinetic text and morphing shapes, kept quiet under the voice.

engine/run sounds                     # list every sound that can be used
engine/run sounds save thump            # keep a sound as MP3, for one person
engine/run sounds share thump-me       # copy that one to everybody
engine/run sounds make coin --from 900 --to 1900 --length 0.3      # a new one
engine/run sounds make sweep --everyone --shape swell --noise 1 --from 300 --to 4000

save and make need --creator or --everyone, so nothing changes for everybody by accident.

A sound is looked up by name: first the creator's resources/sfx, then the shared resources/sfx,
then the ones built in here. "pop" matches pop.wav, pop.mp3 and pop-soft.wav, so dropping in a
file with that name replaces the built-in sound everywhere. Other files are found by how their
name begins: "crickets" finds "crickets awkward silence.mp3".

In project.json, "sound" on an emphasis or a graphic picks another sound, or "none". Sounds for
any other moment go in "sounds": [{"at": 12.4, "sound": "ding"}], in seconds of the raw video.
A sound picked this way plays in full; add "length": 3 to stop it after 3 seconds.
"""
import argparse
import re
import subprocess
import sys
import wave

import numpy as np

import paths
from cut_dead_air import FFMPEG, ROOT

RATE = 48000
LONGEST = 2.0  # seconds, for the sounds that are added by themselves
FULL = 15.0    # seconds, for a sound somebody picked
APART = 0.12   # closer together than this sounds like a rattle
KINDS = {".wav", ".mp3", ".m4a", ".aac", ".aif", ".aiff", ".flac", ".ogg"}
# How loud each use is against the "level" setting (dB), and which wins when two collide.
USES = {"word": (-6, 1), "circle": (-2, 2), "morph": (-4, 3), "key": (0, 4), "extra": (0, 5)}
BUILT_IN = {
    "tick": dict(start=1500, stop=900, length=0.06),
    "pop": dict(start=340, stop=820, length=0.11),
    "thump": dict(start=230, stop=95, length=0.28, noise=0.12),
    "whoosh": dict(start=350, stop=3200, length=0.55, noise=1, shape="swell"),
    "ding": dict(start=1320, stop=1320, length=0.7),
    "riser": dict(start=220, stop=880, length=0.8, noise=0.4, shape="swell"),
}


# ---------- making sounds ----------

def synth(start, stop, length, noise=0.0, shape="hit"):
    """A tone gliding from start to stop Hz, mixed with noise (0 to 1) that follows the glide."""
    n = int(length * RATE)
    p = np.arange(n) / n
    glide = p if shape == "swell" else 1 - (1 - p) ** 3
    pitch = start * (stop / start) ** glide
    phase = 2 * np.pi * np.cumsum(pitch) / RATE
    tone = np.sin(phase) + 0.3 * np.sin(2 * phase) + 0.1 * np.sin(3 * phase)
    raw = np.random.default_rng(7).standard_normal(n)  # same noise every time
    low = band = 0.0
    air = np.empty(n)
    for i, f in enumerate(2 * np.sin(np.pi * np.minimum(pitch, 7000) / RATE)):
        low += f * band
        band += f * (raw[i] - low - 0.9 * band)
        air[i] = band
    air /= np.abs(air).max()
    envelope = (np.sin(np.pi * p ** 0.8) ** 2 if shape == "swell"
                else np.minimum(1, p * length / 0.003) * np.exp(-5 * p))
    return ((1 - noise) * tone / 1.4 + noise * air) * envelope * np.minimum(1, (1 - p) * 20)


def read(path, longest=LONGEST, channels=1):
    """Samples from -1 to 1. With 2 channels the result has a left and right column."""
    raw = subprocess.run([FFMPEG, "-v", "error", "-i", str(path), "-map", "0:a:0", "-t",
                          str(longest + 30), "-ac", str(channels), "-ar", str(RATE),
                          "-f", "f32le", "-"], capture_output=True)
    sound = np.frombuffer(raw.stdout, np.float32).astype(float)
    if raw.returncode or not len(sound) or np.abs(sound).max() < 1e-4:
        sys.exit(f"Could not read a sound from {path}")
    # Start on the sound itself, not on the silence many files open with.
    sound = sound.reshape(-1, channels)
    begin = np.argmax(np.abs(sound).max(1) > 0.05 * np.abs(sound).max())
    sound = sound[max(0, begin - RATE // 200):][:int(longest * RATE)].copy()
    fade = min(len(sound), RATE // 20)
    sound[-fade:] *= np.linspace(1, 0, fade)[:, None]
    return sound if channels > 1 else sound[:, 0]


def folders(creator, kind="sfx"):
    own = [paths.creator(creator) / "resources" / kind] if creator else []
    return [*own, ROOT / "resources" / kind]


def files(creator, kind="sfx"):
    return [f for folder in folders(creator, kind) if folder.is_dir()
            for f in sorted(folder.iterdir()) if f.suffix.lower() in KINDS and f.name[0] != "."]


def find(name, creator, kind="sfx"):
    """The file for a name: the creator's own first, an exact name before a longer one."""
    name = name.lower()
    # Built-in names are stricter, so "Pop song.mp3" does not quietly become the pop.
    begins = re.compile(re.escape(name) + ("-" if name in BUILT_IN else r"[^a-z0-9]"))
    for folder in folders(creator, kind):
        here = [f for f in files(creator, kind) if f.parent == folder]
        for f in [f for f in here if f.stem.lower() == name] + here:
            if f.stem.lower() == name or begins.match(f.stem.lower()):
                return f
    return None


def load(name, creator, longest=LONGEST):
    """The sound and where it came from."""
    if f := find(name, creator):
        return read(f, longest), str(paths.shown(f))
    if name in BUILT_IN:
        return synth(**BUILT_IN[name]), "built in"
    sys.exit(f"No sound called '{name}'. Put a file in resources/sfx/, make one with "
             f"tools/sounds.py make, or use: {', '.join(BUILT_IN)}")


# ---------- placing them ----------

def cues(lines, graphics, extras, settings):
    """Every sound as (time, sound name, use, pitch, longest), already thinned out."""
    found = []

    def longest(owner):
        seconds = owner.get("length", FULL)
        if not isinstance(seconds, (int, float)) or not 0.05 <= seconds <= FULL:
            sys.exit(f"A sound's length is 0.05 to {FULL:.0f} seconds, got {seconds}")
        return seconds
    for *_, big in lines:
        pick = big and big["item"].get("sound")
        if not big or pick == "none":
            continue
        from kinetic import plain
        key = plain(big["item"].get("key", big["words"][-1]["word"]))
        last = max(i for i, w in enumerate(big["words"]) if plain(w["word"]) == key)
        for i, w in enumerate(big["words"]):
            use = "key" if i == last else "word"
            picked = use == "key" and pick
            found.append((w["start"], picked or settings[use], use, 1,
                          longest(big["item"]) if picked else LONGEST))
    for g in graphics:
        if g.get("sound") != "none":
            found += [(item["at"], settings["circle"], "circle", 1 + 0.12 * i, LONGEST)
                      for i, item in enumerate(g["items"])]
            found.append((g["morph"], g.get("sound") or settings["morph"], "morph", 1,
                          longest(g) if g.get("sound") else LONGEST))
    found += [(x["at"], x["sound"], "extra", 1, longest(x)) for x in extras]
    out = []
    for cue in sorted((c for c in found if c[1] != "none"), key=lambda c: -USES[c[2]][1]):
        if all(abs(cue[0] - other[0]) >= APART for other in out):
            out.append(cue)
    return sorted(out)


def power(sound, rate, low=150):
    """Loudness of each 50 ms, ignoring bass that phones cannot play."""
    spectrum = np.fft.rfft(sound)
    spectrum[np.fft.rfftfreq(len(sound), 1 / rate) < low] = 0
    clear, size = np.fft.irfft(spectrum, len(sound)), rate // 20
    clear = np.pad(clear, (0, -len(clear) % size))
    return 10 * np.log10((clear.reshape(-1, size) ** 2).mean(1) + 1e-12)


def track(found, voice, voice_rate, length, creator, level):
    """One track with every effect, set against how loud the speaker is."""
    usual = np.percentile(power(voice, voice_rate), 75)
    out = np.zeros(int(length * RATE) + 1)
    for at, name, use, pitch, longest in found:
        sound = load(name, creator, longest)[0]
        if pitch != 1:
            sound = np.interp(np.arange(0, len(sound) - 1, pitch), np.arange(len(sound)), sound)
        # Follow the speaker up when they get loud, or the effect would vanish there.
        near = voice[max(0, int((at - 0.2) * voice_rate)):int((at + 0.4) * voice_rate)]
        loud = power(near, voice_rate).max() - 6 if len(near) else usual
        wanted = max(usual, loud) + level + USES[use][0]
        sound = sound * 10 ** ((wanted - power(sound, RATE).max()) / 20)
        begin = int(at * RATE)
        part = sound[:max(0, len(out) - begin)]
        out[begin:begin + len(part)] += part
    return np.clip(out, -0.9, 0.9)


def write_wav(path, sound, channels=1):
    """sound is mono, or has a left and right column."""
    if sound.ndim == 1:
        sound = np.repeat(sound[:, None], channels, 1)
    elif channels == 1:
        sound = sound.mean(1)
    with wave.open(str(path), "wb") as f:
        f.setparams((channels, 2, RATE, 0, "NONE", ""))
        f.writeframes((sound * 32767).astype("<i2").tobytes())


def write_mp3(path, sound):
    path.parent.mkdir(parents=True, exist_ok=True)
    sound = (0.7 * sound / np.abs(sound).max()).astype("<f4")
    subprocess.run([FFMPEG, "-v", "error", "-n", "-f", "f32le", "-ar", str(RATE), "-ac",
                    str(sound.ndim), "-i", "-", "-c:a", "libmp3lame", "-b:a", "192k", str(path)],
                   input=sound.tobytes(), check=True)


def report(path, creator):
    print(f"saved {paths.shown(path)}")
    who = f"{creator}'s videos" if creator else "everybody without their own version"
    for name in BUILT_IN:
        if find(name, creator) == path:
            print(f"from now on this is the '{name}' in {who}")


def main():
    p = argparse.ArgumentParser(description=__doc__,
                                formatter_class=argparse.RawDescriptionHelpFormatter)
    p.add_argument("command", nargs="?", choices=["list", "make", "save", "share"],
                   default="list")
    p.add_argument("name", nargs="?")
    p.add_argument("--creator", help="use or save in this creator's own folder")
    p.add_argument("--everyone", action="store_true", help="save in the shared folder")
    p.add_argument("--as", dest="new_name", help="name for the saved or shared copy")
    p.add_argument("--from", dest="start", type=float, default=400, help="pitch at the start, Hz")
    p.add_argument("--to", dest="stop", type=float, default=800, help="pitch at the end, Hz")
    p.add_argument("--length", type=float, default=0.15, help=f"seconds, up to {LONGEST}")
    p.add_argument("--noise", type=float, default=0, help="0 is a clean tone, 1 is only air")
    p.add_argument("--shape", choices=["hit", "swell"], default="hit")
    args = p.parse_args()
    if args.creator is None:
        args.creator = "" if args.everyone else paths.PERSON
    if args.creator and not paths.creator(args.creator).is_dir():
        p.error(f"no creator called {args.creator}")
    if args.command == "list":
        for f in files(args.creator):
            print(f"{f.stem:20} {paths.shown(f)}")
        for name in BUILT_IN:
            print(f"{name:20} built in")
        return
    if not args.name:
        p.error(f"which sound should I {args.command}?")
    if args.command == "share" and (not args.creator or args.everyone):
        p.error("share copies from --creator to everybody")
    if args.command != "share" and bool(args.creator) == args.everyone:
        p.error("say who it is for: or --everyone")

    owner = "" if args.command == "share" else args.creator
    if args.command == "make":
        if not (20 <= args.start <= 12000 and 20 <= args.stop <= 12000
                and 0.02 <= args.length <= LONGEST and 0 <= args.noise <= 1):
            p.error(f"pitch is 20 to 12000 Hz, length 0.02 to {LONGEST}, noise 0 to 1")
        sound = synth(args.start, args.stop, args.length, args.noise, args.shape)
        name = args.new_name or args.name
    else:
        source = find(args.name, args.creator)
        if args.command == "share" and (not source or source.parent != folders(args.creator)[0]):
            p.error(f"{args.creator} has no saved sound called {args.name}")
        sound = load(args.name, args.creator, FULL)[0]
        name = args.new_name or (source.stem if args.command == "share" else
                                 f"{args.name}-{args.creator}" if args.creator else args.name)
    if not name.replace("-", "").replace("_", "").replace(" ", "").isalnum():
        p.error("a sound's name takes letters, numbers, spaces and dashes")
    path = folders(owner)[0] / f"{name}.mp3"
    if any(f.parent == path.parent and f.stem.lower() == name.lower() for f in files(owner)):
        p.error(f"{paths.shown(path.parent)} already has a {name}, add --as another-name")
    write_mp3(path, sound)
    report(path, owner)


if __name__ == "__main__":
    main()
