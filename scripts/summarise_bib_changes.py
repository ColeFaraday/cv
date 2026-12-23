#!/usr/bin/env python3
"""Print a Markdown summary of the differences between two .bib files.

Usage: summarise_bib_changes.py OLD.bib NEW.bib

Prints nothing if only citation counts, field order or the header differ.
Exits non-zero if an entry in OLD is missing from NEW.
"""
import sys

import bibtexparser
from bibtexparser.bparser import BibTexParser

IGNORED = {"citation_count"}


def load(path):
    with open(path, encoding="utf-8") as f:
        db = bibtexparser.load(f, parser=BibTexParser())
    return {entry["ID"]: entry for entry in db.entries}


def main():
    old, new = load(sys.argv[1]), load(sys.argv[2])

    lost = sorted(old.keys() - new.keys())
    if lost:
        sys.exit(f"Entries would be lost: {', '.join(lost)}")

    lines = []
    for key in sorted(new.keys() - old.keys()):
        entry = new[key]
        lines += [f"### New: `{key}`", "", entry.get("title", "(no title)"), ""]
        if "eprint" in entry:
            lines += [f"https://arxiv.org/abs/{entry['eprint']}", ""]
        lines += ["- [ ] Add `abbr`, `preview`, `pdf` or `selected` if wanted", ""]

    for key in sorted(old.keys() & new.keys()):
        before, after = old[key], new[key]
        fields = [
            f for f in sorted(before.keys() | after.keys())
            if f not in IGNORED and before.get(f) != after.get(f)
        ]
        if fields:
            lines += [f"### Updated: `{key}`", ""]
            for f in fields:
                lines.append(f"- **{f}**: {before.get(f, '(none)')} → {after.get(f, '(none)')}")
            lines.append("")

    if lines:
        print("\n".join(lines))


if __name__ == "__main__":
    main()
