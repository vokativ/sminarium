"""play_modules.py on the workstation: the module table, the manifest text, the plan from a build record, and the layout from a small fake
APK (a zip with a build-provenance.json and files of known hashes). No SDK, no cache, no device, nothing is run.
fixtures/play-build-provenance.json is a trimmed copy of the provenance of the real build of 27 October 2026 (all 17 native_map records,
12 of 514 toolset.native records), so the plan is also read from a build-shaped record. The app's module table is read from what
HarnessModules.ALL reports when it runs (tests/HarnessModulesCheck.java, test_harness_modules.py), not from its source text.
Not covered, on purpose: that build.py really packs the module files into the APK under these names (run `play_modules.py plan`
and `layout` on a real APK), that SessionRunner calls the module check before a harness starts (needs a device), assembling the
bundle (aapt2 --proto-format, bundletool), Play's size count, and a real install through Play (docs/PLAY_MODULES.md).

    python3 -m unittest discover -s lab/android-auth-lab/tests -v
"""
import hashlib
import json
import pathlib
import re
import struct
import sys
import tempfile
import unittest
import unittest.mock
import xml.etree.ElementTree as ET
import zipfile

HERE = pathlib.Path(__file__).resolve().parent
LAB = HERE.parent
sys.path.insert(0, str(LAB))
import play_modules as pm  # noqa: E402

OMP_EXEC, OMP_NATIVES, COMPAT = b"omp-binary" * 10, b"natives" * 10, b"compat"
# Mistral Vibe's module: five named files and one extension module named by its hash (every libvibe_* file of the build is the module).
VIBE = {name: name.encode() * 3 for name in ("libvibe_compat.so", "libvibe_glibc_ld.so", "libvibe_python_exec.so", "libvibe_rs_exec.so",
                                              "libvibe_runtime.so", "libvibe_x_0123456789ab.so")}
# Binary AndroidManifest.xml of two real aapt2 links (versionCode 42 and 43, --min-sdk-version 30), see fixtures/README.md.
AXML = {code: (HERE / "fixtures" / f"base-manifest-versioncode-{code}.axml").read_bytes() for code in (42, 43)}


def sha(data):
    return hashlib.sha256(data).hexdigest()


GOOD = ("manifest", [("versionCode", 7)], [("uses-sdk", [("minSdkVersion", 30)], [])])
ATTR_IDS = {"versionCode": 0x0101021B, "minSdkVersion": 0x0101020C, "label": 0x01010001}
ANDROID = "http://schemas.android.com/apk/res/android"


def axml(tree, utf8=False):
    """A binary manifest built by hand, for the cases no real build produces. `tree` = (tag, [(attribute, integer)], [children]).
    Returns (bytes, {tag: offset of that tag's first start-element chunk}). The layout is aapt2's: string pool (attribute names first),
    resource map of their framework ids, namespace, elements, end tags. The two real aapt2 files in fixtures/ show it matches."""
    attrs, tags = [], []

    def collect(node):
        tags.append(node[0])
        attrs.extend(a for a, _ in node[1])
        for child in node[2]:
            collect(child)
    collect(tree)
    attrs = list(dict.fromkeys(attrs))
    strings = attrs + [ANDROID] + list(dict.fromkeys(tags))
    index = {s: i for i, s in enumerate(strings)}
    blobs = []
    for text in strings:
        if utf8:
            raw = text.encode()
            blobs.append(bytes([len(text), len(raw)]) + raw + b"\0")
        else:
            blobs.append(struct.pack("<H", len(text)) + text.encode("utf-16-le") + b"\0\0")
    offsets, body = [], b""
    for blob in blobs:
        offsets.append(len(body))
        body += blob
    body += b"\0" * (-len(body) % 4)
    table = struct.pack(f"<{len(offsets)}I", *offsets)
    pool = struct.pack("<HHIIIIII", 1, 28, 28 + len(table) + len(body), len(strings), 0, 0x100 if utf8 else 0, 28 + len(table), 0) + table + body
    ids = struct.pack(f"<{len(attrs)}I", *(ATTR_IDS[a] for a in attrs))
    chunks = [pool, struct.pack("<HHI", 0x0180, 8, 8 + len(ids)) + ids,
              struct.pack("<HHIIiii", 0x0100, 16, 24, 1, -1, index[ANDROID], index[ANDROID])]
    starts = {}

    def element(node, offset):
        tag, attributes, children = node
        body = b"".join(struct.pack("<iiiHBBI", index[ANDROID], index[a], -1, 8, 0, 0x10, v) for a, v in attributes)
        chunk = struct.pack("<HHIIiiiHHHHHH", 0x0102, 16, 36 + len(body), 1, -1, -1, index[tag], 20, 20, len(attributes), 0, 0, 0) + body
        starts.setdefault(tag, offset)
        out = [chunk]
        offset += len(chunk)
        for child in children:
            for piece in element(child, offset):
                out.append(piece)
                offset += len(piece)
        out.append(struct.pack("<HHIIiii", 0x0103, 16, 24, 1, -1, -1, index[tag]))
        return out

    offset = 8 + sum(len(c) for c in chunks)
    chunks += element(tree, offset)
    chunks.append(struct.pack("<HHIIiii", 0x0101, 16, 24, 1, -1, index[ANDROID], index[ANDROID]))
    data = b"".join(chunks)
    return struct.pack("<HHI", 3, 8, 8 + len(data)) + data, starts


def record(name, data):
    return {"apk_entry": f"lib/arm64-v8a/{name}", "extracted_filename": name, "needed_name": name, "sha256": sha(data), "size": len(data)}


def provenance(**changes):
    value = {"package": pm.PACKAGE, "harnesses": {"omp": {"version": "18.11.2"}, "vibe": {"version": "3.0.4"}},
             "native_map": [record("libomp_exec.so", OMP_EXEC), record("libomp_natives.so", OMP_NATIVES), record("libomp_compat.so", COMPAT),
                            *(record(name, data) for name, data in VIBE.items())]}
    value.update(changes)
    return value


def make_apk(directory, prov=None, entries=None, version=42, manifest=None, replace=False):
    """A fake APK: the provenance, the native files and a real binary manifest (AXML[version]); `manifest` (or None, with replace)
    puts other bytes there, or none."""
    path = pathlib.Path(directory) / "fake.apk"
    entries = {"lib/arm64-v8a/libomp_exec.so": OMP_EXEC, "lib/arm64-v8a/libomp_natives.so": OMP_NATIVES,
               "lib/arm64-v8a/libomp_compat.so": COMPAT, **{f"lib/arm64-v8a/{n}": d for n, d in VIBE.items()}} if entries is None else entries
    manifest = manifest if replace else AXML[version]
    with zipfile.ZipFile(path, "w") as archive:
        archive.writestr("assets/build-provenance.json", json.dumps(provenance() if prov is None else prov))
        if manifest is not None:
            archive.writestr("AndroidManifest.xml", manifest)
        for name, data in entries.items():
            archive.writestr(name, data)
    return path


class OmpModuleCase(unittest.TestCase):
    """OMP is paused (D65), so pm.MODULES has no OMP module. The module mechanics are generic and these tests keep OMP's two files as the
    fixture: the paused entry is put back for the length of each test (AppTableTest and PausedTest run on the real table)."""

    def setUp(self):
        patcher = unittest.mock.patch.dict(pm.MODULES, {"omp": pm.ALL_MODULES["omp"]})
        patcher.start()
        self.addCleanup(patcher.stop)


class PausedTest(unittest.TestCase):
    def test_omp_is_paused_and_not_a_module(self):
        self.assertEqual(pm.PAUSED_HARNESSES, {"omp"})
        self.assertEqual(set(pm.MODULES), {"vibe"})
        self.assertEqual(set(pm.ALL_MODULES), {"omp", "vibe"})   # the declaration stays, behind the switch

    def test_a_default_plan_and_layout_leave_omp_files_in_the_base(self):
        result = pm.plan(provenance())
        self.assertEqual(set(result["modules"]), {"vibe"})
        self.assertEqual(result["base_native_files"], 3)   # libomp_exec.so, libomp_natives.so, libomp_compat.so
        with tempfile.TemporaryDirectory() as tmp:
            out = pathlib.Path(tmp) / "out"
            pm.layout(make_apk(tmp), out)
            self.assertFalse((out / "harness_omp").exists())
            self.assertNotIn("module_title_harness_omp", (out / "base-res/values/strings.xml").read_text())

    def test_a_build_without_omp_files_plans_cleanly(self):
        value = provenance()
        value["native_map"] = [r for r in value["native_map"] if not r["extracted_filename"].startswith(("libomp_exec", "libomp_natives"))]
        result = pm.plan(value)
        self.assertEqual(set(result["modules"]), {"vibe"})


class SpecTest(OmpModuleCase):
    def test_the_table_is_well_formed(self):
        self.assertEqual(pm.check_spec(), {"libomp_exec.so": "omp", "libomp_natives.so": "omp", **{f: "vibe" for f in pm.MODULES["vibe"]["files"]}})

    def test_a_file_in_two_modules_or_a_bad_name_is_refused(self):
        twice = {"a": {"split": "harness_a", "files": ("libx.so",)}, "b": {"split": "harness_b", "files": ("libx.so",)}}
        with self.assertRaisesRegex(ValueError, "both"):
            pm.check_spec(twice)
        for bad in ({"split": "Harness-A", "files": ("libx.so",)}, {"split": "harness_a", "files": ("../libx.so",)},
                    {"split": "harness_a", "files": ()}):
            with self.assertRaises(ValueError):
                pm.check_spec({"a": bad})

    def test_codex_pi_claude_agy_are_not_modules_yet(self):
        self.assertEqual(set(pm.ALL_MODULES), {"omp", "vibe"})
        self.assertEqual(set(pm.NEXT), {"codex", "pi", "claude", "agy"})

    def test_a_prefix_must_fit_the_files_and_belong_to_one_module(self):
        good = {"split": "harness_a", "files": ("libvx_a.so",), "prefix": "libvx_"}
        self.assertEqual(pm.check_spec({"a": good}), {"libvx_a.so": "a"})
        with self.assertRaisesRegex(ValueError, "bad prefix"):
            pm.check_spec({"a": {**good, "prefix": "libother_"}})
        with self.assertRaisesRegex(ValueError, "starts with"):
            pm.check_spec({"a": good, "b": {"split": "harness_b", "files": ("libvx_b.so",)}})

    def test_the_licence_is_open_source_for_every_module(self):
        for harness, spec in pm.MODULES.items():
            self.assertIn(spec["licence"], {"MIT", "Apache-2.0"}, harness)


class ManifestTest(OmpModuleCase):
    NS = {"a": "http://schemas.android.com/apk/res/android", "d": "http://schemas.android.com/apk/distribution"}

    def parse(self, delivery="on-demand", version_code=1, min_sdk=30):
        return ET.fromstring(pm.module_manifest("omp", delivery, version_code, min_sdk))

    def test_split_name_title_and_delivery(self):
        root = self.parse()
        self.assertEqual(root.get("split"), "harness_omp")
        self.assertEqual(root.get(f"{{{self.NS['a']}}}isFeatureSplit"), "true")
        self.assertEqual(root.get("package"), pm.PACKAGE)
        module = root.find("d:module", self.NS)
        self.assertEqual(module.get(f"{{{self.NS['d']}}}title"), "@string/module_title_harness_omp")
        self.assertIsNotNone(module.find("d:delivery/d:on-demand", self.NS))
        self.assertEqual(module.find("d:fusing", self.NS).get(f"{{{self.NS['d']}}}include"), "false")

    def test_both_variants_carry_the_given_version_code_and_min_sdk(self):
        # bundletool refuses a module whose versionCode differs from the base's, and an install-time module whose minSdk differs.
        for delivery in pm.DELIVERIES:
            root = self.parse(delivery, version_code=7, min_sdk=31)
            self.assertEqual(root.get(f"{{{self.NS['a']}}}versionCode"), "7")
            self.assertEqual(root.find("uses-sdk").get(f"{{{self.NS['a']}}}minSdkVersion"), "31")

    def test_install_time_variant(self):
        module = self.parse("install-time").find("d:module", self.NS)
        self.assertIsNotNone(module.find("d:delivery/d:install-time", self.NS))
        self.assertIsNone(module.find("d:delivery/d:on-demand", self.NS))

    def test_no_code_no_exported_component_and_native_libraries_extracted(self):
        root = self.parse()
        self.assertEqual(root.find("application").get(f"{{{self.NS['a']}}}hasCode"), "false")
        # Set explicitly, so the module does not depend on a default; whether Play honours it for a split is untested (PLAY_MODULES.md 4).
        self.assertEqual(root.find("application").get(f"{{{self.NS['a']}}}extractNativeLibs"), "true")
        self.assertEqual(list(root.find("application")), [])  # guardrail 2 (RELEASE_PLAN.md section 3): nothing to export

    def test_unknown_delivery_is_refused(self):
        with self.assertRaises(ValueError):
            pm.module_manifest("omp", "fast-follow", 1, 30)

    def test_base_strings_hold_every_title(self):
        strings = ET.fromstring(pm.base_strings())
        self.assertEqual({s.get("name"): s.text for s in strings}, {"module_title_harness_omp": "OMP", "module_title_harness_vibe": "Mistral Vibe"})


def read_manifest(manifest):
    with tempfile.TemporaryDirectory() as tmp:
        return pm.read_base_manifest(make_apk(tmp, manifest=manifest, replace=True))


class BaseManifestTest(unittest.TestCase):
    def test_reads_version_code_and_min_sdk_of_a_real_aapt2_manifest(self):
        with tempfile.TemporaryDirectory() as tmp:
            self.assertEqual(pm.read_base_manifest(make_apk(tmp, version=42)), (42, 30))
            self.assertEqual(pm.read_base_manifest(make_apk(tmp, version=43)), (43, 30))

    def test_an_apk_without_a_binary_manifest_is_refused(self):
        with tempfile.TemporaryDirectory() as tmp:
            for manifest in (None, b"<manifest/>", b""):
                with self.assertRaises(ValueError):
                    pm.read_base_manifest(make_apk(tmp, manifest=manifest, replace=True))

    def test_every_truncation_of_a_real_manifest_is_refused(self):
        for length in range(len(AXML[42])):
            with self.assertRaises(ValueError, msg=f"first {length} bytes"):
                read_manifest(AXML[42][:length])

    def test_both_string_encodings_are_read(self):
        for utf8 in (False, True):
            self.assertEqual(read_manifest(axml(GOOD, utf8=utf8)[0]), (7, 30))

    def test_attributes_count_only_on_their_own_element(self):
        # android:minSdkVersion on <manifest> before the real <uses-sdk>, and android:versionCode on <uses-sdk>, must not be picked up.
        tree = ("manifest", [("versionCode", 7), ("minSdkVersion", 21)],
                [("application", [("versionCode", 99), ("minSdkVersion", 5)], [("uses-sdk", [("minSdkVersion", 6)], [])]),
                 ("uses-sdk", [("versionCode", 98), ("minSdkVersion", 30)], [])])
        self.assertEqual(read_manifest(axml(tree)[0]), (7, 30))

    def test_a_value_on_the_wrong_element_does_not_count(self):
        wrong = {
            "no versionCode on <manifest>": ("manifest", [("minSdkVersion", 21)], [("uses-sdk", [("versionCode", 7), ("minSdkVersion", 30)], [])]),
            "no minSdkVersion on <uses-sdk>": ("manifest", [("versionCode", 7), ("minSdkVersion", 30)], [("uses-sdk", [], [])]),
            "<uses-sdk> not a direct child": ("manifest", [("versionCode", 7)], [("application", [], [("uses-sdk", [("minSdkVersion", 30)], [])])]),
            "two <uses-sdk>": ("manifest", [("versionCode", 7)], [("uses-sdk", [("minSdkVersion", 30)], []), ("uses-sdk", [("minSdkVersion", 31)], [])]),
            "root is not <manifest>": ("application", [("versionCode", 7)], [("uses-sdk", [("minSdkVersion", 30)], [])]),
            "versionCode 0": ("manifest", [("versionCode", 0)], [("uses-sdk", [("minSdkVersion", 30)], [])]),
        }
        for name, tree in wrong.items():
            with self.assertRaises(ValueError, msg=name):
                read_manifest(axml(tree)[0])

    def test_a_chunk_or_array_that_crosses_its_boundary_is_refused(self):
        data, starts = axml(GOOD)
        sdk = starts["uses-sdk"]
        ext = sdk + 16
        # (what is overwritten, where, format, value)
        cases = {
            "document size ends inside the <uses-sdk> attributes": (4, "<I", sdk + 16 + 20),
            "document size smaller than its first chunk": (4, "<I", 12),
            "outer header size": (2, "<H", 16),
            "chunk length past the document": (sdk + 4, "<I", 0x7FFFFF00),
            "chunk length shorter than its header": (sdk + 4, "<I", 12),
            "chunk length not a multiple of 4": (sdk + 4, "<I", 38),
            "chunk header size past its chunk": (sdk + 2, "<H", 400),
            "chunk header size under 16": (sdk + 2, "<H", 8),
            "attribute stride of zero with many attributes": (ext + 10, "<H", 0),
            "attribute stride under 20": (ext + 10, "<H", 16),
            "more attributes than the chunk holds": (ext + 12, "<H", 1000),
            "attribute array starts past the chunk": (ext + 8, "<H", 4000),
            "element name outside the string pool": (ext + 4, "<I", 9999),
            "name index negative": (ext + 4, "<i", -1),
        }
        for name, (at, fmt, value) in cases.items():
            broken = bytearray(data)
            struct.pack_into(fmt, broken, at, value)
            with self.assertRaises(ValueError, msg=name):
                read_manifest(bytes(broken))

    def test_a_missing_or_an_unopened_end_tag_is_refused(self):
        data, _ = axml(GOOD)
        broken = bytearray(data)
        struct.pack_into("<I", broken, 4, len(data) - 48)  # cuts off the namespace end and the </manifest> end
        with self.assertRaises(ValueError):
            read_manifest(bytes(broken))
        extra = struct.pack("<HHIIiii", 0x0103, 16, 24, 1, -1, -1, 0)  # an end tag after the root is closed
        grown = bytearray(data[:-24] + extra + data[-24:])
        struct.pack_into("<I", grown, 4, len(grown))
        with self.assertRaises(ValueError):
            read_manifest(bytes(grown))


class PlanTest(OmpModuleCase):
    def test_vibe_moves_out_with_every_libvibe_file_of_the_build(self):
        result = pm.plan(provenance())
        module = result["modules"]["vibe"]
        self.assertEqual(sorted(f["name"] for f in module["files"]), sorted(VIBE))
        self.assertEqual(module["bytes"], sum(len(d) for d in VIBE.values()))
        self.assertEqual(module["version"], "3.0.4")
        # A file of the build that starts with the prefix but is not named in the spec still belongs to the module.
        self.assertIn("libvibe_x_0123456789ab.so", [f["name"] for f in module["files"]])
        self.assertNotIn("libvibe_compat.so", [f["name"] for f in result["modules"]["omp"]["files"]])

    def test_vibe_without_a_named_file_is_an_error(self):
        value = provenance()
        value["native_map"] = [r for r in value["native_map"] if r["extracted_filename"] != "libvibe_runtime.so"]
        with self.assertRaisesRegex(ValueError, "libvibe_runtime.so is not in"):
            pm.plan(value)

    def test_omp_moves_out_and_the_shared_shim_stays(self):
        result = pm.plan(provenance())
        module = result["modules"]["omp"]
        self.assertEqual([f["name"] for f in module["files"]], ["libomp_exec.so", "libomp_natives.so"])
        self.assertEqual(module["bytes"], len(OMP_EXEC) + len(OMP_NATIVES))
        self.assertEqual(module["version"], "18.11.2")
        self.assertEqual((result["base_native_files"], result["base_native_bytes"]), (1, len(COMPAT)))

    def test_a_missing_file_is_an_error(self):
        value = provenance(native_map=[record("libomp_exec.so", OMP_EXEC)])   # OMP is paused: its records are not looked at, Vibe's are
        with self.assertRaisesRegex(ValueError, "libvibe_compat.so is not in"):
            pm.plan(value)

    def test_a_file_recorded_twice_is_an_error(self):
        value = provenance()
        value["native_map"].append(record("libomp_exec.so", OMP_EXEC))
        with self.assertRaisesRegex(ValueError, "twice"):
            pm.plan(value)

    def test_a_record_without_a_hash_or_with_another_entry_is_an_error(self):
        for change in ({"sha256": "abc"}, {"apk_entry": "assets/libomp_exec.so"}):
            value = provenance()
            value["native_map"][0].update(change)
            with self.assertRaises(ValueError):
                pm.plan(value)

    def test_toolset_natives_count_in_the_base_once(self):
        value = provenance(toolset={"native": [{"apk_name": "libbash_exec.so", "size": 1000}, {"apk_name": "libcurl_exec.so", "size": 500},
                                               {"apk_name": "libomp_compat.so", "size": len(COMPAT)}]})
        result = pm.plan(value)
        # libomp_compat.so is in both records: once. Plus the two toolset files.
        self.assertEqual((result["base_native_files"], result["base_native_bytes"]), (3, len(COMPAT) + 1500))

    def test_a_module_file_that_the_toolset_also_packs_is_an_error(self):
        with self.assertRaisesRegex(ValueError, "toolset packs libomp_exec.so"):
            pm.plan(provenance(toolset={"native": [{"apk_name": "libomp_exec.so", "size": 5}]}))

    def test_the_real_build_record_of_27_october_2026(self):
        real = json.loads((HERE / "fixtures" / "play-build-provenance.json").read_text())
        result = pm.plan(real, {"omp": pm.MODULES["omp"]})   # a record from before Vibe: it has no libvibe_* files
        module = result["modules"]["omp"]
        self.assertEqual(module["version"], "18.11.2")
        self.assertEqual([(f["name"], f["size"]) for f in module["files"]],
                         [("libomp_exec.so", 207818672), ("libomp_natives.so", 105041008)])
        self.assertEqual(module["bytes"], 312859680)
        names = {i["extracted_filename"]: i["size"] for i in real["native_map"]}
        for name in ("libomp_exec.so", "libomp_natives.so"):
            del names[name]
        names.update({i["apk_name"]: i["size"] for i in real["toolset"]["native"]})
        self.assertEqual((result["base_native_files"], result["base_native_bytes"]), (len(names), sum(names.values())))
        # The shared files stay in the base.
        self.assertGreater(result["base_native_files"], len(real["native_map"]) - 2)
        self.assertEqual(result["moved_bytes"], 312859680)


class LayoutTest(OmpModuleCase):
    def test_layout_writes_manifest_files_strings_and_plan(self):
        with tempfile.TemporaryDirectory() as tmp:
            apk, out = make_apk(tmp), pathlib.Path(tmp) / "out"
            result = pm.layout(apk, out)
            root = out / "harness_omp"
            self.assertEqual((root / "lib/arm64-v8a/libomp_exec.so").read_bytes(), OMP_EXEC)
            self.assertEqual((root / "lib/arm64-v8a/libomp_natives.so").read_bytes(), OMP_NATIVES)
            self.assertFalse((root / "lib/arm64-v8a/libomp_compat.so").exists())
            self.assertIn('split="harness_omp"', (root / "AndroidManifest.xml").read_text())
            self.assertIn("module_title_harness_omp", (out / "base-res/values/strings.xml").read_text())
            saved = json.loads((out / "modules-plan.json").read_text())
            self.assertEqual(saved["delivery"], "on-demand")
            self.assertEqual(saved["moved_bytes"], result["moved_bytes"])
            self.assertEqual(oct((root / "lib/arm64-v8a/libomp_exec.so").stat().st_mode & 0o777), "0o600")

    def test_a_changed_file_removes_the_whole_output(self):
        with tempfile.TemporaryDirectory() as tmp:
            entries = {f"lib/arm64-v8a/{n}": d for n, d in VIBE.items()}
            entries["lib/arm64-v8a/libvibe_runtime.so"] = b"X" * len(VIBE["libvibe_runtime.so"])
            apk = make_apk(tmp, entries=entries)
            out = pathlib.Path(tmp) / "out"
            with self.assertRaisesRegex(ValueError, "does not match"):
                pm.layout(apk, out)
            self.assertFalse(out.exists())

    def test_an_existing_output_is_refused_and_left_alone(self):
        with tempfile.TemporaryDirectory() as tmp:
            out = pathlib.Path(tmp) / "out"
            out.mkdir()
            (out / "keep").write_text("x")
            with self.assertRaisesRegex(ValueError, "exists"):
                pm.layout(make_apk(tmp), out)
            self.assertEqual((out / "keep").read_text(), "x")

    def test_install_time_delivery_reaches_the_manifest(self):
        with tempfile.TemporaryDirectory() as tmp:
            out = pathlib.Path(tmp) / "out"
            pm.layout(make_apk(tmp), out, delivery="install-time")
            self.assertIn("<dist:install-time/>", (out / "harness_omp/AndroidManifest.xml").read_text())

    def test_read_provenance_from_apk_and_from_file(self):
        with tempfile.TemporaryDirectory() as tmp:
            apk = make_apk(tmp)
            file = pathlib.Path(tmp) / "p.json"
            file.write_text(json.dumps(provenance()))
            self.assertEqual(pm.read_provenance(apk=apk), pm.read_provenance(provenance=file))

    def test_versions_come_from_the_supplied_apk_not_from_the_checkout(self):
        # A saved build processed after the checkout's versionCode moved on (the checkout says 1, the saved APKs say 42 and 43).
        with tempfile.TemporaryDirectory() as tmp:
            for version in (42, 43):
                out = pathlib.Path(tmp) / f"out{version}"
                pm.layout(make_apk(tmp, version=version), out)
                root = ET.fromstring((out / "harness_omp/AndroidManifest.xml").read_text())
                self.assertEqual(root.get("{http://schemas.android.com/apk/res/android}versionCode"), str(version))
                self.assertEqual(root.find("uses-sdk").get("{http://schemas.android.com/apk/res/android}minSdkVersion"), "30")

    def test_an_apk_without_a_readable_manifest_writes_nothing(self):
        with tempfile.TemporaryDirectory() as tmp:
            out = pathlib.Path(tmp) / "out"
            with self.assertRaises(ValueError):
                pm.layout(make_apk(tmp, manifest=b"<manifest/>", replace=True), out)
            self.assertFalse(out.exists())


class AppTableTest(unittest.TestCase):
    """HarnessModules.ALL as the compiled class reports it (tests/HarnessModulesCheck.java prints MODULE lines)."""

    @classmethod
    def setUpClass(cls):
        sys.path.insert(0, str(HERE))
        import test_harness_modules as thm
        if not thm.BIN:
            raise unittest.SkipTest("needs JDK 17")
        thm.run_once()
        cls.output = thm.RESULT["output"]

    def test_the_apps_table_equals_the_python_table(self):
        app = {}
        for line in self.output.splitlines():
            found = re.fullmatch(r"MODULE (\S+) (\S+) (.+?) ((?:lib\S+\.so)(?:,lib\S+\.so)*)", line)
            if found:
                app[found.group(1)] = (found.group(2), found.group(3), tuple(found.group(4).split(",")))
        python = {h: (s["split"], s["title"], tuple(s["files"])) for h, s in pm.MODULES.items()}
        self.assertEqual(app, python, self.output)

    def test_no_harness_outside_the_python_table_is_a_module_in_the_app(self):
        listed = re.findall(r"^MODULE (\S+) ", self.output, re.M)
        self.assertEqual(sorted(listed), sorted(pm.MODULES))
        self.assertTrue(set(pm.NEXT).isdisjoint(listed))


if __name__ == "__main__":
    unittest.main()
