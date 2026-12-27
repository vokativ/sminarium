"""Tests for scripts/testplan.py (the test planner) and the rules in scripts/test_mapping.json: which paths owe which tests, what the ledger
still lacks, and the changed-path list of a git checkout. Written 4 November 2026. No device; temporary directories and a temporary git
repository only.

Run: python3 -m unittest discover -s scripts/tests
"""
import contextlib
import io
import json
import os
import pathlib
import re
import shutil
import subprocess
import sys
import tempfile
import unittest
from unittest import mock

from common import REPO

sys.path.insert(0, str(REPO / "scripts"))
import testplan  # noqa: E402

sys.path.insert(0, str(REPO / "lab" / "android-lab-common"))
import results_ledger  # noqa: E402

STEPS = {"step:go-vet", "step:py-compile", "step:redactor", "step:app-compile", "step:verify-only-tools", "step:verify-only-auth"}


def device_keys(result, layer=None):
    """(backend, runner, harness) of each device entry, optionally of one layer."""
    return [(e["backend"], e["runner"], e["harness"]) for e in result["device"] if layer in (None, e["layer"])]


class RuleTest(unittest.TestCase):
    def test_docs_only_runs_nothing(self):
        result = testplan.plan(["docs/TESTING.md", "README.md", "lab/linux-vm/README.md", "docs/flow-research/mockups/a.png"])
        self.assertEqual(result["rules"], ["docs"])
        self.assertEqual(result["ws"], [])
        self.assertEqual(result["device"], [])
        self.assertEqual(result["unmatched"], [])

    def test_no_changes_run_nothing(self):
        result = testplan.plan([])
        self.assertEqual((result["rules"], result["ws"], result["device"]), ([], [], []))

    def test_unknown_code_runs_everything(self):
        result = testplan.plan(["docs/TESTING.md", "tools/new_thing.c"])
        self.assertEqual(result["ws"], "all")
        self.assertEqual(result["unmatched"], ["tools/new_thing.c"])
        self.assertIn("fallback", result["rules"])

    def test_the_py_compile_rule_alone_does_not_make_a_path_known(self):
        """A new Python file nobody mapped still gets the whole block: `python-syntax` is additive."""
        result = testplan.plan(["tools/new_thing.py"])
        self.assertEqual(result["ws"], "all")
        self.assertIn("python-syntax", result["rules"])

    def test_a_mapped_python_file_gets_py_compile_and_its_tests(self):
        result = testplan.plan(["lab/client/jobclient.py"])
        self.assertIn("step:py-compile", result["ws"])
        self.assertIn("lab/client/tests/test_client.py", result["ws"])
        self.assertNotEqual(result["ws"], "all")

    def test_acp_host_path_gets_the_acp_tests_and_one_claude_canary(self):
        result = testplan.plan(["lab/android-auth-lab/src/AcpBroker.java"])
        for target in ("lab/android-auth-lab/tests/test_acp_broker.py", "lab/android-auth-lab/tests/test_acp_core.py",
                       "lab/client/tests/test_acp_end_to_end.py::AppChainTest"):
            self.assertIn(target, result["ws"])
        canary = [e for e in result["device"] if e["layer"] == "L2"]
        self.assertEqual([(e["backend"], e["runner"], e["harness"], e["task"]) for e in canary],
                         [("app", "acp_suite", "claude", ["cancel", "restart_mid_turn"])])
        self.assertIn("--task cancel --task restart_mid_turn", canary[0]["cmd"])
        self.assertIn("--output <new>.jsonl", canary[0]["cmd"])
        self.assertEqual([e for e in result["device"] if e["layer"] == "L1"], [], "ACP conformance is workstation only (decision C)")

    def test_agentd_code_plans_no_vm_entry_while_the_vm_is_paused(self):
        """Linux-mode testing is paused (D91): the workstation tests of these paths still run, the VM device cells are not planned."""
        for path in ("lab/linux-vm/agentd/acp_broker.py", "lab/linux-vm/agentd/agentd.py", "lab/linux-vm/vm_suite.py", "lab/linux-vm/soak.py",
                     "lab/android-auth-lab/linux_mode_test.py", "lab/linux-vm/agentd/tests/live/preexisting.sh"):
            with self.subTest(path=path):
                self.assertEqual([e for e in testplan.plan([path])["device"] if e["backend"] == "vm"], [])
        acp = testplan.plan(["lab/linux-vm/agentd/acp_broker.py"])
        self.assertIn("lab/linux-vm/agentd/tests", acp["ws"])
        self.assertIn("lab/client/tests/test_acp_agentd.py", acp["ws"])

    def test_a_harness_specific_path_uses_that_harness(self):
        self.assertEqual(device_keys(testplan.plan(["lab/android-auth-lab/native/omp-compat/omp_compat.c"]), "L2"), [("app", "run_suite", "claude")])  # Claude Code's musl launch preloads the shim: it is the canary
        vibe = testplan.plan(["lab/android-auth-lab/vibe_runtime.py"])
        self.assertEqual(device_keys(vibe, "L2"), [("app", "run_suite", "vibe")])
        self.assertEqual(device_keys(vibe, "L1"), [("app", "vibe_device_test", "vibe")])
        self.assertEqual(next(e for e in vibe["device"] if e["runner"] == "vibe_device_test")["count"], 2)

    def test_session_path_triggers(self):
        session = testplan.plan(["lab/android-auth-lab/src/SessionRunner.java"])
        self.assertEqual(device_keys(session), [("app", "conformance", None), ("app", "run_suite", "claude")])
        always_on = testplan.plan(["lab/android-auth-lab/src/AlwaysOn.java"])
        scenarios = next(e for e in always_on["device"] if e["runner"] == "always_on_test")["task"]
        self.assertEqual(scenarios, ["enable", "idle", "job", "kill", "forcestop", "update"])
        self.assertEqual(device_keys(testplan.plan(["lab/android-lab-common/src/com/vokativ/phoneagent/lab/HarnessEnv.java"]), "L1"),
                         [("app", "selftest", None)])
        self.assertEqual(device_keys(testplan.plan(["lab/android-auth-lab/src/Vault.java"]), "L1"), [])  # VaultTest runs before a release (D93)

    def test_phone_client_screens_run_on_the_oppo_and_the_emulator_keeps_only_its_track(self):
        result = testplan.plan(["lab/android-auth-lab/src/PhoneActivity.java"])
        self.assertEqual(device_keys(result), [("oppo", "phone_client_test", None), ("emu", "phone_client_test", None), ("emu", "back_walk", None), ("emu", "back_walk", None),
                                               ("emu", "phone_client_test", None), ("emu", "phone_client_test", None)])
        # D102, D104: an emulator entry is the API-compatibility walk (API 30/31), the emulator track or the tabs walk (the OPPO's Gboard), never the default client run
        for entry in result["device"]:
            if entry["backend"] == "emu" and entry["runner"] == "phone_client_test" and entry["task"] != "home_tabs_filter":
                self.assertTrue(entry.get("manual"), entry["task"])
                self.assertTrue("--api 31" in entry["cmd"] or entry["task"] == ["scan_screen", "scan_no_paste", "scan_screen_small", "scan_screen_landscape", "roles_landscape", "roles_phone_landscape", "home_landscape", "host_layout", "task_away_warning", "task_on_home", "task_cancel"], entry["cmd"])
            if entry["backend"] == "oppo":
                self.assertIn("scripts/oppo install-and-test", entry["cmd"])
                self.assertIn("--package com.vokativ.phoneagent.authlab.client", entry["cmd"])
        self.assertIn("home_tabs_filter", [e["task"] for e in result["device"]], "a Home change owes the tabs and filters walk (D94)")
        self.assertEqual([e["task"] for e in result["device"] if e["runner"] == "back_walk"], ["api30", "api31"])  # the old-Android runs (22 November 2026); API 29 is dropped, API 30 and 31 stay (D93)
        self.assertEqual([e for e in result["device"] if "--api 29" in e["cmd"] or "min29" in e["cmd"]], [])
        old = [e for e in result["device"] if "--api 31" in e["cmd"]]
        self.assertEqual(len(old), 2)
        self.assertTrue(all(e.get("manual") for e in old), "no runner records the old-Android runs: confirm by hand")
        shared = testplan.plan(["lab/android-auth-lab/src/Ui.java"])  # the insets code that crashed Android 10
        self.assertEqual([e["task"] for e in shared["device"] if e["runner"] == "back_walk"], ["api30", "api31"])

    def test_redactor_runs_its_step_and_the_redaction_tests(self):
        result = testplan.plan(["lab/android-auth-lab/src/Redactor.java"])
        self.assertIn("step:redactor", result["ws"])
        self.assertIn("lab/android-auth-lab/tests/test_acp_shared_rules.py", result["ws"])

    def test_scripts_and_lab_common_and_builders(self):
        self.assertIn("scripts/tests", testplan.plan(["scripts/wscheck"])["ws"])
        build = testplan.plan(["lab/android-lab-common/lab_retention.py"])["ws"]
        self.assertIn("lab/tests", build)
        self.assertIn("step:verify-only-tools", build)
        self.assertIn("step:verify-only-auth", build)
        self.assertEqual(testplan.plan(["lab/clean.py"])["ws"], ["step:py-compile", "lab/tests"])
        self.assertIn("step:go-vet", testplan.plan(["lab/android-auth-lab/native/ptyrun/main.go"])["ws"])

    def test_the_lock_scripts_owe_a_selftest_smoke(self):
        self.assertEqual(device_keys(testplan.plan(["scripts/install-and-test"])), [("app", "selftest", None)])

    def test_runner_changes_owe_one_cell_through_the_runner(self):
        self.assertEqual(device_keys(testplan.plan(["lab/linux-vm/vm_suite.py"]), "L2"), [])  # Linux mode paused (D91)
        self.assertEqual(device_keys(testplan.plan(["lab/android-auth-lab/run_suite.py"]), "L2"), [("app", "run_suite", "claude")])

    def test_a_test_file_maps_to_itself(self):
        result = testplan.plan(["scripts/tests/test_testplan.py"])
        self.assertEqual(result["ws"], ["step:py-compile", "scripts/tests/test_testplan.py"])
        self.assertIn("test-file", result["rules"])

    def test_a_deleted_test_file_has_no_target(self):
        result = testplan.plan(["scripts/tests/test_gone.py"])
        self.assertEqual(result["ws"], ["step:py-compile"])
        self.assertEqual(result["unmatched"], [])

    def test_shared_canaries_are_listed_once(self):
        result = testplan.plan(["lab/android-auth-lab/src/SessionRunner.java", "lab/android-auth-lab/src/JobSessions.java", "lab/android-auth-lab/src/Tasks.java"])
        self.assertEqual(device_keys(result), [("app", "conformance", None), ("app", "run_suite", "claude")])

    def test_layers_are_in_order(self):
        result = testplan.plan(["lab/android-auth-lab/src/AcpBroker.java", "lab/android-auth-lab/src/PhoneActivity.java"])
        self.assertEqual([e["layer"] for e in result["device"]], ["L1", "L1", "L1", "L1", "L1", "L1", "L2"])

    def test_release_adds_the_l4_list(self):
        plain = testplan.plan(["docs/TESTING.md"])
        release = testplan.plan(["docs/TESTING.md"], release=True)
        self.assertEqual(plain["device"], [])
        self.assertEqual({e["layer"] for e in release["device"]}, {"L4"})
        self.assertTrue(any("run_suite.py" in e["cmd"] and "--task" not in e["cmd"] for e in release["device"]))
        self.assertEqual([e for e in release["device"] if e["backend"] == "vm"], [], "the VM suites are paused (D91)")

    def test_the_takeover_canary_runs_claude_and_codex_before_a_release(self):
        shown = [e for e in testplan.plan(["docs/TESTING.md"], release=True)["device"] if e["runner"] == "takeover_canary"]
        self.assertEqual(sorted(e["harness"] for e in shown), ["claude", "codex"])
        self.assertIn("--harness codex", next(e for e in shown if e["harness"] == "codex")["cmd"])

    def test_a_paused_entry_is_never_planned_but_stays_in_the_file(self):
        paused = entry("vm_suite", "vm", paused="D91")
        live = entry()
        mapping = {"rules": [{"name": "r", "paths": ["a/*"], "ws": [], "device": [paused, live]}], "release": [dict(paused, layer="L4"), dict(live, layer="L4")]}
        self.assertEqual(testplan.plan(["a/x.py"], mapping=mapping)["device"], [live])
        self.assertEqual([e["layer"] for e in testplan.plan(["a/x.py"], mapping=mapping, release=True)["device"]], ["L2", "L4"])


class PruneTest(unittest.TestCase):
    def test_a_whole_file_swallows_its_classes_and_a_directory_its_files(self):
        pruned = testplan._prune(["lab/a/tests/test_x.py::One", "lab/a/tests/test_x.py", "lab/b/tests/test_y.py::Two", "lab/b/tests", "lab/b/tests/test_z.py",
                                  "step:py-compile", "lab/a/tests/test_x.py"])
        self.assertEqual(pruned, ["step:py-compile", "lab/a/tests/test_x.py", "lab/b/tests"])

    def test_classes_of_different_files_stay(self):
        self.assertEqual(testplan._prune(["a/test_x.py::One", "a/test_x.py::Two", "a/test_y.py::One"]), ["a/test_x.py::One", "a/test_x.py::Two", "a/test_y.py::One"])


class MappingFileTest(unittest.TestCase):
    """The rules file itself: every target it names exists and every device entry is complete."""

    @classmethod
    def setUpClass(cls):
        cls.mapping = testplan.load_mapping()

    def targets(self):
        for rule in self.mapping["rules"]:
            for target in rule["ws"]:
                yield rule["name"], target

    def test_every_ws_target_exists(self):
        for name, target in self.targets():
            with self.subTest(rule=name, target=target):
                if target.startswith("step:"):
                    self.assertIn(target, STEPS)
                    continue
                path, _, cls = target.partition("::")
                self.assertTrue((REPO / path).exists(), f"{target} does not exist")
                if cls:
                    self.assertRegex((REPO / path).read_text(), rf"(?m)^class {re.escape(cls)}\b")

    def test_shards_and_serial_name_real_classes(self):
        for file, classes in self.mapping["shards"].items():
            text = (REPO / file).read_text()
            for cls in classes:
                with self.subTest(file=file, cls=cls):
                    self.assertRegex(text, rf"(?m)^class {re.escape(cls)}\b|^{re.escape(cls)} = ")
            self.assertEqual(len(set(classes)), len(classes))
        for target in self.mapping["serial"]:
            path, _, cls = target.partition("::")
            self.assertTrue((REPO / path).is_file(), target)
            if cls:
                self.assertIn(cls, self.mapping["shards"][path], "a serial class must also be a shard")

    def test_every_device_entry_is_complete(self):
        entries = [d for rule in self.mapping["rules"] for d in rule["device"]] + self.mapping["release"]
        for entry in entries:
            with self.subTest(entry=entry["runner"] + "/" + str(entry["task"])):
                for key in ("layer", "backend", "runner", "harness", "task", "cmd", "why"):
                    self.assertIn(key, entry)
                self.assertIn(entry["layer"], ("L1", "L2", "L4"))
                self.assertIn(entry["backend"], ("app", "vm", "emu", "oppo"))
                self.assertTrue(entry["cmd"].strip() and entry["why"].strip())
                if entry["layer"] == "L2":
                    self.assertIn("--output <new>.jsonl", entry["cmd"])
                    self.assertIsNotNone(entry["harness"])
                    self.assertTrue("scripts/install-and-test" in entry["cmd"] or "scripts/tablet" in entry["cmd"])

    def test_a_rule_with_a_note_that_asks_for_a_hand_run_has_a_manual_device_entry(self):
        """A note is not an obligation: `plan` and `owed` print only device entries. A rule whose note says the work is done by hand or by
        the owner must carry a manual entry (with its command and why), in its `device` list or, for the on-device check that runs before a
        release, in the top-level `release` list under `"rule": <its name>`; only a rule whose note names no such work may have neither."""
        hand_work = re.compile(r"by hand|owner", re.I)
        released = {item.get("rule") for item in self.mapping["release"] if item.get("manual")}
        for rule in self.mapping["rules"]:
            if rule.get("note") and hand_work.search(rule["note"]):
                with self.subTest(rule=rule["name"]):
                    self.assertTrue(rule["device"] or rule["name"] in released, "the note asks for work on a device that the plan does not show")
                    self.assertTrue(any(entry.get("manual") for entry in rule["device"]) or rule["name"] in released, "the hand-run is not marked manual")

    def test_a_release_entry_that_names_a_rule_names_a_real_one(self):
        names = {rule["name"] for rule in self.mapping["rules"]}
        for item in self.mapping["release"]:
            if "rule" in item:
                with self.subTest(rule=item["rule"], runner=item["runner"]):
                    self.assertIn(item["rule"], names)
                    self.assertEqual(item["layer"], "L4")

    def test_every_vm_entry_is_paused_by_d91(self):
        entries = [d for rule in self.mapping["rules"] for d in rule["device"]] + self.mapping["release"]
        vm = [d for d in entries if d["backend"] == "vm"]
        self.assertTrue(vm)
        for item in vm:
            with self.subTest(entry=item["runner"] + "/" + str(item["task"])):
                self.assertEqual(item.get("paused"), "D91")

    def test_the_old_android_runs_are_api_30_and_31_only(self):
        for rule in self.mapping["rules"]:
            for item in rule["device"]:
                with self.subTest(rule=rule["name"], runner=item["runner"]):
                    self.assertNotIn("--api 29", item["cmd"])
                    self.assertNotIn("min29", item["cmd"])

    def test_the_hand_run_entries_show_up_in_plan_and_owed(self):
        """The hand-run entries of a rule are in the release list (a change to the path does not owe them), except the API 30 and 31 emulator runs."""
        for path, runner, rule in (("lab/android-tools-lab/tests/compare_builds.py", "tools_lab_build_checks", "tools-lab-build-checks"),
                                   ("lab/android-auth-lab/src/LoginFlows.java", "vibe_signin", "app-logins"),
                                   ("lab/android-auth-lab/tamper_test.py", "changed_device_runner", "device-runners-with-own-tests")):
            with self.subTest(path=path):
                self.assertEqual([e for e in testplan.plan([path])["device"] if e.get("rule") == rule], [])
                result = testplan.plan([path], release=True)
                shown = [e for e in result["device"] if e["runner"] == runner and e.get("rule") == rule]
                self.assertEqual(len(shown), 1, result["device"])
                self.assertTrue(shown[0]["manual"] and shown[0]["cmd"].strip() and shown[0]["why"].strip())
                self.assertIn(rule, [e.get("rule") for e in testplan.owed(result, [], "abc", None, True)], "owed lists it with an empty ledger")
        result = testplan.plan(["lab/android-auth-lab/back_walk.py"])
        shown = [e for e in result["device"] if e["runner"] == "back_walk"]
        self.assertEqual([e["task"] for e in shown], ["api30", "api31"])
        self.assertTrue(shown[0]["manual"] and shown[0]["cmd"].strip() and shown[0]["why"].strip())
        self.assertIn("back_walk", [e["runner"] for e in testplan.owed(result, [], "abc", None, True)], "owed lists it with an empty ledger")

    def test_rule_names_are_unique_and_patterns_are_relative(self):
        names = [rule["name"] for rule in self.mapping["rules"]]
        self.assertEqual(len(names), len(set(names)))
        for rule in self.mapping["rules"]:
            for glob in rule["paths"]:
                self.assertFalse(glob.startswith("/"), glob)

    def test_the_heavy_files_are_sharded(self):
        for file in ("lab/android-auth-lab/tests/test_acp_suite.py", "lab/client/tests/test_acp_end_to_end.py", "lab/client/tests/test_acp_agentd.py",
                     "lab/android-auth-lab/tests/test_acp_broker_faults.py"):
            self.assertIn(file, self.mapping["shards"])
        # nothing needs to run alone since 4 November 2026 (D54); test_client.py needs one process (not shards), not a serial slot
        self.assertNotIn("lab/client/tests/test_client.py", self.mapping["serial"])
        self.assertNotIn("lab/client/tests/test_client.py", self.mapping["shards"], "test_zz_* must run last in one process")


def entry(runner="run_suite", backend="app", harness="claude", task="script", **extra):
    return dict({"layer": "L2", "backend": backend, "runner": runner, "harness": harness, "task": task, "cmd": "x", "why": "y"}, **extra)


def row(runner="run_suite", backend="app", harness="claude", task="script", result="PASS", commit="abc", dirty=False, apk=None, file=None, utc=None, legacy=False):
    """A ledger row. Unless `legacy`, an acp_suite row carries the provenance of a clean run and a vibe_device_test row that of a real install."""
    made = {"backend": backend, "runner": runner, "harness": harness, "task": task, "result": result, "commit": commit, "dirty": dirty,
            "build": {"apk_sha256": apk} if apk else {}, "file": file, "utc": utc}
    if not legacy and runner == "acp_suite":
        made.update(run_verdict="clean", run_id="0" * 32)
    if not legacy and runner == "vibe_device_test":
        made["install_skipped"] = False
    return made


class OwedTest(unittest.TestCase):
    def owed(self, entries, rows, commit="abc", apk=None, clean=True):
        return testplan.owed({"device": entries}, rows, commit, apk, clean)

    def test_nothing_in_the_ledger_means_everything_is_owed(self):
        self.assertEqual(self.owed([entry()], []), [entry()])

    def test_a_pass_row_for_this_commit_settles_an_entry(self):
        self.assertEqual(self.owed([entry()], [row()]), [])

    def test_other_results_commits_cells_and_dirty_trees_do_not(self):
        for bad in (row(result="FAIL"), row(result="QUOTA"), row(result="RUN_NOT_CLEAN"), row(result="PASS_NO_INSTALL"), row(commit="old"),
                    row(harness="codex"), row(task="edit"), row(backend="vm"), row(runner="vm_suite"), row(dirty=True)):
            with self.subTest(bad=bad):
                self.assertEqual(len(self.owed([entry()], [bad])), 1)

    def test_a_null_harness_matches_any_row_harness(self):
        self.assertEqual(self.owed([entry("conformance", "vm", None, "conformance")], [row("conformance", "vm", None, "conformance")]), [])
        self.assertEqual(self.owed([entry("selftest", "app", None, "selftest")], [row("selftest", "app", "claude", "selftest")]), [])

    def test_the_apk_sha_settles_an_entry_from_another_commit_or_a_dirty_tree(self):
        sha = "ab" * 32
        self.assertEqual(self.owed([entry()], [row(commit="old", dirty=True, apk=sha)], apk=sha), [])
        self.assertEqual(self.owed([entry()], [row(commit="old", apk=sha)], apk=sha[:8]), [])
        self.assertEqual(len(self.owed([entry()], [row(commit="old", apk=sha)], apk="cd" * 32)), 1)
        self.assertEqual(len(self.owed([entry()], [row(commit="old", apk=sha)], apk=sha[:6])), 1, "a short prefix proves nothing")
        self.assertEqual(len(self.owed([entry()], [row(commit="old", apk=sha)])), 1, "without an APK sha only the commit counts")

    def test_a_list_of_tasks_needs_every_task(self):
        both = entry("acp_suite", task=["cancel", "restart_mid_turn"])
        self.assertEqual(len(self.owed([both], [row("acp_suite", task="cancel")])), 1)
        self.assertEqual(self.owed([both], [row("acp_suite", task="cancel"), row("acp_suite", task="restart_mid_turn")]), [])

    def test_count_needs_that_many_distinct_runs_of_one_apk(self):
        twice = entry("vibe_device_test", harness="vibe", task="vibe_device_test", count=2)
        sha, other = "ab" * 32, "cd" * 32

        def run(n, apk=sha, **extra):
            return dict(row("vibe_device_test", harness="vibe", task="vibe_device_test", apk=apk, file=f"run-{n}.jsonl", utc=f"2026-11-04T10:0{n}:00Z"), **extra)
        self.assertEqual(self.owed([twice], [run(1), run(2)]), [], "two distinct runs of one APK")
        self.assertEqual(len(self.owed([twice], [run(1)])), 1)
        self.assertEqual(len(self.owed([twice], [run(1), dict(run(1))])), 1, "a duplicated row is one run")
        self.assertEqual(self.owed([twice], [run(1), run(2, file="run-1.jsonl")]), [], "another utc is another run")
        self.assertEqual(self.owed([twice], [run(1), dict(run(1), utc="2026-11-04T10:09:00Z")]), [], "another file or utc is another run")
        self.assertEqual(len(self.owed([twice], [run(1), run(2, apk=other)])), 1, "two builds are not a reinstall of one")
        self.assertEqual(len(self.owed([twice], [run(1), run(2, apk=None)])), 1, "a row without an APK sha cannot be shown to be the same build")
        self.assertEqual(self.owed([twice], [run(1), run(2, apk=other), run(3, apk=other)]), [], "two of one APK among a third build")

    def test_runs_whose_install_was_skipped_do_not_count(self):
        twice = entry("vibe_device_test", harness="vibe", task="vibe_device_test", count=2)
        skipped = [dict(row("vibe_device_test", harness="vibe", task="vibe_device_test", result="PASS_NO_INSTALL", apk="ab" * 32),
                        file=f"run-{n}.jsonl", utc=f"2026-11-04T10:0{n}:00Z", install_skipped=True) for n in (1, 2)]
        self.assertEqual(len(self.owed([twice], skipped)), 1)
        installed = row("vibe_device_test", harness="vibe", task="vibe_device_test", apk="ab" * 32, file="run-3.jsonl", utc="2026-11-04T10:03:00Z")
        self.assertEqual(len(self.owed([twice], [*skipped, installed])), 1, "one real install and two skipped ones is still one")

    def test_an_acp_row_settles_only_from_a_clean_run_with_a_run_id(self):
        acp = entry("acp_suite", task="cancel")
        self.assertEqual(self.owed([acp], [row("acp_suite", task="cancel")]), [], "clean verdict and run_id")
        no_provenance = row("acp_suite", task="cancel", legacy=True)
        self.assertEqual(len(self.owed([acp], [no_provenance])), 1, "a legacy PASS without run_verdict is owed")
        self.assertEqual(len(self.owed([acp], [dict(no_provenance, run_id="1" * 32)])), 1, "no run_verdict")
        self.assertEqual(len(self.owed([acp], [dict(no_provenance, run_verdict="not_clean", run_id="1" * 32)])), 1, "an explicit not_clean PASS")
        self.assertEqual(len(self.owed([acp], [dict(no_provenance, run_verdict="clean")])), 1, "no run_id")

    def test_a_vibe_row_settles_only_from_a_real_install_with_a_full_sha(self):
        vibe = entry("vibe_device_test", harness="vibe", task="vibe_device_test")
        sha = "ab" * 32

        def make(**extra):
            return dict(row("vibe_device_test", harness="vibe", task="vibe_device_test", apk=sha), **extra)
        self.assertEqual(self.owed([vibe], [make()]), [])
        legacy = make()
        del legacy["install_skipped"]
        self.assertEqual(len(self.owed([vibe], [legacy])), 1, "a legacy PASS without install_skipped")
        self.assertEqual(len(self.owed([vibe], [make(install_skipped=True)])), 1)
        short = dict(make(), build={"apk_sha256": sha[:16]})
        self.assertEqual(len(self.owed([vibe], [short], apk=sha[:16])), 1, "a short sha is not enough")
        twice = entry("vibe_device_test", harness="vibe", task="vibe_device_test", count=2)
        runs = [make(file=f"run-{n}.jsonl", utc=f"2026-11-04T10:0{n}:00Z") for n in (1, 2)]
        self.assertEqual(self.owed([twice], runs), [], "two distinct installed runs of one full sha")

    def test_a_dirty_or_unknown_checkout_matches_by_apk_sha_only(self):
        sha = "ab" * 32
        for clean in (False, None):
            with self.subTest(clean=clean):
                self.assertEqual(len(self.owed([entry()], [row()], clean=clean)), 1, "the commit proves nothing about this tree")
                self.assertEqual(self.owed([entry()], [row(apk=sha)], apk=sha, clean=clean), [])

    def test_a_row_whose_cleanliness_is_unknown_counts_as_dirty(self):
        unknown, missing = row(dirty=None), row()
        del missing["dirty"]
        for bad in (unknown, missing):
            with self.subTest(bad=bad):
                self.assertEqual(len(self.owed([entry()], [bad])), 1)

    def test_an_oppo_entry_is_settled_by_an_oppo_row_and_the_ledgers_are_read_together(self):
        oppo = entry("phone_client_test", "oppo", harness=None, task="all", layer="L1")
        self.assertEqual(self.owed([oppo], [row("phone_client_test", "emu", harness=None, task="all")]), [oppo], "an emulator run does not settle the OPPO's")
        self.assertEqual(self.owed([oppo], [row("phone_client_test", "oppo", harness=None, task="all")]), [])
        import tempfile
        with tempfile.TemporaryDirectory() as folder:
            main, phone = pathlib.Path(folder) / "ledger.jsonl", pathlib.Path(folder) / "ledger-oppo.jsonl"
            main.write_text(json.dumps(row()) + "\n")
            phone.write_text(json.dumps(row("phone_client_test", "oppo", harness=None, task="all")) + "\n" + json.dumps(row()) + "\n")  # an OPPO-as-host `app` row
            with mock.patch.dict(os.environ, {"PBA_LEDGER": str(main), "OPPO_LEDGER": str(phone)}):
                self.assertEqual([r["backend"] for r in testplan.ledger_rows(results_ledger)], ["app", "oppo"])
                self.assertEqual([r["backend"] for r in testplan.ledger_rows(results_ledger, str(main))], ["app"], "--ledger reads that file alone")
            with mock.patch.dict(os.environ, {"PBA_LEDGER": str(phone), "OPPO_LEDGER": str(phone)}):
                self.assertEqual([r["backend"] for r in testplan.ledger_rows(results_ledger)], ["oppo"], "the same file is read once, its host rows left out")
                self.assertEqual([r["backend"] for r in testplan.ledger_rows(results_ledger, str(phone))], ["oppo"], "--ledger on the OPPO's file drops its host rows too")

    def test_a_manual_entry_is_always_owed(self):
        manual = entry("vaulttest", harness=None, task="vaulttest", manual=True)
        self.assertEqual(len(self.owed([manual], [row("vaulttest", harness=None, task="vaulttest")])), 1)

    def test_only_unsettled_entries_are_returned_and_the_plan_is_not_changed(self):
        done, open_ = entry(), entry("vm_suite", "vm")
        result = {"device": [done, open_]}
        left = testplan.owed(result, [row()], "abc", None, True)
        self.assertEqual(left, [open_])
        self.assertEqual(result["device"], [done, open_])

    def test_owed_against_a_real_plan(self):
        result = testplan.plan(["lab/android-auth-lab/src/AcpBroker.java"])
        self.assertEqual(len(testplan.owed(result, [], "abc", None, True)), 1)
        rows = [row("acp_suite", task="cancel"), row("acp_suite", task="restart_mid_turn")]
        self.assertEqual(testplan.owed(result, rows, "abc", None, True), [])


class GitCase(unittest.TestCase):
    def setUp(self):
        self.repo = pathlib.Path(tempfile.mkdtemp(prefix="testplan-git-"))
        self.addCleanup(shutil.rmtree, self.repo, ignore_errors=True)
        self.env = dict(os.environ, GIT_AUTHOR_NAME="t", GIT_AUTHOR_EMAIL="t@example.com", GIT_COMMITTER_NAME="t", GIT_COMMITTER_EMAIL="t@example.com",
                        GIT_CONFIG_GLOBAL="/dev/null", GIT_CONFIG_SYSTEM="/dev/null")
        self.git("init", "-q", "-b", "main")

    def git(self, *args):
        subprocess.run(["git", "-C", str(self.repo), *args], check=True, capture_output=True, text=True, env=self.env)

    def write(self, name, text="x\n"):
        path = self.repo / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(text)

    def commit(self, message):
        self.git("add", "-A")
        self.git("commit", "-q", "-m", message)


class ChangedPathsTest(GitCase):
    def test_committed_uncommitted_untracked_and_deleted_files_but_not_ignored_ones(self):
        self.write(".gitignore", "ignored.log\n")
        self.write("kept.py")
        self.write("edited.py")
        self.write("removed.py")
        self.write("main_only.txt")
        self.commit("base")
        self.git("checkout", "-q", "-b", "feature")
        self.write("committed/new.java")
        self.write("renamed_from.txt")
        self.commit("on the branch")
        self.write("edited.py", "changed\n")
        (self.repo / "removed.py").unlink()
        self.write("untracked.sh")
        self.write("ignored.log")
        self.write("deep/untracked/file.md")
        self.write("staged.py")
        self.git("add", "staged.py")
        self.assertEqual(testplan.changed_paths("main", repo=self.repo),
                         ["committed/new.java", "deep/untracked/file.md", "edited.py", "removed.py", "renamed_from.txt", "staged.py", "untracked.sh"])

    def test_changes_made_on_main_after_the_branch_point_are_not_ours(self):
        self.write("a.txt")
        self.commit("base")
        self.git("checkout", "-q", "-b", "feature")
        self.write("ours.txt")
        self.commit("ours")
        self.git("checkout", "-q", "main")
        self.write("theirs.txt")
        self.commit("theirs")
        self.git("checkout", "-q", "feature")
        self.assertEqual(testplan.changed_paths("main", repo=self.repo), ["ours.txt"])

    def test_a_clean_checkout_has_no_changes(self):
        self.write("a.txt")
        self.commit("base")
        self.assertEqual(testplan.changed_paths("main", repo=self.repo), [])

    def test_a_rename_lists_both_paths(self):
        self.write("old.py")
        self.commit("base")
        self.git("checkout", "-q", "-b", "feature")
        self.git("mv", "old.py", "new.py")
        self.commit("rename")
        self.assertEqual(testplan.changed_paths("main", repo=self.repo), ["new.py", "old.py"])

    def test_an_unknown_base_is_an_error_not_an_empty_plan(self):
        self.write("a.txt")
        self.commit("base")
        with self.assertRaises(testplan.PlanError):
            testplan.changed_paths("origin/main", repo=self.repo)


class TreeCleanTest(GitCase):
    """_tree_clean: what owed asks about the checkout being planned. Tracked edits (staged or not) and untracked files that git does not
    ignore make it dirty; an ignored file does not; a directory that is not a repository is unknown."""

    def setUp(self):
        super().setUp()
        self.write(".gitignore", "ignored.log\n")
        self.write("tracked.py")
        self.commit("base")

    def test_a_committed_checkout_is_clean_and_an_ignored_file_does_not_change_that(self):
        self.assertIs(testplan._tree_clean(self.repo), True)
        self.write("ignored.log")
        self.assertIs(testplan._tree_clean(self.repo), True)

    def test_clean_pass_then_edit_is_owed_again(self):
        head = testplan._head(self.repo)
        plan = {"device": [entry()]}
        passed = [row(commit=head)]
        self.assertEqual(testplan.owed(plan, passed, head, None, testplan._tree_clean(self.repo)), [])
        self.write("tracked.py", "edited\n")
        self.assertIs(testplan._tree_clean(self.repo), False)
        self.assertEqual(len(testplan.owed(plan, passed, head, None, testplan._tree_clean(self.repo))), 1)

    def test_a_staged_change_is_dirty(self):
        self.write("tracked.py", "edited\n")
        self.git("add", "tracked.py")
        self.assertIs(testplan._tree_clean(self.repo), False)

    def test_an_untracked_input_is_dirty_and_owes_the_test(self):
        head = testplan._head(self.repo)
        self.write("new_source.java")
        self.assertIs(testplan._tree_clean(self.repo), False)
        self.assertEqual(len(testplan.owed({"device": [entry()]}, [row(commit=head)], head, None, testplan._tree_clean(self.repo))), 1)

    def test_a_directory_that_is_not_a_repository_is_unknown(self):
        outside = pathlib.Path(tempfile.mkdtemp(prefix="testplan-nogit-"))
        self.addCleanup(shutil.rmtree, outside, ignore_errors=True)
        with mock.patch.dict(os.environ, {"GIT_CEILING_DIRECTORIES": str(outside.parent)}):
            self.assertIsNone(testplan._tree_clean(outside))

    # The ledger's own cleanliness (the `dirty` of the row a runner writes) follows the same rule.

    def test_the_ledger_marks_untracked_and_edited_checkouts_dirty(self):
        head = testplan._head(self.repo)
        self.assertEqual(results_ledger.git_state(self.repo), (head, False))
        self.write("ignored.log")
        self.assertEqual(results_ledger.git_state(self.repo), (head, False), "an ignored file is not an input")
        self.write("new_source.java")
        self.assertEqual(results_ledger.git_state(self.repo), (head, True), "an untracked input makes the run dirty")
        (self.repo / "new_source.java").unlink()
        self.write("tracked.py", "edited\n")
        self.assertEqual(results_ledger.git_state(self.repo), (head, True))

    def test_the_ledger_has_no_state_outside_git(self):
        outside = pathlib.Path(tempfile.mkdtemp(prefix="testplan-nogit-"))
        self.addCleanup(shutil.rmtree, outside, ignore_errors=True)
        with mock.patch.dict(os.environ, {"GIT_CEILING_DIRECTORIES": str(outside.parent)}):
            self.assertEqual(results_ledger.git_state(outside), (None, None))


class CommandLineTest(GitCase):
    def run_main(self, *argv):
        out, err = io.StringIO(), io.StringIO()
        with contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
            code = testplan.main(list(argv))
        return code, out.getvalue(), err.getvalue()

    def test_json_plan_for_given_paths(self):
        code, out, _ = self.run_main("--path", "lab/android-auth-lab/src/AcpBroker.java", "--json")
        self.assertEqual(code, 0)
        data = json.loads(out)
        self.assertEqual(set(data), {"rules", "ws", "device", "unmatched", "paths"})

    def test_text_plan_names_the_commands(self):
        code, out, _ = self.run_main("--path", "lab/android-auth-lab/src/AcpBroker.java")
        self.assertEqual(code, 0)
        self.assertIn("acp_suite.py --backend app --harness claude", out)
        self.assertIn("scripts/wscheck --changed", out)

    def test_docs_only_text_plan(self):
        code, out, _ = self.run_main("--path", "docs/TESTING.md")
        self.assertEqual(code, 0)
        self.assertIn("[ws] nothing", out)
        self.assertIn("Device: nothing", out)

    def test_all_for_an_unknown_path(self):
        _, out, _ = self.run_main("--path", "mystery.bin")
        self.assertIn("[ws] all: scripts/wscheck --all", out)

    def test_owed_exit_codes_follow_the_ledger(self):
        ledger = self.repo / "ledger.jsonl"
        with mock.patch.object(testplan, "_head", return_value="abc"), mock.patch.object(testplan, "_tree_clean", return_value=True):
            ledger.write_text("")
            code, out, _ = self.run_main("owed", "--path", "lab/android-auth-lab/src/AcpBroker.java", "--ledger", str(ledger))
            self.assertEqual(code, 1)
            self.assertIn("Owed (1)", out)
            ledger.write_text("".join(json.dumps(row("acp_suite", task=task)) + "\n" for task in ("cancel", "restart_mid_turn")) + "torn line\n")
            code, out, _ = self.run_main("owed", "--path", "lab/android-auth-lab/src/AcpBroker.java", "--ledger", str(ledger))
            self.assertEqual(code, 0)
            self.assertIn("Nothing owed", out)

    def test_a_dirty_or_unknown_checkout_does_not_reuse_the_commits_rows(self):
        ledger = self.repo / "ledger.jsonl"
        ledger.write_text("".join(json.dumps(row("acp_suite", task=task)) + "\n" for task in ("cancel", "restart_mid_turn")))
        for clean, text in ((False, "has uncommitted or untracked changes"), (None, "cannot be checked")):
            with self.subTest(clean=clean), mock.patch.object(testplan, "_head", return_value="abc"), \
                    mock.patch.object(testplan, "_tree_clean", return_value=clean):
                code, out, err = self.run_main("owed", "--path", "lab/android-auth-lab/src/AcpBroker.java", "--ledger", str(ledger))
                self.assertEqual(code, 1)
                self.assertIn("Owed (1)", out)
                self.assertIn(text, err)

    def test_a_manual_entry_alone_does_not_fail_the_exit_code(self):
        ledger = self.repo / "ledger.jsonl"
        ledger.write_text("")
        with mock.patch.object(testplan, "_head", return_value="abc"), mock.patch.object(testplan, "_tree_clean", return_value=True):
            code, out, _ = self.run_main("owed", "--path", "lab/android-auth-lab/src/DotenvResidue.java", "--ledger", str(ledger))
            self.assertEqual(code, 1, "the canary cell is not manual")
            ledger.write_text(json.dumps(row()) + "\n")
            code, out, _ = self.run_main("owed", "--path", "lab/android-auth-lab/src/DotenvResidue.java", "--ledger", str(ledger))
            self.assertEqual(code, 0)
            code, out, _ = self.run_main("owed", "--path", "docs/TESTING.md", "--release", "--ledger", str(ledger))
        self.assertEqual(code, 0, "the release list is all manual entries")
        self.assertIn("confirm by hand", out)

    def test_an_unknown_base_exits_two(self):
        self.write("a.txt")
        self.commit("base")
        with mock.patch.object(testplan, "REPO", self.repo):
            code, _, err = self.run_main("--base", "origin/nope")
        self.assertEqual(code, 2)
        self.assertIn("plan:", err)

    def test_the_wrapper_script_runs(self):
        done = subprocess.run([str(REPO / "scripts" / "plan"), "--path", "docs/TESTING.md", "--json"], capture_output=True, text=True, timeout=60)
        self.assertEqual(done.returncode, 0, done.stderr)
        self.assertEqual(json.loads(done.stdout)["ws"], [])
        self.assertTrue(os.access(REPO / "scripts" / "plan", os.X_OK))


if __name__ == "__main__":
    unittest.main()
