"""screen_walk_report.py without a device: the findings checks (cap, missing picture, escaping), the decision line, the box over a
screenshot, and a small real render of a fixture walk directory (tiny generated PNGs, no PIL needed).

    python3 -m unittest discover -s lab/android-auth-lab/tests -v
"""
import base64
import contextlib
import io
import json
import pathlib
import re
import struct
import sys
import tempfile
import unittest
import zlib
from unittest import mock

HERE = pathlib.Path(__file__).resolve().parent
sys.path.insert(0, str(HERE.parent))
import screen_walk_report as swr  # noqa: E402


def make_png(width, height):
    """A valid grayscale PNG of the given size, all black."""
    def chunk(kind, body):
        return struct.pack(">I", len(body)) + kind + body + struct.pack(">I", zlib.crc32(kind + body) & 0xFFFFFFFF)
    raw = (b"\x00" + bytes(width)) * height
    return (swr.PNG_SIGNATURE + chunk(b"IHDR", struct.pack(">IIBBBBB", width, height, 8, 0, 0, 0, 0))
            + chunk(b"IDAT", zlib.compress(raw)) + chunk(b"IEND", b""))


def finding(fid, severity, **over):
    base = {"id": fid, "severity": severity, "scenario": "home", "step": 1, "screen": "HomeActivity", "png": "home/01-home.png",
            "now": f"{fid} is confusing", "proposed": f"Say it plainly ({fid})", "why": "A first-time user cannot tell what this is for.",
            "cost": "1 string", "rubric": [1], "numbers": {}}
    base.update(over)
    return base


def walk_row(scenario, step, png, **over):
    row = {"scenario": scenario, "step": step, "kind": "expect", "screen": "HomeActivity", "seconds": 1.0, "checks": [],
           "png": png, "dump": None, "prescore": {"text_tokens": 31, "smallest_target_dp": 27.1}}
    row.update(over)
    return row


class Fixture(unittest.TestCase):
    """<tmp>/2026-11-10-emulator-1/{session.json, walk/{walk.jsonl, home/01-home.png (840x1680), roles/01-roles.png (300x600)}}"""

    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = pathlib.Path(tmp.name)
        self.review = self.root / "2026-11-10-emulator-1"
        self.walk = self.review / "walk"
        for relative, size in (("home/01-home.png", (840, 1680)), ("home/02-new.png", (840, 1680)), ("roles/01-roles.png", (300, 600))):
            path = self.walk / relative
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_bytes(make_png(*size))
        rows = [walk_row("home", 1, "home/01-home.png"), walk_row("home", 2, "home/02-new.png"),
                walk_row("roles", 1, "roles/01-roles.png"),
                walk_row("away_card", 1, None, withheld="a pairing offer is on this screen")]
        (self.walk / "walk.jsonl").write_text("".join(json.dumps(r) + "\n" for r in rows), encoding="utf-8")
        (self.review / "session.json").write_text(json.dumps({"device": "emulator", "installed_apk_sha256": "ab" * 32}), encoding="utf-8")

    def write(self, name, data):
        path = self.root / name
        path.write_text(json.dumps(data), encoding="utf-8")
        return path

    def three(self):
        return [finding("U1", "polish", png="roles/01-roles.png", scenario="roles", screen="FirstRunActivity"),
                finding("U2", "stops", bounds=[84, 168, 420, 336], numbers={"smallest_target_dp": 27.1}),
                finding("U3", "slows", png="home/02-new.png", step=2)]

    def render(self, findings, previous=None, **kw):
        swr.check_findings(findings, self.walk)
        return swr.render(self.walk, findings, previous, out_dir=self.walk, **kw)

    def main(self, *argv):
        err = io.StringIO()
        with contextlib.redirect_stderr(err), contextlib.redirect_stdout(io.StringIO()):
            code = swr.main([str(self.walk), *argv])
        return code, err.getvalue()


class PureFunctions(unittest.TestCase):
    def test_png_size_reads_the_header_and_rejects_other_bytes(self):
        self.assertEqual(swr.png_size(make_png(7, 13)), (7, 13))
        self.assertIsNone(swr.png_size(b"not a png at all, not a png at all"))

    def test_mark_box_scales_from_the_real_size_to_the_displayed_size(self):
        real = (840, 1680)
        shown = swr.displayed_size(*real)
        self.assertEqual(shown, (420, 840))
        self.assertEqual(swr.mark_box([84, 168, 420, 336], real, shown), (42, 84, 168, 84))

    def test_a_narrow_picture_is_not_scaled_up(self):
        self.assertEqual(swr.displayed_size(300, 600), (300, 600))
        self.assertEqual(swr.mark_box([30, 60, 90, 120], (300, 600), (300, 600)), (30, 60, 60, 60))

    def test_decision_line_follows_the_pattern_and_leaves_the_unanswered_out(self):
        answers = [("U1", "yes", ""), ("U2", "no", ""), ("U3", "later", ""), ("U4", None, "")]
        self.assertEqual(swr.decision_line(answers), "U1 yes; U2 no: ; U3 later")
        self.assertEqual(swr.decision_line([("U2", "no", " too long; shorten ")]), "U2 no: too long, shorten")

    def test_without_pil_the_bytes_are_embedded_as_they_are(self):
        data = make_png(840, 1680)
        self.assertEqual(swr.embed_png(data, None), (data, 840, 1680))

    @unittest.skipUnless(swr.load_pil(), "PIL is not importable")
    def test_with_pil_a_wide_picture_is_scaled_down(self):
        data, width, height = swr.embed_png(make_png(840, 1680), swr.load_pil())
        self.assertEqual((width, height), (420, 840))
        self.assertEqual(swr.png_size(data), (420, 840))

    def test_severity_order_is_stops_slows_polish_then_id(self):
        ordered = swr.severity_order([finding("U10", "polish"), finding("U2", "slows"), finding("U1", "polish"), finding("U3", "stops")])
        self.assertEqual([f["id"] for f in ordered], ["U3", "U2", "U1", "U10"])

    def test_since_last_run_states(self):
        previous = [finding("U1", "stops", decision="yes"), finding("U2", "stops", decision="yes"), finding("U3", "slows", decision="yes"),
                    finding("U4", "slows", decision="no")]
        current = [finding("U1", "stops", now="U1 is confusing", supersedes=["U1"]),
                   finding("U2", "slows", now="something else", supersedes=["U2"])]
        states = {old["id"]: (state, ids) for old, state, ids in swr.since_last_run(previous, current)}
        self.assertEqual(states, {"U1": ("still there", ["U1"]), "U2": ("changed", ["U2"]), "U3": ("fixed", [])})


class Report(Fixture):
    def test_decision_table_is_severity_ordered_with_cost_and_radios(self):
        page = self.render(self.three())
        table = page[page.index('id="decisions-table"'):page.index("</table>")]
        self.assertEqual(re.findall(r'<tr id="row-(U\d+)"', table), ["U2", "U3", "U1"])
        self.assertIn("sticky", swr.STYLE)
        row = table[table.index('id="row-U2"'):table.index('id="row-U3"')]
        for choice in swr.CHOICES:
            self.assertIn(f'name="u2" value="{choice}"', row)
        self.assertIn("1 string", row)
        self.assertIn("stops them", row)
        self.assertIn("U2 is confusing", row)
        self.assertIn("Say it plainly (U2)", row)
        self.assertRegex(table, r'<svg width="80" height="160"')

    def test_header_states_the_context_and_that_unanswered_is_not_approved(self):
        page = self.render(self.three(), today=None)
        for text in ("2026-11-10", "emulator", "ab" * 32, "opinion, not PASS evidence", "3 proposals", "Unanswered is not approved.",
                     "non-technical person of 25 to 50"):
            self.assertIn(text.lower(), page.lower())

    def test_screen_is_embedded_once_per_screen_as_base64_and_grouped(self):
        page = self.render(self.three())
        self.assertEqual(page.count('href="data:image/png;base64,'), 3)  # three distinct screens, not one per finding or thumbnail
        self.assertEqual(len(re.findall(r'<section id="screen-\d+"', page)), 3)
        self.assertNotIn("http://", page.replace("http://www.w3.org", ""))
        self.assertNotIn("https://", page)

    def test_two_findings_on_one_screen_share_one_section(self):
        findings = [finding("U1", "stops"), finding("U2", "slows", bounds=[0, 0, 84, 84])]
        page = self.render(findings)
        self.assertEqual(len(re.findall(r'<section id="screen-\d+"', page)), 1)
        self.assertEqual(page.count('id="shot-1"'), 1)
        self.assertEqual(page.count('class="mark"'), 1)  # only U2 carries bounds

    def test_bounds_box_is_scaled_to_the_displayed_image(self):
        page = self.render(self.three())
        self.assertIn('style="left:42px;top:84px;width:168px;height:84px"', page)
        self.assertEqual(page.count('class="mark"'), 1)

    def test_section_shows_now_proposed_why_and_only_the_out_of_threshold_numbers(self):
        page = self.render(self.three())
        section = page[page.index('<article id="U2"'):page.index('</article>', page.index('<article id="U2"'))]
        for text in ("Now", "Proposed", "Why", "smallest_target_dp: 27.1", "<details>", "Can a first-time user tell"):
            self.assertIn(text, section)
        self.assertIn("&quot;text_tokens&quot;: 31", section)  # all the prescore numbers are in the details

    def test_copy_button_and_textarea(self):
        page = self.render(self.three())
        self.assertIn('id="copy">Copy decisions</button>', page)
        self.assertRegex(page, r'<textarea id="decisions"[^>]*placeholder="U2 yes; U3 no: ; U1 later"')
        self.assertIn("navigator.clipboard.writeText", page)
        self.assertIn("area.select()", page)
        self.assertEqual(page.count("<script"), 1)

    def test_appendix_links_are_relative_to_the_report(self):
        page = self.render(self.three())
        appendix = page[page.index('id="all-steps"'):]
        self.assertIn("All steps (4)", appendix)
        self.assertIn('<a href="home/01-home.png">home/01-home.png</a>', appendix)
        self.assertIn("no picture: a pairing offer is on this screen", appendix)
        self.assertNotIn("href=\"/", appendix)
        self.assertNotIn(str(self.root), appendix)
        self.assertIn("resolve only while the walk directory", page)

    def test_appendix_links_follow_the_output_directory(self):
        findings = self.three()
        swr.check_findings(findings, self.walk)
        page = swr.render(self.walk, findings, out_dir=self.review)
        self.assertIn('<a href="walk/home/01-home.png">', page)

    def test_all_text_is_escaped(self):
        findings = self.three()
        findings[1]["now"] = "<script>alert(1)</script>"
        findings[1]["why"] = '"><img src=x onerror=1>'
        findings[1]["numbers"] = {"<b>": "<i>"}
        page = self.render(findings)
        self.assertNotIn("<script>alert(1)</script>", page)
        self.assertNotIn("<img src=x", page)
        self.assertIn("&lt;script&gt;alert(1)&lt;/script&gt;", page)
        self.assertEqual(page.count("<script"), 1)  # the page's own script only

    def test_since_last_run_only_with_previous(self):
        previous = [finding("U1", "stops", decision="yes", now="old problem"), finding("U2", "slows", decision="no")]
        findings = self.three()
        findings[1]["supersedes"] = ["U1"]
        without = self.render(findings)
        self.assertNotIn("Since last run", without)
        page = self.render(findings, previous)
        section = page[page.index('id="since"'):page.index('<section id="screen-1"')]
        self.assertEqual(section.count('class="since"'), 1)  # U2 was not approved
        self.assertIn("old problem", section)
        self.assertIn("changed", section)
        self.assertIn('href="#U2"', section)


class ScaledEmbedding(Fixture):
    """PR #106 review (P2): with PIL the embedded bitmap is downscaled, but every view of it must stay in the screenshot's original
    coordinates, or the decision-table thumbnail shows the picture at a quarter of its box."""

    class FakePil:
        """Stands in for PIL's Image module: 'downscales' to the requested size by writing a fresh PNG of that size."""
        LANCZOS = object()

        class _Image:
            def __init__(self, width, height):
                self.width, self.height = width, height

            def load(self):
                pass

            def resize(self, size, _filter):
                return ScaledEmbedding.FakePil._Image(*size)

            def save(self, out, format, optimize):
                out.write(make_png(self.width, self.height))

        @classmethod
        def open(cls, stream):
            width, height = swr.png_size(stream.read())
            return cls._Image(width, height)

    def test_a_downscaled_picture_keeps_the_original_coordinates_in_every_view(self):
        page = self.render([finding("U1", "stops", bounds=[84, 168, 420, 336])], pil=self.FakePil)
        image = re.search(r'<image id="shot-1" width="(\d+)" height="(\d+)" href="data:image/png;base64,([^"]+)"', page)
        self.assertEqual((image.group(1), image.group(2)), ("840", "1680"))  # the <image> box: the original pixels
        self.assertEqual(swr.png_size(base64.b64decode(image.group(3))), (420, 840))  # the bitmap inside it: downscaled
        boxes = re.findall(r'<svg width="(\d+)" height="(\d+)" viewBox="([^"]+)"[^>]*><use href="#shot-1"/>', page)
        self.assertEqual({box[2] for box in boxes}, {"0 0 840 1680"})  # the thumbnail and the main view share it
        thumb = [box for box in boxes if box[0] == str(swr.THUMB_WIDTH)]
        self.assertEqual(thumb, [(str(swr.THUMB_WIDTH), str(2 * swr.THUMB_WIDTH), "0 0 840 1680")])



class Refusals(Fixture):
    def test_the_13th_finding_refuses_and_prints_the_overflow(self):
        findings = [finding(f"U{n}", "polish") for n in range(1, 14)]
        with self.assertRaisesRegex(swr.Refused, "1 too many"):
            swr.check_findings(findings, self.walk)
        path = self.write("f.json", findings)
        code, err = self.main("--findings", str(path))
        self.assertEqual(code, 2)
        self.assertIn("13 findings", err)
        self.assertIn("1 too many", err)
        self.assertFalse((self.walk / "EVALUATION.html").exists())

    def test_twelve_findings_are_accepted(self):
        self.assertEqual(len(swr.check_findings([finding(f"U{n}", "polish") for n in range(1, 13)], self.walk)), 12)

    def test_a_missing_png_refuses(self):
        path = self.write("f.json", [finding("U1", "stops", png="home/99-gone.png")])
        code, err = self.main("--findings", str(path))
        self.assertEqual(code, 2)
        self.assertIn("does not exist", err)
        self.assertFalse((self.walk / "EVALUATION.html").exists())

    def test_a_png_outside_the_walk_dir_or_not_a_png_refuses(self):
        (self.review / "secret.png").write_bytes(make_png(10, 10))
        (self.walk / "home" / "text.png").write_text("hello, not a picture at all", encoding="utf-8")
        with self.assertRaisesRegex(swr.Refused, "outside"):
            swr.check_findings([finding("U1", "stops", png="../secret.png")], self.walk)
        with self.assertRaisesRegex(swr.Refused, "not a PNG"):
            swr.check_findings([finding("U1", "stops", png="home/text.png")], self.walk)

    def test_malformed_findings_refuse(self):
        for bad, why in ((finding("X1", "stops"), "id"), (finding("U1", "urgent"), "severity"), (finding("U1", "stops", rubric=[9]), "rubric"),
                         (finding("U1", "stops", bounds=[1, 2, 3]), "bounds")):
            with self.assertRaisesRegex(swr.Refused, why):
                swr.check_findings([bad], self.walk)
        with self.assertRaisesRegex(swr.Refused, "twice"):
            swr.check_findings([finding("U1", "stops"), finding("U1", "slows")], self.walk)
        lacking = finding("U1", "stops")
        del lacking["cost"]
        with self.assertRaisesRegex(swr.Refused, "lacks cost"):
            swr.check_findings([lacking], self.walk)

    def test_long_texts_warn_but_are_not_refused(self):
        warnings = []
        swr.check_findings([finding("U1", "stops", now="word " * 13, proposed="word " * 21)], self.walk, warnings.append)
        self.assertEqual(len(warnings), 2)


class Main(Fixture):
    def test_writes_the_default_file_inside_the_walk_dir(self):
        path = self.write("f.json", self.three())
        code, err = self.main("--findings", str(path))
        self.assertEqual((code, err), (0, ""))
        page = (self.walk / "EVALUATION.html").read_text(encoding="utf-8")
        self.assertTrue(page.startswith("<!DOCTYPE html>"))
        self.assertNotIn("Since last run", page)

    def test_previous_and_out(self):
        path = self.write("f.json", self.three())
        old = self.write("old.json", [finding("U1", "stops", decision="yes")])
        out = self.root / "report.html"
        code, err = self.main("--findings", str(path), "--previous", str(old), "--out", str(out))
        self.assertEqual((code, err), (0, ""))
        page = out.read_text(encoding="utf-8")
        self.assertIn("Since last run", page)
        self.assertIn('<a href="2026-11-10-emulator-1/walk/home/01-home.png">', page)

    def test_a_walk_dir_that_does_not_exist_refuses(self):
        path = self.write("f.json", [])
        with contextlib.redirect_stderr(io.StringIO()):
            self.assertEqual(swr.main([str(self.root / "nope"), "--findings", str(path)]), 2)

    def test_a_bad_findings_file_refuses(self):
        (self.root / "bad.json").write_text("{not json", encoding="utf-8")
        code, err = self.main("--findings", str(self.root / "bad.json"))
        self.assertEqual(code, 2)
        self.assertIn("cannot be read", err)


if __name__ == "__main__":
    unittest.main()
