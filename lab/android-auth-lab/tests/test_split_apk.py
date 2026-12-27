"""split_apk.py on the workstation, with stand-ins for the SDK tools: the base APK without the module's files, the split APK with the
module manifest and files, every file checked against the build's record, and the failure paths that must leave nothing behind. The
stand-ins copy files (zipalign, apksigner) and put the manifest text into a zip (aapt2); they do not align, sign or compile anything.
Not covered, on purpose: that the real aapt2 accepts the manifest, that zipalign -P 16 and apksigner accept the output, and that Android
installs the pair and extracts the split's libraries (docs/PLAY_MODULES.md section 4: run split_apk.py on a real APK, then the tablet).

    python3 -m unittest discover -s lab/android-auth-lab/tests -v
"""
import hashlib
import inspect
import json
import os
import pathlib
import stat
import sys
import tempfile
import unittest
import unittest.mock
import xml.etree.ElementTree as ET
import zipfile

HERE = pathlib.Path(__file__).resolve().parent
LAB = HERE.parent
sys.path.insert(0, str(LAB))
sys.path.insert(0, str(HERE))
import play_modules as pm  # noqa: E402
import split_apk as sa  # noqa: E402
import test_play_modules as tpm  # noqa: E402

SIGNER_A, SIGNER_B = "ab" * 32, "cd" * 32
OTHER, TOOLSET_SO = b"toolset-file" * 5, b"bash" * 9

AAPT2 = """#!{python}
import sys, zipfile
a = sys.argv[1:]
text = open(a[a.index("--manifest") + 1], "rb").read()
with zipfile.ZipFile(a[a.index("-o") + 1], "w") as z:
    z.writestr("AndroidManifest.xml", text)
    z.writestr("resources.arsc", b"arsc")
"""
ZIPALIGN = """#!{python}
import shutil, sys
a = sys.argv[1:]
if a[0] != "-c":
    shutil.copyfile(a[-2], a[-1])
"""
APKSIGNER = """#!{python}
import os, shutil, sys
a = sys.argv[1:]
if a[0] == "sign":
    shutil.copyfile(a[-1], a[a.index("--out") + 1])
else:
    name = os.path.basename(a[-1])
    bad = name == os.environ.get("STUB_DIFFERENT")
    if name != os.environ.get("STUB_NO_SIGNER"):
        print("Signer #1 certificate DN: CN=Android Auth Lab")
        print("Signer #1 certificate SHA-256 digest: " + ("cd" * 32 if bad else "ab" * 32))
    if name == os.environ.get("STUB_TWO_SIGNERS"):
        print("Signer #2 certificate SHA-256 digest: " + "ef" * 32)
"""


def sha(data):
    return hashlib.sha256(data).hexdigest()


def libs(**changes):
    """The native files of a complete fake build, by APK entry: OMP's two module files, the files the base keeps (the shim, the toolset's,
    every libvibe_* one) and `changes` by file name. tpm.provenance() records all of them, so an APK without one is refused."""
    files = {"libomp_exec.so": tpm.OMP_EXEC, "libomp_natives.so": tpm.OMP_NATIVES, "libomp_compat.so": tpm.COMPAT,
             "libbash_exec.so": TOOLSET_SO, **tpm.VIBE, **changes}
    return {f"lib/arm64-v8a/{name}": data for name, data in files.items()}


class SplitApkTest(unittest.TestCase):
    def setUp(self):
        # OMP is paused (D65), so the module table has no OMP module; the split mechanics are generic and keep OMP's two files as the
        # fixture. test_a_paused_module_is_refused_and_vibe_is_the_default runs without this.
        patcher = unittest.mock.patch.dict(pm.MODULES, {"omp": pm.ALL_MODULES["omp"]})
        patcher.start()
        self.addCleanup(patcher.stop)
        self.directory = tempfile.TemporaryDirectory()
        self.root = pathlib.Path(self.directory.name)
        self.addCleanup(self.directory.cleanup)
        self.tools = {}
        for name, text in (("aapt2", AAPT2), ("zipalign", ZIPALIGN), ("apksigner", APKSIGNER)):
            path = self.root / name
            path.write_text(text.format(python=sys.executable))
            path.chmod(stat.S_IRWXU)
            self.tools[name] = path
        self.tools["android.jar"] = self.root / "android.jar"
        self.keystore = self.root / "lab.keystore"
        self.keystore.write_bytes(b"key")
        self.out = self.root / "out"

    def make(self, prov=None, entries=None):
        entries = {**libs(), "assets/other.bin": OTHER} if entries is None else entries
        prov = tpm.provenance(toolset={"native": [{"apk_name": "libbash_exec.so", "size": len(TOOLSET_SO), "sha256": sha(TOOLSET_SO)}]}) \
            if prov is None else prov
        apk = tpm.make_apk(self.root, prov, entries)
        with zipfile.ZipFile(apk, "a") as archive:  # the old signature files and a directory entry, as in a signed APK
            for name in ("META-INF/AUTH-LAB.SF", "META-INF/AUTH-LAB.RSA", "META-INF/MANIFEST.MF"):
                archive.writestr(name, b"old signature")
            archive.writestr("lib/", b"")
            archive.writestr(zipfile.ZipInfo("assets/deflated.txt"), b"deflate me " * 50, zipfile.ZIP_DEFLATED)
        return apk

    def build(self, apk=None, harness="omp", **keywords):
        return sa.build(apk or self.make(), self.out, harness=harness, tools=self.tools, keystore=self.keystore, **keywords)

    def test_base_has_everything_but_the_module_files_and_old_signatures(self):
        apk = self.make()
        result = self.build(apk)
        with zipfile.ZipFile(result["base"]) as base, zipfile.ZipFile(apk) as source:
            names = set(base.namelist())
            self.assertFalse({"lib/arm64-v8a/libomp_exec.so", "lib/arm64-v8a/libomp_natives.so", "lib/"} & names)
            self.assertFalse([n for n in names if n.startswith("META-INF")])
            expected = set(source.namelist()) - {"lib/arm64-v8a/libomp_exec.so", "lib/arm64-v8a/libomp_natives.so", "lib/"} \
                - {n for n in source.namelist() if n.startswith("META-INF")}
            self.assertEqual(names, expected)
            for name in names:
                self.assertEqual(base.read(name), source.read(name), name)
                self.assertEqual(base.getinfo(name).compress_type, source.getinfo(name).compress_type, name)
        self.assertEqual(result["base_entries"], len(expected))

    def test_split_has_the_manifest_and_exactly_the_module_files_stored(self):
        result = self.build()
        with zipfile.ZipFile(result["split"]) as split:
            libs = {i.filename: i for i in split.infolist() if i.filename.startswith("lib/")}
            self.assertEqual(set(libs), {"lib/arm64-v8a/libomp_exec.so", "lib/arm64-v8a/libomp_natives.so"})
            self.assertEqual(split.read("lib/arm64-v8a/libomp_exec.so"), tpm.OMP_EXEC)
            self.assertEqual(split.read("lib/arm64-v8a/libomp_natives.so"), tpm.OMP_NATIVES)
            self.assertTrue(all(i.compress_type == zipfile.ZIP_STORED for i in libs.values()))
            self.assertEqual(sorted(set(split.namelist()) - set(libs)), ["AndroidManifest.xml", "resources.arsc"])
            root = ET.fromstring(split.read("AndroidManifest.xml"))
        android = "{http://schemas.android.com/apk/res/android}"
        self.assertEqual(root.get("package"), pm.PACKAGE)
        self.assertEqual(root.get("split"), "harness_omp")
        self.assertEqual(root.get(android + "isFeatureSplit"), "true")
        self.assertEqual(root.get(android + "versionCode"), "42")  # the base's, read from its binary manifest
        self.assertEqual(root.find("uses-sdk").get(android + "minSdkVersion"), "30")
        application = root.find("application")
        self.assertEqual(application.get(android + "extractNativeLibs"), "true")
        self.assertEqual(application.get(android + "hasCode"), "false")

    def test_the_vibe_module_takes_every_libvibe_file_of_the_build_including_the_ones_named_by_hash(self):
        result = self.build(harness="vibe")
        wanted = {f"lib/arm64-v8a/{name}" for name in tpm.VIBE}
        with zipfile.ZipFile(result["split"]) as split, zipfile.ZipFile(result["base"]) as base:
            self.assertEqual({n for n in split.namelist() if n.startswith("lib/")}, wanted)
            self.assertEqual(split.read("lib/arm64-v8a/libvibe_x_0123456789ab.so"), tpm.VIBE["libvibe_x_0123456789ab.so"])
            self.assertFalse([n for n in base.namelist() if "libvibe_" in n])
            self.assertIn("lib/arm64-v8a/libomp_exec.so", base.namelist())  # only the module's own files leave the base
        self.assertEqual(set(result["moved_files"]), set(tpm.VIBE))

    def test_the_split_manifest_has_no_distribution_metadata(self):
        text = sa.split_manifest("omp", 42, 30, {"omp": pm.MODULES["omp"]})
        self.assertNotIn("dist", text)
        ET.fromstring(text)

    def test_result_lists_paths_hashes_and_sizes_of_the_files_on_disk(self):
        apk = self.make()
        result = self.build(apk)
        for key in ("base", "split"):
            self.assertEqual(result["sha256s"][key], sha(pathlib.Path(result[key]).read_bytes()))
            self.assertEqual(result["bytes"][key], pathlib.Path(result[key]).stat().st_size)
        self.assertEqual(result["sha256s"]["source"], sha(apk.read_bytes()))
        self.assertEqual(result["signer_sha256"], SIGNER_A)
        self.assertEqual(result["version_code"], 42)
        self.assertEqual(sorted(p.name for p in self.out.iterdir()), ["base.apk", "split.apk"])  # no intermediate left
        json.dumps(result)

    def test_a_module_file_that_differs_from_the_record_removes_the_output(self):
        apk = self.make(entries=libs(**{"libomp_exec.so": b"x" * len(tpm.OMP_EXEC)}))
        with self.assertRaisesRegex(ValueError, "does not match the build's record"):
            self.build(apk)
        self.assertFalse(self.out.exists())

    def test_a_kept_native_file_that_differs_from_the_record_removes_the_output(self):
        for name in ("libomp_compat.so", "libbash_exec.so"):  # one from native_map, one from the toolset's record
            apk = self.make(entries=libs(**{name: b"tampered"}))
            with self.assertRaisesRegex(ValueError, "does not match the build's record"):
                self.build(apk)
            self.assertFalse(self.out.exists(), name)

    def test_a_recorded_native_file_missing_from_the_apk_is_refused(self):
        apk = self.make(entries={n: d for n, d in libs().items() if not n.endswith("libomp_compat.so")})
        with self.assertRaisesRegex(ValueError, "lacks: lib/arm64-v8a/libomp_compat.so"):
            self.build(apk)
        self.assertFalse(self.out.exists())

    def test_a_signer_that_differs_from_the_source_removes_the_output(self):
        with unittest.mock.patch.dict(os.environ, {"STUB_DIFFERENT": "split.apk"}):
            with self.assertRaisesRegex(ValueError, "signer of the new APKs differs"):
                self.build()
        self.assertFalse(self.out.exists())

    def test_more_than_one_signer_is_refused_whichever_apk_has_it(self):
        for who in ("fake.apk", "base.apk"):  # the source with two signers, then a new APK with two
            with unittest.mock.patch.dict(os.environ, {"STUB_TWO_SIGNERS": who}):
                with self.assertRaisesRegex(ValueError, "expected exactly one signer certificate .*reported 2"):
                    self.build()
            self.assertFalse(self.out.exists(), who)

    def test_no_reported_signer_is_refused(self):
        with unittest.mock.patch.dict(os.environ, {"STUB_NO_SIGNER": "fake.apk"}):
            with self.assertRaisesRegex(ValueError, "reported 0"):
                self.build()
        self.assertFalse(self.out.exists())

    def test_a_native_file_the_record_does_not_list_is_refused_not_copied_unchecked(self):
        apk = self.make(entries={**libs(), "lib/arm64-v8a/libsneaky.so": b"not in the record"})
        with self.assertRaisesRegex(ValueError, "libsneaky.so is a native file the build's record does not list"):
            self.build(apk)
        self.assertFalse(self.out.exists())

    def test_a_failing_tool_removes_the_output_and_says_which(self):
        bad = self.root / "zipalign-bad"
        bad.write_text(f"#!{sys.executable}\nimport sys\nprint('boom', file=sys.stderr)\nsys.exit(3)\n")
        bad.chmod(stat.S_IRWXU)
        self.tools["zipalign"] = bad
        with self.assertRaisesRegex(ValueError, "zipalign-bad failed .3.: boom"):
            self.build()
        self.assertFalse(self.out.exists())

    def test_an_existing_output_is_refused_and_left_alone(self):
        self.out.mkdir()
        (self.out / "keep").write_text("mine")
        with self.assertRaisesRegex(ValueError, "output exists"):
            self.build()
        self.assertEqual((self.out / "keep").read_text(), "mine")

    def test_a_missing_keystore_is_refused_and_none_is_created(self):
        self.keystore.unlink()
        with self.assertRaisesRegex(ValueError, "keystore"):
            self.build()
        self.assertFalse(self.keystore.exists())
        self.assertFalse(self.out.exists())

    def test_a_paused_module_is_refused_and_vibe_is_the_default(self):
        with unittest.mock.patch.dict(pm.MODULES, clear=True):
            pm.MODULES.update({h: s for h, s in pm.ALL_MODULES.items() if h not in pm.PAUSED_HARNESSES})
            with self.assertRaisesRegex(ValueError, "omp is paused"):
                self.build(harness="omp")
            self.assertFalse(self.out.exists())
        self.assertEqual(inspect.signature(sa.build).parameters["harness"].default, "vibe")

    def test_an_unknown_module_is_refused(self):
        with self.assertRaisesRegex(ValueError, "unknown module"):
            self.build(harness="claude")

    def test_an_apk_without_a_record_of_the_module_file_is_refused(self):
        prov = tpm.provenance(native_map=[tpm.record("libomp_compat.so", tpm.COMPAT)])
        with self.assertRaisesRegex(ValueError, "not in the build's native_map"):
            self.build(self.make(prov=prov))
        self.assertFalse(self.out.exists())

    def test_the_sdk_is_located_by_the_same_layout_build_py_uses(self):
        with self.assertRaisesRegex(ValueError, "SDK aapt2 not found"):
            sa.tool_paths(self.root / "no-sdk")
        sdk = self.root / "sdk"
        for name in ("aapt2", "zipalign", "apksigner"):
            (sdk / "build-tools" / sa.BUILD_TOOLS).mkdir(parents=True, exist_ok=True)
            (sdk / "build-tools" / sa.BUILD_TOOLS / name).write_text("")
        (sdk / "platforms" / sa.PLATFORM).mkdir(parents=True)
        (sdk / "platforms" / sa.PLATFORM / "android.jar").write_text("")
        with unittest.mock.patch.dict(os.environ, {"JAVA_HOME": "/somewhere"}):
            found = sa.tool_paths(sdk)
        self.assertEqual(found["android.jar"], (sdk / "platforms" / sa.PLATFORM / "android.jar").resolve())


if __name__ == "__main__":
    unittest.main()
