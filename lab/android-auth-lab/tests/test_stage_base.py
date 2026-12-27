"""stage_base.py: the pins it reads and rewrites, and its check of an Alpine package. No network: the packages are made here."""
import base64
import fcntl
import gzip
import hashlib
import importlib.util
import io
import re
import tarfile
import tempfile
import unittest
from pathlib import Path
from unittest import mock

LAB = Path(__file__).resolve().parents[1]
_spec = importlib.util.spec_from_file_location("stage_base", LAB / "stage_base.py")
stage_base = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(stage_base)


def part(files):
    raw = io.BytesIO()
    with tarfile.open(fileobj=raw, mode="w") as archive:
        for name, body in files.items():
            info = tarfile.TarInfo(name)
            info.size = len(body)
            archive.addfile(info, io.BytesIO(body))
    return gzip.compress(raw.getvalue())


def apk(files):
    data = part(files)
    control = part({".PKGINFO": f"pkgname = x\ndatahash = {hashlib.sha256(data).hexdigest()}\n".encode()})
    return part({".SIGN.RSA.x": b"s"}) + control + data, "Q1" + base64.b64encode(hashlib.sha1(control).digest()).decode()


class PinsTest(unittest.TestCase):
    def test_the_node_pins_of_the_builder_are_found_and_replaced(self):
        text = stage_base.PINS.read_text(encoding="utf-8")
        found, _ = stage_base.pins(text)
        self.assertTrue(any(pattern.startswith("nodejs-lts_") for pattern, _ in found))
        self.assertTrue(all(pattern.endswith("_aarch64.deb") for pattern, _ in found))
        new = stage_base.with_pins(text, [{"Filename": "pool/main/n/nodejs-lts/nodejs-lts_99_aarch64.deb", "SHA256": "a" * 64}])
        self.assertEqual([("nodejs-lts_99_aarch64.deb", "a" * 64)], stage_base.pins(new)[0])
        self.assertEqual(text.count("_x86_64.deb"), new.count("_x86_64.deb"), "the other architecture's pins stay")
        compile(new, "build.py", "exec")

    def test_a_pinned_package_that_is_gone_stops_and_is_named(self):
        index = {"zlib": {"Filename": "pool/main/z/zlib/zlib_1_aarch64.deb", "SHA256": "b" * 64}}
        self.assertEqual([index["zlib"]], stage_base.pinned_packages(index, [("zlib_1*_aarch64.deb", "b" * 64)]))
        with self.assertRaisesRegex(SystemExit, "c-ares_1.*--current"):
            stage_base.pinned_packages(index, [("zlib_1*_aarch64.deb", "b" * 64), ("c-ares_1*_aarch64.deb", "c" * 64)])

    def test_the_alpine_and_zxing_pins_of_the_builder_are_found(self):
        text = stage_base.BUILD.read_text(encoding="utf-8")
        directories = {path.split("/")[0] for _, path, _, _ in stage_base.ALPINE_PIN.findall(text)}
        self.assertEqual({directory for _, directory in stage_base.ALPINE_PACKAGES}, directories)
        self.assertIn(stage_base.ZXING_NAME, text)
        self.assertRegex(text, re.compile(r'^ZXING_SHA256 = "[0-9a-f]{64}"', re.M))


    def test_an_index_cannot_put_code_into_the_builder(self):
        """Review of PR #228: the pins are written into a Python file that the next step runs."""
        text = stage_base.PINS.read_text(encoding="utf-8")
        for name, sha256 in (('x"),__import__("os").system("id"),("_1_aarch64.deb', "a" * 64), ("x\n_1.deb", "a" * 64), ("x\\_1.deb", "a" * 64),
                             ("*_1.deb", "a" * 64), ("..", "a" * 64), ("x_1.deb", 'a"' * 32), ("x_1.deb", "a" * 63)):
            with self.subTest(name=name), self.assertRaisesRegex(SystemExit, "unusable file name or checksum"):
                stage_base.with_pins(text, [{"Filename": "pool/" + name, "SHA256": sha256}])


def deb(entries):
    """A .deb with a data.tar of (name, body) files and (name, None, target) links."""
    raw = io.BytesIO()
    with tarfile.open(fileobj=raw, mode="w") as archive:
        for name, body, *link in entries:
            info = tarfile.TarInfo("./" + stage_base.tools_stage.PREFIX + name)
            if link:
                info.type, info.linkname = tarfile.SYMTYPE, link[0]
                archive.addfile(info)
            else:
                info.size = len(body)
                archive.addfile(info, io.BytesIO(body))
    data = raw.getvalue()
    return b"!<arch>\n" + f"{'data.tar':<16}{0:<12}{0:<6}{0:<6}{100644:<8}{len(data):<10}`\n".encode() + data


class ExtractTest(unittest.TestCase):
    """Review of PR #228: a package writes only under the staging folder."""

    def extract(self, entries):
        with tempfile.TemporaryDirectory() as base:
            usr = Path(base) / "usr"
            (Path(base) / "outside").mkdir()
            stage_base.tools_stage.extract(deb(entries), usr)
            return {p.relative_to(usr).as_posix() for p in usr.rglob("*") if not p.is_dir() or p.is_symlink()}

    def test_files_and_inner_links_are_written(self):
        self.assertEqual({"lib/a.so.1", "lib/a.so", "bin/x"}, self.extract([
            ("lib/a.so.1", b"a"), ("lib/a.so", None, "a.so.1"), ("bin/x", None, "/data/data/com.termux/files/usr/lib/a.so.1")]))

    def test_links_out_and_writes_through_a_link_are_refused(self):
        for entries in ([("lib", None, "../../outside")], [("lib", None, "/tmp")], [("lib/x", None, "../../outside")],
                        [("lib", None, "/data/data/com.termux/files/usr/../../../../../tmp")]):
            with self.subTest(entries=entries), self.assertRaisesRegex(ValueError, "Link out of the prefix"):
                self.extract(entries)
        with self.assertRaisesRegex(ValueError, "Path through a link"):
            self.extract([("real/a", b"a"), ("lib", None, "real"), ("lib/b", b"b")])


    def test_the_root_is_a_real_folder(self):
        """Fix check 2 of PR #228: a link in place of the prefix would send every later file next to the staging folder."""
        for target in (".", "..", "/data/data/com.termux/files/usr"):
            with self.subTest(target=target), self.assertRaisesRegex(ValueError, "prefix itself is not a directory"):
                self.extract([(".", None, target), ("a", b"a")])
        with self.assertRaisesRegex(ValueError, "prefix itself is not a directory"):
            self.extract([(".", b"a")])
        with tempfile.TemporaryDirectory() as base:
            (Path(base) / "usr").symlink_to(base)
            with self.assertRaisesRegex(ValueError, "staging folder is a link"):
                stage_base.tools_stage.extract(deb([("a", b"a")]), Path(base) / "usr")


class NodeCacheTest(unittest.TestCase):
    """Review of PR #228: an interrupted run is never taken for a complete cache."""

    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.cache = Path(folder.name) / "cache"
        self.cache.mkdir()
        self.pins = Path(folder.name) / "build.py"
        self.pins.write_text(stage_base.PINS.read_text(encoding="utf-8"))
        self.debs = {"nodejs-lts": deb([("bin/node", b"node")]), "zlib": deb([("lib/libz.so.1.3", b"z"), ("lib/libz.so.1", None, "libz.so.1.3")])}
        index = {name: {"Package": name, "Filename": f"pool/{name}_1_aarch64.deb", "SHA256": hashlib.sha256(data).hexdigest(),
                        "Depends": "zlib" if name == "nodejs-lts" else ""} for name, data in self.debs.items()}
        self.fail_on = None

        def fetch(url):
            if "Packages" in url:
                return b""
            name = url.rsplit("/", 1)[1].split("_")[0]
            if name == self.fail_on:
                raise KeyboardInterrupt
            return self.debs[name]
        for patch in (mock.patch.object(stage_base, "CACHE", self.cache), mock.patch.object(stage_base, "PINS", self.pins),
                      mock.patch.object(stage_base.tools_stage, "fetch", fetch), mock.patch.object(stage_base.tools_stage, "parse_index", lambda _: index)):
            patch.start()
            self.addCleanup(patch.stop)

    def test_a_run_that_is_interrupted_leaves_nothing_and_the_next_one_finishes(self):
        before = self.pins.read_text()
        self.fail_on = "zlib"
        with self.assertRaises(KeyboardInterrupt):
            stage_base.stage_node(True)
        self.assertEqual([], list(self.cache.iterdir()))
        self.assertEqual(before, self.pins.read_text())
        self.fail_on = None
        self.assertEqual(["nodejs-lts_1_aarch64.deb", "zlib_1_aarch64.deb"], stage_base.stage_node(True))
        self.assertEqual("already in the cache", stage_base.stage_node(True))

    def test_a_run_stopped_between_the_two_moves_is_finished_by_the_next_one(self):
        """Fix check 2 of PR #228."""
        rename = Path.rename

        def stop(path, target):
            if Path(target).name == "node-aarch64-debs":
                raise KeyboardInterrupt
            return rename(path, target)
        with mock.patch.object(Path, "rename", stop), self.assertRaises(KeyboardInterrupt):
            stage_base.stage_node(True)
        self.assertEqual(["node-aarch64-extract"], [p.name for p in self.cache.iterdir()])
        for current in (False, True):   # the pins are already the new ones, so either way of running it again works
            with self.subTest(current=current):
                self.assertEqual(2, len(stage_base.stage_node(current)))
                self.assertEqual("already in the cache", stage_base.stage_node(current))
                (self.cache / "node-aarch64-debs").rename(self.cache.parent / f"debs-{current}")
        self.assertEqual([], [p.name for p in self.pins.parent.iterdir() if p.name.endswith(".part")])

    def test_the_whole_run_holds_the_shared_staging_lock(self):
        """Fix check 3 of PR #228: a second run must not take away what the first one has just put in place."""
        held = []

        def probe(*_):
            with (self.cache / ".staging.lock").open("a") as other:
                try:
                    fcntl.flock(other, fcntl.LOCK_EX | fcntl.LOCK_NB)
                except BlockingIOError:
                    held.append(True)
        with mock.patch.object(stage_base, "stage_zxing", probe), mock.patch.object(stage_base, "stage_alpine", probe), \
                mock.patch.object(stage_base, "stage_node", probe), mock.patch("sys.argv", ["stage_base.py"]), mock.patch("builtins.print"):
            stage_base.main()
        self.assertEqual([True] * 3, held)

    def test_a_missing_or_changed_link_stops(self):
        """Fix check 2 of PR #228: the build resolves libraries through these links."""
        stage_base.stage_node(True)
        link = self.cache / "node-aarch64-extract" / stage_base.tools_stage.PREFIX / "lib/libz.so.1"
        link.unlink()
        with self.assertRaisesRegex(SystemExit, "Move it away"):
            stage_base.stage_node(True)
        link.symlink_to("other")
        with self.assertRaisesRegex(SystemExit, "Move it away"):
            stage_base.stage_node(True)

    def test_a_part_that_is_missing_changed_or_not_pinned_here_stops(self):
        stage_base.stage_node(True)
        node = self.cache / "node-aarch64-extract" / stage_base.tools_stage.PREFIX / "bin/node"
        node.write_bytes(b"other")
        with self.assertRaisesRegex(SystemExit, "Move it away"):
            stage_base.stage_node(True)
        node.write_bytes(b"node")
        self.assertEqual("already in the cache", stage_base.stage_node(False))
        (self.cache / "node-aarch64-debs" / "zlib_1_aarch64.deb").unlink()
        with self.assertRaisesRegex(SystemExit, "Move it away"):
            stage_base.stage_node(True)


class AlpineTest(unittest.TestCase):
    def test_a_good_package_passes_and_gives_its_files(self):
        data, checksum = apk({"lib/ld-musl-aarch64.so.1": b"elf"})
        stage_base.check_apk(data, checksum, "x")
        self.assertEqual({"lib/ld-musl-aarch64.so.1": b"elf"}, stage_base.apk_files(data))

    def test_changed_files_or_another_checksum_are_refused(self):
        data, checksum = apk({"lib/a": b"one"})
        other, _ = apk({"lib/a": b"two"})
        signature, control, _ = stage_base.gzip_members(data)
        with self.assertRaisesRegex(SystemExit, "SHA-256 mismatch"):
            stage_base.check_apk(signature + control + stage_base.gzip_members(other)[2], checksum, "x")
        with self.assertRaisesRegex(SystemExit, "does not match Alpine's index"):
            stage_base.check_apk(other, checksum, "x")

    def test_a_path_out_of_the_target_is_refused(self):
        with self.assertRaisesRegex(SystemExit, "unsafe path"):
            stage_base.apk_files(apk({"lib/../../x": b"a"})[0])


if __name__ == "__main__":
    unittest.main()
