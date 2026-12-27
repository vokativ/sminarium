"""bundle.py on the workstation: which native file lands in which module (every one exactly once), the module manifests, the strings,
the BundleConfig, the size parser, and that `build.py --bundle` is an opt-in that cannot be combined with --release. No SDK, no cache,
no bundletool, nothing is run besides build.py's argument parser.
The provenance is the trimmed record of a real build (fixtures/play-build-provenance.json: 17 native_map records, 12 toolset records)
plus the Mistral Vibe files, which that fixture predates. Not covered, on purpose: aapt2, bundletool and the install (run
`build.py --bundle` and docs/PRODUCT_PACKAGING.md section 8.8 for the real run).

    python3 -m unittest discover -s lab/android-auth-lab/tests -p test_bundle.py -v
"""
import copy
import hashlib
import io
import json
import pathlib
import subprocess
import sys
import types
import unittest
import unittest.mock
import xml.etree.ElementTree as ET

HERE = pathlib.Path(__file__).resolve().parent
LAB = HERE.parent
sys.path.insert(0, str(LAB))
import bundle  # noqa: E402

VIBE = ("libvibe_compat.so", "libvibe_glibc_ld.so", "libvibe_python_exec.so", "libvibe_rs_exec.so", "libvibe_runtime.so",
        "libvibe_x_0123456789ab.so")


def sha(data):
    return hashlib.sha256(data).hexdigest()


def provenance():
    record = json.loads((HERE / "fixtures/play-build-provenance.json").read_text())
    for name in VIBE:
        record["native_map"].append({"apk_entry": "lib/arm64-v8a/" + name, "extracted_filename": name, "needed_name": name,
                                     "sha256": sha(name.encode()), "size": len(name)})
    return record


def names(record):
    return [item["extracted_filename"] for item in record["native_map"]] + [item["apk_name"] for item in record["toolset"]["native"]]


class Layout(unittest.TestCase):
    def test_every_native_file_in_exactly_one_module(self):
        record = provenance()
        everything = names(record)
        modules = bundle.plan(record, everything)
        placed = [name for files in modules.values() for name in files]
        self.assertEqual(sorted(placed), sorted(everything))
        self.assertEqual(len(placed), len(set(placed)))
        self.assertEqual(set(modules), set(bundle.MODULES))

    def test_each_harness_owns_its_files_and_the_rest_is_the_core(self):
        modules = bundle.plan(provenance(), names(provenance()))
        self.assertEqual(sorted(modules["harness_codex"]), ["libcodex_code_mode_host_exec.so", "libcodex_exec.so"])
        self.assertEqual(sorted(modules["harness_claude"]), ["libclaude_exec.so"])
        self.assertEqual(sorted(modules["harness_agy"]), ["libagy_exec.so"])
        self.assertEqual(sorted(modules["harness_vibe"]), sorted(VIBE))
        core = modules["host_core"]
        # the shared runtime and the whole toolset: Claude Code and Codex need them too, so they are never in a harness module
        for shared in ("libnode_exec.so", "libmusl_loader_exec.so", "libmusl_stdcxx.so", "libexe_override.so", "libptyrun_exec.so",
                       "libbash_exec.so", "libgit_exec.so"):
            self.assertIn(shared, core)
        self.assertFalse([n for n in core if n.startswith("libvibe_")])

    def test_records_keep_their_hash_and_size(self):
        modules = bundle.plan(provenance(), names(provenance()))
        self.assertEqual(modules["harness_agy"]["libagy_exec.so"], {"sha256": next(
            i["sha256"] for i in provenance()["native_map"] if i["extracted_filename"] == "libagy_exec.so"),
            "size": next(i["size"] for i in provenance()["native_map"] if i["extracted_filename"] == "libagy_exec.so")})

    def test_file_missing_from_the_apk_is_refused(self):
        everything = names(provenance())
        with self.assertRaisesRegex(ValueError, "differ from the build's record"):
            bundle.plan(provenance(), [n for n in everything if n != "libbash_exec.so"])

    def test_file_in_the_apk_but_not_recorded_is_refused(self):
        with self.assertRaisesRegex(ValueError, "differ from the build's record"):
            bundle.plan(provenance(), [*names(provenance()), "libsurprise_exec.so"])

    def test_file_twice_in_the_apk_is_refused(self):
        with self.assertRaisesRegex(ValueError, "twice"):
            bundle.plan(provenance(), [*names(provenance()), "libbash_exec.so"])

    def test_name_recorded_by_both_lists_is_refused(self):
        record = provenance()
        record["toolset"]["native"].append(copy.deepcopy(record["toolset"]["native"][0]))
        with self.assertRaisesRegex(ValueError, "twice"):
            bundle.plan(record, names(record)[:-1])
        record = provenance()
        clash = copy.deepcopy(record["toolset"]["native"][0])
        clash["apk_name"] = "libcodex_exec.so"
        record["toolset"]["native"].append(clash)
        with self.assertRaisesRegex(ValueError, "twice"):
            bundle.plan(record, names(record)[:-1])

    def test_record_without_a_hash_is_refused(self):
        record = provenance()
        del record["native_map"][0]["sha256"]
        with self.assertRaisesRegex(ValueError, "no SHA-256"):
            bundle.plan(record, names(record))

    def test_wrong_entry_path_in_the_record_is_refused(self):
        record = provenance()
        record["native_map"][0]["apk_entry"] = "lib/x86_64/libcodex_exec.so"
        with self.assertRaisesRegex(ValueError, "recorded at"):
            bundle.plan(record, names(record))

    def test_a_build_without_a_harness_is_refused_not_shipped_empty(self):
        record = provenance()
        record["native_map"] = [i for i in record["native_map"] if i["extracted_filename"] != "libagy_exec.so"]
        with self.assertRaisesRegex(ValueError, "harness_agy would be empty"):
            bundle.plan(record, names(record))

    def test_module_of_and_spec(self):
        bundle.check_spec()
        self.assertEqual(bundle.module_of("libvibe_x_deadbeef0000.so"), "harness_vibe")
        self.assertEqual(bundle.module_of("libcodex_exec.so"), "harness_codex")
        self.assertEqual(bundle.module_of("libcurl_exec.so"), "host_core")
        self.assertEqual(bundle.module_of("libomp_exec.so"), "host_core")   # paused (D65): not packaged; if it returns it needs its own module

    def test_spec_with_a_file_claimed_twice_is_refused(self):
        saved = bundle.MODULES
        try:
            bundle.MODULES = {**saved, "harness_x": {"title": "X", "files": ("libcodex_exec.so",), "prefix": None}}
            with self.assertRaisesRegex(ValueError, "repeated"):
                bundle.check_spec()
            with self.assertRaisesRegex(ValueError, "claimed by"):
                bundle.module_of("libcodex_exec.so")
        finally:
            bundle.MODULES = saved


class Classify(unittest.TestCase):
    def test_every_apk_entry_has_a_place(self):
        expect = {"lib/arm64-v8a/libbash_exec.so": "native", "classes.dex": "dex", "classes2.dex": "dex",
                  "assets/tools-tree.zip": "asset", "assets/art/a.webp": "asset", "AndroidManifest.xml": "skip", "resources.arsc": "skip",
                  "META-INF/CERT.RSA": "skip", "assets/art/": "skip"}
        for entry, kind in expect.items():
            self.assertEqual(bundle.classify(entry), kind, entry)

    def test_an_entry_twice_in_the_apk_is_refused_before_it_is_indexed(self):
        with self.assertRaisesRegex(ValueError, "entry twice: lib/arm64-v8a/libbash_exec.so"):
            bundle.entry_kinds(["classes.dex", "lib/arm64-v8a/libbash_exec.so", "lib/arm64-v8a/libbash_exec.so"])
        self.assertEqual(bundle.entry_kinds(["classes.dex"]), {"classes.dex": "dex"})

    def test_the_launcher_icon_resources_are_skipped_not_packed_twice(self):
        for entry in ("res/drawable/ic_launcher_foreground.xml", "res/drawable-nodpi-v4/ic_launcher_monochrome.png", "res/mipmap-anydpi-v21/ic_launcher.xml"):
            self.assertEqual(bundle.classify(entry), "skip", entry)

    def test_unknown_entries_are_refused(self):
        for entry in ("lib/x86_64/libx.so", "lib/arm64-v8a/sub/libx.so", "res/raw/x.bin", "root/x", "kotlin/x.kotlin_module"):
            with self.assertRaises(ValueError, msg=entry):
                bundle.classify(entry)


class Texts(unittest.TestCase):
    def test_module_manifest(self):
        text = bundle.module_manifest("com.vokativ.phoneagent.authlab", "harness_vibe", 123, 30)
        root = ET.fromstring(text)
        android, dist = "{http://schemas.android.com/apk/res/android}", "{http://schemas.android.com/apk/distribution}"
        self.assertEqual(root.get("split"), "harness_vibe")
        self.assertEqual(root.get(android + "versionCode"), "123")
        self.assertEqual(root.get(android + "isFeatureSplit"), "true")
        self.assertEqual(root.find("uses-sdk").get(android + "minSdkVersion"), "30")
        module = root.find(dist + "module")
        self.assertEqual(module.get(dist + "title"), "@string/module_title_harness_vibe")
        self.assertIsNotNone(module.find(f"{dist}delivery/{dist}install-time"))
        self.assertIsNone(module.find(f"{dist}delivery/{dist}on-demand"))
        self.assertEqual(module.find(f"{dist}delivery/{dist}install-time/{dist}removable").get(dist + "value"), "true")
        self.assertEqual(module.find(dist + "fusing").get(dist + "include"), "true")   # the universal APK includes it
        application = root.find("application")
        self.assertEqual(application.get(android + "hasCode"), "false")
        self.assertEqual(application.get(android + "extractNativeLibs"), "true")

    def test_sizing_manifest_is_on_demand_and_not_fused(self):
        root = ET.fromstring(bundle.module_manifest("p.q", "host_core", 5, 30, "on-demand"))
        dist = "{http://schemas.android.com/apk/distribution}"
        self.assertIsNotNone(root.find(f"{dist}module/{dist}delivery/{dist}on-demand"))
        self.assertEqual(root.find(f"{dist}module/{dist}fusing").get(dist + "include"), "false")
        with self.assertRaises(ValueError):
            bundle.module_manifest("p.q", "host_core", 5, 30, "conditional")

    def test_every_module_has_a_title_string(self):
        root = ET.fromstring(bundle.strings_xml())
        found = {item.get("name"): item.text for item in root.findall("string")}
        self.assertEqual(found, {"module_title_" + split: spec["title"] for split, spec in bundle.MODULES.items()})

    def test_bundle_config_keeps_native_libraries_compressed(self):
        self.assertIs(bundle.BUNDLE_CONFIG["optimizations"]["uncompressNativeLibraries"]["enabled"], False)

    def test_size_parser(self):
        self.assertEqual(bundle.parse_size("MIN,MAX\n100,200\n"), {"min": 100, "max": 200})
        for bad in ("", "MIN,MAX\n", "100,200\n", "MIN,MAX\n1,2\n3,4\n"):
            with self.assertRaises(ValueError):
                bundle.parse_size(bad)

    def test_checked_copy(self):
        data = b"program" * 100
        out = io.BytesIO()
        bundle._copy_checked(io.BytesIO(data), out, sha(data), len(data))
        self.assertEqual(out.getvalue(), data)
        with self.assertRaisesRegex(ValueError, "differ"):
            bundle._copy_checked(io.BytesIO(data), io.BytesIO(), sha(b"other"), len(data))
        with self.assertRaisesRegex(ValueError, "differ"):
            bundle._copy_checked(io.BytesIO(data), io.BytesIO(), sha(data), len(data) + 1)


class Prerequisites(unittest.TestCase):
    def test_a_missing_bundletool_names_the_command_that_stages_it(self):
        class Probe:
            @staticmethod
            def pinned(name, fetch=False):
                raise SystemExit("missing /x/bundletool-all-1.18.3.jar: run with --fetch")
        saved = bundle._probe
        bundle._probe = lambda: Probe
        try:
            with self.assertRaisesRegex(ValueError, "bundle.py --fetch-bundletool"):
                bundle.bundletool_jar()
        finally:
            bundle._probe = saved

    def test_build_checks_bundletool_before_the_apk_build(self):
        text = (LAB / "build.py").read_text()
        self.assertLess(text.index("bundle.bundletool_jar()"), text.index("def _terminated"))
        self.assertLess(text.index("bundle.bundletool_jar()"), text.index("mapping, native = library_closure("))
        self.assertIn("bundle.EXTRA_FREE_GIB if bundling and min_free else 0", text)   # --min-free-gb 0 stays "no check"

    def test_bundletool_scratch_dir_is_one_argument_not_a_tool_option(self):
        text = (LAB / "bundle.py").read_text()
        self.assertNotIn("JAVA_TOOL_OPTIONS\"", text)   # JAVA_TOOL_OPTIONS splits on spaces in the path
        self.assertIn('f"-Djava.io.tmpdir={tmp}"', text)

    def test_bundletool_runs_from_a_private_verified_copy(self):
        import tempfile
        data = b"a stand-in for the pinned jar"

        loads = []

        def load():   # every real `_probe()` call loads the probe module anew, so a pin may differ between calls
            loads.append(1)
            return types.SimpleNamespace(PINS={"bundletool": (f"bundletool-all-{len(loads)}.jar", None, hashlib.sha256(data).hexdigest(), None)},
                                         pinned=lambda name, fetch=False: shared)

        with tempfile.TemporaryDirectory() as folder, unittest.mock.patch.object(bundle, "_probe", load):
            shared = pathlib.Path(folder) / "shared.jar"
            work = pathlib.Path(folder) / "work"
            work.mkdir()
            shared.write_bytes(b"some other bytes")
            with self.assertRaisesRegex(ValueError, "differs from the pin"):
                bundle.private_bundletool(work)
            self.assertFalse((work / "bundletool.jar").exists())
            shared.write_bytes(data)
            copy, name = bundle.private_bundletool(work)
            self.assertEqual(len(loads), 2)   # one load per call (the refused one and this one), never two in one call
            self.assertEqual(name, "bundletool-all-2.jar")
            shared.write_bytes(b"changed after the check")
            self.assertEqual(copy.read_bytes(), data)   # the copy is what runs; the shared file may change from here on
        self.assertNotIn("bundletool_jar()", "\n".join(line for line in (LAB / "bundle.py").read_text().splitlines() if '"-jar"' in line))

    def test_fetch_uses_a_temporary_file_of_its_own(self):
        text = (LAB.parent / "android-play-probe" / "build.py").read_text()
        self.assertIn("uuid.uuid4().hex[:8]}.part", text)

    def test_tools_run_with_a_utf8_locale(self):
        self.assertEqual(bundle._tool_env("/jdk/bin/java")["LC_ALL"], "C.UTF-8")   # a non-ASCII output path must open in bundletool

    def test_tool_output_stays_off_stdout(self):
        code = ("import sys; sys.path.insert(0, %r); import bundle; bundle._run([sys.executable, '-c', 'print(\\'tool says hi\\')'])" % str(LAB))
        result = subprocess.run([sys.executable, "-c", code], capture_output=True, text=True, timeout=60)
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(result.stdout, "")   # build.py's single JSON result line must be the only thing on stdout
        self.assertIn("tool says hi", result.stderr)

    def test_scratch_is_never_deleted_by_bundle_py(self):
        text = (LAB / "bundle.py").read_text()
        self.assertNotIn("rmtree", text)   # BuildRun's mount-safe cleanup removes staging/
        self.assertIn("bundle.build_bundle(apk, run, staging,", (LAB / "build.py").read_text())

    def test_sizing_uses_the_sdk_aapt2(self):
        self.assertIn('f"--aapt2={aapt2}"', (LAB / "bundle.py").read_text())

    def test_apk_and_bundle_are_made_from_one_manifest_snapshot(self):
        text = (LAB / "build.py").read_text()
        self.assertIn('shutil.copyfile(SOURCE / "AndroidManifest.xml", manifest_snapshot)', text)
        self.assertIn("manifest_file = manifest_snapshot or SOURCE", text)
        self.assertIn('manifest_snapshot if manifest_snapshot and name == "AndroidManifest.xml"', text)

    def test_manifest_must_be_the_one_the_apk_was_linked_from(self):
        text = (LAB / "bundle.py").read_text()
        self.assertIn('provenance["source_inputs"]["AndroidManifest.xml"]["sha256"]', text)


class BuildFlag(unittest.TestCase):
    def run_build(self, *flags):
        return subprocess.run([sys.executable, str(LAB / "build.py"), *flags], capture_output=True, text=True, timeout=120)

    def test_bundle_is_off_unless_asked(self):
        text = (LAB / "build.py").read_text()
        self.assertIn('getattr(arguments, "bundle", False)', text)
        self.assertIn('parser.add_argument("--bundle", action="store_true"', text)

    def test_bundle_cannot_be_combined_with_a_release_or_a_check(self):
        for other in ("--verify-only", "--update-lock"):
            result = self.run_build("--bundle", other)
            self.assertEqual(result.returncode, 2, result.stderr)
            self.assertIn("--bundle builds from a finished lab APK", result.stderr)
        result = self.run_build("--bundle", "--release")
        self.assertEqual(result.returncode, 2, result.stderr)
        self.assertIn("--bundle builds from a finished lab APK", result.stderr)


if __name__ == "__main__":
    unittest.main()
