"""The 16 KB page check of every native file in a lab APK (`lab/android-lab-common/native_alignment.py`; backlog §15, issue #42).

Pins down, on the workstation:
- an ELF whose LOAD segments have p_align 16384 or more, and whose offsets agree with their addresses modulo 16384, passes; p_align 4096
  (the six Termux libraries of October 2026) and an offset that does not match the address fail; a file that is not an ELF is not counted;
- `scan_apk` reads only `lib/` of a zip and names each failing entry;
- `enforce` fails on every unlisted offender and names it; an entry in the exceptions file (dated, with a reason, naming the APKs that
  ship the file) excuses exactly that file, in those APKs only; an exception whose file is aligned or gone fails a complete check of an
  APK it names, and is ignored by the other; a malformed exceptions file (no date, a bad date, a vague reason, a path, a duplicate, no or
  unknown APKs) is refused; the real exceptions file loads;
- the verdict of `segments_ok` agrees with `readelf -lW` on real binaries of this machine (skipped without readelf).
"""
import json
import shutil
import struct
import subprocess
import sys
import tempfile
import unittest
import zipfile
from pathlib import Path

LAB = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(LAB / "android-lab-common"))
import native_alignment as na  # noqa: E402


def elf(segments, kind=1):
    """A minimal little-endian ELF64 header plus program headers: segments = [(offset, vaddr, align)], every one a PT_LOAD."""
    header = bytearray(64)
    header[:4] = b"\x7fELF"
    header[4], header[5], header[6] = 2, 1, 1
    struct.pack_into("<HHIQQQIHHHHHH", header, 16, 3, 183, 1, 0, 64, 0, 0, 64, 56, len(segments), 0, 0, 0)
    body = b"".join(struct.pack("<IIQQQQQQ", kind, 5, offset, vaddr, vaddr, 4096, 4096, align) for offset, vaddr, align in segments)
    return bytes(header) + body + b"\0" * 64


GOOD = elf([(0, 0, 16384), (16384, 16384, 16384)])
SMALL = elf([(0, 0, 4096), (4096, 4096, 4096)])
SKEW = elf([(0, 0, 16384), (4096, 8192, 16384)])


def exceptions_file(directory, entries):
    path = Path(directory) / "exceptions.json"
    path.write_text(json.dumps({"schema": 1, "exceptions": entries}))
    return path


ENTRY = {"file": "libvendor_exec.so", "apks": ["auth-lab.apk"], "date": "2026-11-22", "reason": "Vendor binary, 4 KB aligned in release 1.2.3; we wait for the next release."}


class SegmentsTest(unittest.TestCase):
    def test_aligned_passes(self):
        self.assertEqual(na.segments_ok(GOOD), [])
        self.assertEqual(na.segments_ok(elf([(0, 0, 65536)])), [])

    def test_small_alignment_fails(self):
        problems = na.segments_ok(SMALL)
        self.assertEqual(len(problems), 2)
        self.assertIn("4096", problems[0])

    def test_offset_and_address_must_agree_modulo_the_page(self):
        problems = na.segments_ok(SKEW)
        self.assertEqual(len(problems), 1)
        self.assertIn("modulo", problems[0])

    def test_other_headers_do_not_count(self):
        self.assertEqual(na.segments_ok(elf([(0, 0, 4096)], kind=6)), [])   # PT_PHDR only

    def test_not_an_elf(self):
        self.assertIsNone(na.segments_ok(b"PK\x03\x04" + b"\0" * 100))
        self.assertIsNone(na.segments_ok(b""))

    def test_elf32_fails(self):
        self.assertEqual(na.segments_ok(b"\x7fELF\x01\x01\x01" + b"\0" * 100), ["not a complete little-endian ELF64 header"])
        self.assertEqual(na.segments_ok(b"\x7fELF"), ["not a complete little-endian ELF64 header"])
        self.assertIn("outside", na.segments_ok(GOOD[:80])[0])        # program headers cut off


class ApkTest(unittest.TestCase):
    def test_scan_reads_lib_only(self):
        with tempfile.TemporaryDirectory() as directory:
            apk = Path(directory) / "a.apk"
            with zipfile.ZipFile(apk, "w") as archive:
                archive.writestr("lib/arm64-v8a/libgood.so", GOOD)
                archive.writestr("lib/arm64-v8a/libsmall.so", SMALL, zipfile.ZIP_DEFLATED)
                archive.writestr("lib/arm64-v8a/libskew.so", SKEW)
                archive.writestr("lib/arm64-v8a/libvibe_runtime.so", b"PK\x03\x04 not an ELF")
                archive.writestr("assets/helper.so", SMALL)           # not under lib/: Android never maps it from the APK
                archive.writestr("classes.dex", b"dex\n035")
            bad, seen = na.scan_apk(apk)
        self.assertEqual(seen, 3)
        self.assertEqual(sorted(bad), ["lib/arm64-v8a/libskew.so", "lib/arm64-v8a/libsmall.so"])


class EnforceTest(unittest.TestCase):
    def setUp(self):
        self.directory = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, self.directory)

    def test_unlisted_offenders_fail_and_are_named(self):
        with self.assertRaises(ValueError) as context:
            na.enforce(["lib/arm64-v8a/libwebp.so", "libsharpyuv.so"], "auth-lab.apk", exceptions={})
        message = str(context.exception)
        self.assertIn("libwebp.so", message)
        self.assertIn("libsharpyuv.so", message)
        self.assertIn("auth-lab.apk", message)

    def test_nothing_to_report_passes(self):
        self.assertEqual(na.enforce([], "x", exceptions={}), [])
        self.assertEqual(na.enforce([], "x", exceptions={}, complete=True), [])

    def test_listed_file_is_excused_and_only_that_file(self):
        exceptions = na.load_exceptions(exceptions_file(self.directory, [ENTRY]))
        self.assertEqual(na.enforce(["lib/arm64-v8a/libvendor_exec.so"], "auth-lab.apk", exceptions=exceptions, complete=True),
                         ["libvendor_exec.so"])
        with self.assertRaises(ValueError) as context:
            na.enforce(["lib/arm64-v8a/libvendor_exec.so", "lib/arm64-v8a/libother.so"], "x", exceptions=exceptions,
                       apks=["auth-lab.apk"])
        self.assertIn("libother.so", str(context.exception))
        self.assertNotIn("libvendor_exec.so", str(context.exception))

    def test_stale_exception_fails_a_complete_check_only(self):
        exceptions = na.load_exceptions(exceptions_file(self.directory, [ENTRY]))
        na.enforce([], "inputs", exceptions=exceptions)                       # partial list of offenders: nothing to say about it
        with self.assertRaises(ValueError) as context:
            na.enforce([], "auth-lab.apk", exceptions=exceptions, complete=True)
        self.assertIn("libvendor_exec.so", str(context.exception))

    def test_input_checks_need_an_exception_for_every_apk_the_files_go_into(self):
        exceptions = na.load_exceptions(exceptions_file(self.directory, [ENTRY]))   # auth-lab.apk only
        self.assertEqual(na.enforce(["libvendor_exec.so"], "inputs", exceptions=exceptions, apks=["auth-lab.apk"]), ["libvendor_exec.so"])
        with self.assertRaises(ValueError):                                         # the toolset: both APKs
            na.enforce(["libvendor_exec.so"], "toolset", exceptions=exceptions)

    def test_an_exception_counts_only_for_the_apks_it_names(self):
        exceptions = na.load_exceptions(exceptions_file(self.directory, [ENTRY]))   # auth-lab.apk only
        self.assertEqual(na.enforce([], "tools-lab.apk", exceptions=exceptions, complete=True), [])   # not stale there
        with self.assertRaises(ValueError):                                                         # nor an excuse there
            na.enforce(["lib/arm64-v8a/libvendor_exec.so"], "tools-lab.apk", exceptions=exceptions, complete=True)

    def test_malformed_exceptions_are_refused(self):
        bad = [
            [{**ENTRY, "date": None}], [{**ENTRY, "date": "22 November 2026"}], [{**ENTRY, "reason": "old"}],
            [{**ENTRY, "file": "lib/arm64-v8a/libvendor_exec.so"}], [{**ENTRY, "file": ""}], [ENTRY, ENTRY],
            [{**ENTRY, "apks": []}], [{**ENTRY, "apks": "auth-lab.apk"}], [{**ENTRY, "apks": ["other.apk"]}],
            [{k: v for k, v in ENTRY.items() if k != "apks"}],
        ]
        for entries in bad:
            with self.subTest(entries=entries), self.assertRaises(ValueError):
                na.load_exceptions(exceptions_file(self.directory, entries))
        path = Path(self.directory) / "wrong.json"
        path.write_text(json.dumps({"schema": 2, "exceptions": []}))
        with self.assertRaises(ValueError):
            na.load_exceptions(path)

    def test_the_real_exceptions_file_loads(self):
        self.assertIsInstance(na.load_exceptions(), dict)


@unittest.skipUnless(shutil.which("readelf"), "readelf not installed")
class ReadelfAgreementTest(unittest.TestCase):
    def test_same_verdict_as_readelf_on_real_binaries(self):
        candidates = [Path(p) for p in (shutil.which("readelf"), shutil.which("python3"), "/usr/lib/libc.so.6", "/usr/lib/libm.so.6",
                                        "/usr/lib/libz.so.1", "/usr/lib/libstdc++.so.6") if p and Path(p).is_file()]
        self.assertTrue(candidates)
        for path in candidates:
            with self.subTest(path=str(path)):
                listing = subprocess.run(["readelf", "-lW", str(path.resolve())], capture_output=True, text=True).stdout
                loads = [line.split() for line in listing.splitlines() if line.lstrip().startswith("LOAD")]
                expected = all(int(row[-1], 16) >= 16384 and int(row[1], 16) % 16384 == int(row[2], 16) % 16384 for row in loads)
                self.assertEqual(na.segments_ok(path.resolve().read_bytes()[:65536]) == [], expected)


if __name__ == "__main__":
    unittest.main()
