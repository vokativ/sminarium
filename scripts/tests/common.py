"""Shared helpers for the workstation tests in this directory. Nothing here touches a device: `adb` is a fake
(scripts/tests/fakes/adb) found first on PATH, and every lock file lives in a temporary directory.

Run all of them: python3 -m unittest discover -s scripts/tests
"""
import os
import pathlib
import shutil
import tempfile
import time
import unittest

HERE = pathlib.Path(__file__).resolve().parent
REPO = HERE.parent.parent
FAKES = HERE / "fakes"
TABLET = REPO / "scripts" / "tablet"
INSTALL_AND_TEST = REPO / "scripts" / "install-and-test"
RUN_SELFTEST = REPO / "lab" / "android-tools-lab" / "run_selftest.sh"


class FakeAdbCase(unittest.TestCase):
    """A temporary directory (self.dir), the fake adb's state directory (self.fake), and self.env with the fake first on PATH,
    the tablet lock and the OMP review lock moved into the temporary directory, and HOME there too."""

    def setUp(self):
        self.dir = pathlib.Path(tempfile.mkdtemp(prefix="tablet-test-"))
        self.addCleanup(shutil.rmtree, self.dir, ignore_errors=True)
        self.fake = self.dir / "fake-adb"
        (self.fake / "data").mkdir(parents=True)
        self.lock = self.dir / "tablet.lock"
        self.omp_lock = self.dir / "omp.lock"
        self.env = {k: v for k, v in os.environ.items() if not k.startswith(("TABLET_", "INSTALL", "SELFTEST_", "OMP_"))}
        self.env.update({
            "PATH": f"{FAKES}:{os.environ['PATH']}", "FAKE_ADB_DIR": str(self.fake), "HOME": str(self.dir),
            "TABLET_LOCK": str(self.lock), "OMP_REVIEW_LOCK": str(self.omp_lock), "TABLET_SERIAL": "TESTSERIAL",
            "TABLET_LOCK_WAIT": "5", "INSTALL_SETTLE_SECONDS": "0", "USER": "tester", "AAPT2": str(FAKES / "aapt2"), "ANDROID_HOME": "",
        })

    def adb_log(self):
        path = self.fake / "log"
        return path.read_text().splitlines() if path.exists() else []

    def put(self, name, text):
        path = self.fake / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(text if isinstance(text, bytes) else text.encode())
        return path


def wait_for(condition, seconds=10, message="timed out"):
    deadline = time.time() + seconds
    while time.time() < deadline:
        value = condition()
        if value:
            return value
        time.sleep(0.05)
    raise AssertionError(message)
