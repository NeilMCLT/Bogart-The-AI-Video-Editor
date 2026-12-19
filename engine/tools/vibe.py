"""Measure the feel of a reference track, so new music can have the same feel.

Only general numbers are kept: tempo, major or minor, swing, tone, and how full each stretch
is. Its melody, chords and sound are never stored. `closeness` checks that a new piece did not
end up sharing them by accident. Used by music.py.
"""
import numpy as np

import sounds
from sounds import RATE

EDGES = [30, 80, 150, 300, 600, 1200, 2500, 5000, 10000, 18000]  # octaves used for the tone
MAJOR = [6.35, 2.23, 3.48, 2.33, 4.38, 4.09, 2.52, 5.19, 2.39, 3.66, 2.29, 2.88]
MINOR = [6.33, 2.68, 3.52, 5.38, 2.6, 3.53, 2.54, 4.75, 3.98, 2.69, 3.34, 3.17]


def spectra(mono, size, hop):
    window = np.hanning(size)
    out = [np.abs(np.fft.rfft(mono[i:i + size] * window))
           for i in range(0, len(mono) - size, hop)]
    return np.array(out, np.float32), np.fft.rfftfreq(size, 1 / RATE)


def hits(power, freqs, low, high):
    """How suddenly a range gets louder, per frame: peaks where something is struck."""
    level = np.log1p(30 * np.sqrt((power[:, (freqs >= low) & (freqs < high)] ** 2).sum(1)))
    return np.r_[0, np.maximum(0, np.diff(level))]


def fold(values, period, parts):
    """The average beat (or bar), split into parts."""
    place = (np.arange(len(values)) / period % 1 * parts).astype(int)
    return np.bincount(place, values, parts) / np.maximum(1, np.bincount(place, minlength=parts))


def tempo(strike, rate):
    n = len(strike)
    strike = strike - np.convolve(strike, np.ones(rate) / rate, "same")
    repeat = np.fft.irfft(np.abs(np.fft.rfft(strike, 2 * n)) ** 2)[:n]
    speeds = np.arange(60, 140, 0.1)
    score = [sum(np.interp(60 * rate / b * k, np.arange(n), repeat) for k in (1, 2, 4, 8, 16))
             for b in speeds]
    near = speeds[int(np.argmax(score))]
    fine = np.arange(near - 0.4, near + 0.4, 0.01)
    return fine[int(np.argmax([fold(strike, 60 * rate / b, 48).var() for b in fine]))]


def tone(sound):
    """Energy per octave in dB, against the whole."""
    energy = np.abs(np.fft.rfft(sound.mean(1))) ** 2
    freqs = np.fft.rfftfreq(len(sound), 1 / RATE)
    bands = np.array([energy[(freqs >= a) & (freqs < b)].sum() for a, b in zip(EDGES, EDGES[1:])])
    return 10 * np.log10(bands / bands.sum() + 1e-9)


def notes(mono, step):
    """How strong each of the 12 notes is, per step seconds."""
    power, freqs = spectra(mono, 16384, max(1, int(step * RATE)))
    use = (freqs > 110) & (freqs < 2000)
    note = np.round(12 * np.log2(freqs[use] / 440) + 69).astype(int) % 12
    out = np.array([np.bincount(note, row[use] ** 2, 12) for row in power])
    return out / (out.sum(1, keepdims=True) + 1e-9)


def is_minor(mono):
    """A guess: a major key and its relative minor share all their notes."""
    usual = notes(mono, 0.25).mean(0)
    fit = [max(np.corrcoef(np.roll(shape, i), usual)[0, 1] for i in range(12))
           for shape in (MAJOR, MINOR)]
    return bool(fit[1] > fit[0])


def measure(path):
    sound = sounds.read(path, 600, channels=2)
    if len(sound) < 20 * RATE:
        raise SystemExit("The reference needs at least 20 seconds of music")
    mono, rate = sound.mean(1), 200
    power, freqs = spectra(mono, 1024, RATE // rate)
    low, snap, air = (hits(power, freqs, *r) for r in ((30, 130), (1500, 5000), (7000, 16000)))
    bpm = tempo(low + snap + air, rate)
    beat = 60 / bpm
    on_beat = fold(low + snap, beat * rate, 48)
    start = np.argmax(on_beat) / 48 * beat
    # Where the hi-hat between two beats falls: 0.5 is straight, 0.67 is full swing.
    hat = np.roll(fold(air, beat * rate, 48), -round(start / beat * 48))
    swing = (18 + np.argmax(hat[18:36])) / 48

    group, flow = 16 * beat, []
    slow, freqs = spectra(mono, 4096, RATE // 20)
    for a, b in ((40, 150), (250, 1200), (2500, 12000)):
        level = 10 * np.log10((slow[:, (freqs >= a) & (freqs < b)] ** 2).sum(1) + 1e-9)
        edges = np.arange(start, len(level) / 20 - 0.9 * group, group)
        part = np.array([np.percentile(level[int(t * 20):int((t + group) * 20)], 80)
                         for t in edges])
        flow.append(np.clip(part - part.max(), -9, 0).round())
    return {"bpm": round(float(bpm)), "minor": is_minor(mono),
            "swing": round(float(np.clip(swing, 0.5, 0.67)), 2),
            "tone": [round(float(v), 1) for v in tone(sound)],
            "flow": [[int(v) for v in parts] for parts in zip(*flow)]}


def closeness(sound, path, beat, other_beat):
    """How alike the notes are at the most alike 4 bars, in any key: 0 unrelated, 1 the same."""
    def pattern(mono, step):
        rows = notes(mono, step / 2)  # every half beat
        rows = rows - rows.mean(1, keepdims=True)
        return rows / (np.linalg.norm(rows, axis=1, keepdims=True) + 1e-9)
    a = pattern(sound.mean(1), beat)
    b = pattern(sounds.read(path, 600, channels=2).mean(1), other_beat)
    size, best = 32, 0.0
    for turn in range(12):
        match = np.roll(a, turn, 1) @ b.T
        total = np.zeros((len(a) + 1, len(b) + 1))
        for i in range(len(a)):  # running sums along the diagonals
            total[i + 1, 1:] = total[i, :-1] + match[i]
        if len(a) >= size and len(b) >= size:
            best = max(best, float((total[size:, size:] - total[:-size, :-size]).max()) / size)
    return best
