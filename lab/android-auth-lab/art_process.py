#!/usr/bin/env python3
"""Turns a generated illustration into the file the app ships (docs/ART_STYLE.md "Backgrounds", docs/ART_PROMPTS.md).

The image model draws on one flat background colour (#EEEAE2, not exactly: it drifts by a few percent). This makes that colour transparent
(a flood fill from the four corners, so the same colour inside a drawing stays), trims the empty border, fits the picture into a box
with a small margin and writes a lossy WebP with a lossless alpha channel into assets/art/. ImageMagick (`magick`) does the work.

  python3 lab/android-auth-lab/art_process.py <generated image> <name> --box 384x384
"""
import argparse
import pathlib
import subprocess
import sys

OUT = pathlib.Path(__file__).resolve().parent / "assets" / "art"
FUZZ = "3%"


def magick(*args):
    return subprocess.run(["magick", *map(str, args)], check=True, capture_output=True, text=True).stdout


def process(source, name, box, margin_percent):
    width, height = (int(part) for part in box.split("x"))
    # Reference colour: the pixel next to the top-left corner (the file's own corner can be anti-aliased or cropped).
    reference = magick(source, "-format", "%[pixel:p{6,6}]", "info:").strip()
    w, h = (int(part) for part in magick(source, "-format", "%w %h", "info:").split())
    pad = round(width * margin_percent / 100)
    OUT.mkdir(parents=True, exist_ok=True)
    target = OUT / (name + ".webp")
    command = [source, "-alpha", "set", "-fuzz", FUZZ, "-fill", "none"]
    for x, y in ((0, 0), (w - 1, 0), (0, h - 1), (w - 1, h - 1)):
        command += ["-floodfill", f"+{x}+{y}", reference]
    command += ["-trim", "+repage", "-filter", "Lanczos", "-background", "none"]
    if height:  # a fixed canvas: the picture fits inside it, centred
        command += ["-resize", f"{width - 2 * pad}x{height - 2 * pad}", "-gravity", "center", "-extent", f"{width}x{height}"]
    else:  # width only (a height of 0): the picture's own shape, with the margin around it
        command += ["-resize", f"{width - 2 * pad}x", "-bordercolor", "none", "-border", str(pad)]
    command += ["-define", "webp:method=6", "-define", "webp:alpha-quality=100", "-quality", "88", target]
    magick(*command)
    return target


def main():
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("source")
    parser.add_argument("name")
    parser.add_argument("--box", default="384x384", help="canvas WxH in pixels (default 384x384)")
    parser.add_argument("--margin", type=float, default=4.0, help="empty margin on each side, percent of the canvas (default 4)")
    arguments = parser.parse_args()
    target = process(arguments.source, arguments.name, arguments.box, arguments.margin)
    print(target, target.stat().st_size, "bytes")


if __name__ == "__main__":
    sys.exit(main())
