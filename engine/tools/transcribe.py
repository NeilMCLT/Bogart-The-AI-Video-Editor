#!/usr/bin/env python3
"""Transcribe a video on this Mac with a start and end time for every word.

engine/run transcribe "Videos/My video/raw/clip.mp4" [--language tl] [--start 5 --end 8] [-o words.json]
"""
import argparse
import json
import os
import subprocess
import sys
from pathlib import Path

import jobs
from paths import LANGUAGE, ROOT

MODEL = ROOT / "models/whisper-large-v3-turbo"
os.environ["HF_HUB_OFFLINE"] = "1"  # the model is local, never reach for the network


def load_audio(src):
    import numpy as np
    raw = subprocess.run([str(ROOT / "bin/ffmpeg"), "-v", "error", "-i", str(src),
                          "-map", "0:a:0", "-af", "aresample=16000:async=1:first_pts=0",
                          "-ac", "1", "-f", "s16le", "-"], capture_output=True, check=True).stdout
    return np.frombuffer(raw, np.int16).astype(np.float32) / 32768


def transcribe(audio, language="tl"):
    """Words with start, end (seconds) and confidence. language: tl, en, or auto."""
    import mlx_whisper
    result = mlx_whisper.transcribe(
        audio, path_or_hf_repo=str(MODEL), word_timestamps=True,
        language=None if language == "auto" else language, condition_on_previous_text=False)
    return [{"word": w["word"].strip(), "start": round(float(w["start"]), 2),
             "end": round(float(w["end"]), 2), "confidence": round(float(w["probability"]), 2)}
            for s in result["segments"] for w in s.get("words", []) if w["word"].strip()]


def main():
    p = argparse.ArgumentParser(description=__doc__,
                                formatter_class=argparse.RawDescriptionHelpFormatter)
    p.add_argument("source", type=Path)
    p.add_argument("--language", default=LANGUAGE,
                   help=f"tl (Tagalog/Taglish), en or auto, default {LANGUAGE}")
    p.add_argument("--start", type=float, default=0, help="only from this second")
    p.add_argument("--end", type=float, help="only up to this second")
    p.add_argument("-o", "--output", type=Path, help="save as JSON")
    args = p.parse_args()
    if not args.source.is_file():
        sys.exit(f"No such file: {args.source}")
    audio = load_audio(args.source)
    words = transcribe(audio[int(args.start * 16000):args.end and int(args.end * 16000)],
                       args.language)
    for w in words:
        w["start"], w["end"] = (round(w[k] + args.start, 2) for k in ("start", "end"))
        print(f"{w['start']:8.2f} {w['end']:8.2f}  {w['confidence']:.2f}  {w['word']}")
    if args.output:
        args.output.write_text(json.dumps(words, ensure_ascii=False, indent=1))


if __name__ == "__main__":
    jobs.run(main)
