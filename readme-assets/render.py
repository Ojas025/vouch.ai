#!/usr/bin/env python3
"""Provide the render module."""

import io
import pathlib
import sys

from PIL import Image
from playwright.sync_api import sync_playwright  # ty: ignore[import-not-found]

if len(sys.argv) != 3:
    raise SystemExit("usage: render.py assets.html output-directory")

source = pathlib.Path(sys.argv[1]).resolve()
output = pathlib.Path(sys.argv[2])
output.mkdir(parents=True, exist_ok=True)
shots = []
snippets = []
warnings = []

with sync_playwright() as playwright:
    browser = playwright.chromium.launch()
    for theme, suffix in (("light", ""), ("dark", "-dark")):
        page = browser.new_page(
            viewport={"width": 1000, "height": 800}, device_scale_factor=2, color_scheme=theme
        )
        page.goto(source.as_uri())
        page.evaluate("document.fonts.ready")
        elements = page.query_selector_all("[data-asset]")
        for element in elements:
            name = element.get_attribute("data-asset")
            alt = element.get_attribute("data-alt")
            image = Image.open(io.BytesIO(element.screenshot(omit_background=True)))
            path = output / f"{name}{suffix}.webp"
            image.save(path, quality=92, method=6)
            shots.append((theme, image))
            if suffix:
                continue
            width = round(image.width / 2)
            if not alt:
                warnings.append(f"{name}: missing alt text")
            if width > 880:
                warnings.append(f"{name}: {width}px wide")
            if path.stat().st_size > 300_000:
                warnings.append(f"{name}: over 300 KB")
            snippets.append(
                f'<picture>\n  <source media="(prefers-color-scheme: dark)" srcset="assets/readme/{name}-dark.webp">\n'
                f'  <img src="assets/readme/{name}.webp" alt="{alt}" width="{width}">\n</picture>'
            )
        page.close()
    browser.close()

tiles = []
for theme, image in shots:
    width = min(360, image.width // 2)
    height = round(image.height * width / image.width)
    tile = Image.new("RGBA", (360, height + 16), "#17221f" if theme == "dark" else "#f7f4e9")
    tile.alpha_composite(image.convert("RGBA").resize((width, height)), ((360 - width) // 2, 8))
    tiles.append(tile)
sheet = Image.new("RGBA", (360, sum(tile.height for tile in tiles)))
y = 0
for tile in tiles:
    sheet.paste(tile, (0, y))
    y += tile.height
sheet.save(output / "_phone.png")
print("\n\n".join(snippets))  # noqa: T201
for warning in dict.fromkeys(warnings):
    print(f"WARN {warning}", file=sys.stderr)  # noqa: T201
