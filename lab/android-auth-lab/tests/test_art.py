"""The illustrations (docs/ART_STYLE.md, docs/ART_PROMPTS.md), workstation only: no device, no JDK.

    python3 -m unittest discover -s lab/android-auth-lab/tests -p test_art.py -v

What it checks:
  * every picture Art.java names is a file in assets/art, and every file in assets/art is named there and described in docs/ART_PROMPTS.md
    (a stray or an undocumented picture would ship with no provenance);
  * each file is a WebP with a transparent background (the build makes the model's flat background colour transparent, art_process.py);
  * the pictures together stay small: the APK may grow by about 1.5 MB at most for the pictures (14 November 2026 brief); that limit is enforced here;
  * build.py packages the folder.
"""
import pathlib
import re
import struct
import unittest

HERE = pathlib.Path(__file__).resolve().parents[1]
ART = HERE / "assets" / "art"
BUDGET = 1_500_000


def named_in_art_java():
    source = (HERE / "src" / "Art.java").read_text(encoding="utf8")
    block = source[source.index("static final String ROLE_DEVICE"):source.index("private static final LruCache")]
    return set(re.findall(r'"([a-z0-9-]+)"', block))


def webp_has_alpha(data):
    """True when the file is a WebP that carries an alpha channel: a VP8X header with the alpha flag, or a lossless VP8L with its alpha bit."""
    if data[:4] != b"RIFF" or data[8:12] != b"WEBP":
        return False
    kind = data[12:16]
    if kind == b"VP8X":
        return bool(data[20] & 0x10)
    if kind == b"VP8L":
        return bool(struct.unpack("<I", data[21:25])[0] >> 28 & 1)
    return False


class ArtFiles(unittest.TestCase):
    def test_every_named_picture_is_a_file_and_the_other_way_round(self):
        files = {path.stem for path in ART.glob("*.webp")}
        self.assertEqual(sorted(named_in_art_java()), sorted(files), "Art.java and assets/art must name the same pictures")
        self.assertEqual([], sorted(path.name for path in ART.iterdir() if path.suffix != ".webp"), "only .webp files ship in assets/art")

    def test_every_picture_is_in_the_prompts_document(self):
        text = (HERE.parents[1] / "docs" / "ART_PROMPTS.md").read_text(encoding="utf8")
        missing = sorted(name for name in named_in_art_java() if f"`{name}`" not in text)
        self.assertEqual([], missing, "docs/ART_PROMPTS.md must record the prompt and provenance of each picture")

    def test_pictures_are_webp_with_alpha(self):
        for path in sorted(ART.glob("*.webp")):
            self.assertTrue(webp_has_alpha(path.read_bytes()), f"{path.name} must be a WebP with an alpha channel")

    def test_pictures_stay_inside_the_size_budget(self):
        total = sum(path.stat().st_size for path in ART.glob("*.webp"))
        self.assertLess(total, BUDGET, f"assets/art is {total} bytes")

    def test_the_build_packages_the_folder(self):
        build = (HERE / "build.py").read_text(encoding="utf8")
        self.assertIn('"assets/art"', build)


if __name__ == "__main__":
    unittest.main()
