"""The Google Play app's parts on the workstation: src/AgentParts.java and src/PartsWording.java (run by AgentPartsCheck.java), src/AgentDownload.java (AgentDownloadCheck.java), the same split
names and archive files in bundle.py, and play_build.py's manifest. Not covered, on purpose: PlayModuleStore (it needs Google Play) and the
bundle itself (`build.py --play`).

    python3 -m unittest discover -s lab/android-auth-lab/tests -p test_agent_parts.py -v
"""
import io
import os
import pathlib
import re
import subprocess
import sys
import tempfile
import unittest
import xml.etree.ElementTree as ET
import zlib

HERE = pathlib.Path(__file__).resolve().parent
LAB = HERE.parent
sys.path[:0] = [str(LAB), str(HERE), str(LAB.parent / "android-lab-common")]
import bundle  # noqa: E402
import play_build  # noqa: E402
import release_build  # noqa: E402
from test_harness_modules import BIN  # noqa: E402

PLAY = release_build.FROZEN_PACKAGES["play"]
A = "{http://schemas.android.com/apk/res/android}"
MANIFEST = (LAB / "AndroidManifest.xml").read_text(encoding="utf-8")


@unittest.skipUnless(BIN, "needs a JDK")
class Parts(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        with tempfile.TemporaryDirectory(prefix="agent-parts-classes-") as out:
            subprocess.run([BIN / "javac", "-d", out, LAB / "src/AgentParts.java", LAB / "src/PartsWording.java", LAB / "src/AgentDownload.java",
                            HERE / "AgentPartsCheck.java", HERE / "AgentDownloadCheck.java"],
                           check=True, capture_output=True, text=True)
            cls.result = subprocess.run([BIN / "java", "-cp", out, "com.vokativ.phoneagent.authlab.AgentPartsCheck"], capture_output=True, text=True)
            cls.download = subprocess.run([BIN / "java", "-cp", out, "com.vokativ.phoneagent.authlab.AgentDownloadCheck"], capture_output=True, text=True)
        cls.files = {line.split()[-2]: line.split()[-1].split(",") for line in cls.result.stdout.splitlines() if line.startswith(("CORE", "PART"))}

    def test_the_java_checks_pass(self):
        self.assertEqual(0, self.result.returncode, self.result.stdout + self.result.stderr)
        self.assertIn("ALL PASS", self.result.stdout)

    def test_the_device_is_held_for_a_download_and_given_back(self):
        self.assertEqual(0, self.download.returncode, self.download.stdout + self.download.stderr)
        self.assertIn("ALL PASS", self.download.stdout)

    def test_every_admission_asks_for_a_download(self):
        """Jobs, sign-ins, conversations and lab runs all ask busyReason() under its lock (JobSessions, AuthLabActivity)."""
        text = (LAB / "src/AuthLabActivity.java").read_text(encoding="utf-8")
        body = text[text.index("static String busyReason()"):]
        self.assertIn("ModuleStore.holdsDevice()", body[:body.index("\n    }")])

    def test_the_splits_are_the_bundles(self):
        self.assertEqual(set(bundle.PLAY_MODULES), set(self.files))

    def test_each_file_the_app_looks_for_is_in_that_module(self):
        archives = {bundle.archive_file(asset): split for asset, split in bundle.PLAY_ARCHIVES.items()}
        for split, files in self.files.items():
            for name in files:
                self.assertEqual(split, archives.get(name) or bundle.module_of(name), name)
        looked_for = {name for files in self.files.values() for name in files}
        self.assertLessEqual(set(archives), looked_for, "an archive the app does not wait for")


class Bundle(unittest.TestCase):
    def test_archive_names_fit_the_library_folder(self):
        self.assertEqual("libpba_tools_tree_zip.so", bundle.archive_file("tools-tree.zip"))
        java = (LAB.parent / "android-lab-common/src/com/vokativ/phoneagent/lab/HarnessEnv.java").read_text()
        self.assertIn('return "libpba_" + asset.replaceAll("[^a-z0-9]+", "_") + ".so";', java)

    def test_deflated_size(self):
        data = os.urandom(5000) + bytes(3 << 20)
        packer = zlib.compressobj(6, zlib.DEFLATED, -15)
        self.assertEqual(len(packer.compress(data) + packer.flush()), bundle.deflated_size(io.BytesIO(data)))


class Manifest(unittest.TestCase):
    def test_only_the_id_moves_and_class_names_stay(self):
        before, after = ET.fromstring(MANIFEST), ET.fromstring(play_build.manifest_for(MANIFEST, PLAY))
        self.assertEqual(PLAY, after.get("package"))
        old = before.get("package")
        names = lambda root: [e.get(A + "name") for e in root.find("application")]
        self.assertEqual([old + n if n.startswith(".") else n for n in names(before)], names(after))
        self.assertEqual(old + ".AuthLabApplication", after.find("application").get(A + "name"))
        self.assertEqual([PLAY + ".outputs"], [p.get(A + "authorities") for p in after.iter("provider")])

    def test_the_library_joins_only_with_play(self):
        self.assertNotIn("play.core", play_build.manifest_for(MANIFEST, PLAY))
        self.assertIn("PlayCoreDialogWrapperActivity", play_build.manifest_for(MANIFEST, PLAY, play=True))

    def test_the_release_manifest_passes_the_release_rules(self):
        text = play_build.manifest_for(release_build.release_manifest_text(MANIFEST), PLAY, play=True)
        release_build.check_manifest_or_raise(release_build.parse_manifest_xml(text), "play")

    def test_googles_library_is_named_only_in_src_play(self):
        for path in (LAB / "src").glob("*.java"):
            self.assertIsNone(re.search(r"com\.google\.android\.(play|gms)", path.read_text(encoding="utf-8")), path.name)


class Flag(unittest.TestCase):
    def run_build(self, *arguments):
        return subprocess.run([sys.executable, LAB / "build.py", *arguments], capture_output=True, text=True)

    def test_play_combines_only_with_release(self):
        for other in ("--bundle", "--fixture", "--verify-only", "--compile-check"):
            result = self.run_build("--play", other)
            self.assertEqual(2, result.returncode, other)
            self.assertIn("--play builds the Google Play bundle", result.stderr)

    def test_an_upload_needs_a_version_code(self):
        result = self.run_build("--play", "--release", "--release-keystore", "/nonexistent")
        self.assertEqual(2, result.returncode)
        self.assertIn("needs --version-code", result.stderr)


if __name__ == "__main__":
    unittest.main()
