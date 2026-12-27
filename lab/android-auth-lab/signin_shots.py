#!/usr/bin/env python3
"""Makes assets/signin/*.webp, the screenshots of the phone's sign-in guides (#140 R6-14, owner, 20 November 2026).

    python3 lab/android-auth-lab/signin_shots.py [--approved DIR]

The source pictures are the owner's approved, blurred screenshots of the 20 November 2026 review (private-artifacts/voice-shots/approved, never in
git). The owner's rule: they go into the app only where a screen uses them. Each one is cropped to the part the step is about, names, addresses
and one-time codes are painted over with solid grey bars (MASKS), the width is reduced to 540 px and
the result is stored as WebP. Nothing is added to a picture except the how-to picture (`howto-address`): an arrow, a ring and numbers drawn over the
approved bottom bar of the browser, its address barred, and a drawn menu. Needs ImageMagick (`magick`) with WebP support.
"""
import argparse
import pathlib
import subprocess
import sys

HERE = pathlib.Path(__file__).resolve().parent
OUT = HERE / "assets" / "signin"
DEFAULT = HERE.parents[1] / "private-artifacts" / "voice-shots" / "approved"
WIDTH = 540
TEAL = "#006b63"

GREY = "#d9d6cf"
# Painted over the approved blur in every copy that ships (the owner, 21 November 2026: pixelated faces still read as faces, pixelated lines still show
# their shape): ("disc", cx, cy, r) for an account picture, ("bar", x0, y_centre, x1, height) for a name, address or code line, ("field", x0, y0, x1, y1,
# colour) to blank a code box to its own colour first (a one-time code is never pixelated, only blanked and barred). 1080 x 2400 coordinates.
MASKS = {
    "agy-account": [m for c in (900, 1079, 1260, 1441) for m in (("disc", 104, c, 48), ("bar", 160, c - 30, 850, 56), ("bar", 160, c + 26, 720, 40))],
    "agy-download": [("disc", 98, 777, 44), ("bar", 140, 777, 720, 44)],
    "pi-account": [("disc", 142, 908, 60), ("bar", 220, 874, 600, 58), ("bar", 220, 937, 730, 42)],
    "pi-connect": [("bar", 280, 1018, 620, 58), ("bar", 280, 1072, 780, 44)],
    "claude-code": [("field", 60, 1105, 1015, 1265, "#f0f0ef"), ("bar", 80, 1135, 1000, 34), ("bar", 80, 1185, 1000, 34), ("bar", 80, 1235, 130, 34)],
    "agy-copied": [("field", 110, 1185, 990, 1370, "#f6f8f9"), ("bar", 125, 1215, 950, 36), ("bar", 125, 1285, 950, 36), ("bar", 475, 1340, 600, 36)],
    "vibe-authorize": [("bar", 540, 1433, 915, 58), ("bar", 350, 1538, 915, 58)],
}
# name: (source, y0, height): the crop of the 1080 x 2400 original
SHOTS = {
    "codex-code": ("codex/02-chrome-link-shown.png", 150, 1420),
    "codex-done": ("codex/04-chrome-signed-in.png", 150, 1000),
    "claude-login": ("claude/01-chrome-link-shown.png", 130, 1600),
    "claude-authorize": ("claude/03-chrome-link-shown.png", 250, 1550),
    "claude-code": ("claude/04-chrome-link-shown.png", 750, 800),
    "agy-account": ("agy/01-chrome-code-prompt.png", 250, 1400),
    "agy-download": ("agy/02-chrome-code-prompt.png", 200, 1450),
    "agy-copied": ("agy/04-chrome-code-prompt.png", 720, 1100),
    "pi-account": ("pi/02-chrome-code-prompt.png", 300, 1350),
    "pi-connect": ("pi/03-chrome-code-prompt.png", 350, 1400),
    "pi-error": ("pi/04-chrome-code-prompt.png", 330, 900),
    "vibe-login": ("vibe/09-chrome.png", 300, 1400),
    "vibe-authorize": ("vibe/11-chrome.png", 480, 1620),
}


def magick(*args):
    subprocess.run(["magick", *map(str, args)], check=True)


def shot(approved, name, spec):
    source, y0, height = spec
    args = [approved / source]
    for mask in MASKS.get(name, []):
        if mask[0] == "field":
            _, x0, y0_, x1, y1, colour = mask
            args += ["-fill", colour, "-stroke", "none", "-draw", f"rectangle {x0},{y0_} {x1},{y1}"]
        elif mask[0] == "disc":
            _, cx, cy, r = mask
            args += ["-fill", GREY, "-stroke", "none", "-draw", f"circle {cx},{cy} {cx + r},{cy}"]
        else:
            _, x0, yc, x1, h = mask
            args += ["-fill", GREY, "-stroke", "none", "-draw", f"roundrectangle {x0},{yc - h // 2} {x1},{yc + h // 2} {h // 2},{h // 2}"]
    args += ["-crop", f"1080x{height}+0+{y0}", "+repage", "-resize", f"{WIDTH}x", "-quality", "80", OUT / f"{name}.webp"]
    magick(*args)


def howto(approved):
    """The bottom bar of the browser on the "This site can't be reached" page, its address barred, with an arrow to the address, a ring on the
    three dots and a drawn menu (Share, Copy) under it: the way to copy the address of a page that will not load."""
    import tempfile
    w, h = 1080, 1500
    with tempfile.TemporaryDirectory() as scratch:
        strip = pathlib.Path(scratch) / "strip.png"
        magick(approved / "pi/04-chrome-code-prompt.png", "-crop", "1080x150+0+2180", "+repage", "-fill", "#e9e7ee", "-stroke", "none", "-draw", "rectangle 150,30 710,120",
               "-fill", GREY, "-draw", "roundrectangle 170,53 690,97 22,22", strip)  # the address blanked and barred
        magick("-size", f"{w}x{h}", "xc:white", strip, "-geometry", "+0+230", "-composite",
               "-fill", "none", "-stroke", TEAL, "-strokewidth", "10", "-draw", "roundrectangle 110,236 710,374 60,60",  # ring on the address field
               "-draw", "circle 1005,304 1005,380",                                                                          # ring on the three dots
               "-fill", TEAL, "-stroke", TEAL, "-strokewidth", "14", "-draw", "line 410,60 410,185", "-strokewidth", "1",
               "-draw", "polygon 355,175 465,175 410,230",                                                                    # arrow down to the address
               "-draw", "circle 410,60 410,20",
               "-fill", "white", "-stroke", "none", "-font", "Adwaita-Sans-Bold", "-pointsize", "52", "-gravity", "NorthWest", "-annotate", "+392+30", "1",
               "-fill", "#f4f2ec", "-stroke", "#c9c5b9", "-strokewidth", "4", "-draw", "roundrectangle 520,470 1040,860 40,40",             # the menu
               "-fill", "#24251f", "-stroke", "none", "-font", "Adwaita-Sans", "-pointsize", "64", "-annotate", "+620+540", "Share", "-annotate", "+620+720", "Copy",
               "-fill", TEAL, "-stroke", TEAL, "-strokewidth", "10", "-draw", "line 1005,395 1005,435", "-strokewidth", "1", "-draw", "polygon 970,430 1040,430 1005,475",
               "-draw", "circle 570,578 570,538", "-draw", "circle 570,758 570,718",
               "-fill", "white", "-stroke", "none", "-font", "Adwaita-Sans-Bold", "-pointsize", "48", "-annotate", "+553+552", "2", "-annotate", "+553+732", "3",
               "-fill", "none", "-stroke", TEAL, "-strokewidth", "8", "-draw", "roundrectangle 540,690 1020,790 24,24",
               "-resize", f"{WIDTH}x", "-quality", "80", OUT / "howto-address.webp")


def main():
    parser = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    parser.add_argument("--approved", default=str(DEFAULT))
    approved = pathlib.Path(parser.parse_args().approved)
    OUT.mkdir(parents=True, exist_ok=True)
    for name, spec in SHOTS.items():
        if not (approved / spec[0]).is_file():
            sys.exit(f"missing {approved / spec[0]}")
        shot(approved, name, spec)
    howto(approved)
    print(len(SHOTS) + 1, "pictures,", sum(p.stat().st_size for p in OUT.glob("*.webp")), "bytes")


if __name__ == "__main__":
    main()
