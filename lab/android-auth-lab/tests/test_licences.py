"""Licence records for everything the two input locks bundle (release plan item 6; lab/android-auth-lab/licences.py).

Fails when a locked code file has no record, a record has no licence or source, a lock tree with entries holds no component
(the index's `trees` must name every tree the locks pin), a copyleft record has no offer or no text (unless it is on the
known-gaps list in licences/overrides.json), a shipped notice is an HTTP error page, or the committed assets/licences differ
from a fresh run against the locks and the cache (the whole index, not only the licences). The regeneration check needs the
staged cache and is skipped without it.
"""

import hashlib
import json
import pathlib
import sys
import unittest

HERE = pathlib.Path(__file__).resolve().parents[1]
sys.path.insert(0, str(HERE))

import licences  # noqa: E402

ASSETS = HERE / "assets" / "licences"


class LicenceRecords(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.index = json.loads((ASSETS / "index.json").read_text(encoding="utf8"))
        cls.coverage = json.loads((ASSETS / "coverage.json").read_text(encoding="utf8"))
        cls.components = {c["id"]: c for c in cls.index["components"]}
        cls.gaps = set(json.loads((HERE / "licences" / "overrides.json").read_text(encoding="utf8"))["_known_text_gaps"])
        cls.files, _ = licences.lock_data()
        cls.lock_trees = {}
        for lock in (licences.TOOLS_LOCK, licences.AUTH_LOCK):
            cls.lock_trees.update(json.loads(lock.read_text(encoding="utf8")).get("trees", {}))

    def test_every_locked_code_file_has_a_record(self):
        missing = sorted(key for key in self.files if key not in licences.MANIFEST_KEYS and key not in self.coverage)
        self.assertEqual([], missing, "locked code files with no licence record: add a rule to licences.py and run it")

    def test_every_record_points_at_a_component(self):
        dangling = sorted({cid for cid in self.coverage.values() if cid not in self.components})
        self.assertEqual([], dangling)

    def test_every_lock_tree_with_entries_is_named_by_a_component(self):
        for key, spec in self.lock_trees.items():
            with self.subTest(tree=key):
                if spec["entries"] == 0:
                    continue
                ids = self.index["trees"].get(key)
                self.assertTrue(ids, "lock tree with no component: add it to licences.py (lock_trees or the owners fallback)")
                for cid in ids:
                    self.assertIn(cid, self.components)

    def test_every_component_has_a_licence_and_evidence(self):
        for cid, comp in self.components.items():
            with self.subTest(component=cid):
                self.assertTrue(comp.get("licence"), "no licence")
                self.assertTrue(comp.get("licence_evidence"), "no evidence for the licence")

    def test_copyleft_records_have_an_offer_and_their_text(self):
        for cid, comp in self.components.items():
            if not licences.COPYLEFT.search(comp["licence"]):
                continue
            with self.subTest(component=cid):
                self.assertTrue(comp.get("offer"), "copyleft without a written source offer")
                if cid not in self.gaps:
                    self.assertTrue(comp["texts"], "copyleft licence whose text is not shipped and not on the known-gaps list")

    def test_download_addresses_are_not_source_addresses(self):
        for cid, comp in self.components.items():
            source = comp.get("source") or {}
            if source.get("binary_url") and not comp.get("offer"):
                with self.subTest(component=cid):
                    self.assertIsNone(source.get("url"), "a download address stored as a source address")

    def test_known_gaps_are_still_gaps(self):
        for cid in self.gaps:
            with self.subTest(component=cid):
                self.assertIn(cid, self.components)
                self.assertTrue(any("not shipped yet" in note for note in self.components[cid]["notes"]),
                                "a known text gap that now has its text: take it off the list")

    def test_shipped_texts_and_notices_exist_and_match_their_hash(self):
        for lid, text in self.index["texts"].items():
            with self.subTest(text=lid):
                path = ASSETS / "texts" / text["file"]
                self.assertTrue(path.is_file())
                self.assertEqual(text["sha256"], hashlib.sha256(path.read_bytes()).hexdigest())
        for comp in self.components.values():
            if comp.get("notice"):
                with self.subTest(notice=comp["notice"]):
                    self.assertTrue((ASSETS / comp["notice"]).is_file())
            for lid in comp["texts"]:
                self.assertIn(lid, self.index["texts"])

    def test_no_notice_is_an_http_error_page(self):
        for path in sorted((ASSETS / "notices").iterdir()):
            with self.subTest(notice=path.name):
                self.assertFalse(licences.is_error_payload(path.read_bytes()), "an error page stored as a notice")

    def test_error_page_detector_flags_error_pages_only(self):
        self.assertTrue(licences.is_error_payload(b"404: Not Found"))
        self.assertTrue(licences.is_error_payload(b"403 Forbidden\n"))
        self.assertFalse(licences.is_error_payload(b"Copyright (c) 2026 someone\nPermission is hereby granted"))

    def test_committed_output_matches_a_fresh_run(self):
        if not licences.CACHE.is_dir():
            self.skipTest("no staged cache on this machine: the regeneration check needs ~/.phone-agent-harness-cache")
        builder = licences.collect()
        self.assertEqual([], builder.unmapped)
        self.assertEqual([], builder.errors)
        self.assertEqual(dict(sorted(builder.coverage.items())), self.coverage)
        self.assertEqual(builder.index_document(), self.index)


class LicenceClosures(unittest.TestCase):
    """What the evidence closed (docs/TOOL_TESTS.md section 4), pinned from the committed records and the locks only: no staged
    cache needed, so it runs on every machine. A change of a licence, a version or a patch hash must be a deliberate edit here."""

    GHOSTSCRIPT_PATCHES = {
        "build.sh": "15582de98f12ff0e14133bc68caedeb389ac37b7e62a18fb88ef3fb2fd366a24",
        "base-gserrors.h.patch": "8447268b7527ee687cd85f2d0e4c240f8fb2ee1cf14c18f512de81fd07f082d5",
        "configure.patch": "f29e4e676c4e19933d57f7b846241b7366ecdce3073726ada43da7deb284c889",
        "genarch-termux-proot-run.diff": "04854bca91b9e53e2d931838ab22056444968e45faa7d961b3395259a9fc14e3",
        "no-brotli-huffman-code-fast-load.patch": "a88a41298d55fd9f0d7cd45c476fcb67fe11609af9bffcec786a5b764601c599",
        "psi-idict.c.patch": "c4347f6030276512e1e99a85782e867b742ff6055f35c9dfd85e5b1e1f8a9020",
    }
    JBIG2DEC_PATCHES = {
        "build.sh": "ae6f8a43280ef5fddbc97a7a6143f26ab736149daa4f2ba0ff743dd7a659d713",
        "no-auto-configure.patch": "0e0d56cc121a059b6b2336956bd3a0e69a7d11a053cb5bccd36d732a632ff3ce",
    }

    @classmethod
    def setUpClass(cls):
        index = json.loads((ASSETS / "index.json").read_text(encoding="utf8"))
        cls.components = {c["id"]: c for c in index["components"]}
        cls.files, _ = licences.lock_data()

    def locked_version(self, family, name):
        """The version in the lock path harnesses/<family>-<version>/<name>."""
        found = {key.split("/")[1][len(family) + 1:] for key in self.files if key.startswith(f"harnesses/{family}-") and key.endswith("/" + name)}
        self.assertEqual(1, len(found), f"{family}: not exactly one locked version: {found}")
        return found.pop()

    def test_harness_versions_are_the_locked_ones(self):
        self.assertEqual("0.180.0", self.locked_version("codex", "codex"))
        # OMP is paused (D65): the lock holds no OMP file, so the records carry no OMP component (its decision stays in overrides.json)
        self.assertFalse([key for key in self.files if key.startswith("harnesses/omp-")])
        self.assertNotIn("harness:omp", self.components)
        self.assertEqual(self.locked_version("codex", "codex"), self.components["harness:codex"]["version"])

    def test_closed_licences(self):
        for cid, licence in {"deb:libltdl": "LGPL-2.0-or-later", "deb:libuuid": "BSD-3-Clause",
                             "pypi:agent-client-protocol-1.0.0": "Apache-2.0", "pypi:mistralai-3.5.0": "Apache-2.0"}.items():
            with self.subTest(component=cid):
                self.assertEqual(licence, self.components[cid]["licence"])
        self.assertEqual("Apache-2.0", self.components["harness:codex"]["licence"])
        self.assertTrue(self.components["deb:mesa-vulkan-icd-swrast"]["licence"].startswith("MIT"))
        for cid in ("harness:codex", "deb:libltdl", "deb:libuuid", "deb:mesa-vulkan-icd-swrast",
                    "pypi:agent-client-protocol-1.0.0", "pypi:mistralai-3.5.0"):
            with self.subTest(notice=cid):
                self.assertTrue(self.components[cid]["notice"], "a closed licence with no notice")
                self.assertNotEqual("UNVERIFIED", self.components[cid]["licence"])
        self.assertEqual([], [cid for cid, c in self.components.items() if c["licence"] == "UNVERIFIED"])

    def test_agpl_offers_pin_their_patches(self):
        for cid, expected in (("deb:ghostscript", self.GHOSTSCRIPT_PATCHES), ("deb:jbig2dec", self.JBIG2DEC_PATCHES)):
            with self.subTest(component=cid):
                patches = {p["file"]: p["sha256"] for p in self.components[cid]["offer"]["patches"]}
                self.assertEqual(expected, patches)
                for patch in self.components[cid]["offer"]["patches"]:
                    self.assertIn(licences.RECIPE_COMMIT, patch["url"])
                    self.assertEqual("recipe" if patch["file"] == "build.sh" else ("cross-build" if patch["file"].endswith(".diff") else "patch"), patch["kind"])

    def test_inferred_licences_are_flagged(self):
        for cid in ("deb:curl", "deb:file", "deb:ncurses-ui-libs", "deb:sqlite", "deb:xz-utils", "jar:zxing-core"):
            with self.subTest(component=cid):
                self.assertTrue(self.components[cid].get("inferred"), "an inferred licence shown as fact")
        for cid, comp in self.components.items():
            if "[INFERENCE]" in comp["licence_evidence"]:
                with self.subTest(evidence=cid):
                    self.assertTrue(comp.get("inferred"))


class ProjectLicence(unittest.TestCase):
    """D98: the app's own record (AGPL-3.0 with the Play library exception, the published source address) and the Play library of
    the Play build are on the Licences screen; the repository's licence files and the texts the app ships are the same bytes."""

    ROOT = HERE.parents[1]

    @classmethod
    def setUpClass(cls):
        cls.components = {c["id"]: c for c in json.loads((ASSETS / "index.json").read_text(encoding="utf8"))["components"]}

    def test_repository_licence_files_are_the_shipped_texts(self):
        texts = HERE / "licences" / "texts"
        self.assertEqual((texts / "AGPL-3.0.txt").read_bytes(), (self.ROOT / "LICENSE").read_bytes())
        self.assertEqual("0d96a4ff68ad6d4b6f1f30f713b18d5184912ba8dd389f86aa7710db079abcb0", hashlib.sha256((self.ROOT / "LICENSE").read_bytes()).hexdigest())
        self.assertEqual((texts / "Play-library-exception.txt").read_bytes(), (self.ROOT / "PLAY-LIBRARY-EXCEPTION.txt").read_bytes())

    def test_the_app_lists_itself_with_its_source_offer(self):
        app = self.components["app:sminarium"]
        self.assertEqual("AGPL-3.0-only WITH AdditionRef-Play-library-exception", app["licence"])
        self.assertEqual(["AGPL-3.0", "Play-library-exception"], app["texts"])
        self.assertIsNotNone(app["offer"])
        for cid in ("app:sminarium", "app:sminarium-shims"):
            self.assertEqual("https://github.com/vokativ/sminarium", self.components[cid]["source"]["url"], cid)

    def test_the_shims_ship_their_full_mit_notice(self):
        shims = self.components["app:sminarium-shims"]
        self.assertEqual("MIT", shims["licence"])
        self.assertEqual((self.ROOT / "LICENSES" / "MIT.txt").read_bytes(), (ASSETS / shims["notice"]).read_bytes())

    def test_the_app_notice_points_to_published_source(self):
        notice = (ASSETS / self.components["app:sminarium"]["notice"]).read_text(encoding="utf8")
        self.assertIn("https://github.com/vokativ/sminarium", notice)
        self.assertIn("https://sminarium.com/source/", notice)
        self.assertIn("written source offer", notice)
        self.assertNotIn("not live yet", notice)

    def test_the_play_library_matches_the_pins_the_play_build_uses(self):
        source = (self.ROOT / "lab" / "android-play-probe" / "build.py").read_text(encoding="utf8")
        for name in ("feature-delivery", "core-common", "play-services-tasks", "play-services-basement"):
            with self.subTest(library=name):
                comp = self.components["aar:" + name]
                self.assertIn(comp["source"]["sha256"], source)
                self.assertIn(comp["source"]["binary_url"].replace("https://dl.google.com/dl/android/maven2/", 'MAVEN + "'), source)
                self.assertIsNone(comp["source"]["url"], "a download address shown as a source address")
                self.assertIsNone(comp["offer"])


if __name__ == "__main__":
    unittest.main()
