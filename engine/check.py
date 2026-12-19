#!/usr/bin/env python3
"""Make a small video from start to finish to prove the installation works, then remove it."""
import json
import shutil
import subprocess
import sys
import tempfile
from pathlib import Path

sys.dont_write_bytecode = True
sys.path.insert(0, str(Path(__file__).resolve().parent / "tools"))
import paths  # noqa: E402
from cut_dead_air import FFMPEG, probe  # noqa: E402

NAME = "install check"


def run(*command):
    done = subprocess.run([str(c) for c in command], capture_output=True, text=True)
    if done.returncode:
        sys.exit(f"The test failed:\n{(done.stderr or done.stdout)[-2000:]}")
    return done.stdout


def main():
    made = [paths.project(NAME), paths.HOME / "Videos" / NAME]
    for folder in made:
        if folder.exists():
            sys.exit(f"{folder} is in the way. Look inside, then remove or rename it.")
    try:
        with tempfile.TemporaryDirectory() as tmp:
            voice, raw = Path(tmp, "voice.aiff"), Path(tmp, "test.mp4")
            run("say", "-o", voice, "Welcome to the video editor. [[slnc 2500]] "
                "This long pause should be gone.")
            run(FFMPEG, "-v", "error", "-i", voice, "-f", "lavfi", "-i",
                "testsrc2=size=540x960:rate=30", "-map", "1:v", "-map", "0:a", "-shortest",
                "-pix_fmt", "yuv420p", raw)
            run(sys.executable, paths.ROOT / "tools/edit.py", raw, "--name", NAME,
                "--language", "en")
            before = probe(raw)[1]
            after = probe(paths.final(NAME) / f"{NAME}.mp4")[1]
            words = json.loads((paths.project(NAME) / "transcript.json").read_text())
        heard = json.dumps(words).lower()
        if before - after < 1.5 or "pause" not in heard or "video" not in heard:
            sys.exit(f"The test video came out wrong: {before:.1f}s became {after:.1f}s.")
    finally:
        for folder in made:
            shutil.rmtree(folder, ignore_errors=True)
    print(f"READY. Cutting, captions and rendering work ({before:.1f}s became {after:.1f}s).")


if __name__ == "__main__":
    main()
