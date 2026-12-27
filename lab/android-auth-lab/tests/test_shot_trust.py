"""shot_trust.py: when a screenshot of the phone app may be kept (workstation only, no adb). One check serves phone_client_test.shot and screen_walk.py: the installed APK is the file
PBA_SHOTS_APK, the build-provenance.json beside it binds that APK's dex to the sources of PairActivity, ScanActivity and Ui, and those sources set FLAG_SECURE (re-review of #184).

    python3 -m unittest lab/android-auth-lab/tests/test_shot_trust.py -v
"""
import hashlib
import json
import pathlib
import sys
import tempfile
import types
import unittest
import zipfile
from unittest import mock

HERE = pathlib.Path(__file__).resolve().parent
LAB = HERE.parent
sys.path.insert(0, str(LAB))
import phone_client_test as pct  # noqa: E402
import shot_trust  # noqa: E402

SOURCES = {"src/PairActivity.java": "class PairActivity { void onCreate() { Ui.secure(this); } }", "src/ScanActivity.java": "class ScanActivity { void onCreate() { Ui.secure(this); } }",
           "src/Ui.java": "class Ui { static void secure(Activity a) { a.getWindow().setFlags(FLAG_SECURE, FLAG_SECURE); } }"}


def sha(data):
    return hashlib.sha256(data if isinstance(data, bytes) else data.encode()).hexdigest()


class Device:
    package = "com.vokativ.phoneagent.authlab"

    def __init__(self, installed_sha):
        self.installed_sha, self.log = installed_sha, []

    def adb(self, *args, timeout=60):
        command = args[-1]
        self.log.append(command)
        if command.startswith("pm path"):
            return 0, "package:/data/app/x/base.apk\n"
        if command.startswith("sha256sum"):
            return 0, f"{self.installed_sha}  /data/app/x/base.apk\n"
        return 1, ""


class Build:
    """A made-up build in a temporary folder: the tree's sources, the APK with its dex, and the provenance beside it."""

    def __init__(self, tmp, sources=None, dex=b"DEXBYTES"):
        self.tmp = pathlib.Path(tmp)
        self.tree = self.tmp / "tree"
        for name, text in (sources or SOURCES).items():
            (self.tree / name).parent.mkdir(parents=True, exist_ok=True)
            (self.tree / name).write_text(text, encoding="utf-8")
        self.apk = self.tmp / "out" / "auth-lab.apk"
        self.apk.parent.mkdir()
        with zipfile.ZipFile(self.apk, "w") as archive:
            archive.writestr("classes.dex", dex)
            archive.writestr("AndroidManifest.xml", b"manifest")
        self.record = {"dex_outputs": {"classes.dex": {"sha256": sha(dex), "size": len(dex)}},
                       "source_inputs": {name: {"sha256": sha((self.tree / name).read_bytes()), "size": 1} for name in SOURCES}}

    def write(self):
        (self.apk.parent / "build-provenance.json").write_text(json.dumps(self.record), encoding="utf-8")
        return self

    def device(self):
        return Device(sha(self.apk.read_bytes()))

    def trusted(self, env=None):
        env = {"PBA_SHOTS_APK": str(self.apk)} if env is None else env
        with mock.patch.dict(shot_trust.os.environ, env), mock.patch.object(shot_trust, "HERE", self.tree):
            return shot_trust.trusted(self.device())


class Trust(unittest.TestCase):
    def setUp(self):
        self.dir = tempfile.TemporaryDirectory()
        self.addCleanup(self.dir.cleanup)

    def build(self, **kwargs):
        return Build(self.dir.name, **kwargs)

    def test_matching_provenance_is_trusted(self):
        self.assertEqual(self.build().write().trusted(), (True, ""))

    def test_a_matching_apk_without_provenance_is_not(self):
        ok, why = self.build().trusted()
        self.assertFalse(ok)
        self.assertIn("build-provenance.json", why)

    def test_a_tampered_provenance_is_not(self):
        cases = {}
        build = self.build()
        build.record["dex_outputs"]["classes.dex"]["sha256"] = "0" * 64
        cases["another dex recorded"] = build
        for name in SOURCES:
            other = Build(pathlib.Path(self.dir.name) / name.split("/")[-1], sources=SOURCES)
            other.record["source_inputs"][name]["sha256"] = "1" * 64
            cases[f"another {name} recorded"] = other
        missing = Build(pathlib.Path(self.dir.name) / "missing", sources=SOURCES)
        del missing.record["source_inputs"]["src/Ui.java"]
        cases["a source not recorded"] = missing
        for label, tampered in cases.items():
            with self.subTest(label):
                self.assertFalse(tampered.write().trusted()[0])

    def test_a_dex_that_is_not_the_recorded_one_or_an_extra_dex_is_not_trusted(self):
        build = self.build().write()
        with zipfile.ZipFile(build.apk, "a") as archive:
            archive.writestr("classes2.dex", b"EXTRA")
        self.assertIn("dex", build.trusted()[1])
        self.assertFalse(build.trusted()[0])
        swapped = Build(pathlib.Path(self.dir.name) / "swapped").write()
        with zipfile.ZipFile(swapped.apk, "w") as archive:
            archive.writestr("classes.dex", b"OLDER BUILD")
        self.assertFalse(swapped.trusted()[0], "provenance of one APK beside another")

    def test_sources_that_do_not_set_flag_secure_are_not_trusted_even_when_recorded(self):
        for name, plain in (("src/PairActivity.java", "class PairActivity { }"), ("src/ScanActivity.java", "class ScanActivity { }"), ("src/Ui.java", "class Ui { }")):
            with self.subTest(name):
                build = Build(pathlib.Path(self.dir.name) / name.split("/")[-1], sources={**SOURCES, name: plain}).write()
                ok, why = build.trusted()
                self.assertFalse(ok)
                self.assertIn(name, why)

    def test_a_working_tree_that_moved_on_from_the_build_is_not_trusted(self):
        build = self.build().write()
        (build.tree / "src/PairActivity.java").write_text(SOURCES["src/PairActivity.java"] + "// edited", encoding="utf-8")
        self.assertFalse(build.trusted()[0])

    def test_an_installed_apk_that_is_not_the_named_file_or_an_unset_variable_is_not_trusted(self):
        build = self.build().write()
        with mock.patch.dict(shot_trust.os.environ, {"PBA_SHOTS_APK": str(build.apk)}), mock.patch.object(shot_trust, "HERE", build.tree):
            self.assertFalse(shot_trust.trusted(Device("0" * 64))[0])
        with mock.patch.dict(shot_trust.os.environ, {}):
            shot_trust.os.environ.pop("PBA_SHOTS_APK", None)
            self.assertFalse(shot_trust.trusted(build.device())[0])

    def test_the_real_tree_sets_flag_secure_where_the_provenance_looks(self):
        for name, needle in shot_trust.SECURE_SOURCES.items():
            self.assertIn(needle, (LAB / name).read_text(encoding="utf-8"), name)

    def test_phone_client_test_takes_no_picture_on_a_matching_apk_without_provenance(self):
        build = self.build()  # no provenance file
        dev = build.device()
        dev.is_emulator = lambda: True
        dev.serial = "emulator-5554"
        run = types.SimpleNamespace(dev=dev, notes=[], note=lambda text: run.notes.append(text))
        with mock.patch.dict(pct.os.environ, {"PBA_SHOTS": self.dir.name + "/shots", "PBA_SHOTS_APK": str(build.apk)}), mock.patch.object(shot_trust, "HERE", build.tree), \
                mock.patch.object(pct.subprocess, "run") as screencap:
            pct.shot(run, "x")
        screencap.assert_not_called()
        self.assertFalse((pathlib.Path(self.dir.name) / "shots").exists())
        self.assertIn("withheld", run.notes[0])


if __name__ == "__main__":
    unittest.main()
