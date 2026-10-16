#!/usr/bin/env python3
"""Check local Markdown links and heading fragments without network access."""
from pathlib import Path
import re
import sys
from urllib.parse import unquote, urlsplit

ROOT = Path(__file__).resolve().parents[1]
IGNORED = {".git", "dist", "test-output", "__pycache__"}


def markdown_text(path):
    text = path.read_text(encoding="utf-8")
    return re.sub(r"^\s*(```|~~~).*?^\s*\1\s*$", "", text, flags=re.M | re.S)


def headings(path):
    counts, anchors = {}, set()
    for title in re.findall(r"^#{1,6}\s+(.+?)\s*#*\s*$", markdown_text(path), re.M):
        anchor = re.sub(r"[^\w\- ]", "", title.lower()).replace(" ", "-")
        duplicate = counts.get(anchor, 0)
        counts[anchor] = duplicate + 1
        anchors.add(anchor + (f"-{duplicate}" if duplicate else ""))
    return anchors


def main():
    errors, checked = [], 0
    for path in sorted(ROOT.rglob("*.md")):
        if any(part in IGNORED for part in path.relative_to(ROOT).parts):
            continue
        for match in re.finditer(r"!?\[[^\]]*\]\(([^\s)]+)(?:\s+\"[^\"]*\")?\)", markdown_text(path)):
            link = match[1].strip("<>")
            target = urlsplit(link)
            if target.scheme or target.netloc:
                continue
            checked += 1
            destination = (path.parent / unquote(target.path)).resolve() if target.path else path
            try:
                destination.relative_to(ROOT)
            except ValueError:
                errors.append(f"{path.relative_to(ROOT)}: link leaves repository: {link}")
                continue
            if not destination.exists():
                errors.append(f"{path.relative_to(ROOT)}: missing target: {link}")
            elif target.fragment and destination.suffix == ".md" and unquote(target.fragment) not in headings(destination):
                errors.append(f"{path.relative_to(ROOT)}: missing heading: {link}")
    for error in errors:
        print(error, file=sys.stderr)
    print(f"Checked {checked} local documentation links; {len(errors)} error(s).")
    return bool(errors)


if __name__ == "__main__":
    raise SystemExit(main())
