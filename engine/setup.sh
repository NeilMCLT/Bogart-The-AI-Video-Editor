#!/bin/bash
# Installs everything the editor needs, inside this folder only. Safe to run again.
set -euo pipefail
cd "$(dirname "$0")"

FFMPEG_URL="https://github.com/eugeneware/ffmpeg-static/releases/download/b6.0/ffmpeg-darwin-arm64"
FFMPEG_SUM="a90e3db6a3fd35f6074b013f948b1aa45b31c6375489d39e572bea3f18336584"
FFPROBE_URL="https://github.com/eugeneware/ffmpeg-static/releases/download/b6.0/ffprobe-darwin-arm64"
FFPROBE_SUM="bb2db6f5d8cef919da12fbf592119a987202a8c060a886f3cab091f9cab90b64"
MODEL="whisper-large-v3-turbo"
MODEL_VERSION="a4aaeec0636e6fef84abdcbe3544cb2bf7e9f6fb"

stop() { echo "STOPPED: $1" >&2; exit 1; }
matches() { [ -f "$1" ] && [ "$(shasum -a 256 "$1" | cut -d' ' -f1)" = "$2" ]; }

[ "$(uname -s)" = Darwin ] && [ "$(uname -m)" = arm64 ] ||
  stop "this version needs a Mac with Apple silicon (M1 or newer)."

python=""
for name in python3.13 python3.12 python3.14 python3.15 python3.11 python3.10 python3; do
  if command -v "$name" >/dev/null &&
     "$name" -c 'import sys, venv, ensurepip; sys.exit(sys.version_info < (3, 10))' 2>/dev/null; then
    python="$name"; break
  fi
done
[ -n "$python" ] || stop "Python 3.10 or newer is needed. Install it from https://www.python.org/downloads/ and run this again."

if [ ! -f "models/$MODEL/weights.safetensors" ]; then
  free=$(df -k . | awk 'NR==2 {print int($4 / 1048576)}')
  [ "$free" -ge 6 ] || stop "6 GB of free space is needed here, there is $free GB."
fi

echo "1/5 Python libraries ($("$python" --version))"
[ -x .venv/bin/python ] || "$python" -m venv .venv
.venv/bin/python -m pip install --quiet --disable-pip-version-check -r requirements.txt

echo "2/5 FFmpeg"
mkdir -p bin
work="$(mktemp -d)"
trap 'rm -rf "$work"' EXIT
get() {  # name, address, checksum
  matches "bin/$1" "$3" && return
  curl --fail --location --silent --show-error --retry 3 -o "$work/$1" "$2"
  matches "$work/$1" "$3" || stop "the $1 download is not the expected file."
  chmod +x "$work/$1"
  mv "$work/$1" "bin/$1"
}
get ffmpeg "$FFMPEG_URL" "$FFMPEG_SUM"
get ffprobe "$FFPROBE_URL" "$FFPROBE_SUM"

echo "3/5 Speech model (1.6 GB the first time)"
if [ ! -f "models/$MODEL/weights.safetensors" ]; then
  .venv/bin/python -c "
from huggingface_hub import snapshot_download
snapshot_download('mlx-community/$MODEL', revision='$MODEL_VERSION', local_dir='models/$MODEL',
                  allow_patterns=['config.json', 'weights.safetensors'])"
fi

echo "4/5 Your folders"
style="../My Style"
mkdir -p ../Videos projects "$style/looks" "$style/styles"
for kind in music sfx broll images logos clips/time-cards clips/reactions clips/overlays clips/effects; do
  mkdir -p "$style/resources/$kind"
done
[ -f "$style/taste.md" ] || cp templates/taste.md "$style/taste.md"
[ -f "$style/styles/README.md" ] || cp templates/styles.md "$style/styles/README.md"
[ -f "$style/profile.json" ] || printf '{\n  "settings": {}\n}\n' > "$style/profile.json"

echo "5/5 Test: making a short video"
.venv/bin/python check.py
