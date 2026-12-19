#!/usr/bin/env python3
"""List the words said with the most force, to help choose what to emphasize.

engine/run stress <project>

Force is loudness against the words around it (in dB) plus how drawn out the word is. It only
hears the voice: what matters in the message is still the editor's call.
"""
import argparse
import json

import numpy as np

import paths
from transcribe import load_audio

RATE = 16000


def stressed(audio, captions):
    words = [(text, a, b) for c in captions if len(c["text"].split()) == len(c.get("times", []))
             for text, (a, b) in zip(c["text"].split(), c["times"])]
    # Cut the low rumble of cars and wind; most of the voice's force is above it.
    spectrum = np.fft.rfft(audio)
    freq = np.fft.rfftfreq(len(audio), 1 / RATE)
    spectrum[(freq < 300) | (freq > 4000)] = 0
    power = np.fft.irfft(spectrum, len(audio)) ** 2

    def level(a, b):
        frames = power[int(a * RATE):max(int(b * RATE), int(a * RATE) + 800)]
        parts = [p.mean() for p in np.array_split(frames, max(1, len(frames) // 800))]
        return 10 * np.log10(np.percentile(parts, 80) + 1e-12)  # ignores silence inside a word

    levels = np.array([level(a, b) for _, a, b in words])
    pace = np.array([(b - a) / (len(t) + 2) for t, a, b in words])
    out = []
    for i, (text, a, b) in enumerate(words):
        near = [j for j in range(len(words)) if j != i and abs(words[j][1] - a) < 4]
        if near:
            louder = levels[i] - np.median(levels[near])
            longer = min(pace[i] / np.median(pace[near]), 3)
            out.append((louder + 3 * np.log2(max(longer, 0.25)), text, a, louder, longer))
    return sorted(out, reverse=True)


if __name__ == "__main__":
    p = argparse.ArgumentParser(description=__doc__,
                                formatter_class=argparse.RawDescriptionHelpFormatter)
    p.add_argument("project")
    args = p.parse_args()
    path = paths.project(args.project) / "project.json"
    if not path.is_file():
        p.error(f"no project called {args.project}")
    project = json.loads(path.read_text(encoding="utf-8"))
    if not project["captions"]:
        p.error("this project has no captions yet, run edit.py --plan first")
    for _, text, at, louder, longer in stressed(load_audio(paths.HOME / project["source"]),
                                                project["captions"])[:15]:
        print(f"{at:7.2f}  {text:18} {louder:+5.1f} dB  {longer:.1f}x as long")
