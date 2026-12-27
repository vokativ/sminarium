"""The agy terms screen rules of src/AgyRemoteScreen.java and the capture of src/RawCapture.java on the workstation (tests/AgyTermsCheck.java, tests/RawCaptureCheck.java).
Needs JDK 17; skipped without it.

    python3 lab/android-auth-lab/tests/test_agy_terms.py replay CAPTURE [seed] [every]

compiles src/AgyRemoteScreen.java and tests/AgyReplay.java and prints what the screen made of a raw capture (agy_remote_trial.py --capture --capture-out PATH).
"""
import pathlib
import subprocess
import sys
import tempfile
import unittest

HERE = pathlib.Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))
from test_login_rules import BIN, LAB, PACKAGE  # noqa: E402


def compile_and_run(main_class, sources, args=(), timeout=60):
    with tempfile.TemporaryDirectory() as build:
        subprocess.run([BIN / "javac", "-encoding", "UTF-8", "--release", "8", "-Xlint:-options", "-d", build, *sources], check=True)
        return subprocess.run([BIN / "java", "-cp", build, f"{PACKAGE}.{main_class}", *map(str, args)], capture_output=True, text=True, timeout=timeout)


@unittest.skipUnless(BIN, "needs JDK 17")
class AgyTermsTest(unittest.TestCase):
    def test_every_check_passes(self):
        done = compile_and_run("AgyTermsCheck", [LAB / "src" / "AgyRemoteScreen.java", HERE / "AgyTermsCheck.java"])
        self.assertIn("ALL PASS", done.stdout, done.stdout + done.stderr)

    def test_raw_capture_is_cut_before_the_banner_and_the_link(self):
        done = compile_and_run("RawCaptureCheck", [LAB / "src" / "RawCapture.java", HERE / "RawCaptureCheck.java"])
        self.assertIn("ALL PASS", done.stdout, done.stdout + done.stderr)

    def test_replay_of_a_small_capture(self):
        with tempfile.TemporaryDirectory() as tmp:
            capture = pathlib.Path(tmp) / "c.bin"
            capture.write_bytes(b"\x1b[2J\x1b[H\x1b[3;1HTerms of Service\x1b[5;1H> [x] Yes, I agree to help improve\x1b[5;4H ")
            done = compile_and_run("AgyReplay", [LAB / "src" / "AgyRemoteScreen.java", HERE / "AgyReplay.java"], [capture, 7])
        self.assertIn("terms_box=[ ]", done.stdout, done.stdout + done.stderr)
        self.assertIn("CSI n;nH: 3", done.stdout)
        self.assertIn("04| > [ ] Yes, I agree to help improve", done.stdout)


CAPTURE = pathlib.Path(__import__("os").environ.get("AGY_CAPTURE") or LAB.parent.parent / "private-artifacts/browser-live/r25/agy-capture.bin")


CAPTURE_R26 = pathlib.Path(__import__("os").environ.get("AGY_CAPTURE_R26") or LAB.parent.parent / "private-artifacts/browser-live/r26/agy-capture.bin")


def facts(output):
    line = next(l for l in output.splitlines() if l.startswith("terms_box="))
    return dict(part.split("=", 1) for part in line.replace(" focus_line=", "|focus_line=").split("|")[0].split() + line.split(" toggle_hint=")[1].split())


@unittest.skipUnless(BIN and CAPTURE.is_file(), "needs JDK 17 and the real capture (private-artifacts, git-ignored; AGY_CAPTURE=path)")
class RealCaptureTest(unittest.TestCase):
    """agy 1.5.25's first interactive run as captured on the tablet (1000 x 50 pty): the terms screen is drawn with absolute positions and \\n only, the toggle
    writes ESC[14;6H ] over the x, and the session leaves the alternate screen. Replayed in reads of 1..4096 bytes for several seeds."""

    def replay(self, data, seed):
        with tempfile.TemporaryDirectory() as tmp:
            part = pathlib.Path(tmp) / "c.bin"
            part.write_bytes(data)
            done = compile_and_run("AgyReplay", [LAB / "src" / "AgyRemoteScreen.java", HERE / "AgyReplay.java"], [part, seed])
        self.assertEqual(done.returncode, 0, done.stderr)
        return done.stdout

    def test_toggle_unticks_the_box_for_every_read_size(self):
        data = CAPTURE.read_bytes()
        before_toggle = data[:data.index(b"\x1b[14;6H")]
        before_exit = data[:data.index(b"\x1b[?1049l")]
        for seed in (1, 2, 3, 7, 11):
            with self.subTest(seed=seed):
                shown = self.replay(before_toggle, seed)
                self.assertRegex(shown, r"(?m)^13\|   > \[x\] Yes, I agree to help improve Antigravity CLI by allowing$")
                self.assertIn("terms_box=[x] ", shown)
                self.assertIn("toggle_hint=true", shown)
                self.assertIn("can_toggle=true", shown)
                after = self.replay(before_exit, seed)
                self.assertRegex(after, r"(?m)^13\|   > \[ \] Yes, I agree to help improve Antigravity CLI by allowing$")
                self.assertIn("terms_box=[ ] ", after)
                self.assertIn("can_toggle=false", after)

    def test_second_capture_reads_the_focus_on_previous(self):
        if not CAPTURE_R26.is_file():
            self.skipTest("no r26 capture")
        data = CAPTURE_R26.read_bytes()
        before_exit = data[:data.index(b"\x1b[?1049l")]
        for seed in (1, 4, 9):
            with self.subTest(seed=seed):
                shown = self.replay(before_exit, seed)
                self.assertIn("terms_box=[ ] ", shown)
                self.assertIn("focus_item=Previous ", shown)
                self.assertIn("focus_line=>  Previous       [Done] ", shown)
                self.assertIn("can_enter=false", shown)

    def test_leaving_the_alternate_screen_restores_the_main_screen(self):
        shown = self.replay(CAPTURE.read_bytes(), 5)
        self.assertIn("terms_box=null", shown)
        self.assertIn("Resume with -c", shown)
        self.assertNotIn("Terms of Service", shown.split("---- end")[1].split("---- screen_tail")[0])


if __name__ == "__main__":
    if len(sys.argv) > 1 and sys.argv[1] == "replay":
        if not BIN:
            sys.exit("needs JDK 17")
        done = compile_and_run("AgyReplay", [LAB / "src" / "AgyRemoteScreen.java", HERE / "AgyReplay.java"], sys.argv[2:], timeout=300)
        sys.stdout.write(done.stdout)
        sys.stderr.write(done.stderr)
        sys.exit(done.returncode)
    unittest.main()
