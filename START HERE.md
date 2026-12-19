# Start here

Bogart is a video editor you talk to. You give Claude your footage, say what you want, and it makes the edit on your own Mac.

## What you need

- A Mac with Apple silicon (M1 or newer)
- [Claude Code](https://claude.com/claude-code), in the desktop app or the terminal
- About 6 GB of free space
- Python 3.10 or newer. Claude checks this and tells you if it is missing

## Install

Tell Claude Code:

> Install this for me: https://github.com/NeilMCLT/Bogart-The-AI-Video-Editor

It asks which folder to use, then does the rest. When it says READY, open that folder in Claude Code.

## Your first video

1. Say: **"New video called My first video"**
2. Put your footage in `Videos/My first video/raw/`. A script, logo or notes go in `materials/`.
3. Say what it is for and how it should feel: **"Edit this. It's a funny short for Reels."**
4. Watch it in `final/`, then say what to change. Claude remembers what you like for next time.

## The only two folders you need

| Folder | What it is |
|---|---|
| `Videos/` | one folder for each video: `raw`, `materials`, `final` |
| `My Style/` | what Claude has learned about your taste, plus your own music, sounds and logos |

`engine/` is the machinery. You never have to open it.

## What it can do

Cut dead air, write captions, highlight key words, add shapes, sound effects, music and logos, colour grade, zoom slowly, and join many clips into a skit.

## Good to know

- Your raw footage is never changed.
- Cutting, speech recognition and rendering happen on your Mac. Claude does see what it needs to make the edit, such as the transcript and some frames.
- Nothing in `Videos/` or `My Style/` goes to GitHub.
- To get a newer version, say **"Update the editor."** Your videos and style stay as they are.
