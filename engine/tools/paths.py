"""Where everything lives. Every other tool asks here.

Installed copy:  Videos/<title>/raw, materials and final, and My Style/ are the user's.
                 engine/ holds the code, and the notes on each edit in engine/projects/.
Workspace:       the same parts side by side, with a folder per person in creators/.
"""
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
INSTALLED = ROOT.name == "engine"
HOME = ROOT.parent if INSTALLED else ROOT
PERSON = "me" if INSTALLED else ""  # whose taste and materials to use when nobody is named
LANGUAGE = "auto" if INSTALLED else "tl"


def creator(name):
    """One person's settings, taste and materials."""
    return HOME / "My Style" if INSTALLED and name == PERSON else ROOT / "creators" / name


CORRECTIONS = creator(PERSON) / "corrections.json" if INSTALLED \
    else ROOT / "knowledge/corrections.json"


def project(name):
    return ROOT / "projects" / name


def footage(name):
    return HOME / "Videos" / name / "raw" if INSTALLED else ROOT / "input"


def final(name):
    return HOME / "Videos" / name / "final" if INSTALLED else ROOT / "output" / name


def title(video):
    """The project a raw video belongs to: its folder in Videos/, or else its own name."""
    video = Path(video).resolve()
    if INSTALLED and video.is_relative_to(HOME / "Videos") and video.parent.name == "raw":
        return video.parent.parent.name
    return video.stem


def is_raw(path):
    """Raw footage is never written to."""
    path = Path(path).resolve()
    if not INSTALLED:
        return path.is_relative_to(ROOT / "input")
    return path.is_relative_to(HOME / "Videos") and "raw" in path.relative_to(HOME).parts[:3]


def shown(path):
    """A short name for messages."""
    path = Path(path)
    return path.relative_to(HOME) if path.is_relative_to(HOME) else path
