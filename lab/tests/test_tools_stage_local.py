"""`lab/android-tools-lab/stage.py --local-only` (restage_local): swap our own rebuilds into an existing toolset stage and change nothing
else (22 November 2026, the 16 KB rebuild of libwebp, libandroid-utimes and libandroid-complex-math; backlog §15).

Pins down, with made-up .deb files in a temporary cache:
- a local package replaces the staged Termux one: its .deb and files land, a file only the old version had is removed, the pin in
  inputs.json says `repo: local` with the new hash, every other pin and the wheels stay byte for byte;
- a second run changes nothing; a .deb that does not match local-packages.json, a package the stage does not have, a dependency the
  stage does not have, a staged .deb that changed since it was pinned, and a file that became a directory are each refused, with the stage untouched;
- with two packages, a refusal of the second leaves the first untouched too (everything is checked before anything is written);
- a run stopped while it saves the .debs (after the files were replaced; before a save, or after a .deb was written but before it
  replaced the old one) leaves inputs.json as it was, and the next run finishes it.
"""
import hashlib
import importlib.util
import io
import json
import shutil
import tarfile
import tempfile
import unittest
from pathlib import Path
from unittest import mock

LAB = Path(__file__).resolve().parents[1]
_spec = importlib.util.spec_from_file_location("tools_stage_local_test", LAB / "android-tools-lab" / "stage.py")
stage = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(stage)


def deb(files):
    """An ar archive with a data.tar.gz holding `files` ({path under the Termux prefix: bytes})."""
    tar = io.BytesIO()
    with tarfile.open(fileobj=tar, mode="w:gz") as archive:
        for path, content in files.items():
            info = tarfile.TarInfo("./" + stage.PREFIX + path)
            if content is None:            # a directory
                info.type = tarfile.DIRTYPE
                archive.addfile(info)
                continue
            info.size = len(content)
            archive.addfile(info, io.BytesIO(content))
    payload = tar.getvalue()
    member = b"data.tar.gz".ljust(16) + b"0".ljust(12) + b"0".ljust(6) + b"0".ljust(6) + b"100644".ljust(8) \
        + str(len(payload)).encode().ljust(10) + b"`\n"
    return b"!<arch>\n" + member + payload + (b"\n" if len(payload) % 2 else b"")


def pin(name, version, data, repo="termux"):
    return {"package": name, "version": version, "filename": f"{name}_{version}_aarch64.deb",
            "sha256": hashlib.sha256(data).hexdigest(), "size": len(data), "repo": repo}


class RestageLocalTest(unittest.TestCase):
    def setUp(self):
        self.root = Path(tempfile.mkdtemp())
        self.addCleanup(shutil.rmtree, self.root)
        self.cache, self.local = self.root / "cache", self.root / "local-debs"
        self.manifest = self.root / "local-packages.json"
        for directory in (self.cache / "debs", self.local):
            directory.mkdir(parents=True)
        self.old = deb({"lib/libwebp.so": b"old webp", "lib/libwebpdecoder.so": b"old decoder", "share/old-only.txt": b"x"})
        self.other = deb({"bin/jq": b"jq"})
        self.new = deb({"lib/libwebp.so": b"new webp", "lib/libwebpdecoder.so": b"new decoder"})
        pins = [pin("jq", "1.8", self.other), pin("libwebp", "1.6.0", self.old), pin("zlib", "1.3", deb({"lib/libz.so": b"z"}))]
        for item, data in zip(pins, (self.other, self.old)):
            (self.cache / "debs" / item["filename"]).write_bytes(data)
            stage.extract(data, self.cache / "usr")
        self.inputs = {"schema": 1, "termux_index_sha256": "a" * 64, "tur_index_sha256": "b" * 64, "local_manifest_sha256": None,
                       "groups": {"media": ["libwebp"]}, "termux_debs": pins, "wheels": [{"name": "six"}]}
        (self.cache / "inputs.json").write_text(json.dumps(self.inputs))
        self.write_local(self.new, "zlib | giflib, zlib")
        for name, value in (("CACHE", self.cache), ("LOCAL_DEBS", self.local), ("LOCAL_MANIFEST", self.manifest)):
            patcher = mock.patch.object(stage, name, value)
            patcher.start()
            self.addCleanup(patcher.stop)

    def write_local(self, data, depends, name="libwebp", stored=None, more=None):
        """local-packages.json with `name` (and `more`: {name: data}); each .deb in local-debs/ under Termux's file name, as our
        rebuilds keep it (`stored`: other bytes than the manifest says)."""
        packages = {}
        for package, content, saved in [(name, data, stored)] + [(n, d, None) for n, d in (more or {}).items()]:
            filename = next((p["filename"] for p in self.inputs["termux_debs"] if p["package"] == package), f"{package}_1.6.0_aarch64.deb")
            (self.local / filename).write_bytes(saved if saved is not None else content)
            packages[package] = {"version": "1.6.0-1", "filename": filename, "sha256": hashlib.sha256(content).hexdigest(),
                                 "size": len(content), "depends": depends if package == name else ""}
        self.manifest.write_text(json.dumps({"schema": 1, "packages": packages}))

    def stage_zlib(self):
        """Put the pinned zlib .deb into the stage too, so it can be replaced; returns the new zlib build."""
        old = deb({"lib/libz.so": b"z"})
        (self.cache / "debs/zlib_1.3_aarch64.deb").write_bytes(old)
        stage.extract(old, self.cache / "usr")
        return deb({"lib/libz.so": b"new z"})

    def snapshot(self):
        return {str(p.relative_to(self.cache)): p.read_bytes() for p in sorted(self.cache.rglob("*")) if p.is_file()}

    def test_a_refused_second_package_leaves_the_first_untouched(self):
        new_zlib = deb({"lib/libz.so": b"new z"})       # the staged zlib .deb is missing: refused after libwebp was checked
        self.write_local(self.new, "zlib", more={"zlib": new_zlib})
        before = self.snapshot()
        with self.assertRaises(ValueError):
            stage.restage_local()
        self.assertEqual(self.snapshot(), before)

    def test_a_run_stopped_while_saving_is_finished_by_the_next(self):
        self.write_local(self.new, "zlib", more={"zlib": self.stage_zlib()})
        before = (self.cache / "inputs.json").read_bytes()
        old_zlib = (self.cache / "debs/zlib_1.3_aarch64.deb").read_bytes()
        real_save, calls = stage.save, []

        def save_once(path, data):
            calls.append(path)
            real_save(path, data)
            if len(calls) == 2:
                raise KeyboardInterrupt        # zlib's .deb written in full, not yet moved over the old one
        with mock.patch.object(stage, "save", side_effect=save_once), self.assertRaises(KeyboardInterrupt):
            stage.restage_local()
        self.assertEqual((self.cache / "debs/zlib_1.3_aarch64.deb").read_bytes(), old_zlib)
        self.assertEqual((self.cache / "inputs.json").read_bytes(), before)
        self.assertEqual((self.cache / "usr/lib/libz.so").read_bytes(), b"new z")     # the files went first
        with mock.patch("sys.stdout", new=io.StringIO()) as out:
            stage.restage_local()
        self.assertEqual(sorted(c["package"] for c in json.loads(out.getvalue())["replaced"]), ["libwebp", "zlib"])
        after = {p["package"]: p for p in json.loads((self.cache / "inputs.json").read_text())["termux_debs"]}
        self.assertEqual((after["libwebp"]["repo"], after["zlib"]["repo"]), ("local", "local"))
        self.assertEqual((self.cache / "usr/lib/libwebp.so").read_bytes(), b"new webp")
        self.assertFalse((self.cache / "usr/share/old-only.txt").exists())

    def test_replaces_only_the_local_package(self):
        with mock.patch("sys.stdout", new=io.StringIO()):
            stage.restage_local()
        usr = self.cache / "usr"
        self.assertEqual((usr / "lib/libwebp.so").read_bytes(), b"new webp")
        self.assertEqual((usr / "lib/libwebpdecoder.so").read_bytes(), b"new decoder")
        self.assertFalse((usr / "share/old-only.txt").exists())
        self.assertEqual((usr / "bin/jq").read_bytes(), b"jq")
        self.assertEqual((self.cache / "debs/libwebp_1.6.0_aarch64.deb").read_bytes(), self.new)
        after = json.loads((self.cache / "inputs.json").read_text())
        self.assertEqual(after["termux_debs"][1], {**pin("libwebp", "1.6.0-1", self.new, repo="local"), "filename": "libwebp_1.6.0_aarch64.deb"})
        self.assertEqual(after["termux_debs"][0], self.inputs["termux_debs"][0])
        self.assertEqual(after["termux_debs"][2], self.inputs["termux_debs"][2])
        for key in ("termux_index_sha256", "tur_index_sha256", "groups", "wheels"):
            self.assertEqual(after[key], self.inputs[key])
        self.assertEqual(after["local_manifest_sha256"], hashlib.sha256(self.manifest.read_bytes()).hexdigest())
        first = (self.cache / "inputs.json").read_bytes()
        with mock.patch("sys.stdout", new=io.StringIO()) as out:
            stage.restage_local()
        self.assertEqual(json.loads(out.getvalue())["replaced"], [])
        self.assertEqual((self.cache / "inputs.json").read_bytes(), first)

    def test_refusals(self):
        cases = {
            "mismatch": lambda: self.write_local(self.new, "zlib", stored=self.new + b"x"),
            "not staged": lambda: self.write_local(self.new, "zlib", name="libnew"),
            "dependency": lambda: self.write_local(self.new, "zlib, libheif"),
            "versioned dependency": lambda: self.write_local(self.new, "zlib (>= 1.4)"),
            "file becomes a directory": lambda: self.write_local(
                deb({"lib/libwebp.so": b"new webp", "share/old-only.txt": None}), "zlib"),
            "changed": lambda: (self.cache / "debs/libwebp_1.6.0_aarch64.deb").write_bytes(b"tampered"),
        }
        before = (self.cache / "inputs.json").read_bytes()
        for label, arrange in cases.items():
            with self.subTest(label):
                self.write_local(self.new, "zlib")
                (self.cache / "debs/libwebp_1.6.0_aarch64.deb").write_bytes(self.old)
                arrange()
                with self.assertRaises(ValueError):
                    stage.restage_local()
                self.assertEqual((self.cache / "inputs.json").read_bytes(), before)


if __name__ == "__main__":
    unittest.main()
