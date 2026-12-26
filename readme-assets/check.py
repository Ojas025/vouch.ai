#!/usr/bin/env python3
"""Provide the check module."""

import pathlib
import re
import sys

path = pathlib.Path(sys.argv[1])
text = re.sub(r"```.*?```|`[^`\n]*`", "", path.read_text(encoding="utf-8"), flags=re.S)
bad = []
if re.search(r"<(style|script)\b", text, re.I):
    bad.append("<style>/<script> is not rendered by GitHub")
if re.search(r"<[^>]+\s(style|class)=", text, re.I):
    bad.append("style=/class= attributes are stripped")
bad.extend(
    f"img without alt: {tag}"
    for tag in re.findall(r"<img\b[^>]*>", text)
    if not re.search(r'\balt="[^"]+"', tag)
)
refs = re.findall(r'(?:src|srcset|href)="([^"]+)"', text) + re.findall(r"\]\(([^)\s]+)", text)


def slug(heading: str) -> str:
    """Run slug."""
    return re.sub(r"[^\w\- ]", "", heading.strip().lower()).replace(" ", "-")


anchors = (
    set(re.findall(r'\bid="([^"]+)"', text))
    | set(re.findall(r'<a name="([^"]+)"', text))
    | {slug(h) for h in re.findall(r"^#+ (.+)$", text, re.M)}
)
for reference in refs:
    if re.match(r"[a-z]+:", reference):
        continue
    file, _, fragment = reference.partition("#")
    if file and not (path.parent / file).exists():
        bad.append(f"missing file: {file}")
    elif fragment and not fragment.startswith("gh-") and fragment not in anchors:
        bad.append(f"broken anchor: #{fragment}")
print("\n".join(dict.fromkeys(bad)) or "OK")  # noqa: T201
sys.exit(1 if bad else 0)
