"""Measure how much the camera itself moves, so a zoom is never added to shaky footage.

The picture is split into blocks and the shift of each block between frames is measured. A
speaker moves a few blocks; a hand-held camera moves nearly all of them together.
"""
import subprocess

import numpy as np

from cut_dead_air import FFMPEG

WIDTH, BLOCK, FPS = 320, 40, 10


def frames(src, start, seconds):
    """Small grey frames, with the height FFmpeg chose."""
    raw = subprocess.run([FFMPEG, "-v", "error", "-ss", f"{start:.3f}", "-t", f"{seconds:.3f}",
                          "-i", str(src), "-an", "-vf", f"fps={FPS},scale={WIDTH}:-2,format=gray",
                          "-f", "yuv4mpegpipe", "-"], capture_output=True, check=True).stdout
    head, _, body = raw.partition(b"\n")
    if not head:
        return np.zeros((0, 2, WIDTH), np.float32)
    height = next(int(x[1:]) for x in head.split() if x[:1] == b"H")
    size = WIDTH * height + 6  # every frame starts with "FRAME\n"
    whole = np.frombuffer(body[:len(body) // size * size], np.uint8).reshape(-1, size)
    return whole[:, 6:].reshape(-1, height, WIDTH).astype(np.float32)


def shifts(pictures):
    """Camera movement between frames, in percent of the frame's width."""
    n, height, _ = pictures.shape
    down, across = height // BLOCK, WIDTH // BLOCK
    blocks = (pictures[:, :down * BLOCK, :across * BLOCK]
              .reshape(n, down, BLOCK, across, BLOCK).swapaxes(2, 3)
              .reshape(n, -1, BLOCK, BLOCK))
    window = np.outer(np.hanning(BLOCK), np.hanning(BLOCK))
    blocks = (blocks - blocks.mean((2, 3), keepdims=True)) * window
    detail = blocks.std((2, 3))
    waves = np.fft.rfft2(blocks)
    cross = waves[1:] * waves[:-1].conj()
    match = np.fft.irfft2(cross / (np.abs(cross) + 1e-3 * np.abs(cross).max((2, 3), keepdims=True)
                                   + 1e-6), (BLOCK, BLOCK))
    peak = match.reshape(*match.shape[:2], -1).argmax(2)
    out = np.zeros((n - 1, 2))
    for t in range(n - 1):
        good = detail[t] > max(1.5, np.percentile(detail[t], 30))  # flat walls show no movement
        if good.sum() < 4:
            continue
        for axis, at in enumerate((peak[t] % BLOCK, peak[t] // BLOCK)):
            here = np.arange(len(at))
            line = match[t, here, peak[t] // BLOCK] if axis == 0 else \
                match[t, here, :, peak[t] % BLOCK]
            a, b, c = (line[here, (at + d) % BLOCK] for d in (-1, 0, 1))
            part = np.clip((a - c) / (2 * (a - 2 * b + c) - 1e-9), -0.5, 0.5)  # between pixels
            move = (at + BLOCK // 2) % BLOCK - BLOCK // 2 + part
            out[t, axis] = np.median(move[good])
    return out / WIDTH * 100


def shake(src, keep, longest=24):
    """Typical camera movement per second, in percent of the width, over the kept pieces."""
    pieces = [(a, b) for a, b in keep if b - a >= 0.5]
    share = min(1, longest / max(1e-9, sum(b - a for a, b in pieces)))
    speeds = []
    for a, b in pieces:
        pictures = frames(src, a, max(0.5, (b - a) * share))
        if len(pictures) > 2:
            speeds += list(np.hypot(*shifts(pictures).T) * FPS)
    return float(np.percentile(speeds, 70)) if speeds else 0.0
