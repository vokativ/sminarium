"""Staging and packaging of the Mistral Vibe runtime on the workstation: stage_harnesses.py (the wheel set read from the release's
uv.lock; no network here) and vibe_runtime.py (the APK payload built from pinned archives). Archives are made in memory; no real
download, no real ELF, nothing is run.

    python3 -m unittest lab/android-auth-lab/tests/test_stage_vibe.py -v
"""
import hashlib
import importlib.util
import io
import json
import pathlib
import struct
import sys
import tarfile
import tempfile
import unittest
from unittest import mock
import zipfile

HERE = pathlib.Path(__file__).resolve().parent
LAB = HERE.parent
sys.path.insert(0, str(LAB))
import stage_harnesses as stage  # noqa: E402
import vibe_runtime as runtime  # noqa: E402

_spec = importlib.util.spec_from_file_location("pi_node_build", LAB.parent / "android-pi-node-probe" / "build.py")
probe = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(probe)

ENVIRONMENT = {"sys_platform": "linux", "platform_machine": "aarch64", "platform_python_implementation": "CPython",
               "implementation_name": "cpython", "python_full_version": "3.14.0"}


def sha(data):
    return hashlib.sha256(data).hexdigest()


def fake_elf(needed=(), soname=None, marker=b""):
    """A minimal ELF64 aarch64 ET_DYN with 64 KiB-aligned PT_LOAD, PT_DYNAMIC, a string table and DT_NEEDED/DT_SONAME entries: what
    probe.elf_metadata reads."""
    strings, offsets = b"\0", {}
    for name in [*needed, *([soname] if soname else [])]:
        offsets[name] = len(strings)
        strings += name.encode() + b"\0"
    strtab = 0x1000
    dyn = [(1, offsets[n]) for n in needed] + ([(14, offsets[soname])] if soname else []) + [(5, strtab), (10, len(strings)), (0, 0)]
    dynamic = b"".join(struct.pack("<qQ", t, v) for t, v in dyn)
    dyn_offset = strtab + len(strings)
    total = dyn_offset + len(dynamic)
    head = bytearray(0x1000)
    head[0:64] = struct.pack("<16sHHIQQQIHHHHHH", b"\x7fELF\x02\x01\x01" + b"\0" * 9, 3, 183, 1, 0, 64, 0, 0, 64, 56, 2, 0, 0, 0)
    head[64:120] = struct.pack("<IIQQQQQQ", 1, 5, 0, 0, 0, total, total, 0x10000)
    head[120:176] = struct.pack("<IIQQQQQQ", 2, 6, dyn_offset, dyn_offset, dyn_offset, len(dynamic), len(dynamic), 8)
    head[200:200 + len(marker)] = marker
    return bytes(head) + strings + dynamic


class MarkerTest(unittest.TestCase):
    def test_every_marker_form_of_the_release_lock(self):
        cases = {"sys_platform == 'win32'": False, "sys_platform != 'emscripten'": True, "python_full_version < '3.13'": False,
                 "sys_platform == 'linux'": True, "python_full_version < '3.15'": True, "implementation_name != 'PyPy'": True,
                 "platform_python_implementation != 'PyPy'": True, "sys_platform == 'darwin'": False,
                 "platform_machine != 'ppc64le' and platform_machine != 's390x'": True,
                 "(platform_machine == 'x86_64' and sys_platform == 'linux') or sys_platform == 'darwin' or sys_platform == 'win32'": False,
                 "(platform_machine == 'x86_64' and sys_platform == 'linux') or platform_python_implementation != 'PyPy' or sys_platform == 'win32'": True}
        for marker, expected in cases.items():
            self.assertEqual(stage.marker_true(marker, ENVIRONMENT), expected, marker)

    def test_a_marker_it_does_not_know_stops_the_staging(self):
        with self.assertRaises(ValueError):
            stage.marker_true("extra == 'voice'", ENVIRONMENT)


class WheelRankTest(unittest.TestCase):
    def test_what_runs_on_cpython_314_linux_aarch64_with_the_staged_glibc(self):
        rank = stage.wheel_rank
        self.assertEqual(rank("a-1-cp314-cp314-manylinux_2_17_aarch64.manylinux2014_aarch64.whl"), (0,))
        self.assertEqual(rank("mistral_vibe-3.0.4-cp312-abi3-manylinux_2_28_aarch64.whl"), (1,))
        self.assertEqual(rank("a-1-py3-none-any.whl"), (2,))
        self.assertEqual(rank("a-1-py2.py3-none-any.whl"), (2,))
        for refused in ("a-1-cp314-cp314t-manylinux_2_17_aarch64.whl", "a-1-cp313-cp313-manylinux_2_17_aarch64.whl",
                        "a-1-cp314-cp314-musllinux_1_2_aarch64.whl", "a-1-cp314-cp314-manylinux_2_17_x86_64.whl",
                        "a-1-cp315-abi3-manylinux_2_17_aarch64.whl", "a-1-cp314-cp314-manylinux_2_99_aarch64.whl",
                        "a-1-cp314-cp314-macosx_11_0_arm64.whl", "a-1-cp314-cp314-win_arm64.whl"):
            self.assertIsNone(rank(refused), refused)

    def test_the_cpython_build_wins_over_the_stable_abi_and_a_pure_wheel(self):
        lock = {"package": [
            {"name": "mistral-vibe", "version": "1", "source": {"editable": "."}, "dependencies": [{"name": "native"}, {"name": "pure"}]},
            {"name": "native", "version": "1", "wheels": [
                {"url": "https://x/n-1-cp312-abi3-manylinux_2_28_aarch64.whl", "hash": "sha256:" + "a" * 64},
                {"url": "https://x/n-1-cp314-cp314-manylinux_2_28_aarch64.whl", "hash": "sha256:" + "b" * 64}]},
            {"name": "pure", "version": "2", "wheels": [{"url": "https://x/p-2-py3-none-any.whl", "hash": "sha256:" + "c" * 64}]}]}
        wheels = stage.vibe_wheels(lock, "mistral-vibe", ENVIRONMENT)
        self.assertEqual([(w["name"], w["file"][:11]) for w in wheels], [("native", "n-1-cp314-c"), ("pure", "p-2-py3-non")])
        self.assertEqual(wheels[0]["sha256"], "b" * 64)


class DependencyWalkTest(unittest.TestCase):
    def lock(self):
        def wheel(name):
            return [{"url": f"https://x/{name}-1-py3-none-any.whl", "hash": "sha256:" + sha(name.encode())}]
        return {"package": [
            {"name": "mistral-vibe", "version": "1", "source": {"editable": "."}, "dependencies": [
                {"name": "plain"}, {"name": "winonly", "marker": "sys_platform == 'win32'"}, {"name": "with-extra", "extra": ["fast"]},
                {"name": "Under_Score"}]},
            {"name": "plain", "version": "1", "wheels": wheel("plain"), "dependencies": [{"name": "shared"}]},
            {"name": "winonly", "version": "1", "wheels": wheel("winonly")},
            {"name": "with-extra", "version": "1", "wheels": wheel("with-extra"), "dependencies": [{"name": "shared"}],
             "optional-dependencies": {"fast": [{"name": "speedy"}], "slow": [{"name": "snail"}]}},
            {"name": "speedy", "version": "1", "wheels": wheel("speedy")},
            {"name": "snail", "version": "1", "wheels": wheel("snail")},
            {"name": "under-score", "version": "1", "wheels": wheel("under_score")},
            {"name": "shared", "version": "1", "wheels": wheel("shared")}]}

    def test_markers_extras_and_shared_dependencies(self):
        names = [w["name"] for w in stage.vibe_wheels(self.lock(), "mistral-vibe", ENVIRONMENT)]
        self.assertEqual(names, ["plain", "shared", "speedy", "under-score", "with-extra"])

    def test_a_package_with_no_usable_wheel_stops_the_staging(self):
        lock = self.lock()
        lock["package"][1]["wheels"] = [{"url": "https://x/plain-1-cp314-cp314-win_amd64.whl", "hash": "sha256:" + "d" * 64}]
        with self.assertRaisesRegex(ValueError, "plain 1: no wheel"):
            stage.vibe_wheels(lock, "mistral-vibe", ENVIRONMENT)


class PayloadTest(unittest.TestCase):
    """vibe_runtime.build_payload over synthetic archives: two Termux packages, a CPython archive and two wheels."""

    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.base = pathlib.Path(self.tmp.name) / "cache"
        (self.base / "dl").mkdir(parents=True)
        self.staging = pathlib.Path(self.tmp.name) / "staging"
        self.staging.mkdir()

    def archive(self, name, build):
        path = self.base / "dl" / name
        build(path)
        data = path.read_bytes()
        return {"path": f"dl/{name}", "sha256": sha(data), "size": len(data)}

    def tar(self, members, symlinks=None):
        def build(path):
            with tarfile.open(path, "w:xz") as archive:
                for name, data in members.items():
                    info = tarfile.TarInfo(name)
                    info.size = len(data)
                    archive.addfile(info, io.BytesIO(data))
                for name, target in (symlinks or {}).items():
                    info = tarfile.TarInfo(name)
                    info.type, info.linkname = tarfile.SYMTYPE, target
                    archive.addfile(info)
        return build

    def manifest(self, wheel_files=None, needed=("libc.so.6",), python_files=None):
        root = runtime.GLIBC_ROOT
        glibc_members = {root + n: fake_elf(soname=n, marker=n.encode()) for n in runtime.GLIBC_FILES["glibc"] if n != "libc.so.6"}
        glibc_members[root + "libc-real.so"] = fake_elf(soname="libc.so.6", marker=b"libc")
        glibc = self.archive("glibc.tar.xz", self.tar(glibc_members, {root + "libc.so.6": "libc-real.so"}))
        gcc = self.archive("gcc.tar.xz", self.tar({root + n: fake_elf(soname=n, marker=n.encode()) for n in runtime.GLIBC_FILES["gcc-libs-glibc"]}))
        python = self.archive("py.tar.xz", self.tar({
            "python/bin/python3.14": fake_elf(needed=needed, marker=b"python"), "python/lib/python3.14/os.py": b"# os\n",
            "python/lib/python3.14/lib-dynload/_dbm.so": fake_elf(needed=needed, marker=b"dbm"),
            "python/lib/python3.14/test/test_x.py": b"skipped", "python/include/Python.h": b"skipped",
            "python/lib/python3.14/site-packages/pip/__init__.py": b"skipped", **(python_files or {})}))

        def wheel(files):
            def build(path):
                with zipfile.ZipFile(path, "w") as archive:
                    for name, data in files.items():
                        archive.writestr(name, data)
            return build
        vibe = self.archive("vibe.whl", wheel({
            "vibe/__init__.py": b"__version__ = '3'\n", "vibe/_bin/vibe-rs": fake_elf(needed=("libc.so.6",), marker=b"rs"),
            "vibe_data-3.dist-info/METADATA": b"Name: mistral-vibe\n", **(wheel_files or {})}))
        other = self.archive("other.whl", wheel({"other/__init__.py": b"", "other/_ext.so": fake_elf(needed=("libc.so.6", "libstdc++.so.6"), marker=b"ext"),
                                                 "other-1.data/scripts/tool": b"skipped", "other-1.data/purelib/extra.py": b"x = 1\n"}))
        lock = self.archive("uv.lock", lambda p: p.write_bytes(b"lock"))
        manifest = {"version": "3", "python_minor": "3.14", "lock": {**lock, "source": "https://x/uv.lock"},
                    "python": {**python, "version": "3.14.10", "release": "1", "source": "https://x/py"},
                    "glibc": {"index_sha256": "0" * 64, "packages": {"glibc": {**glibc, "version": "2.44-0"},
                                                                       "gcc-libs-glibc": {**gcc, "version": "14-1"}}},
                    "wheels": [{"name": "mistral-vibe", "version": "3", "file": "vibe.whl", **vibe},
                               {"name": "other", "version": "1", "file": "other.whl", **other}]}
        path = self.base / "vibe.json"
        path.write_text(json.dumps(manifest))
        return path

    def test_every_elf_gets_a_libvibe_name_and_everything_else_goes_into_the_runtime_zip(self):
        result = runtime.build_payload(self.manifest(), self.base, self.staging, probe)
        names = {r["needed_name"]: r for r in result["mapping"]}
        for fixed in (runtime.LOADER, runtime.PYTHON, runtime.VIBE_RS, runtime.RUNTIME, "libvibe_glibc_libc_so_6.so", "libvibe_glibc_libstdc___so_6.so"):
            self.assertIn(fixed, names)
            self.assertTrue((self.staging / fixed).is_file(), fixed)
            self.assertEqual(names[fixed]["sha256"], sha((self.staging / fixed).read_bytes()))
            self.assertEqual(names[fixed]["apk_entry"], f"lib/arm64-v8a/{fixed}")
        self.assertTrue(all(n.startswith("libvibe_") and n.endswith(".so") for n in names))
        with zipfile.ZipFile(self.staging / runtime.RUNTIME) as archive:
            members = set(archive.namelist())
            links = json.loads(archive.read("links.json"))["links"]
        self.assertTrue({"py/lib/python3.14/os.py", "site/vibe/__init__.py", "site/extra.py", "site/vibe_data-3.dist-info/METADATA",
                         "links.json"} <= members)
        for skipped in ("py/include/Python.h", "py/lib/python3.14/test/test_x.py", "py/lib/python3.14/site-packages/pip/__init__.py",
                        "site/other-1.data/scripts/tool"):
            self.assertNotIn(skipped, members)
        self.assertEqual(links["py/bin/python3.14"], runtime.PYTHON)
        self.assertEqual(links["site/vibe/_bin/vibe-rs"], runtime.VIBE_RS)
        self.assertEqual(links["glibc/lib/libc.so.6"], "libvibe_glibc_libc_so_6.so")
        self.assertEqual(links["glibc/lib/ld-linux-aarch64.so.1"], runtime.LOADER)
        self.assertEqual(result["provenance"]["not_16k_aligned"], [])
        self.assertEqual(result["provenance"]["version"], "3")

    def test_the_same_archives_give_the_same_runtime_zip(self):
        manifest = self.manifest()
        first = runtime.build_payload(manifest, self.base, self.staging, probe)["provenance"]["runtime_zip"]["sha256"]
        second_staging = pathlib.Path(self.tmp.name) / "second"
        second_staging.mkdir()
        self.assertEqual(runtime.build_payload(manifest, self.base, second_staging, probe)["provenance"]["runtime_zip"]["sha256"], first)

    def test_a_library_the_runtime_does_not_hold_stops_the_build(self):
        with self.assertRaisesRegex(ValueError, "libmissing.so"):
            runtime.build_payload(self.manifest(needed=("libc.so.6", "libmissing.so")), self.base, self.staging, probe)

    def test_a_changed_archive_stops_the_build(self):
        manifest = self.manifest()
        (self.base / "dl" / "other.whl").write_bytes(b"changed")
        with self.assertRaisesRegex(ValueError, "Pinned Vibe input changed"):
            runtime.build_payload(manifest, self.base, self.staging, probe)

    def test_two_wheels_writing_different_bytes_to_one_path_stop_the_build(self):
        with self.assertRaisesRegex(ValueError, "two wheels write different bytes"):
            runtime.build_payload(self.manifest(wheel_files={"other/__init__.py": b"different"}), self.base, self.staging, probe)

    def test_an_unknown_wheel_data_kind_stops_the_build(self):
        with self.assertRaisesRegex(ValueError, "unknown wheel data kind"):
            runtime.build_payload(self.manifest(wheel_files={"vibe-3.data/weird/x": b"x"}), self.base, self.staging, probe)

    def test_identical_elf_bytes_at_two_runtime_paths_keep_both_links(self):
        twin = fake_elf(needed=("libc.so.6",), marker=b"twin")
        result = runtime.build_payload(self.manifest(wheel_files={"other/a.so": twin, "other/b.so": twin}), self.base, self.staging, probe)
        with zipfile.ZipFile(self.staging / runtime.RUNTIME) as archive:
            links = json.loads(archive.read("links.json"))["links"]
        self.assertEqual(links["site/other/a.so"], links["site/other/b.so"])
        self.assertTrue((self.staging / links["site/other/a.so"]).is_file())
        record = next(r for r in result["mapping"] if r["needed_name"] == links["site/other/a.so"])
        self.assertEqual(record["runtime_paths"], ["site/other/a.so", "site/other/b.so"])

    def test_unsafe_cpython_member_names_stop_the_build(self):
        for name in ("python/../links.json", "/python/lib/x.py", "python/lib/../../links.json", "python/lib//x.py", "python/lib/./x.py"):
            with self.subTest(name=name), tempfile.TemporaryDirectory() as tmp:
                staging = pathlib.Path(tmp)
                with self.assertRaisesRegex(ValueError, "unsafe member name"):
                    runtime.build_payload(self.manifest(python_files={name: b"x"}), self.base, staging, probe)

    def test_a_cpython_member_outside_python_stops_the_build(self):
        with self.assertRaisesRegex(ValueError, "outside python/"):
            runtime.build_payload(self.manifest(python_files={"other/x.py": b"x"}), self.base, self.staging, probe)

    def test_a_normalized_duplicate_cpython_member_stops_the_build(self):
        with self.assertRaisesRegex(ValueError, "duplicate member"):
            runtime.build_payload(self.manifest(python_files={"./python/lib/python3.14/os.py": b"other"}), self.base, self.staging, probe)

    def test_a_runtime_file_with_the_reserved_name_stops_the_build_instead_of_a_second_archive_entry(self):
        # No member can be named links.json by construction (everything lands under py/ or site/); the guard is for a path that ever would, so the reserved name is moved onto a real member.
        with mock.patch.object(runtime, "RESERVED", "py/lib/x.py"):
            with self.assertRaises(ValueError):
                runtime.build_payload(self.manifest(python_files={"python/lib/x.py": b"x"}), self.base, self.staging, probe)
        self.assertFalse((self.staging / runtime.RUNTIME).exists(), "no archive with a duplicated entry was written")

    def test_cpython_dynload_module_can_use_library_shipped_in_python_lib(self):
        result = runtime.build_payload(self.manifest(python_files={
            "python/lib/libncursesw.so.6": fake_elf(needed=("libc.so.6",), soname="libncursesw.so.6", marker=b"ncursesw"),
            "python/lib/python3.14/lib-dynload/_curses.cpython-314-aarch64-linux-gnu.so": fake_elf(needed=("libncursesw.so.6", "libc.so.6"), marker=b"curses"),
        }), self.base, self.staging, probe)
        with zipfile.ZipFile(self.staging / runtime.RUNTIME) as archive:
            links = json.loads(archive.read("links.json"))["links"]
        self.assertIn("py/lib/libncursesw.so.6", links)
        self.assertTrue(any(r["runtime_path"] == "py/lib/libncursesw.so.6" for r in result["mapping"]))

    def test_nested_python_lib_file_does_not_satisfy_missing_dt_needed(self):
        with self.assertRaisesRegex(ValueError, "libnested.so"):
            runtime.build_payload(self.manifest(python_files={
                "python/lib/python3.14/lib-dynload/libnested.so": fake_elf(needed=("libc.so.6",), soname="libnested.so", marker=b"nested"),
                "python/lib/python3.14/lib-dynload/_x.so": fake_elf(needed=("libnested.so", "libc.so.6"), marker=b"x"),
            }), self.base, self.staging, probe)


if __name__ == "__main__":
    unittest.main()
