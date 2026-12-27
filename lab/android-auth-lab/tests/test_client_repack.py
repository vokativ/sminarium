"""client_repack.py: the copy has no natives and no big assets, keeps the code, is stored and 16 KB aligned, and is signed by the same key as
the source; a wrong key, a colliding output path and a failed signing leave everything as it was. The zip and tool-choice parts run
everywhere; the signing part needs the Android SDK build-tools and a JDK (it skips, saying why, when they are missing)."""
import hashlib
import shutil
import struct
import subprocess
import sys
import tempfile
import unittest
import zipfile
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
import client_repack  # noqa: E402

MANIFEST = '<manifest xmlns:android="http://schemas.android.com/apk/res/android" package="x.y"/>'
SDK = Path.home() / "Android/Sdk"


def fake_apk(path):
    with zipfile.ZipFile(path, "w", zipfile.ZIP_DEFLATED) as z:
        z.writestr("AndroidManifest.xml", b"manifest")
        z.writestr("classes.dex", b"dex" * 100)
        z.writestr("resources.arsc", b"arsc" * 100)
        z.writestr("assets/build-provenance.json", b"{}")
        z.writestr("assets/native-map.json", b"{}")
        z.writestr("assets/tools-tree.zip", b"big" * 1000)
        z.writestr("assets/pi-runtime.zip", b"big" * 1000)
        z.writestr("lib/arm64-v8a/libcodex_exec.so", b"elf" * 1000)
        z.writestr("META-INF/OLD.RSA", b"sig")


class Strip(unittest.TestCase):
    def test_no_natives_no_big_assets_code_kept_and_stored(self):
        with tempfile.TemporaryDirectory() as tmp:
            source, target = Path(tmp) / "a.apk", Path(tmp) / "b.apk"
            fake_apk(source)
            client_repack.strip(source, target)
            with zipfile.ZipFile(target) as z:
                self.assertEqual(set(z.namelist()), {"AndroidManifest.xml", "classes.dex", "resources.arsc",
                                                     "assets/build-provenance.json", "assets/native-map.json"})
                self.assertTrue(all(i.compress_type == zipfile.ZIP_STORED for i in z.infolist()))
                self.assertEqual(z.read("classes.dex"), b"dex" * 100)


def fake_manifest(min_sdk, target_sdk=36):
    """The parts of a compiled manifest patch_min_sdk reads: a resource map naming android:minSdkVersion and targetSdkVersion, and their entries."""
    ids = struct.pack("<II", client_repack.MIN_SDK_ATTRIBUTE, 0x01010270)
    entries = b"".join(struct.pack("<IiHBBI", name, -1, 8, 0, 0x10, value) for name, value in ((0, min_sdk), (1, target_sdk)))
    return struct.pack("<HHI", 3, 8, 0) + struct.pack("<HHI", 0x0180, 8, 8 + len(ids)) + ids + b"\x00" * 8 + entries


class MinSdk(unittest.TestCase):
    def test_only_the_min_sdk_entry_changes(self):
        before = fake_manifest(30)
        after = client_repack.patch_min_sdk(before, 29)
        self.assertEqual(after, fake_manifest(29))
        self.assertNotEqual(before, after)

    def test_a_manifest_without_the_attribute_is_refused(self):
        with self.assertRaises(SystemExit):
            client_repack.patch_min_sdk(struct.pack("<HHI", 3, 8, 0) + struct.pack("<HHII", 0x0180, 8, 12, 0x01010270), 29)

    def test_strip_patches_only_the_manifest(self):
        with tempfile.TemporaryDirectory() as tmp:
            source, target = Path(tmp) / "a.apk", Path(tmp) / "b.apk"
            with zipfile.ZipFile(source, "w") as z:
                z.writestr("AndroidManifest.xml", fake_manifest(30))
                z.writestr("classes.dex", b"dex")
            client_repack.strip(source, target, 29)
            with zipfile.ZipFile(target) as z:
                self.assertEqual(z.read("AndroidManifest.xml"), fake_manifest(29))
                self.assertEqual(z.read("classes.dex"), b"dex")


class BuildTools(unittest.TestCase):
    def make(self, root, name, tools=("zipalign", "apksigner")):
        folder = root / "build-tools" / name
        folder.mkdir(parents=True)
        for tool in tools:
            (folder / tool).write_text("")
        return folder

    def test_newest_numeric_stable_with_both_tools(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            self.make(root, "9.0.0")
            newest = self.make(root, "36.0.0")
            self.make(root, "36.0.0-rc5")
            self.make(root, "37.0.0", tools=("zipalign",))
            (root / "build-tools" / "38.0.0").write_text("not a directory")
            self.assertEqual(client_repack.build_tools(root), newest)

    def test_none_usable_is_an_error(self):
        with tempfile.TemporaryDirectory() as tmp:
            with self.assertRaises(SystemExit):
                client_repack.build_tools(tmp)


def sdk_ready():
    try:
        client_repack.build_tools(SDK)
    except SystemExit:
        return False
    return bool(shutil.which("keytool")) and bool(list(SDK.glob("platforms/android-*/android.jar")))


@unittest.skipUnless(sdk_ready(), "needs a JDK (keytool) and the Android SDK build-tools and platform")
class Signing(unittest.TestCase):
    def setUp(self):
        self.dir = tempfile.TemporaryDirectory()
        self.tmp = Path(self.dir.name)
        self.addCleanup(self.dir.cleanup)
        self.tools = client_repack.build_tools(SDK)
        self.key = self.keystore("k")
        self.source = self.signed_source(self.key)

    def keystore(self, name):
        path = self.tmp / (name + ".keystore")
        subprocess.run(["keytool", "-genkeypair", "-keystore", path, "-storetype", "JKS", "-storepass", "android", "-keypass", "android",
                        "-alias", "auth-lab", "-keyalg", "RSA", "-keysize", "2048", "-validity", "30", "-dname", "CN=" + name, "-noprompt"],
                       check=True, capture_output=True)
        return path

    def signed_source(self, key):
        android_jar = sorted(SDK.glob("platforms/android-*/android.jar"))[-1]
        (self.tmp / "AndroidManifest.xml").write_text(MANIFEST)
        (self.tmp / "res").mkdir(exist_ok=True)
        (self.tmp / "res/values").mkdir(exist_ok=True)
        (self.tmp / "res/values/s.xml").write_text('<resources><string name="a">b</string></resources>')
        compiled = self.tmp / "compiled.zip"
        subprocess.run([self.tools / "aapt2", "compile", "--dir", self.tmp / "res", "-o", compiled], check=True, capture_output=True)
        base = self.tmp / "base.apk"
        subprocess.run([self.tools / "aapt2", "link", "--manifest", self.tmp / "AndroidManifest.xml", "-I", android_jar, "-o", base, compiled],
                       check=True, capture_output=True)
        with zipfile.ZipFile(base) as z:
            content = {i.filename: z.read(i) for i in z.infolist()}
        self.assertIn("resources.arsc", content)
        unsigned = self.tmp / "unsigned.apk"
        with zipfile.ZipFile(unsigned, "w", zipfile.ZIP_STORED) as z:
            for name, data in content.items():
                z.writestr(name, data)
            z.writestr("classes.dex", b"dex")
            z.writestr("lib/arm64-v8a/libx.so", b"elf" * 100)
            z.writestr("assets/tools-tree.zip", b"big" * 100)
        signed = self.tmp / "signed.apk"
        subprocess.run([self.tools / "apksigner", "sign", "--ks", key, "--ks-key-alias", "auth-lab", "--ks-pass", "pass:android",
                        "--key-pass", "pass:android", "--v4-signing-enabled", "false", "--out", signed, unsigned], check=True, capture_output=True)
        return signed

    def test_stripped_aligned_stored_and_same_signer(self):
        out = self.tmp / "client.apk"
        digest = client_repack.repack(self.source, out, self.key, SDK)
        self.assertEqual(digest, hashlib.sha256(out.read_bytes()).hexdigest())
        self.assertEqual(client_repack.signer(self.tools, out), client_repack.signer(self.tools, self.source))
        subprocess.run([self.tools / "zipalign", "-c", "-P", "16", "4", out], check=True)
        with zipfile.ZipFile(out) as z:
            self.assertFalse([n for n in z.namelist() if n.startswith("lib/") or n == "assets/tools-tree.zip"])
            self.assertIn("classes.dex", z.namelist())
            self.assertEqual(z.getinfo("resources.arsc").compress_type, zipfile.ZIP_STORED)
        self.assertEqual(sorted(p.name for p in self.tmp.glob(".client-repack-*")), [])

    def test_a_stale_sidecar_is_removed(self):
        out = self.tmp / "client.apk"
        Path(str(out) + ".idsig").write_text("old")
        client_repack.repack(self.source, out, self.key, SDK)
        self.assertFalse(Path(str(out) + ".idsig").exists())

    def test_another_key_is_refused_and_an_earlier_output_stays(self):
        out = self.tmp / "client.apk"
        out.write_bytes(b"earlier output")
        with self.assertRaises(SystemExit):
            client_repack.repack(self.source, out, self.keystore("other"), SDK)
        self.assertEqual(out.read_bytes(), b"earlier output")
        self.assertEqual(sorted(p.name for p in self.tmp.glob(".client-repack-*")), [])

    def test_a_failed_signing_keeps_an_earlier_output(self):
        out = self.tmp / "client.apk"
        out.write_bytes(b"earlier output")
        with self.assertRaises(subprocess.CalledProcessError):
            client_repack.repack(self.source, out, self.key, SDK, password="wrong")
        self.assertEqual(out.read_bytes(), b"earlier output")

    def test_output_may_not_be_the_source_or_the_key(self):
        before = self.source.read_bytes()
        with self.assertRaises(SystemExit):
            client_repack.repack(self.source, self.source, self.key, SDK)
        with self.assertRaises(SystemExit):
            client_repack.repack(self.source, self.key, self.key, SDK)
        link = self.tmp / "link.apk"
        link.symlink_to(self.source)
        with self.assertRaises(SystemExit):
            client_repack.repack(self.source, link, self.key, SDK)
        self.assertEqual(self.source.read_bytes(), before)
        self.assertTrue(self.key.exists())

    def test_the_password_is_not_on_the_command_line(self):
        seen = []
        real = subprocess.run

        def spy(command, *args, **kwargs):
            seen.append([str(c) for c in command])
            return real(command, *args, **kwargs)
        client_repack.subprocess.run = spy
        try:
            client_repack.repack(self.source, self.tmp / "c.apk", self.key, SDK, password="android")
        finally:
            client_repack.subprocess.run = real
        signing = [c for c in seen if "sign" in c]
        self.assertTrue(signing)
        self.assertFalse([a for c in signing for a in c if a.startswith("pass:")])


if __name__ == "__main__":
    unittest.main()
