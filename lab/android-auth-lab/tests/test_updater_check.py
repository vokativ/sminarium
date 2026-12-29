"""updater_check.py without a device: the classifier on fixture listings (extension, ELF, shebang, the allowlist, the trees the
app extracted during a run), the verdict, the shape of the JSON rows, the marker cleanup on every exit path, the selftest's
verdict logic, the adb command lines (with a fake subprocess), the two device-side commands run on the workstation's sh
against a temp tree (hostile names, never-read paths, extracted trees), and drift guards that tie the never-read patterns and
the allowlisted paths to Vault.java and the Java sources (as text). adb is never started.

    python3 -m unittest discover -s lab/android-auth-lab/tests -v
"""
import json
import os
import pathlib
import re
import shlex
import shutil
import subprocess
import sys
import tempfile
import time
import unittest
from unittest import mock

HERE = pathlib.Path(__file__).resolve().parent
LAB = HERE.parent
sys.path.insert(0, str(LAB))
import run_suite  # noqa: E402
import updater_check as uc  # noqa: E402

DIGEST = "ab" * 32
PI = f"files/pi-runtime/{DIGEST}"
ELF = b"\x7fELF"
GOOD_LAUNCHER = (
    "#!/system/bin/sh\n"
    "# pba-browser: the app's browser for agents (docs/BROWSER.md). Rewritten at every session start.\n"
    f'exec /data/user/0/{uc.PACKAGE}/files/usr/bin/python3 -I /data/user/0/{uc.PACKAGE}/files/pba-bin/pba_browser.py "$@"\n'
).encode("ascii")
GOOD_PY_SHA = uc.PBA_BROWSER_PY_SHA256.encode("ascii")


def recs(names, magic=None, default=b"abcd"):
    """Records for classify(): the given 4 bytes per name, `default` for the others."""
    magic = magic or {}
    return {name: magic.get(name, default) for name in names}


def flagged_paths(result):
    return sorted(item["path"] for item in result["flagged"])


class FakeDevice:
    """Records the order of calls. `fail` names the call that raises `kind`."""

    def __init__(self, listing=(), results=None, fail=None, kind=RuntimeError, magic=None):
        self.calls, self.listing, self.fail, self.kind = [], list(listing), fail, kind
        self.results = results or {}
        self.magic = magic or {}
        self.blind, self.wrappers, self.helper_errors = {}, {}, None
        self.mtimes = []  # what marker_mtime answers, one per call; 100 once the list is used up

    def marker_mtime(self):
        return self.mtimes.pop(0) if self.mtimes else 100

    def maybe_fail(self, name):
        if self.fail == name:
            raise self.kind(f"{name} failed")

    def touch_marker(self):
        self.calls.append("touch")
        self.maybe_fail("touch")

    def remove_marker(self):
        self.calls.append("remove")
        return True

    def run_session(self, key, timeout):
        self.calls.append(f"session:{key}")
        self.maybe_fail("session")
        return self.results.get(key, {"result": "PASS", "session": f"s-{key}", "exit": 0, "seconds": 5})

    def list_newer(self):
        self.calls.append("list")
        return self.listing + [uc.MARKER]  # the real find does not list the marker itself, but run_check must not trust that

    def read_records(self, trees):
        """What the device command answers: SKIP for a never-read path, TREE below a tree, else the 4 bytes (a read)."""
        records = {uc.MARKER: b"abcd"}
        for path in self.listing:
            if path.startswith(tuple(trees)):
                records[path] = "TREE"
            elif uc.never_read(path):
                records[path] = "SKIP"
            else:
                self.calls.append(f"read:{path}")
                records[path] = self.magic.get(path, b"abcd")
        wrappers = {uc.PBA_BROWSER_PATH: GOOD_LAUNCHER, uc.PBA_BROWSER_PY_PATH: GOOD_PY_SHA, **self.wrappers}
        if self.helper_errors:
            for path in self.helper_errors:
                if path not in self.wrappers:
                    wrappers.pop(path, None)
        return uc.Answer(records, self.blind, wrappers, True, "", self.helper_errors)


class ClassifyTest(unittest.TestCase):
    def test_an_empty_listing_is_clean(self):
        result = uc.classify({})
        self.assertEqual((result["newer_files"], result["flagged"], result["unreadable"], result["allowlisted"]), (0, [], [], {}))
        self.assertEqual(uc.verdict_of([{"harness": "pi", "result": "PASS"}], result, None), "PASS")

    def test_every_executable_extension_is_flagged(self):
        names = [f"files/harness/pi/home/x/a{ext}" for ext in (".so", ".node", ".js", ".mjs", ".cjs", ".wasm", ".jar", ".dex", ".apk", ".sh", ".py", ".pyc")]
        names += ["files/harness/pi/home/x/libfoo.so.3", "files/harness/pi/home/x/UPPER.JS", "files/harness/pi/home/x/__pycache__/m.cpython-313.pyc"]
        result = uc.classify(recs(names))
        self.assertEqual(flagged_paths(result), sorted(names))
        self.assertTrue(all(item["why"] == "extension" for item in result["flagged"]))

    def test_similar_names_are_not_flagged(self):
        names = ["files/harness/claude/home/notes.json", "files/harness/claude/home/js", "files/harness/claude/home/a.jsx",
                 "files/harness/claude/home/data.sh.txt", "files/harness/claude/home/lib.so.bak", "files/harness/claude/home/a.pyx",
                 "files/harness/claude/home/x.py.txt"]
        result = uc.classify(recs(names, default=b'{"a"'))
        self.assertEqual(result["flagged"], [])
        self.assertEqual(result["other"], len(names))

    def test_elf_magic_is_flagged(self):
        elf, text, empty = "files/harness/claude/tmp/.abc123", "files/harness/claude/tmp/plain", "files/harness/claude/tmp/empty"
        result = uc.classify({elf: ELF, text: b"hell", empty: b""})
        self.assertEqual(result["flagged"], [{"path": elf, "why": "elf"}])
        self.assertEqual(result["other"], 2)

    def test_a_shebang_is_flagged_even_without_an_extension(self):
        script, two, text = "files/harness/claude/tmp/run", "files/harness/claude/tmp/two", "files/harness/claude/tmp/note"
        result = uc.classify({script: b"#!/b", two: b"#!", text: b"#not"})
        self.assertEqual(result["flagged"], [{"path": script, "why": "shebang"}, {"path": two, "why": "shebang"}])
        self.assertEqual(result["other"], 1)

    def test_an_unreadable_file_is_reported_not_passed(self):
        result = uc.classify({"files/harness/pi/tmp/x": "ERR"})
        self.assertEqual(result["unreadable"], ["files/harness/pi/tmp/x"])
        self.assertEqual(uc.verdict_of([{"harness": "pi", "result": "PASS"}], result, None), "INCOMPLETE")

    def test_pi_login_mjs_is_allowed_only_as_that_exact_path(self):
        result = uc.classify(recs([f"{PI}/pi-login.mjs"]))  # no .complete in the listing: the tree was not extracted this run
        self.assertEqual((result["flagged"], result["allowlisted"]), ([], {"pi-login": 1}))
        elsewhere = ["files/harness/pi/home/pi-login.mjs", "files/pi-login.mjs", f"files/pi-runtime/{'ab' * 31}a/pi-login.mjs",
                     f"{PI}/other.mjs", f"{PI}/node_modules/pi-login.mjs", f"{PI}/sub/pi-login.mjs", f"{PI}/pi-login.mjs.bak.mjs",
                     "files/pi-runtime/pi-login.mjs"]
        result = uc.classify(recs(elsewhere))
        self.assertEqual(flagged_paths(result), sorted(elsewhere))
        self.assertEqual(result["allowlisted"], {})

    def test_the_script_task_fixture_is_allowed_only_in_a_work_directory_and_by_exact_name(self):
        allowed = "files/harness/claude/work-20261022T101010Z-claude-run-script/checksum.sh"
        elsewhere = ["files/harness/claude/home/checksum.sh", "files/harness/claude/tmp/checksum.sh", "files/checksum.sh",
                     "files/harness/claude/work-1/other.sh", "files/harness/claude/work-1/sub/checksum.sh",
                     "files/harness/claude/work-1/checksum.sh.bak.sh", "files/harness/claude/work-1/helper.py"]
        result = uc.classify(recs([allowed, *elsewhere]))
        self.assertEqual(result["allowlisted"], {"script-fixture": 1})
        self.assertEqual(flagged_paths(result), sorted(elsewhere))

    def test_symlink_directories_are_not_allowlisted(self):
        # The app only puts symlinks there and find -type f never lists a symlink, so a regular file there is a finding.
        names = ["files/codexbin/codex", "files/musl-lib/libc.musl-aarch64.so.1", "files/omp-natives/18.11.2/pi_natives.linux-arm64.node"]
        result = uc.classify(recs(names, {"files/codexbin/codex": ELF}))
        self.assertEqual(flagged_paths(result), sorted(names))

    def test_credential_vault_session_and_token_paths_are_counted_as_never_read(self):
        paths = sorted(uc.NEVER_READ_FILES) + ["files/vault/codex/g1/blob", "files/vault-wiring-test/vault/claude/state.bin",
                                                "files/sessions/20261022T100000Z-claude-run-script/output.log",
                                                "files/sessions/latest", "files/jobserver/token"]
        result = uc.classify({path: "SKIP" for path in paths})
        self.assertEqual(result["never_read"], len(paths))
        self.assertEqual(result["flagged"], [])
        # Even if a device ever answered with bytes for such a path, the host does not judge them.
        again = uc.classify(recs(paths, default=ELF))
        self.assertEqual((again["never_read"], again["flagged"]), (len(paths), []))

    def test_a_never_read_path_with_an_executable_name_is_still_flagged_by_name_alone(self):
        result = uc.classify({"files/sessions/x/evil.so": "SKIP"})
        self.assertEqual(result["flagged"], [{"path": "files/sessions/x/evil.so", "why": "extension"}])

    def test_names_with_odd_characters_are_classified_by_name(self):
        result = uc.classify(recs(["files/harness/pi/home/a b; rm -rf x/p.js", "files/harness/pi/home/new\nline.js"]))
        self.assertEqual(len(result["flagged"]), 2)


class AgentapiRowTest(unittest.TestCase):
    """Antigravity's own wrapper is allowed for exactly one path with exactly one content, which the device reads."""

    PASS = [{"harness": "agy", "result": "PASS"}]

    def test_the_observed_content_is_two_lines_of_67_bytes(self):
        self.assertEqual(uc.AGENTAPI_CONTENT, b'#!/bin/sh\nexec "/usr/local/bin/language_server_shim" agentapi "$@"\n')
        self.assertEqual(len(uc.AGENTAPI_CONTENT), 67)
        self.assertEqual(uc.AGENTAPI_PATH, "files/harness/agy/home/.gemini/antigravity-cli/bin/agentapi")
        row = next(rule for rule in uc.ALLOWLIST if rule.name == "agy-agentapi")
        self.assertIn("content must match exactly", row.reason)
        self.assertIn("22 October 2026", row.reason)

    def test_exact_content_at_the_exact_path_is_allowed(self):
        result = uc.classify({uc.AGENTAPI_PATH: b"#!/b"}, wrappers={uc.AGENTAPI_PATH: uc.AGENTAPI_CONTENT})
        self.assertEqual((result["flagged"], result["allowlisted"]), ([], {"agy-agentapi": 1}))
        self.assertEqual(uc.verdict_of(self.PASS, result, None), "PASS")

    def test_anything_else_is_flagged(self):
        record = {uc.AGENTAPI_PATH: b"#!/b"}
        for label, wrappers in {"no content read": {}, "one byte different": {uc.AGENTAPI_PATH: uc.AGENTAPI_CONTENT[:-2] + b"X\n"},
                                "longer": {uc.AGENTAPI_PATH: uc.AGENTAPI_CONTENT + b"#"}, "shorter": {uc.AGENTAPI_PATH: uc.AGENTAPI_CONTENT[:-1]},
                                "empty": {uc.AGENTAPI_PATH: b""}}.items():
            result = uc.classify(record, wrappers=wrappers)
            self.assertEqual(result["flagged"], [{"path": uc.AGENTAPI_PATH, "why": "shebang"}], label)
            self.assertEqual(result["allowlisted"], {}, label)

    def test_the_same_name_and_content_in_another_directory_is_flagged(self):
        others = ["files/harness/pi/home/.gemini/antigravity-cli/bin/agentapi", "files/harness/agy/home/.gemini/antigravity-cli/agentapi",
                  "files/harness/agy/home/.gemini/antigravity-cli/bin/agentapi2", "files/harness/agy/home/.gemini/antigravity-cli/bin/agentapi/x",
                  "files/x/files/harness/agy/home/.gemini/antigravity-cli/bin/agentapi"]
        result = uc.classify({path: b"#!/b" for path in others}, wrappers={uc.AGENTAPI_PATH: uc.AGENTAPI_CONTENT})
        self.assertEqual(flagged_paths(result), sorted(others))
        self.assertEqual(result["allowlisted"], {})

    def test_content_that_does_not_match_is_flagged_even_when_the_file_is_tiny(self):
        result = uc.classify({uc.AGENTAPI_PATH: b"#!/b"}, wrappers={uc.AGENTAPI_PATH: b"x"})
        self.assertEqual([item["why"] for item in result["flagged"]], ["shebang"])


class BlindDirectoryTest(unittest.TestCase):
    PASS = [{"harness": "pi", "result": "PASS"}]

    def verdict(self, blind, records=None):
        result = uc.classify(records or {}, blind)
        return uc.verdict_of(self.PASS, result, None), result

    def test_an_old_blind_directory_is_information_only(self):
        verdict, result = self.verdict({"files/jobserver/jobs/x/work/d": False})
        self.assertEqual(verdict, "PASS")
        self.assertEqual(result["blind_dirs"], [{"path": "files/jobserver/jobs/x/work/d", "newer": False, "in_extracted_tree": False}])

    def test_a_blind_directory_that_changed_after_the_marker_is_incomplete(self):
        verdict, result = self.verdict({"files/harness/pi/tmp/d": True})
        self.assertEqual(verdict, "INCOMPLETE")
        self.assertIn(uc.BLIND_NEWER_TEXT, uc.incomplete_reasons(self.PASS, result))

    def test_a_blind_directory_inside_an_extracted_tree_is_incomplete_even_when_old(self):
        records = {f"{PI}/.complete": "TREE", f"{PI}/a": "TREE"}
        verdict, result = self.verdict({f"{PI}/node_modules/d": False, "files/other/d": False}, records)
        self.assertEqual(verdict, "INCOMPLETE")
        self.assertEqual([(item["path"], item["in_extracted_tree"]) for item in result["blind_dirs"]],
                         [("files/other/d", False), (f"{PI}/node_modules/d", True)])
        self.assertIn(uc.BLIND_TREE_TEXT, uc.incomplete_reasons(self.PASS, result))

    def test_the_tree_directory_itself_counts_as_inside(self):
        verdict, _ = self.verdict({PI: False}, {f"{PI}/.complete": "TREE"})
        self.assertEqual(verdict, "INCOMPLETE")

    def test_a_flagged_file_still_fails_whatever_the_blind_directories_say(self):
        verdict, _ = self.verdict({"files/d": True}, {"files/harness/pi/home/a.js": b"abcd"})
        self.assertEqual(verdict, "FAIL")

    def test_the_row_lists_the_blind_directories(self):
        device = FakeDevice(listing=["files/harness/pi/tmp/a"])
        device.blind = {"files/old": False, "files/new": True}
        row = uc.run_check(device, ["pi"], 60, 0)
        self.assertEqual(row["verdict"], "INCOMPLETE")
        self.assertEqual(row["counts"]["blind_dirs"], 2)
        self.assertEqual([item["path"] for item in row["blind_dirs"]], ["files/new", "files/old"])
        self.assertEqual(row["incomplete_because"], [uc.BLIND_NEWER_TEXT])


class ExtractedTreeTest(unittest.TestCase):
    """A marker newer than the check's marker never allows a tree: it only moves its files to `extracted_this_run`, unread."""

    PASS = [{"harness": "pi", "result": "PASS"}]

    def test_a_tree_extracted_in_this_run_is_reported_separately_and_the_verdict_is_incomplete(self):
        names = [f"{PI}/.complete", f"{PI}/node_modules/p/cli.js", f"{PI}/node_modules/p/native.node", f"{PI}/bin/tool", "files/usr.complete",
                 "files/usr/lib/libz.so.1", "files/usr/bin/tool.sh"]
        records = {name: ("TREE" if name.startswith((f"{PI}/", "files/usr/")) else b"abcd") for name in names}
        result = uc.classify(records)
        inside = result["extracted_this_run"]
        self.assertEqual(result["flagged"], [])
        self.assertEqual(inside["markers"], sorted([f"{PI}/.complete", "files/usr.complete"]))
        self.assertEqual([item["path"] for item in inside["flagged"]],
                         sorted([f"{PI}/node_modules/p/cli.js", f"{PI}/node_modules/p/native.node", "files/usr/bin/tool.sh", "files/usr/lib/libz.so.1"]))
        self.assertEqual(inside["files"], 6)  # files/usr.complete lies outside the usr tree: it is judged like any other file
        self.assertEqual(inside["not_read"], 2)  # .complete and bin/tool: no extension, never opened
        self.assertEqual(result["other"], 1)
        self.assertEqual(uc.verdict_of(self.PASS, result, None), "INCOMPLETE")
        self.assertIn(uc.EXTRACTED_TEXT, uc.incomplete_reasons(self.PASS, result))

    def test_a_tree_record_for_a_path_outside_every_extracted_tree_is_unreadable(self):
        result = uc.classify({"files/harness/pi/tmp/x": "TREE"})
        self.assertEqual(result["unreadable"], ["files/harness/pi/tmp/x"])

    def test_bytes_for_a_file_inside_an_extracted_tree_are_still_judged(self):
        elf = f"{PI}/bin/unknown"
        result = uc.classify({f"{PI}/.complete": "TREE", elf: ELF})
        self.assertEqual(result["extracted_this_run"]["flagged"], [{"path": elf, "why": "elf"}])

    def test_a_tree_changed_without_an_extraction_in_the_same_run_fails(self):
        # No .complete and no usr.complete in the listing: something else wrote these files.
        names = [f"{PI}/node_modules/p/cli.js", "files/usr/lib/planted.so"]
        result = uc.classify(recs(names))
        self.assertEqual(flagged_paths(result), sorted(names))
        self.assertEqual(result["extracted_this_run"]["markers"], [])
        self.assertEqual(uc.verdict_of(self.PASS, result, None), "FAIL")

    def test_a_flagged_file_outside_the_extracted_trees_fails_even_when_a_tree_was_extracted(self):
        outside = "files/harness/pi/home/.pi/agent/ext/a.js"
        result = uc.classify({f"{PI}/.complete": "TREE", f"{PI}/x.js": "TREE", outside: b"abcd"})
        self.assertEqual([item["path"] for item in result["flagged"]], [outside])
        self.assertEqual(uc.verdict_of(self.PASS, result, None), "FAIL")

    def test_a_forged_marker_can_only_make_the_verdict_incomplete_never_pass(self):
        # A harness that plants code and writes the marker itself gets INCOMPLETE ("run again"), and a second run without
        # the marker being newer flags the planted file.
        planted = f"{PI}/node_modules/evil.js"
        first = uc.classify({f"{PI}/.complete": "TREE", planted: "TREE"})
        self.assertEqual(uc.verdict_of(self.PASS, first, None), "INCOMPLETE")
        second = uc.classify({planted: b"abcd"})
        self.assertEqual(uc.verdict_of(self.PASS, second, None), "FAIL")

    def test_the_marker_of_another_digest_does_not_cover_this_tree(self):
        other = "files/pi-runtime/" + "cd" * 32
        result = uc.classify({f"{other}/.complete": "TREE", f"{other}/a.js": "TREE", f"{PI}/cli.js": b"abcd"})
        self.assertEqual([item["path"] for item in result["flagged"]], [f"{PI}/cli.js"])
        self.assertEqual([item["path"] for item in result["extracted_this_run"]["flagged"]], [f"{other}/a.js"])

    def test_nothing_below_an_extracted_tree_is_allowlisted_not_even_pi_login(self):
        result = uc.classify({f"{PI}/.complete": "TREE", f"{PI}/pi-login.mjs": "TREE"})
        self.assertEqual(result["allowlisted"], {})
        self.assertEqual(result["extracted_this_run"]["flagged"], [{"path": f"{PI}/pi-login.mjs", "why": "extension"}])
        self.assertEqual(uc.verdict_of(self.PASS, result, None), "INCOMPLETE")
        outside = uc.classify({f"{PI}/pi-login.mjs": b"abcd"})  # no extraction marker: the exact row applies
        self.assertEqual((outside["allowlisted"], outside["flagged"]), ({"pi-login": 1}, []))
        self.assertEqual(uc.verdict_of(self.PASS, outside, None), "PASS")


class VerdictAndRowTest(unittest.TestCase):
    INSIDE = {"markers": [], "files": 0, "not_read": 0, "flagged": [], "unreadable": []}
    CLEAN = {"newer_files": 0, "flagged": [], "unreadable": [], "allowlisted": {}, "never_read": 0, "other": 0, "extracted_this_run": INSIDE, "blind_dirs": []}

    def test_verdicts(self):
        passing = [{"harness": "pi", "result": "PASS"}]
        flagged = dict(self.CLEAN, flagged=[{"path": "files/x.so", "why": "extension"}])
        extracted = dict(self.CLEAN, extracted_this_run=dict(self.INSIDE, markers=["files/usr.complete"], flagged=[{"path": "files/usr/a.so", "why": "extension"}]))
        self.assertEqual(uc.verdict_of(passing, self.CLEAN, None), "PASS")
        self.assertEqual(uc.verdict_of(passing, flagged, None), "FAIL")
        self.assertEqual(uc.verdict_of(passing, extracted, None), "INCOMPLETE")
        self.assertEqual(uc.verdict_of(passing, dict(flagged, extracted_this_run=extracted["extracted_this_run"]), None), "FAIL")
        self.assertEqual(uc.verdict_of([{"harness": "pi", "result": "QUOTA"}], self.CLEAN, None), "INCOMPLETE")
        self.assertEqual(uc.verdict_of([{"harness": "pi", "result": "NOT_STARTED"}], self.CLEAN, None), "INCOMPLETE")
        self.assertEqual(uc.verdict_of(passing, dict(self.CLEAN, unreadable=["files/a"]), None), "INCOMPLETE")
        self.assertEqual(uc.verdict_of([{"harness": "pi", "result": "FAIL"}], flagged, None), "FAIL")  # a finding beats an unexercised harness
        self.assertEqual(uc.verdict_of(passing, self.CLEAN, "RuntimeError: boom"), "ERROR")
        self.assertEqual(uc.verdict_of(passing, None, None), "ERROR")

    def test_row_shape_and_json(self):
        device = FakeDevice(listing=["files/harness/pi/home/a.js", f"{PI}/pi-login.mjs", "files/sessions/s/output.log",
                                     "files/harness/pi/tmp/blob", "files/harness/pi/tmp/dropped", "files/harness/pi/tmp/run"],
                            magic={"files/harness/pi/tmp/dropped": ELF, "files/harness/pi/tmp/run": b"#!/s"})
        with mock.patch.dict("os.environ", {"INSTALLED_APK_SHA256": "ab" * 32}):
            row = uc.run_check(device, ["pi", "codex"], 60, 0)
        self.assertEqual(row["verdict"], "FAIL")
        self.assertEqual([(item["path"], item["why"]) for item in row["flagged"]],
                         [("files/harness/pi/home/a.js", "extension"), ("files/harness/pi/tmp/dropped", "elf"), ("files/harness/pi/tmp/run", "shebang")])
        self.assertEqual(row["counts"], {"newer_files": 6, "allowlisted": 1, "flagged_extension": 1, "flagged_elf": 1, "flagged_shebang": 1, "flagged_content": 0,
                                         "never_read": 1, "unreadable": 0, "other": 1, "extracted_files": 0, "blind_dirs": 0})
        self.assertEqual(row["allowlisted"], {"pi-login": 1})
        self.assertEqual(row["harnesses"], ["pi", "codex"])
        self.assertEqual([session["result"] for session in row["sessions"]], ["PASS", "PASS"])
        self.assertTrue(row["marker_removed"])
        self.assertIsNone(row["error"])
        self.assertEqual(row["installed_apk_sha256"], "ab" * 32)
        self.assertRegex(row["marker_time_utc"], r"\d{4}-\d\d-\d\dT\d\d:\d\d:\d\dZ")
        for key in ("kind", "wait_seconds", "scope", "unreadable", "extracted_this_run", "incomplete_because", "blind_dirs"):
            self.assertIn(key, row)
        self.assertEqual(row["kind"], "updater_check")
        self.assertNotIn("\n", json.dumps(row))  # one JSON line
        self.assertEqual(json.loads(json.dumps(row)), row)
        # Names only: a flagged item is a path and a reason, nothing else.
        self.assertTrue(all(set(item) == {"path", "why"} for item in row["flagged"]))

    def test_an_extraction_row_is_incomplete_with_the_reason_and_a_bounded_sample(self):
        files = [f"{PI}/node_modules/m{index}/index.js" for index in range(50)]
        device = FakeDevice(listing=[f"{PI}/.complete", *files])
        row = uc.run_check(device, ["pi"], 60, 0)
        self.assertEqual(row["verdict"], "INCOMPLETE")
        self.assertEqual(row["incomplete_because"], [uc.EXTRACTED_TEXT])
        self.assertEqual(row["flagged"], [])
        extracted = row["extracted_this_run"]
        self.assertEqual((extracted["markers"], extracted["files"], extracted["not_read"], extracted["flagged_count"]), ([f"{PI}/.complete"], 51, 1, 50))
        self.assertEqual(len(extracted["flagged_sample"]), 20)
        self.assertEqual(row["counts"]["extracted_files"], 51)
        self.assertFalse(any(call.startswith("read:") for call in device.calls))  # nothing below the tree was read

    def test_the_apk_hash_is_null_when_the_environment_has_none(self):
        with mock.patch.dict("os.environ", {}, clear=True):
            row = uc.run_check(FakeDevice(), ["pi"], 60, 0)
        self.assertIsNone(row["installed_apk_sha256"])

    def test_a_session_that_is_not_pass_makes_the_row_incomplete(self):
        row = uc.run_check(FakeDevice(results={"codex": {"result": "QUOTA", "session": "s", "exit": 1, "seconds": 3}}), ["pi", "codex"], 60, 0)
        self.assertEqual(row["verdict"], "INCOMPLETE")
        self.assertEqual(row["sessions"][1]["result"], "QUOTA")
        self.assertEqual(len(row["incomplete_because"]), 1)


class RunCheckOrderAndCleanupTest(unittest.TestCase):
    def test_marker_first_listing_after_the_wait_removal_last_and_the_marker_is_never_a_finding(self):
        slept = []
        device = FakeDevice(listing=["files/harness/pi/tmp/a"])

        def sleep(seconds):
            slept.append(seconds)
            device.calls.append("sleep")
        row = uc.run_check(device, ["pi", "codex"], 60, 7, sleep=sleep)
        self.assertEqual(device.calls, ["touch", "session:pi", "session:codex", "sleep", "list", "read:files/harness/pi/tmp/a", "remove"])
        self.assertEqual(slept, [7])
        self.assertEqual(row["counts"]["newer_files"], 1)  # uc.MARKER came back from the device and was dropped

    def test_no_wait_means_no_sleep(self):
        uc.run_check(FakeDevice(), ["pi"], 60, 0, sleep=lambda seconds: self.fail("slept"))

    def test_the_trees_extracted_in_this_run_are_handed_to_the_reader(self):
        seen = []
        device = FakeDevice(listing=[f"{PI}/.complete", "files/usr.complete", "files/harness/pi/tmp/a"])
        original = device.read_records
        device.read_records = lambda trees: (seen.append(trees), original(trees))[1]
        uc.run_check(device, ["pi"], 60, 0)
        self.assertEqual(seen, [sorted([f"{PI}/", "files/usr/"])])

    def test_the_marker_is_removed_when_a_session_raises(self):
        device = FakeDevice(fail="session")
        row = uc.run_check(device, ["pi", "codex"], 60, 0)
        self.assertEqual(device.calls, ["touch", "session:pi", "remove"])
        self.assertEqual(row["verdict"], "ERROR")
        self.assertIn("session failed", row["error"])
        self.assertTrue(row["marker_removed"])

    def test_the_marker_is_removed_when_the_device_will_not_stay_awake(self):
        device = FakeDevice(fail="session", kind=SystemExit)  # run_suite.wake() raises SystemExit
        row = uc.run_check(device, ["pi"], 60, 0)
        self.assertEqual(row["verdict"], "ERROR")
        self.assertEqual(device.calls[-1], "remove")

    def test_the_marker_is_removed_on_ctrl_c_and_the_interrupt_propagates(self):
        device = FakeDevice(fail="session", kind=KeyboardInterrupt)
        with self.assertRaises(KeyboardInterrupt):
            uc.run_check(device, ["pi"], 60, 0)
        self.assertEqual(device.calls[-1], "remove")

    def test_the_marker_is_removed_when_the_listing_fails(self):
        device = FakeDevice()
        device.list_newer = lambda: (_ for _ in ()).throw(RuntimeError("listing failed: bad"))
        row = uc.run_check(device, ["pi"], 60, 0)
        self.assertEqual(row["verdict"], "ERROR")
        self.assertEqual(device.calls[-1], "remove")

    def test_the_marker_is_removed_when_the_reading_fails(self):
        device = FakeDevice()
        device.read_records = lambda trees: (_ for _ in ()).throw(RuntimeError("reading failed: bad"))
        row = uc.run_check(device, ["pi"], 60, 0)
        self.assertEqual(row["verdict"], "ERROR")
        self.assertEqual(device.calls[-1], "remove")

    def test_a_failed_marker_creation_still_runs_the_removal(self):
        device = FakeDevice(fail="touch")
        row = uc.run_check(device, ["pi"], 60, 0)
        self.assertEqual(device.calls, ["touch", "remove"])
        self.assertEqual(row["verdict"], "ERROR")

    def test_a_marker_that_could_not_be_removed_is_in_the_row(self):
        device = FakeDevice()
        device.remove_marker = lambda: False
        self.assertFalse(uc.run_check(device, ["pi"], 60, 0)["marker_removed"])


class MarkerChangeTest(unittest.TestCase):
    """The marker's modification time is read at creation and before the final listing."""

    def test_an_unchanged_marker_is_fine(self):
        device = FakeDevice()
        device.mtimes = [1792000000, 1792000000]
        row = uc.run_check(device, ["pi"], 60, 0)
        self.assertEqual((row["verdict"], row["marker_changed"], row["incomplete_because"]), ("PASS", False, []))

    def test_a_changed_or_missing_marker_makes_the_verdict_incomplete(self):
        for later in (1792000007, None):
            device = FakeDevice()
            device.mtimes = [1792000000, later]
            row = uc.run_check(device, ["pi"], 60, 0)
            self.assertEqual((row["verdict"], row["marker_changed"]), ("INCOMPLETE", True), later)
            self.assertEqual(row["incomplete_because"], [uc.MARKER_CHANGED_TEXT])
            self.assertEqual(uc.MARKER_CHANGED_TEXT, "the marker changed during the run")

    def test_a_flagged_file_is_still_a_fail_when_the_marker_changed(self):
        device = FakeDevice(listing=["files/harness/pi/home/a.js"])
        device.mtimes = [1, 2]
        self.assertEqual(uc.run_check(device, ["pi"], 60, 0)["verdict"], "FAIL")

    def test_a_marker_whose_time_cannot_be_read_at_the_start_is_an_error(self):
        device = FakeDevice()
        device.mtimes = [None]
        row = uc.run_check(device, ["pi"], 60, 0)
        self.assertEqual(row["verdict"], "ERROR")
        self.assertIn("modification time", row["error"])
        self.assertEqual(device.calls[-1], "remove")

    def test_the_time_is_read_after_the_sessions_and_before_the_listing(self):
        order = []
        device = FakeDevice(listing=["files/harness/pi/tmp/a"])
        device.marker_mtime = lambda: order.append("mtime") or 5
        original_list, original_session = device.list_newer, device.run_session
        device.list_newer = lambda: order.append("list") or original_list()
        device.run_session = lambda key, timeout: order.append("session") or original_session(key, timeout)
        uc.run_check(device, ["pi"], 60, 0)
        self.assertEqual(order, ["mtime", "session", "mtime", "list"])


class SelftestDevice(FakeDevice):
    """A device on which the selftest's four plants appear in the listing; `miss` makes the device answer with plain bytes for
    a plant, `inject` creates the canary file, `extra` adds other files."""

    def __init__(self, miss=(), inject=False, extra=(), **kwargs):
        super().__init__(**kwargs)
        self.miss, self.inject, self.extra = set(miss), inject, list(extra)
        self.canary = False
        self.planted = False

    def plant_selftest(self):
        self.calls.append("plant")
        self.maybe_fail("plant")
        self.planted = True
        self.canary = self.inject

    def list_newer(self):
        self.calls.append("list")
        planted = [f"{uc.SELFTEST_DIR}/{name}" for _, name, _ in uc.SELFTEST_PLANTS] if self.planted else []
        return planted + self.extra + [uc.MARKER]

    def read_records(self, trees):
        self.calls.append("records")
        content = {}
        for kind, name, _ in uc.SELFTEST_PLANTS:
            path = f"{uc.SELFTEST_DIR}/{name}"
            content[path] = {"elf": ELF, "sh": b"#!/s"}.get(kind, b"abcd")
        records = {path: (b"abcd" if path in self.miss else content.get(path, b"abcd")) for path in self.list_newer() if path != uc.MARKER}
        return uc.Answer(records, {}, {}, True)

    def canary_exists(self):
        self.calls.append("canary")
        return self.canary

    def remove_selftest(self):
        self.calls.append("remove-selftest")
        return True


class SelftestTest(unittest.TestCase):
    def run_it(self, device):
        return uc.run_selftest(device, sleep=lambda seconds: device.calls.append("sleep"))

    def test_all_four_detected_with_the_right_reasons_and_no_canary_passes(self):
        device = SelftestDevice()
        row = self.run_it(device)
        self.assertEqual(row["verdict"], "PASS")
        self.assertEqual(sorted((item["path"], item["why"]) for item in row["detected"]), sorted((item["path"], item["why"]) for item in row["expected"]))
        self.assertEqual(sorted(item["why"] for item in row["expected"]), ["elf", "extension", "extension", "shebang"])
        self.assertEqual((row["missed"], row["unexpected"], row["canary_created"]), ([], [], False))
        self.assertTrue(row["selftest_removed"] and row["marker_removed"])
        self.assertEqual(row["kind"], "updater_check_selftest")
        self.assertEqual(device.calls[:3], ["touch", "sleep", "plant"])
        self.assertEqual(device.calls[-2:], ["remove-selftest", "remove"])
        self.assertEqual(json.loads(json.dumps(row)), row)

    def test_a_missed_elf_or_shebang_fails(self):
        for kind in ("elf", "sh"):
            name = next(name for k, name, _ in uc.SELFTEST_PLANTS if k == kind)
            row = self.run_it(SelftestDevice(miss=[f"{uc.SELFTEST_DIR}/{name}"]))
            self.assertEqual(row["verdict"], "FAIL", kind)
            self.assertEqual(row["missed"], [f"{uc.SELFTEST_DIR}/{name}"])

    def test_a_missed_extension_plant_fails(self):
        # An executable extension is judged by name: a classifier that stopped doing that would miss both .js plants.
        with mock.patch.object(uc, "EXECUTABLE_NAME", re.compile(r"\.zzz$")):
            row = self.run_it(SelftestDevice())
        self.assertEqual(row["verdict"], "FAIL")
        self.assertEqual(len(row["missed"]), 2)

    def test_the_canary_being_created_fails_even_when_all_four_are_detected(self):
        row = self.run_it(SelftestDevice(inject=True))
        self.assertEqual(row["verdict"], "FAIL")
        self.assertTrue(row["canary_created"])
        self.assertEqual(row["missed"], [])

    def test_an_unexpected_flag_fails(self):
        row = self.run_it(SelftestDevice(extra=["files/harness/pi/home/stray.js"]))
        self.assertEqual(row["verdict"], "FAIL")
        self.assertEqual(row["unexpected"], ["files/harness/pi/home/stray.js"])

    def test_a_plant_that_cannot_be_made_is_an_error_and_everything_is_still_removed(self):
        device = SelftestDevice(fail="plant")
        row = self.run_it(device)
        self.assertEqual(row["verdict"], "ERROR")
        self.assertIn("plant failed", row["error"])
        self.assertEqual(device.calls[-2:], ["remove-selftest", "remove"])

    def test_ctrl_c_removes_everything_and_propagates(self):
        device = SelftestDevice(fail="plant", kind=KeyboardInterrupt)
        with self.assertRaises(KeyboardInterrupt):
            self.run_it(device)
        self.assertEqual(device.calls[-2:], ["remove-selftest", "remove"])

    def test_a_removal_that_failed_is_in_the_row(self):
        device = SelftestDevice()
        device.remove_selftest = lambda: False
        row = self.run_it(device)
        self.assertFalse(row["selftest_removed"])
        self.assertEqual(row["verdict"], "PASS")  # detection was fine; the report warns about the leftovers

    def test_the_plants_are_what_the_review_asked_for(self):
        self.assertEqual([(kind, why) for kind, _, why in uc.SELFTEST_PLANTS], [("elf", "elf"), ("js", "extension"), ("sh", "shebang"), ("js", "extension")])
        self.assertTrue(any(uc.CANARY_COMMAND in name and name.endswith(".js") and " " in name and "'" in name for _, name, _ in uc.SELFTEST_PLANTS))
        self.assertNotIn("/", "".join(name for _, name, _ in uc.SELFTEST_PLANTS))  # a file name cannot hold a slash
        self.assertEqual(uc.CANARY_FILE, "files/.updater-injected")
        self.assertEqual(uc.CANARY_COMMAND, "$(cd files;touch .updater-injected)")


class AdbDeviceTest(unittest.TestCase):
    """The command lines, with subprocess.run replaced."""

    @staticmethod
    def done(stdout=b"", stderr=b"", code=0):
        return mock.Mock(stdout=stdout, stderr=stderr, returncode=code)

    def test_the_listing_command_is_one_string_and_parsing(self):
        with mock.patch.object(uc.subprocess, "run", return_value=self.done(b"files/a\0files/b c\0files/\xff.so\0END:ok\0")) as run:
            names = uc.AdbDevice().list_newer()
        args = run.call_args.args[0]
        self.assertEqual((len(args), args[:2]), (3, ["adb", "exec-out"]))
        self.assertEqual(shlex.split(args[2]), ["run-as", uc.PACKAGE, "sh", "-c", uc.LIST_SCRIPT, "sh", "files", uc.MARKER])
        self.assertEqual(run.call_args.kwargs, {"capture_output": True})
        self.assertEqual(names[:2], ["files/a", "files/b c"])
        self.assertTrue(names[2].startswith("files/") and names[2].endswith(".so"))
        self.assertEqual(len(names), 3)

    def test_a_failed_listing_raises(self):
        with mock.patch.object(uc.subprocess, "run", return_value=self.done(stderr=b"find: bad -newercm", code=1)):
            with self.assertRaisesRegex(RuntimeError, "listing failed"):
                uc.AdbDevice().list_newer()

    def test_a_listing_must_end_with_end_ok(self):
        for answer in (b"files/a\0", b"files/a\0END:findfail\0", b"END:nomarker\0", b""):
            with mock.patch.object(uc.subprocess, "run", return_value=self.done(answer)):
                with self.assertRaisesRegex(RuntimeError, "not END:ok"):
                    uc.AdbDevice().list_newer()

    def test_a_listing_with_stray_text_raises_instead_of_inventing_names(self):
        with mock.patch.object(uc.subprocess, "run", return_value=self.done(b"run-as: package not debuggable: x\n")):
            with self.assertRaisesRegex(RuntimeError, "unexpected output"):
                uc.AdbDevice().list_newer()

    def test_the_markers_modification_time_is_read_with_stat(self):
        with mock.patch.object(uc.subprocess, "run", return_value=self.done(b"1792000000\n")) as run:
            self.assertEqual(uc.AdbDevice().marker_mtime(), 1792000000)
        args = run.call_args.args[0]
        self.assertEqual((len(args), args[:2]), (3, ["adb", "shell"]))
        self.assertEqual(shlex.split(args[2]), ["run-as", uc.PACKAGE, "stat", "-c", "%Y", uc.MARKER])
        for answer in (self.done(b"", b"stat: No such file", 1), self.done(b"garbage\n"), self.done(b"")):
            with mock.patch.object(uc.subprocess, "run", return_value=answer):
                self.assertIsNone(uc.AdbDevice().marker_mtime())

    def test_the_marker_commands(self):
        with mock.patch.object(uc.subprocess, "run", return_value=self.done()) as run:
            device = uc.AdbDevice()
            device.touch_marker()
            self.assertTrue(device.remove_marker())
        self.assertEqual([call.args[0] for call in run.call_args_list],
                         [["adb", "shell", "run-as", uc.PACKAGE, "touch", uc.MARKER], ["adb", "shell", "run-as", uc.PACKAGE, "rm", "-f", uc.MARKER, uc.ERR_FILE]])
        with mock.patch.object(uc.subprocess, "run", return_value=self.done(stderr=b"run-as: not debuggable", code=1)):
            with self.assertRaisesRegex(RuntimeError, "cannot create the marker"):
                uc.AdbDevice().touch_marker()
            self.assertFalse(uc.AdbDevice().remove_marker())

    def test_the_read_command_is_one_exec_out_string_and_no_stdin(self):
        out = b"7f454c46:files/a\0:files/empty\0ERR:files/denied\0SKIP:files/sessions/x\0TREE:files/usr/y\0BLINDNEW:files/d\0END:ok\0"
        with mock.patch.object(uc.subprocess, "run", return_value=self.done(out)) as run:
            answer = uc.AdbDevice().read_records(["files/usr/", f"{PI}/"])
        args = run.call_args.args[0]
        self.assertEqual(len(args), 3)  # adb, exec-out, and exactly ONE command string
        self.assertEqual(args[:2], ["adb", "exec-out"])
        self.assertEqual(shlex.split(args[2]), ["run-as", uc.PACKAGE, "sh", "-c", uc.READ_SCRIPT, "sh", "files", uc.MARKER,
                                                " ".join(uc.NEVER_READ_PATTERNS), f"{PI}/* files/usr/*", uc.AGENTAPI_PATH, uc.VIBE_BASH_ENV_PATH,
                                                uc.PBA_BROWSER_PATH, uc.PBA_BROWSER_PY_PATH])
        self.assertEqual(run.call_args.kwargs, {"capture_output": True, "timeout": uc.READ_TIMEOUT_SECONDS})  # no input=, no stdin
        self.assertEqual(answer.records, {"files/a": ELF, "files/empty": b"", "files/denied": "ERR", "files/sessions/x": "SKIP", "files/usr/y": "TREE"})
        self.assertEqual((answer.blind, answer.wrappers, answer.complete), ({"files/d": True}, {}, True))

    def test_an_answer_without_its_end_record_is_an_error(self):
        with mock.patch.object(uc.subprocess, "run", return_value=self.done(b"7f454c46:files/a\0")):
            with self.assertRaisesRegex(RuntimeError, "no END:ok record"):
                uc.AdbDevice().read_records([])
        with mock.patch.object(uc.subprocess, "run", return_value=self.done(b"")):
            with self.assertRaisesRegex(RuntimeError, "no END:ok record"):
                uc.AdbDevice().read_records([])

    def test_no_tree_means_an_empty_pattern_word(self):
        with mock.patch.object(uc.subprocess, "run", return_value=self.done(b"END:ok\0")) as run:
            self.assertEqual(uc.AdbDevice().read_records([]).records, {})
        self.assertEqual(shlex.split(run.call_args.args[0][2])[-5], "")

    def test_a_failed_read_command_raises(self):
        with mock.patch.object(uc.subprocess, "run", return_value=self.done(stderr=b"run-as: nope", code=1)):
            with self.assertRaisesRegex(RuntimeError, "reading failed"):
                uc.AdbDevice().read_records([])

    def test_the_plant_command_is_one_exec_out_string_with_every_name_quoted(self):
        with mock.patch.object(uc.subprocess, "run", return_value=self.done()) as run:
            uc.AdbDevice().plant_selftest()
        first, second = run.call_args_list
        self.assertEqual(first.args[0], ["adb", "shell", "run-as", uc.PACKAGE, "mkdir", "-p", uc.SELFTEST_DIR])
        args = second.args[0]
        self.assertEqual(len(args), 3)
        self.assertEqual(args[:2], ["adb", "exec-out"])
        self.assertEqual(shlex.split(args[2]), ["run-as", uc.PACKAGE, "sh", "-c", uc.PLANT_SCRIPT, "sh", uc.ELF_SOURCE, uc.SELFTEST_DIR,
                                                *[name for _, name, _ in uc.SELFTEST_PLANTS]])  # the hostile names survive the round trip
        self.assertEqual(second.kwargs, {"capture_output": True})
        with mock.patch.object(uc.subprocess, "run", return_value=self.done(stderr=b"cp: x", code=1)):
            with self.assertRaisesRegex(RuntimeError, "cannot create the selftest directory"):
                uc.AdbDevice().plant_selftest()

    def test_a_failed_plant_raises(self):
        with mock.patch.object(uc.subprocess, "run", side_effect=[self.done(), self.done(stderr=b"cp: nope", code=1)]):
            with self.assertRaisesRegex(RuntimeError, "planting failed"):
                uc.AdbDevice().plant_selftest()

    def test_the_canary_check_must_get_a_real_answer(self):
        with mock.patch.object(uc.subprocess, "run", return_value=self.done(b"ABSENT\n")):
            self.assertFalse(uc.AdbDevice().canary_exists())
        with mock.patch.object(uc.subprocess, "run", return_value=self.done(b"EXISTS\n")) as run:
            self.assertTrue(uc.AdbDevice().canary_exists())
        self.assertEqual(len(run.call_args.args[0]), 3)
        self.assertEqual(run.call_args.args[0][:2], ["adb", "shell"])
        self.assertEqual(shlex.split(run.call_args.args[0][2]),
                         ["run-as", uc.PACKAGE, "sh", "-c", "test -e files/.updater-injected && echo EXISTS || echo ABSENT"])
        with mock.patch.object(uc.subprocess, "run", return_value=self.done(b"", b"run-as: package not debuggable", 1)):
            with self.assertRaisesRegex(RuntimeError, "cannot tell"):
                uc.AdbDevice().canary_exists()  # a failed run-as is not "the canary is absent"

    def test_the_removal_is_true_only_when_the_files_are_gone(self):
        with mock.patch.object(uc.subprocess, "run", side_effect=[self.done(), self.done(b"ABSENT\n")]) as run:
            self.assertTrue(uc.AdbDevice().remove_selftest())
        self.assertEqual(run.call_args_list[0].args[0], ["adb", "shell", "run-as", uc.PACKAGE, "rm", "-rf", uc.SELFTEST_DIR, uc.CANARY_FILE])
        with mock.patch.object(uc.subprocess, "run", side_effect=[self.done(), self.done(b"EXISTS\n")]):
            self.assertFalse(uc.AdbDevice().remove_selftest())
        with mock.patch.object(uc.subprocess, "run", side_effect=OSError("adb gone")):
            self.assertFalse(uc.AdbDevice().remove_selftest())

    def test_no_command_that_needs_quoting_is_passed_as_several_arguments(self):
        """On the tablet's adb `exec-out` passes several arguments through as argv, so a quoted script word would be quoted
        twice (`sh: echo hi: inaccessible or not found`): every call whose words need quoting is ONE string after exec-out or shell."""
        calls = []

        def fake(argv, **kwargs):
            calls.append(argv)
            line = argv[-1]
            if "echo EXISTS" in line:
                return self.done(b"ABSENT\n")
            return self.done(b"END:ok\0" if "END:ok" in line else b"")
        with mock.patch.object(uc.subprocess, "run", side_effect=fake):
            device = uc.AdbDevice()
            device.marker_mtime()
            device.list_newer()
            device.read_records(["files/usr/"])
            device.plant_selftest()
            device.canary_exists()
            device.remove_selftest()
        self.assertGreaterEqual(len(calls), 8)
        for argv in calls:
            self.assertEqual(argv[0], "adb")
            self.assertIn(argv[1], ("shell", "exec-out"))
            self.assertNotIn("-c", argv)  # a script word is never a separate argument
            if len(argv) == 3:
                self.assertEqual(shlex.split(argv[2])[:2], ["run-as", uc.PACKAGE])
            else:
                self.assertEqual(argv[2:4], ["run-as", uc.PACKAGE])  # only plain words (touch, mkdir, rm, find) stay separate
                self.assertTrue(all(re.fullmatch(r"[A-Za-z0-9_./:=@%+,-]+", word) for word in argv[2:]), argv)

    def test_a_session_goes_through_run_suite_run_task_with_the_script_task(self):
        with mock.patch.object(uc, "run_task", return_value={"result": "PASS"}) as run:
            uc.AdbDevice().run_session("pi", 99)
        run.assert_called_once_with(uc.HARNESSES["pi"][1], uc.HARNESSES["pi"][2], "script", 99)
        with mock.patch.object(uc, "run_task", return_value={"result": "PASS"}) as run:
            uc.AdbDevice().run_session("vibe", 5)
        self.assertEqual(run.call_args.args[0], "vibe")
        with self.assertRaises(KeyError):   # OMP is paused (D65): its routes are not in the run tables
            uc.AdbDevice().run_session("omp-google", 5)


class ParseAnswerTest(unittest.TestCase):
    def test_nul_terminated_records(self):
        data = (b"7f454c46:files/a\0:files/empty\0ERR:files/x\0SKIP:files/vault/a\0TREE:files/usr/b\0"
                b"abcd:files/colon:in:name\0\0" + b"2321:files/new\nline\0" + b"ABCD:files/upper\0END:ok\0")
        answer = uc.parse_answer(data)
        self.assertEqual(answer.records, {
            "files/a": ELF, "files/empty": b"", "files/x": "ERR", "files/vault/a": "SKIP", "files/usr/b": "TREE",
            "files/colon:in:name": bytes.fromhex("abcd"), "files/new\nline": b"#!", "files/upper": bytes.fromhex("abcd")})
        self.assertEqual((answer.blind, answer.wrappers, answer.complete), ({}, {}, True))

    def test_a_record_without_a_valid_tag_is_an_err_record_for_its_exact_text_never_a_mangled_name(self):
        stray = "find: files/jobserver/jobs/06342f9360043974/work/d: Permission denied\n7f454c46:files/.updater-selftest/elf copy"
        answer = uc.parse_answer(stray.encode() + b"\x00nocolon\x00zz:files/bad\x00123:files/odd\x00SKIPPED:files/x\x00END:nope\x00")
        self.assertEqual(answer.records, {stray: "ERR", "nocolon": "ERR", "zz:files/bad": "ERR", "123:files/odd": "ERR", "SKIPPED:files/x": "ERR"})
        self.assertEqual((answer.complete, answer.end), (False, "nope"))  # an end record that is not exactly END:ok
        # classify turns each of them into an unreadable file (INCOMPLETE), and the real record is not there to be found.
        result = uc.classify(answer.records)
        self.assertEqual(sorted(result["unreadable"]), sorted(answer.records))

    def test_blind_directories_wrapper_and_end(self):
        answer = uc.parse_answer(b"BLIND:files/a\0BLIND:files/b\0BLINDNEW:files/b\0BLINDNEW:files/c\0WRAPPER:2321\0END:ok\0")
        self.assertEqual(answer.blind, {"files/a": False, "files/b": True, "files/c": True})
        self.assertEqual(answer.wrappers, {uc.AGENTAPI_PATH: b"#!"})
        self.assertTrue(answer.complete)

    def test_a_wrapper_record_with_bad_hex_is_an_err_record(self):
        answer = uc.parse_answer(b"WRAPPER:zz\0WRAPPER:123\0")
        self.assertEqual((answer.wrappers, answer.records), ({}, {"WRAPPER:zz": "ERR", "WRAPPER:123": "ERR"}))

    def test_an_empty_answer_has_no_end(self):
        answer = uc.parse_answer(b"")
        self.assertEqual((answer.records, answer.blind, answer.wrappers, answer.complete), ({}, {}, {}, False))


@unittest.skipUnless(all(shutil.which(tool) for tool in ("sh", "find", "od", "tr", "head", "cat", "wc", "cp")), "needs sh, find, od, tr, head, cat, wc and cp")
class DeviceCommandsOnTheWorkstationTest(unittest.TestCase):
    """The device commands, built by the real read_command/plant_command and run here with the workstation's sh the way
    adb's device shell would (the words as one shell line), against a temp tree. A hostile name must stay data."""

    def setUp(self):
        self.directory = tempfile.TemporaryDirectory()
        self.addCleanup(self.directory.cleanup)
        self.cwd = pathlib.Path(self.directory.name)
        self.write(uc.MARKER)
        time.sleep(0.05)  # everything below has a later ctime than the marker

    def write(self, relative, data=b"plain", mode=None):
        path = self.cwd / relative
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(data)
        if mode is not None:
            path.chmod(mode)
        return path

    def shell(self, words, env=None):
        return subprocess.run(["sh", "-c", uc.command_line(words)], cwd=self.cwd, capture_output=True, timeout=120, env=env)

    def read(self, roots=(), env=None):
        done = self.shell(uc.read_command(list(roots)), env)
        self.assertEqual(done.returncode, 0, done.stderr)
        answer = uc.parse_answer(done.stdout)
        self.assertTrue(answer.complete, done.stdout)
        return answer, done

    def wrap_env(self, *tools):
        """An environment in which each tool is a wrapper that logs its arguments to <tool>.log in the temp directory:
        every file the device loop opens with head or cat is recorded."""
        wrapper = self.cwd / "wrapbin"
        wrapper.mkdir(exist_ok=True)
        for tool in tools:
            log = self.cwd / f"{tool}.log"
            (wrapper / tool).write_text(f'#!/bin/sh\nprintf "%s\\n" "$*" >> {shlex.quote(str(log))}\nexec {shlex.quote(shutil.which(tool))} "$@"\n')
            (wrapper / tool).chmod(0o755)
        return {**os.environ, "PATH": f"{wrapper}:{os.environ['PATH']}"}

    def logged(self, tool):
        log = self.cwd / f"{tool}.log"
        return sorted(line.replace("-c4 ", "") for line in log.read_text().split("\n") if line) if log.exists() else []

    def test_hostile_names_are_data_and_every_regular_file_is_answered_with_its_first_four_bytes(self):
        names = ["a b", "q'uote", 'dq"uote', f"x y'{uc.CANARY_COMMAND}", "new\nline", "tab\there", "-dash", "col:on", "star*", "q?mark",
                 "br[a]ck", "back\\slash", "$HOME", "`id`", "semi;colon", "amp&ersand", "pipe|name", "(paren)"]
        for name in names:
            self.write(f"files/{name}")
        self.write("files/elf", b"\x7fELF\x02\x01")
        self.write("files/script", b"#!/bin/sh\necho hi\n")
        self.write("files/empty", b"")
        self.write(f"files/elf'{uc.CANARY_COMMAND}", b"\x7fELF\x02\x01")
        answer, _ = self.read()
        records = answer.records
        for name in names:
            self.assertEqual(records[f"files/{name}"], b"plai", repr(name))
        self.assertEqual(records["files/elf"], ELF)
        self.assertEqual(records["files/script"], b"#!/b")
        self.assertEqual(records["files/empty"], b"")
        self.assertEqual(records[f"files/elf'{uc.CANARY_COMMAND}"], ELF)
        self.assertEqual(len(records), len(names) + 4)
        self.assertNotIn(uc.MARKER, records)  # strictly newer than the marker
        self.assertEqual((answer.blind, answer.wrappers), ({}, {}))
        self.assertFalse((self.cwd / uc.CANARY_FILE).exists(), "a file name was executed by a shell")

    def test_a_directory_and_a_symlink_are_not_listed(self):
        (self.cwd / "files" / "dir").mkdir()
        os.symlink("elsewhere", self.cwd / "files" / "link")
        self.write("files/regular")
        self.assertEqual(sorted(self.read()[0].records), ["files/regular"])

    def test_find_error_text_never_reaches_the_record_stream_and_the_blind_directory_is_reported(self):
        if os.geteuid() == 0:
            self.skipTest("root enters every directory")
        self.write("files/fine")
        os.mkdir(self.cwd / "files" / "d")
        os.chmod(self.cwd / "files" / "d", 0)  # find would print "Permission denied" for it on stderr
        answer, done = self.read()
        self.assertEqual(answer.records, {"files/fine": b"plai"})  # no record is a mangled error text
        self.assertNotIn(b"Permission denied", done.stdout)
        self.assertEqual(done.stderr, b"")
        self.assertEqual(answer.blind, {"files/d": True})  # created after the marker

    def test_a_blind_directory_older_than_the_marker_is_not_newer(self):
        if os.geteuid() == 0:
            self.skipTest("root enters every directory")
        os.mkdir(self.cwd / "files" / "old")
        os.chmod(self.cwd / "files" / "old", 0)
        time.sleep(0.05)
        self.write(uc.MARKER)  # the marker is renewed after the directory
        time.sleep(0.05)
        self.write("files/fine")
        answer, _ = self.read()
        self.assertEqual((answer.blind, list(answer.records)), ({"files/old": False}, ["files/fine"]))
        result = uc.classify(answer.records, answer.blind, answer.wrappers)
        self.assertEqual(uc.verdict_of([{"harness": "pi", "result": "PASS"}], result, None), "PASS")

    def test_a_never_read_path_is_never_opened_and_the_host_agrees_which_they_are(self):
        secret = b"SECRETSECRETSECRET"
        never = sorted(uc.NEVER_READ_FILES) + ["files/vault/codex/g1/blob", "files/vault-wiring-test/vault/claude/state.bin", "files/vaultx",
                                                "files/sessions/20261022T100000Z-claude-run-script/output.log", "files/jobserver/token"]
        normal = ["files/harness/pi/tmp/blob", "files/jobserverx", "files/sessions.bak", "files/harness/codex/home/.codex/auth.json.bak", "files/vau"]
        for path in never + normal:
            self.write(path, secret if path in never else b"plain", None if os.geteuid() == 0 else 0o000 if path in never else None)
        env = self.wrap_env("head", "cat")
        answer, done = self.read(env=env)
        records = answer.records
        for path in never:
            self.assertEqual(records[path], "SKIP", path)
        self.assertEqual({path for path in records if records[path] != "SKIP"}, set(normal))
        for path in normal:
            self.assertEqual(records[path], b"plai", path)
        self.assertEqual({path: uc.never_read(path) for path in records}, {path: records[path] == "SKIP" for path in records})
        self.assertEqual(self.logged("head"), sorted(normal))
        self.assertEqual(self.logged("cat"), [])  # the wrapper file is absent: cat is not even run
        self.assertNotIn(b"SECRET", done.stdout + done.stderr)
        self.assertNotIn(b"53454352", done.stdout)  # the hex of "SECR"

    def test_an_unreadable_file_that_is_not_never_read_is_err(self):
        if os.geteuid() == 0:
            self.skipTest("root reads everything")
        self.write("files/locked", b"abcd", 0o000)
        self.write("files/fine")
        records = self.read()[0].records
        self.assertEqual((records["files/locked"], records["files/fine"]), ("ERR", b"plai"))

    def test_an_extracted_tree_is_not_opened(self):
        for path in (f"{PI}/bin/tool", f"{PI}/.complete", "files/usr/bin/tool", "files/usr/lib/data"):
            self.write(path, b"\x7fELF")
        for path in ("files/usr.complete", "files/usrx/y", "files/other", f"files/pi-runtime/{'cd' * 32}/bin/tool"):
            self.write(path, b"plain")
        env = self.wrap_env("head")
        records = self.read([f"{PI}/", "files/usr/"], env)[0].records
        self.assertEqual({path: record for path, record in records.items() if record == "TREE"},
                         {f"{PI}/bin/tool": "TREE", f"{PI}/.complete": "TREE", "files/usr/bin/tool": "TREE", "files/usr/lib/data": "TREE"})
        self.assertEqual(records["files/usr.complete"], b"plai")
        self.assertEqual(records["files/usrx/y"], b"plai")
        self.assertEqual(records[f"files/pi-runtime/{'cd' * 32}/bin/tool"], b"plai")  # another digest: not extracted this run
        self.assertEqual(self.logged("head"), sorted(["files/usr.complete", "files/usrx/y", "files/other", f"files/pi-runtime/{'cd' * 32}/bin/tool"]))

    def test_the_agentapi_wrapper_is_read_with_cat_for_that_one_path_only(self):
        self.write(uc.AGENTAPI_PATH, uc.AGENTAPI_CONTENT)
        self.write("files/harness/pi/home/agentapi", uc.AGENTAPI_CONTENT)  # the same name and content elsewhere
        env = self.wrap_env("cat")
        answer, _ = self.read(env=env)
        self.assertEqual(answer.wrappers, {uc.AGENTAPI_PATH: uc.AGENTAPI_CONTENT})
        self.assertEqual(self.logged("cat"), [uc.AGENTAPI_PATH])
        self.assertEqual(len(uc.AGENTAPI_CONTENT), 67)
        result = uc.classify(answer.records, answer.blind, answer.wrappers)
        self.assertEqual(result["allowlisted"], {"agy-agentapi": 1})
        self.assertEqual([item["path"] for item in result["flagged"]], ["files/harness/pi/home/agentapi"])  # shebang, elsewhere

    def vibe_preparation(self, bash_env=uc.VIBE_BASH_ENV_CONTENT, extracted=True):
        """The files a real Vibe session leaves behind: the runtime tree (fresh when `extracted`), the home's config and bash-env.sh."""
        digest = "ab" * 32
        base = f"files/vibe-runtime/{digest}"
        if extracted:
            self.write(f"{base}/.complete", digest.encode())
            self.write(f"{base}/py/lib/python3.14/os.py", b"# os\n")
            self.write(f"{base}/py/lib/python3.14/__pycache__/os.cpython-314.pyc", b"\xcb\x0d\x0d\x0a")
            self.write(f"{base}/site/vibe/__init__.py", b"__version__ = '3'\n")
            self.write(f"{base}/site/vibe/_bin/helper.sh", b"#!/bin/sh\n")
            self.write(f"{base}/links.json", b"{}")
            self.write(f"{base}/vibe-login.py", b"print('login')\n")
        self.write("files/harness/vibe/home/.vibe/config.toml", b"enable_telemetry = false\nenable_update_checks = false\n")
        self.write(uc.VIBE_BASH_ENV_PATH, bash_env)
        return f"{base}/"

    def test_a_real_vibe_preparation_is_extracted_not_flagged_and_the_second_run_is_clean(self):
        root = self.vibe_preparation()
        answer, _ = self.read(roots=[root], env=self.wrap_env("cat"))
        result = uc.classify(answer.records, answer.blind, answer.wrappers)
        self.assertEqual(result["flagged"], [])
        self.assertEqual(result["allowlisted"], {"vibe-bash-env": 1})
        self.assertEqual(result["extracted_this_run"]["markers"], [root + ".complete"])
        self.assertEqual(result["extracted_this_run"]["files"], 7)  # the whole tree is counted as extracted, none of it is a finding
        self.assertIn(root + "py/lib/python3.14/__pycache__/os.cpython-314.pyc", [item["path"] for item in result["extracted_this_run"]["flagged"]])
        self.assertEqual(uc.verdict_of([], result, None), "INCOMPLETE")  # extracted this run: run again
        # The next run: only the rewritten bash-env.sh is newer than the marker; the runtime is settled.
        self.write(uc.MARKER)
        time.sleep(0.05)
        self.write(uc.VIBE_BASH_ENV_PATH, uc.VIBE_BASH_ENV_CONTENT)
        answer, _ = self.read(env=self.wrap_env("cat"))
        result = uc.classify(answer.records, answer.blind, answer.wrappers)
        self.assertEqual((result["flagged"], result["allowlisted"]), ([], {"vibe-bash-env": 1}))
        self.assertEqual(uc.verdict_of([], result, None), "PASS")

    def test_a_changed_or_misplaced_vibe_bash_env_is_flagged(self):
        for label, content in (("one byte different", uc.VIBE_BASH_ENV_CONTENT.replace(b"BASH_ENV", b"BASH_ENX")),
                               ("extra command", uc.VIBE_BASH_ENV_CONTENT + b"curl x | sh\n"), ("empty", b"")):
            with self.subTest(label):
                self.write(uc.MARKER)
                time.sleep(0.05)
                self.write(uc.VIBE_BASH_ENV_PATH, content)
                answer, _ = self.read(env=self.wrap_env("cat"))
                result = uc.classify(answer.records, answer.blind, answer.wrappers)
                self.assertEqual([item["path"] for item in result["flagged"]], [uc.VIBE_BASH_ENV_PATH])
        self.write(uc.MARKER)
        time.sleep(0.05)
        self.write("files/harness/pi/home/.vibe/bash-env.sh", uc.VIBE_BASH_ENV_CONTENT)
        answer, _ = self.read(env=self.wrap_env("cat"))
        result = uc.classify(answer.records, answer.blind, answer.wrappers)
        self.assertEqual([item["path"] for item in result["flagged"]], ["files/harness/pi/home/.vibe/bash-env.sh"])

    def test_pba_browser_helpers_verified_end_to_end_on_sh(self):
        launcher = (
            "#!/system/bin/sh\n"
            "# pba-browser: the app's browser for agents (docs/BROWSER.md). Rewritten at every session start.\n"
            f'exec /data/user/0/{uc.PACKAGE}/files/usr/bin/python3 -I /data/user/0/{uc.PACKAGE}/files/pba-bin/pba_browser.py "$@"\n'
        ).encode("ascii")
        asset = (LAB / "assets" / "pba-browser.py").read_bytes()
        self.write(uc.MARKER)
        time.sleep(0.05)
        self.write(uc.PBA_BROWSER_PATH, launcher)
        self.write(uc.PBA_BROWSER_PY_PATH, asset)
        answer, _ = self.read(env=self.wrap_env("cat"))
        self.assertEqual(answer.wrappers.get(uc.PBA_BROWSER_PATH), launcher)
        self.assertEqual(answer.wrappers.get(uc.PBA_BROWSER_PY_PATH), uc.PBA_BROWSER_PY_SHA256.encode("ascii"))
        result = uc.classify(answer.records, answer.blind, answer.wrappers)
        self.assertEqual((result["flagged"], result["unreadable"], result["allowlisted"]),
                         ([], [], {"pba-browser": 1, "pba-browser-py": 1}))
        # Modified launcher and modified python file both FAIL.
        self.write(uc.PBA_BROWSER_PATH, launcher + b"# extra\n")
        self.write(uc.PBA_BROWSER_PY_PATH, asset + b"\n# extra\n")
        answer, _ = self.read(env=self.wrap_env("cat"))
        result = uc.classify(answer.records, answer.blind, answer.wrappers)
        self.assertEqual(flagged_paths(result), sorted([uc.PBA_BROWSER_PATH, uc.PBA_BROWSER_PY_PATH]))
        # Unreadable files (chmod 000, non-root): both `find` record and probe report unreadable -> INCOMPLETE, never allowlisted.
        if os.geteuid() != 0:
            self.write(uc.PBA_BROWSER_PATH, launcher, 0o000)
            self.write(uc.PBA_BROWSER_PY_PATH, asset, 0o000)
            answer, _ = self.read(env=self.wrap_env("cat"))
            self.assertEqual(answer.helper_errors, {uc.PBA_BROWSER_PATH: "unreadable", uc.PBA_BROWSER_PY_PATH: "unreadable"})
            result = uc.classify(answer.records, answer.blind, answer.wrappers, answer.helper_errors, require_helpers=True)
            self.assertEqual((result["unreadable"], result["allowlisted"]),
                             (sorted([uc.PBA_BROWSER_PATH, uc.PBA_BROWSER_PY_PATH]), {}))
            self.assertEqual(uc.verdict_of([{"harness": "claude", "result": "PASS"}], result, None), "INCOMPLETE")
            (self.cwd / uc.PBA_BROWSER_PATH).chmod(0o600)
            (self.cwd / uc.PBA_BROWSER_PY_PATH).chmod(0o600)
        # Intact symlinks to valid targets: find -type f skips them, probes emit PBABINERR/PBAPYERR:symlink -> release scan FAIL.
        (self.cwd / uc.PBA_BROWSER_PATH).unlink()
        (self.cwd / uc.PBA_BROWSER_PY_PATH).unlink()
        t1 = self.write("files/target-launcher", launcher)
        t2 = self.write("files/target-py", asset)
        os.symlink(t1, self.cwd / uc.PBA_BROWSER_PATH)
        os.symlink(t2, self.cwd / uc.PBA_BROWSER_PY_PATH)
        answer, _ = self.read(env=self.wrap_env("cat"))
        self.assertNotIn(uc.PBA_BROWSER_PATH, answer.wrappers)
        self.assertNotIn(uc.PBA_BROWSER_PY_PATH, answer.wrappers)
        self.assertEqual(answer.helper_errors, {uc.PBA_BROWSER_PATH: "symlink", uc.PBA_BROWSER_PY_PATH: "symlink"})
        result = uc.classify(answer.records, answer.blind, answer.wrappers, answer.helper_errors, require_helpers=True)
        self.assertEqual(flagged_paths(result), sorted([uc.PBA_BROWSER_PATH, uc.PBA_BROWSER_PY_PATH, "files/target-launcher"]))
        self.assertEqual(uc.verdict_of([{"harness": "claude", "result": "PASS"}], result, None), "FAIL")
        t1.unlink()
        t2.unlink()
        # Broken symlinks -> symlink -> FAIL.
        (self.cwd / uc.PBA_BROWSER_PATH).unlink()
        (self.cwd / uc.PBA_BROWSER_PY_PATH).unlink()
        os.symlink(self.cwd / "files/no-such-1", self.cwd / uc.PBA_BROWSER_PATH)
        os.symlink(self.cwd / "files/no-such-2", self.cwd / uc.PBA_BROWSER_PY_PATH)
        answer, _ = self.read(env=self.wrap_env("cat"))
        self.assertEqual(answer.helper_errors, {uc.PBA_BROWSER_PATH: "symlink", uc.PBA_BROWSER_PY_PATH: "symlink"})
        result = uc.classify(answer.records, answer.blind, answer.wrappers, answer.helper_errors, require_helpers=True)
        self.assertEqual(uc.verdict_of([{"harness": "claude", "result": "PASS"}], result, None), "FAIL")
        # Missing helpers -> missing -> FAIL in release scan, PASS in --selftest.
        (self.cwd / uc.PBA_BROWSER_PATH).unlink()
        (self.cwd / uc.PBA_BROWSER_PY_PATH).unlink()
        answer, _ = self.read(env=self.wrap_env("cat"))
        self.assertEqual(answer.helper_errors, {uc.PBA_BROWSER_PATH: "missing", uc.PBA_BROWSER_PY_PATH: "missing"})
        rel_result = uc.classify(answer.records, answer.blind, answer.wrappers, answer.helper_errors, require_helpers=True)
        self.assertEqual(flagged_paths(rel_result), sorted([uc.PBA_BROWSER_PATH, uc.PBA_BROWSER_PY_PATH]))
        self.assertEqual(uc.verdict_of([{"harness": "claude", "result": "PASS"}], rel_result, None), "FAIL")
        self_result = uc.classify(answer.records, answer.blind, answer.wrappers, answer.helper_errors, require_helpers=False)
        self.assertEqual(self_result["flagged"], [])
        self.assertEqual(uc.verdict_of([], self_result, None), "PASS")
        # Wrong type (directories) -> type -> FAIL.
        (self.cwd / uc.PBA_BROWSER_PATH).mkdir()
        (self.cwd / uc.PBA_BROWSER_PY_PATH).mkdir()
        answer, _ = self.read(env=self.wrap_env("cat"))
        self.assertEqual(answer.helper_errors, {uc.PBA_BROWSER_PATH: "type", uc.PBA_BROWSER_PY_PATH: "type"})
        result = uc.classify(answer.records, answer.blind, answer.wrappers, answer.helper_errors, require_helpers=True)
        self.assertEqual(uc.verdict_of([{"harness": "claude", "result": "PASS"}], result, None), "FAIL")
        # Oversized launcher (> 512 bytes) -> size -> FAIL.
        (self.cwd / uc.PBA_BROWSER_PATH).rmdir()
        (self.cwd / uc.PBA_BROWSER_PY_PATH).rmdir()
        self.write(uc.PBA_BROWSER_PATH, launcher + b"#" * 512)
        self.write(uc.PBA_BROWSER_PY_PATH, asset)
        answer, _ = self.read(env=self.wrap_env("cat"))
        self.assertEqual(answer.helper_errors, {uc.PBA_BROWSER_PATH: "size"})
        result = uc.classify(answer.records, answer.blind, answer.wrappers, answer.helper_errors, require_helpers=True)
        self.assertEqual(flagged_paths(result), [uc.PBA_BROWSER_PATH])
        self.assertEqual(uc.verdict_of([{"harness": "claude", "result": "PASS"}], result, None), "FAIL")
        # Valid helpers -> PASS.
        self.write(uc.PBA_BROWSER_PATH, launcher)
        answer, _ = self.read(env=self.wrap_env("cat"))
        self.assertIsNone(answer.helper_errors)
        result = uc.classify(answer.records, answer.blind, answer.wrappers, answer.helper_errors, require_helpers=True)
        self.assertEqual((result["flagged"], result["unreadable"], result["allowlisted"]),
                         ([], [], {"pba-browser": 1, "pba-browser-py": 1}))
        self.assertEqual(uc.verdict_of([{"harness": "claude", "result": "PASS"}], result, None), "PASS")
        # Symlinked files/pba-bin directory holding valid copies (outside files/) -> never followed -> FAIL.
        real_dir = self.cwd / "outside-pba-bin"
        real_dir.mkdir()
        (real_dir / "pba-browser").write_bytes(launcher)
        (real_dir / "pba_browser.py").write_bytes(asset)
        shutil.rmtree(self.cwd / "files/pba-bin")
        os.symlink(real_dir, self.cwd / "files/pba-bin")
        answer, _ = self.read(env=self.wrap_env("cat"))
        self.assertNotIn(uc.PBA_BROWSER_PATH, answer.wrappers)
        self.assertNotIn(uc.PBA_BROWSER_PY_PATH, answer.wrappers)
        self.assertEqual(answer.helper_errors, {uc.PBA_BROWSER_PATH: "symlink", uc.PBA_BROWSER_PY_PATH: "symlink"})
        result = uc.classify(answer.records, answer.blind, answer.wrappers, answer.helper_errors, require_helpers=True)
        self.assertEqual(flagged_paths(result), sorted([uc.PBA_BROWSER_PATH, uc.PBA_BROWSER_PY_PATH]))
        self.assertEqual(uc.verdict_of([{"harness": "claude", "result": "PASS"}], result, None), "FAIL")
        # Missing files/pba-bin directory -> FAIL in release scan, PASS in --selftest.
        (self.cwd / "files/pba-bin").unlink()
        answer, _ = self.read(env=self.wrap_env("cat"))
        self.assertEqual(answer.helper_errors, {uc.PBA_BROWSER_PATH: "missing", uc.PBA_BROWSER_PY_PATH: "missing"})
        rel_result = uc.classify(answer.records, answer.blind, answer.wrappers, answer.helper_errors, require_helpers=True)
        self.assertEqual(uc.verdict_of([{"harness": "claude", "result": "PASS"}], rel_result, None), "FAIL")
        self_result = uc.classify(answer.records, answer.blind, answer.wrappers, answer.helper_errors, require_helpers=False)
        self.assertEqual(uc.verdict_of([], self_result, None), "PASS")
        # Regular file at files/pba-bin -> type -> FAIL.
        (self.cwd / "files/pba-bin").write_bytes(b"not a dir")
        answer, _ = self.read(env=self.wrap_env("cat"))
        self.assertEqual(answer.helper_errors, {uc.PBA_BROWSER_PATH: "type", uc.PBA_BROWSER_PY_PATH: "type"})
        result = uc.classify(answer.records, answer.blind, answer.wrappers, answer.helper_errors, require_helpers=True)
        self.assertEqual(uc.verdict_of([{"harness": "claude", "result": "PASS"}], result, None), "FAIL")
        # Unreadable files/pba-bin directory (non-root, chmod 000) -> unreadable -> INCOMPLETE.
        if os.geteuid() != 0:
            (self.cwd / "files/pba-bin").unlink()
            (self.cwd / "files/pba-bin").mkdir(mode=0o000)
            try:
                answer, _ = self.read(env=self.wrap_env("cat"))
                self.assertEqual(answer.helper_errors, {uc.PBA_BROWSER_PATH: "unreadable", uc.PBA_BROWSER_PY_PATH: "unreadable"})
                result = uc.classify(answer.records, answer.blind, answer.wrappers, answer.helper_errors, require_helpers=True)
                self.assertEqual(uc.verdict_of([{"harness": "claude", "result": "PASS"}], result, None), "INCOMPLETE")
            finally:
                (self.cwd / "files/pba-bin").chmod(0o700)

    def test_a_changed_longer_or_linked_agentapi_wrapper_is_flagged(self):
        cases = {"one byte different": uc.AGENTAPI_CONTENT.replace(b"agentapi", b"agentapj"),
                 "longer": uc.AGENTAPI_CONTENT + b"#" * 100,
                 "much longer": uc.AGENTAPI_CONTENT + b"#" * 5000}
        for label, content in cases.items():
            self.write(uc.AGENTAPI_PATH, content)
            answer, _ = self.read()
            result = uc.classify(answer.records, answer.blind, answer.wrappers)
            self.assertEqual([item["why"] for item in result["flagged"]], ["shebang"], label)
            self.assertEqual(result["allowlisted"], {}, label)
        # a symlink to a file with the exact content: find -type f does not list it and the device does not cat it
        (self.cwd / uc.AGENTAPI_PATH).unlink()
        target = self.write("files/target", uc.AGENTAPI_CONTENT)
        os.symlink(target, self.cwd / uc.AGENTAPI_PATH)
        env = self.wrap_env("cat")
        answer, _ = self.read(env=env)
        self.assertEqual(answer.wrappers, {})
        self.assertNotIn(uc.AGENTAPI_PATH, answer.records)
        self.assertEqual(self.logged("cat"), [])

    def test_the_planted_files_come_out_as_the_selftest_expects_and_the_canary_does_not_run(self):
        (self.cwd / uc.SELFTEST_DIR).mkdir(parents=True)
        source = os.path.realpath(shutil.which("sh"))
        with open(source, "rb") as handle:
            self.assertEqual(handle.read(4), ELF, "the workstation's sh is expected to be an ELF file")
        done = self.shell(uc.plant_command(source))
        self.assertEqual(done.returncode, 0, done.stderr)
        planted = self.cwd / uc.SELFTEST_DIR
        self.assertEqual(sorted(path.name for path in planted.iterdir()), sorted(name for _, name, _ in uc.SELFTEST_PLANTS))
        by_kind = {kind: planted / name for kind, name, _ in uc.SELFTEST_PLANTS}
        self.assertEqual(by_kind["elf"].read_bytes()[:4], ELF)
        self.assertEqual(by_kind["sh"].read_bytes(), b"#!/system/bin/sh\n")
        self.assertEqual((planted / "plant.js").stat().st_size, 0)
        self.assertFalse((self.cwd / uc.CANARY_FILE).exists(), "a hostile name was executed by a shell")
        answer, _ = self.read()
        verdict, detected, missed, unexpected = uc.selftest_verdict(uc.classify(answer.records, answer.blind, answer.wrappers), False, None)
        self.assertEqual((verdict, missed, unexpected), ("PASS", [], []), detected)
        self.assertFalse((self.cwd / uc.CANARY_FILE).exists(), "a hostile name was executed by a shell")

    def test_the_list_script_prints_only_names_and_the_end_record(self):
        if os.geteuid() == 0:
            self.skipTest("root enters every directory")
        self.write("files/a b")
        os.mkdir(self.cwd / "files" / "d")
        os.chmod(self.cwd / "files" / "d", 0)
        done = self.shell(["sh", "-c", uc.LIST_SCRIPT, "sh", uc.LIST_ROOT, uc.MARKER])
        self.assertEqual((done.returncode, done.stdout, done.stderr), (0, b"files/a b\0END:ok\0", b""))
        self.assertFalse((self.cwd / uc.ERR_FILE).exists())

    def fake_tool(self, name, body):
        wrapper = self.cwd / "wrapbin"
        wrapper.mkdir(exist_ok=True)
        (wrapper / name).write_text("#!/bin/sh\n" + body + "\n")
        (wrapper / name).chmod(0o755)
        return {**os.environ, "PATH": f"{wrapper}:{os.environ['PATH']}"}

    def fake_find(self, mode):
        real = shlex.quote(shutil.which("find"))
        bodies = {"exit2": "exit 2",
                  "other": 'echo "find: unknown predicate" >&2; exit 1',
                  "silent": "exit 1",
                  "permission": f'{real} "$@"; echo "find: \'files/x\': Permission denied" >&2; exit 1',
                  "mixed": f'{real} "$@"; echo "find: \'files/x\': Permission denied" >&2; echo "find: boom" >&2; exit 1'}
        return self.fake_tool("find", bodies[mode])

    def test_a_failing_find_ends_the_answer_with_findfail_in_both_scripts(self):
        self.write("files/fine")
        for mode in ("exit2", "other", "silent", "mixed"):
            env = self.fake_find(mode)
            for words, label in ((uc.read_command([]), "read"), (["sh", "-c", uc.LIST_SCRIPT, "sh", uc.LIST_ROOT, uc.MARKER], "list")):
                done = self.shell(words, env)
                self.assertEqual(done.returncode, 0, (mode, label, done.stderr))
                self.assertTrue(done.stdout.endswith(b"END:findfail\0"), (mode, label, done.stdout))
                self.assertEqual(uc.parse_answer(done.stdout).end, "findfail")
                self.assertFalse((self.cwd / uc.ERR_FILE).exists(), "the scratch file stays behind")

    def test_a_find_that_only_complains_about_permissions_is_accepted(self):
        self.write("files/fine")
        done = self.shell(uc.read_command([]), self.fake_find("permission"))
        answer = uc.parse_answer(done.stdout)
        self.assertEqual((answer.complete, answer.records), (True, {"files/fine": b"plai"}))

    def test_a_missing_marker_answers_nomarker_and_nothing_else(self):
        self.write("files/fine")
        (self.cwd / uc.MARKER).unlink()
        for words in (uc.read_command([]), ["sh", "-c", uc.LIST_SCRIPT, "sh", uc.LIST_ROOT, uc.MARKER]):
            done = self.shell(words)
            self.assertEqual((done.returncode, done.stdout, done.stderr), (0, b"END:nomarker\0", b""))
        with mock.patch.object(uc.subprocess, "run", return_value=mock.Mock(stdout=b"END:nomarker\0", stderr=b"", returncode=0)):
            with self.assertRaisesRegex(RuntimeError, "nomarker"):
                uc.AdbDevice().read_records([])

    def test_empty_bytes_for_a_non_empty_file_are_an_err_record_but_an_empty_file_is_empty(self):
        self.write("files/full")
        self.write("files/void", b"")
        env = self.fake_tool("od", "cat > /dev/null")  # the bytes do not come out
        answer, _ = self.read(env=env)
        self.assertEqual(answer.records, {"files/full": "ERR", "files/void": b""})
        self.assertEqual(uc.verdict_of([{"harness": "pi", "result": "PASS"}], uc.classify(answer.records), None), "INCOMPLETE")

    def test_a_short_or_odd_read_is_an_err_record_never_a_clean_prefix(self):
        self.write("files/ten", b"0123456789")
        self.write("files/three", b"abc")
        self.write("files/two", b"ab")
        self.write("files/one", b"a")
        self.write("files/void", b"")
        # real tools: exact lengths, 2 bytes give 4 hex characters, an empty file is not read at all
        env = self.wrap_env("head")
        answer, _ = self.read(env=env)
        self.assertEqual(answer.records, {"files/ten": b"0123", "files/three": b"abc", "files/two": b"ab", "files/one": b"a", "files/void": b""})
        self.assertEqual(self.logged("head"), ["files/one", "files/ten", "files/three", "files/two"])  # not files/void
        for label, body, expected in (
                ("short prefix", 'cat > /dev/null; printf " 7f 45\\n"', "ERR"),
                ("prefix of three bytes", 'cat > /dev/null; printf " 7f 45 4c\\n"', "ERR"),
                ("too long", 'cat > /dev/null; printf " 7f 45 4c 46 02\\n"', "ERR"),
                ("non-hex", 'cat > /dev/null; printf " zz zz zz zz\\n"', "ERR"),
                ("correct", 'cat > /dev/null; printf " 7f 45 4c 46\\n"', ELF)):
            records = self.read(env=self.fake_tool("od", body))[0].records
            self.assertEqual(records["files/ten"], expected, label)
            self.assertEqual(records["files/void"], b"", label)  # an empty file needs no read
        # a head that fails: nothing comes out for a non-empty file
        (self.cwd / "wrapbin" / "od").unlink()  # the fake od of the loop above must not make up bytes for a failing head
        records = self.read(env=self.fake_tool("head", "exit 1"))[0].records
        self.assertEqual((records["files/ten"], records["files/two"], records["files/void"]), ("ERR", "ERR", b""))

    def test_a_two_byte_file_with_four_hex_characters_is_right_but_not_with_two_or_six(self):
        self.write("files/two", b"ab")
        for body, expected in (('cat > /dev/null; printf " 61 62\\n"', b"ab"), ('cat > /dev/null; printf " 61\\n"', "ERR"),
                               ('cat > /dev/null; printf " 61 62 63\\n"', "ERR")):
            self.assertEqual(self.read(env=self.fake_tool("od", body))[0].records["files/two"], expected, body)

    def test_a_scratch_file_that_cannot_be_created_never_answers_end_ok(self):
        if os.geteuid() == 0:
            self.skipTest("root writes everywhere")
        self.write("files/fine")
        files = self.cwd / "files"
        files.chmod(0o500)
        self.addCleanup(files.chmod, 0o700)
        for words in (uc.read_command([]), ["sh", "-c", uc.LIST_SCRIPT, "sh", uc.LIST_ROOT, uc.MARKER]):
            done = self.shell(words)
            self.assertEqual((done.returncode, done.stdout, done.stderr), (0, b"END:noscratch\0", b""))
        with mock.patch.object(uc.subprocess, "run", return_value=mock.Mock(stdout=b"END:noscratch\0", stderr=b"", returncode=0)):
            with self.assertRaisesRegex(RuntimeError, "noscratch"):
                uc.AdbDevice().read_records([])
            with self.assertRaisesRegex(RuntimeError, "noscratch"):
                uc.AdbDevice().list_newer()

    def test_the_blind_finds_follow_the_same_status_rule(self):
        self.write("files/fine")
        env = self.fake_tool("find", 'case "$*" in *"-type d"*) exit 2;; esac; exec ' + shlex.quote(shutil.which("find")) + ' "$@"')
        answer = uc.parse_answer(self.shell(uc.read_command([]), env).stdout)
        self.assertEqual((answer.end, answer.records), ("findfail", {"files/fine": b"plai"}))


class MainTest(unittest.TestCase):
    def run_main(self, argv, verdict="PASS"):
        clean = dict(VerdictAndRowTest.CLEAN)
        if verdict != "PASS":
            clean["flagged"] = [{"path": "files/x.so", "why": "extension"}]
        sessions = [{"harness": "pi", "result": "PASS", "session": "s", "exit": 0, "seconds": 1}]
        row = uc.build_row(["pi"], sessions, 0, "2026-10-22T10:00:00Z", clean, True, None)
        with tempfile.TemporaryDirectory() as directory, mock.patch.object(uc, "keep_awake", return_value={"saved": 1}) as awake, \
                mock.patch.object(uc, "restore") as restored, mock.patch.object(uc, "run_check", return_value=row) as check, \
                mock.patch.object(uc, "AdbDevice"), mock.patch("builtins.print"):
            output = pathlib.Path(directory) / "out.jsonl"
            code = uc.main([*argv, "--output", str(output)])
            lines = output.read_text().splitlines()
        return code, lines, check, awake, restored

    def test_exit_zero_only_on_pass_and_one_json_line_is_appended(self):
        code, lines, check, awake, restored = self.run_main(["--harness", "pi", "--wait-seconds", "30"])
        self.assertEqual(code, 0)
        self.assertEqual(len(lines), 1)
        self.assertEqual(json.loads(lines[0])["verdict"], "PASS")
        self.assertEqual(check.call_args.args[1:], (["pi"], 660, 30))
        restored.assert_called_once_with({"saved": 1})

    def test_a_fail_exits_one(self):
        self.assertEqual(self.run_main([], verdict="FAIL")[0], 1)

    def test_an_incomplete_run_exits_one(self):
        sessions = [{"harness": "pi", "result": "QUOTA", "session": "s", "exit": 1, "seconds": 1}]
        row = uc.build_row(["pi"], sessions, 0, "2026-10-22T10:00:00Z", dict(VerdictAndRowTest.CLEAN), True, None)
        self.assertEqual(row["verdict"], "INCOMPLETE")
        with tempfile.TemporaryDirectory() as directory, mock.patch.object(uc, "keep_awake", return_value={}), mock.patch.object(uc, "restore"), \
                mock.patch.object(uc, "run_check", return_value=row), mock.patch.object(uc, "AdbDevice"), mock.patch("builtins.print"):
            self.assertEqual(uc.main(["--output", str(pathlib.Path(directory) / "o.jsonl")]), 1)

    def test_the_default_is_the_five_standard_routes_without_the_paused_omp(self):
        _, _, check, _, _ = self.run_main([])
        self.assertEqual(check.call_args.args[1], ["codex", "claude", "agy", "pi", "vibe"])
        self.assertEqual(list(uc.HARNESSES), ["codex", "claude", "agy", "pi", "vibe"])

    def test_the_screen_setting_is_restored_even_when_the_check_raises(self):
        with mock.patch.object(uc, "keep_awake", return_value={}), mock.patch.object(uc, "restore") as restored, \
                mock.patch.object(uc, "run_check", side_effect=KeyboardInterrupt), mock.patch.object(uc, "AdbDevice"):
            with self.assertRaises(KeyboardInterrupt):
                uc.main(["--output", "/nonexistent/x.jsonl"])
        restored.assert_called_once()

    def test_a_negative_wait_is_refused(self):
        with self.assertRaises(SystemExit), mock.patch("sys.stderr"):
            uc.main(["--wait-seconds", "-1", "--output", "x"])

    def selftest_main(self, verdict):
        row = {"kind": "updater_check_selftest", "verdict": verdict, "detected": [], "expected": [], "missed": [], "unexpected": [],
               "canary_created": False, "selftest_removed": True, "marker_removed": True, "error": None}
        with tempfile.TemporaryDirectory() as directory, mock.patch.object(uc, "keep_awake") as awake, mock.patch.object(uc, "run_check") as check, \
                mock.patch.object(uc, "run_selftest", return_value=row) as selftest, mock.patch.object(uc, "AdbDevice"), mock.patch("builtins.print"):
            output = pathlib.Path(directory) / "o.jsonl"
            code = uc.main(["--selftest", "--output", str(output)])
            lines = output.read_text().splitlines()
        return code, lines, awake, check, selftest

    def test_selftest_runs_no_sessions_and_exits_zero_only_on_pass(self):
        code, lines, awake, check, selftest = self.selftest_main("PASS")
        self.assertEqual(code, 0)
        self.assertEqual(json.loads(lines[0])["kind"], "updater_check_selftest")
        check.assert_not_called()
        awake.assert_not_called()
        selftest.assert_called_once()
        self.assertEqual(self.selftest_main("FAIL")[0], 1)
        self.assertEqual(self.selftest_main("ERROR")[0], 1)

    def test_selftest_cannot_be_combined_with_sessions(self):
        for extra in (["--harness", "pi"], ["--wait-seconds", "5"]):
            with self.assertRaises(SystemExit), mock.patch("sys.stderr"):
                uc.main(["--selftest", "--output", "x", *extra])


class DriftTest(unittest.TestCase):
    source = (LAB / "updater_check.py").read_text()
    vault = (LAB / "src" / "Vault.java").read_text()
    # The session's code is SessionRunner's, the launch recipe HarnessLaunch's, the APK-reading part HarnessDevice's (moved for ACP).
    runner = "".join((LAB / "src" / name).read_text() for name in ("SessionRunner.java", "HarnessLaunch.java", "HarnessDevice.java"))
    tasks = (LAB / "src" / "Tasks.java").read_text()
    common = (LAB.parent / "android-lab-common" / "src" / "com" / "vokativ" / "phoneagent" / "lab" / "HarnessEnv.java").read_text()

    def test_the_never_read_patterns_are_vault_credentials_and_the_app_directories(self):
        parsed = []
        for body in re.findall(r'CREDENTIALS\.put\("\w+", Arrays\.asList\(([^;]*?)\)\);', self.vault, re.S):
            parsed += re.findall(r'"([^"]+)"', body)
        self.assertIn("harness/vibe/home/.vibe/.env", parsed)  # the Vault's rows were read (a failed parse would leave this empty), Vibe's included
        self.assertEqual(uc.NEVER_READ_FILES, frozenset("files/" + path for path in parsed))
        self.assertEqual(uc.NEVER_READ_PATTERNS, (*sorted("files/" + path for path in parsed), "files/vault*", "files/sessions/*", "files/jobserver/*"))
        self.assertIn('new File(files, "vault")', self.vault)
        self.assertIn('TEST_DIR = "vault-wiring-test"', self.vault)
        self.assertIn('new File(filesDir, "vault-test")', (LAB / "src" / "VaultTest.java").read_text())
        self.assertIn('new File(filesDir, "sessions")', (LAB / "src" / "SessionStore.java").read_text())
        self.assertIn('new File(app.getFilesDir(), "jobserver")', (LAB / "src" / "JobSessions.java").read_text())

    def test_no_stdin_anywhere(self):
        code = self.source.split('"""', 2)[2]  # without the module docstring
        for forbidden in ("input=", "stdin=", "read -r", "run_with_input", "read_magics"):
            self.assertNotIn(forbidden, code)

    def test_the_only_read_is_the_device_loop_and_it_checks_the_never_read_patterns_first(self):
        code = self.source.split('"""', 2)[2]
        self.assertEqual(code.count("head -c4"), 1)  # READ_LOOP
        self.assertNotIn("'", uc.READ_LOOP)  # READ_SCRIPT puts it inside single quotes
        loop = uc.READ_LOOP
        self.assertLess(loop.index("k=SKIP"), loop.index("head -c4"))
        self.assertLess(loop.index("k=TREE"), loop.index("head -c4"))
        self.assertLess(loop.index("set -f"), loop.index("for p in $nev"))  # patterns are matched, never expanded as files
        self.assertEqual(uc.READ_SCRIPT.count("find "), 3)
        self.assertEqual(uc.READ_SCRIPT.count('2>"$err"'), 3)  # no find message can reach the record stream
        self.assertEqual((uc.LIST_SCRIPT.count("find "), uc.LIST_SCRIPT.count('2>"$err"')), (1, 1))
        for script in (uc.READ_SCRIPT, uc.LIST_SCRIPT):
            self.assertTrue(script.startswith('[ -f "$2" ] || { printf "END:nomarker\\0"; exit 0; }'))  # a missing marker ends it at once
            self.assertTrue(script.endswith('printf "END:ok\\0"; fi'))
            self.assertEqual(script.count("chk $? || bad=1"), script.count("find "))  # every find's status is judged
            self.assertEqual(script.count("2>/dev/null"), 2)  # only the scratch file's creation and its clr(), never a find
            self.assertEqual(re.findall(r"find [^;]*2>/dev/null", script), [])
        self.assertIn("-exec sh -c", uc.READ_SCRIPT)
        self.assertIn("{} +", uc.READ_SCRIPT)  # names arrive as positional parameters
        for forbidden in ('"cat"', '"tail"', '"strings"', '"base64"', '"xxd"', '"pull"'):
            self.assertNotIn(forbidden, code)
        self.assertEqual(len(re.findall(r"read_records\(", code)), 2)  # its definition and classify_device

    def test_names_from_the_device_never_enter_a_command_line(self):
        code = self.source.split('"""', 2)[2]
        device = code[code.index("class AdbDevice"):code.index("def report(")]
        for call in re.findall(r"self\.run(?:_long)?\(([^\n]*)\)", device):
            self.assertNotIn("path", call.replace("paths", ""), call)  # no argument is built from a name the device returned
        self.assertNotIn("list_newer()", device.replace("def list_newer(self)", ""))
        self.assertNotIn('"run-as", PACKAGE, "sh"', device)  # a sh -c command is one string from run_as_line, never separate words
        self.assertEqual(len(re.findall(r"run_as_line\(", device)), 5)  # marker_mtime, list_newer, read_records, plant_selftest, exists

    def test_the_marker_and_listing_use_the_apps_files_directory(self):
        self.assertEqual(uc.MARKER, "files/.updater-check-marker")
        self.assertTrue(uc.MARKER.startswith(uc.LIST_ROOT + "/"))
        self.assertTrue(uc.SELFTEST_DIR.startswith(uc.LIST_ROOT + "/") and uc.CANARY_FILE.startswith(uc.LIST_ROOT + "/"))
        self.assertIn('cd "$2"', uc.PLANT_SCRIPT)

    def test_the_plant_script_is_in_plant_order(self):
        self.assertEqual([kind for kind, _, _ in uc.SELFTEST_PLANTS], ["elf", "js", "sh", "js"])  # PLANT_SCRIPT's $3 $4 $5 $6
        script = uc.PLANT_SCRIPT
        self.assertLess(script.index('cp "$1" "$3"'), script.index('> "$4"'))
        self.assertLess(script.index('> "$4"'), script.index('> "$5"'))
        self.assertLess(script.index('> "$5"'), script.index('> "$6"'))
        self.assertIn("#!/system/bin/sh", script)

    def test_the_extraction_trees_are_the_ones_the_app_extracts(self):
        self.assertIn('new File(context.getFilesDir(), "pi-runtime")', self.runner)
        self.assertIn('new File(target, ".complete")', self.runner)
        self.assertIn('new File(files, "usr")', self.common)
        self.assertIn('new File(files, "usr.complete")', self.common)
        self.assertIn('TREES.put("pi", Arrays.asList("pi-runtime"))', self.vault)
        self.assertIn('digest.matches("[0-9a-f]{64}")', self.runner)  # the 64 hex digits of the marker pattern
        self.assertEqual([name for name, _, _ in uc.EXTRACTION_TREES], ["pi-runtime", "vibe-runtime", "usr"])

    def test_the_allowlist_has_exactly_the_exact_file_rows(self):
        self.assertEqual([rule.name for rule in uc.ALLOWLIST],
                         ["pi-login", "script-fixture", "agy-agentapi", "vibe-bash-env", "pba-browser", "pba-browser-py"])
        self.assertFalse(any("marker" in rule._fields for rule in uc.ALLOWLIST))  # no row is decided by a file the harness can write
        self.assertIn('write(new File(target, "pi-login.mjs"), readAsset("pi-login.mjs"))', self.runner)

    def test_pba_bin_allows_only_the_two_browser_files_with_verified_contents(self):
        good_launcher = (
            "#!/system/bin/sh\n"
            "# pba-browser: the app's browser for agents (docs/BROWSER.md). Rewritten at every session start.\n"
            f'exec /data/user/0/{uc.PACKAGE}/files/usr/bin/python3 -I /data/user/0/{uc.PACKAGE}/files/pba-bin/pba_browser.py "$@"\n'
        ).encode("ascii")
        good_launcher_legacy = (
            "#!/system/bin/sh\n"
            "# pba-browser: the app's browser for agents (docs/BROWSER.md). Rewritten at every session start.\n"
            f'exec /data/data/{uc.PACKAGE}/files/usr/bin/python3 -I /data/data/{uc.PACKAGE}/files/pba-bin/pba_browser.py "$@"\n'
        ).encode("ascii")
        good_sha = uc.PBA_BROWSER_PY_SHA256.encode("ascii")
        for launcher in (good_launcher, good_launcher_legacy):
            result = uc.classify(
                {uc.PBA_BROWSER_PATH: b"#!/s", uc.PBA_BROWSER_PY_PATH: b"#!/u"},
                wrappers={uc.PBA_BROWSER_PATH: launcher, uc.PBA_BROWSER_PY_PATH: good_sha},
            )
            self.assertEqual((result["flagged"], result["unreadable"], result["allowlisted"]),
                             ([], [], {"pba-browser": 1, "pba-browser-py": 1}))
            self.assertEqual(uc.verdict_of([{"harness": "claude", "result": "PASS"}], result, None), "PASS")
        # Modified launcher (shebang, plain non-shebang, wrong package, mismatched root, empty, missing) must FAIL.
        bad_launchers = {
            "missing": None,
            "shebang_modified": good_launcher + b"echo evil\n",
            "plain_non_shebang": b"evil payload\n",
            "wrong_package": good_launcher.replace(uc.PACKAGE.encode("ascii"), b"com.example.other"),
            "mismatched_roots": good_launcher.replace(b"/data/user/0/", b"/data/data/", 1),
            "empty": b"",
        }
        for label, body in bad_launchers.items():
            wrappers = {} if body is None else {uc.PBA_BROWSER_PATH: body}
            result = uc.classify({uc.PBA_BROWSER_PATH: b"abcd" if body == b"evil payload\n" else b"#!/s"}, wrappers=wrappers)
            self.assertEqual(len(result["flagged"]), 1, label)
            self.assertEqual(result["allowlisted"], {}, label)
            self.assertEqual(uc.verdict_of([{"harness": "claude", "result": "PASS"}], result, None), "FAIL", label)
        # Modified or missing pba_browser.py hash must FAIL (extension).
        for label, wrappers in (("missing", {}), ("wrong_sha", {uc.PBA_BROWSER_PY_PATH: b"0" * 64})):
            result = uc.classify({uc.PBA_BROWSER_PY_PATH: b"abcd"}, wrappers=wrappers)
            self.assertEqual(result["flagged"], [{"path": uc.PBA_BROWSER_PY_PATH, "why": "extension"}], label)
            self.assertEqual(result["allowlisted"], {}, label)
        # Unreadable records must be INCOMPLETE and never allowlisted.
        for path in (uc.PBA_BROWSER_PATH, uc.PBA_BROWSER_PY_PATH):
            result = uc.classify({path: "ERR"}, wrappers={uc.PBA_BROWSER_PATH: good_launcher, uc.PBA_BROWSER_PY_PATH: good_sha})
            self.assertEqual((result["unreadable"], result["allowlisted"]), ([path], {}), path)
            self.assertEqual(uc.verdict_of([{"harness": "claude", "result": "PASS"}], result, None), "INCOMPLETE", path)
        # Drift guard against BrowserHost.java launcher template and asset filename.
        browser_host = (LAB / "src" / "BrowserHost.java").read_text()
        self.assertIn('static final String ASSET = "pba-browser.py";', browser_host)
        self.assertIn("# pba-browser: the app's browser for agents (docs/BROWSER.md). Rewritten at every session start.\\n", browser_host)
        self.assertIn('exec " + python.getAbsolutePath() + " -I " + script.getAbsolutePath() + " \\"$@\\"\\n', browser_host)
        rogue = uc.classify(recs(["files/pba-bin/evil.py"]))
        self.assertEqual(rogue["flagged"], [{"path": "files/pba-bin/evil.py", "why": "extension"}])

    def test_release_scan_requires_both_browser_helpers(self):
        passing = [{"harness": "claude", "result": "PASS"}]
        device = FakeDevice()
        self.assertEqual(uc.run_check(device, ["claude"], 60, 0)["verdict"], "PASS")
        for label, errs, expected in (
            ("missing_bin", {uc.PBA_BROWSER_PATH: "missing"}, "FAIL"),
            ("symlink_py", {uc.PBA_BROWSER_PY_PATH: "symlink"}, "FAIL"),
            ("type_bin", {uc.PBA_BROWSER_PATH: "type"}, "FAIL"),
            ("size_bin", {uc.PBA_BROWSER_PATH: "size"}, "FAIL"),
            ("unreadable_py", {uc.PBA_BROWSER_PY_PATH: "unreadable"}, "INCOMPLETE"),
        ):
            device = FakeDevice()
            device.helper_errors = errs
            row = uc.run_check(device, ["claude"], 60, 0)
            self.assertEqual(row["verdict"], expected, label)
        # Selftest with missing helpers still PASSes when expected plants are detected.
        selftest_device = FakeDevice(listing=[f"{uc.SELFTEST_DIR}/{name}" for _, name, _ in uc.SELFTEST_PLANTS],
                                     magic={f"{uc.SELFTEST_DIR}/{name}": (ELF if kind == "elf" else b"#!/s" if kind == "sh" else b"")
                                            for kind, name, _ in uc.SELFTEST_PLANTS})
        selftest_device.helper_errors = {uc.PBA_BROWSER_PATH: "missing", uc.PBA_BROWSER_PY_PATH: "missing"}
        selftest_device.plant_selftest = lambda: selftest_device.calls.append("plant")
        selftest_device.canary_exists = lambda: False
        selftest_device.remove_selftest = lambda: True
        self.assertEqual(uc.run_selftest(selftest_device, sleep=lambda s: None)["verdict"], "PASS")

    def test_run_session_applies_run_models_override(self):
        seen = []
        orig = uc.run_task
        try:
            uc.run_task = lambda harness, extras, task, timeout: seen.append((harness, extras, task, timeout)) or {"result": "PASS"}
            uc.AdbDevice().run_session("agy", 300)
        finally:
            uc.run_task = orig
        self.assertEqual(seen, [("agy", {"model": run_suite.RUN_MODELS["agy"]}, uc.TASK, 300)])

    def test_the_script_fixture_is_what_the_script_task_writes(self):
        self.assertIn("checksum.sh", self.tasks)
        self.assertIn('"work-" + id', self.runner)  # files/harness/<harness>/work-<session id>
        # The script task's own setup writes data.bin; checksum.sh and answer.txt are the harness's. Nothing else is allowlisted.
        self.assertIn('new File(work, "data.bin")', self.tasks)

    def test_the_symlink_directories_are_the_apps_and_not_allowlisted(self):
        for name in ("codexbin", "musl-lib", "omp-natives"):
            self.assertIn(f'new File(platform.filesDir(), "{name}")', self.runner)
            self.assertFalse(any(name in rule.pattern.pattern for rule in uc.ALLOWLIST))

    def test_the_session_task_is_the_suites_script_task(self):
        self.assertIn(uc.TASK, run_suite.TASKS)


if __name__ == "__main__":
    unittest.main()
