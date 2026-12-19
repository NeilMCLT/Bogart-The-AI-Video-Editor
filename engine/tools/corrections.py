#!/usr/bin/env python3
"""The user's caption corrections: what Whisper hears -> what was really said.

engine/run corrections                                   # list them
engine/run corrections add "good tulls" "good tools"
engine/run corrections remove "good tulls"

edit.py applies these whenever it writes new captions. Matching ignores capitals and
punctuation but is otherwise exact, so nothing else in the caption changes.
"""
import json
import re
import sys

from paths import CORRECTIONS

FILE = CORRECTIONS


def key(text):
    return tuple(k for k in (re.sub(r"[^\w'-]", "", w).lower() for w in text.split()) if k)


def load():
    return json.loads(FILE.read_text(encoding="utf-8")) if FILE.exists() else {}


def save(entries):
    FILE.parent.mkdir(exist_ok=True)
    FILE.write_text(json.dumps(dict(sorted(entries.items())), ensure_ascii=False, indent=1)
                    + "\n", encoding="utf-8")


def replace(span, correct):
    """Put the right words over the same stretch of time as the misheard ones."""
    new = correct.split()
    if span[0]["word"][:1].isupper():
        new[0] = new[0][:1].upper() + new[0][1:]
    new[-1] += re.search(r"[.,?!]*$", span[-1]["word"])[0]
    start, total = span[0]["start"], sum(map(len, new))
    length, done, out = span[-1]["end"] - start, 0, []
    for word in new:
        a, done = done, done + len(word)
        out.append({"word": word, "start": round(start + length * a / total, 2),
                    "end": round(start + length * done / total, 2), "confidence": 1.0})
    return out


def apply(words):
    """Return (corrected words, list of "heard -> correct" that were used)."""
    table = {key(heard): correct for heard, correct in load().items()}
    sizes = sorted({len(k) for k in table}, reverse=True)  # longest phrase wins
    keys = [" ".join(key(w["word"])) for w in words]
    out, used, i = [], [], 0
    while i < len(words):
        for n in sizes:
            if i + n <= len(words) and (correct := table.get(tuple(keys[i:i + n]))):
                span = words[i:i + n]
                out += replace(span, correct)
                used.append(f"{' '.join(w['word'] for w in span)} -> {correct}")
                i += n
                break
        else:
            out.append(words[i])
            i += 1
    return out, used


def main():
    entries, args = load(), sys.argv[1:]
    if not args:
        print("\n".join(f"{h} -> {c}" for h, c in entries.items()) or "No corrections yet.")
    elif args[0] == "add" and len(args) == 3 and key(args[1]) and args[2].strip():
        same = [h for h in entries if key(h) == key(args[1])]
        for h in same:
            print(f"replacing: {h} -> {entries.pop(h)}")
        entries[args[1]] = args[2].strip()
        save(entries)
        print(f"saved: {args[1]} -> {args[2].strip()}")
    elif args[0] == "remove" and len(args) == 2 and args[1] in entries:
        print(f"removed: {args[1]} -> {entries.pop(args[1])}")
        save(entries)
    else:
        sys.exit(__doc__)


if __name__ == "__main__":
    main()
