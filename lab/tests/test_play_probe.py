"""lab/android-play-probe without an SDK, a device or a download: the manifests build.py writes, the padding, the pins, the package guard,
and run_probe.py's refusal of the tablet. Run: python3 -m unittest lab/tests/test_play_probe.py"""
import importlib.util
import io
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest
from unittest import mock

PROBE = Path(__file__).resolve().parents[1] / "android-play-probe"
sys.path.insert(0, str(PROBE))


def load(name):
    spec = importlib.util.spec_from_file_location("play_probe_" + name, PROBE / f"{name}.py")
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


build = load("build")
run_probe = load("run_probe")


class ManifestTest(unittest.TestCase):
    def test_every_module_has_a_title_and_a_program_name_the_app_knows(self):
        self.assertEqual(set(build.TITLES), set(build.MODULES))
        java = (PROBE / "src/lab/pbaprobe/ProbeActivity.java").read_text()
        for module in build.MODULES:
            self.assertIn(f'"lib{module}_exec.so"', java)
            self.assertIn(f'name="module_title_{module}"', build.strings_xml())

    def test_install_time_module_is_removable_and_fused_on_demand_ones_are_not(self):
        installtime = build.module_manifest("a.b", "installtime")
        self.assertIn('<dist:install-time><dist:removable dist:value="true"/></dist:install-time>', installtime)
        self.assertIn('<dist:fusing dist:include="true"/>', installtime)
        core = build.module_manifest("a.b", "core")
        self.assertIn("<dist:on-demand></dist:on-demand>", core)
        self.assertNotIn("removable", core)
        self.assertIn('<dist:fusing dist:include="false"/>', core)
        for text in (installtime, core):
            self.assertIn('android:extractNativeLibs="true"', text)
            self.assertIn('package="a.b"', text)

    def test_base_manifest_carries_the_package_and_extracts_natives(self):
        text = build.base_manifest("org.example.probe")
        self.assertIn('package="org.example.probe"', text)
        self.assertIn('android:extractNativeLibs="true"', text)
        self.assertIn("SplitCompatApplication", text)
        self.assertIn("PlayCoreDialogWrapperActivity", text)

    def test_bundle_config_keeps_native_libraries_compressed(self):
        self.assertIs(build.BUNDLE_CONFIG["optimizations"]["uncompressNativeLibraries"]["enabled"], False)

    def test_padding_is_reproducible_and_sized_in_decimal_megabytes(self):
        self.assertEqual(build.padding("core", 1), build.padding("core", 1))
        self.assertNotEqual(build.padding("core", 1), build.padding("agenta", 1))
        self.assertEqual(len(build.padding("core", 2)), 2_000_000)

    def test_every_padded_module_has_its_own_asset_path(self):
        paths = [build.pad_path(name) for name, (_, pad) in build.MODULES.items() if pad]
        self.assertEqual(len(paths), len(set(paths)))

    def test_play_sizes_put_two_modules_of_one_request_over_the_consent_line(self):
        sizes = {name: pad for name, (_, pad) in build.MODULES.items()}
        self.assertGreater(sizes["core"], 150)
        self.assertGreater(sizes["agenta"], 150)
        self.assertLess(sizes["agentb"], 150)
        self.assertLess(sizes["agentc"], 150)
        self.assertGreater(sizes["agentd"], 150)


class PinTest(unittest.TestCase):
    def test_a_file_with_the_wrong_digest_is_refused(self):
        with tempfile.TemporaryDirectory() as folder, mock.patch.object(build, "CACHE", Path(folder)):
            (Path(folder) / build.PINS["core-common"][0]).write_bytes(b"not the pinned file")
            with self.assertRaises(SystemExit) as caught:
                build.pinned("core-common")
            self.assertIn("differs from the pin", str(caught.exception))

    def test_a_missing_file_without_fetch_names_the_url(self):
        with tempfile.TemporaryDirectory() as folder, mock.patch.object(build, "CACHE", Path(folder)):
            with self.assertRaises(SystemExit) as caught:
                build.pinned("bundletool")
            self.assertIn("--fetch", str(caught.exception))


class GuardTest(unittest.TestCase):
    def test_default_package_is_one_that_play_refuses(self):
        self.assertTrue(build.PACKAGE.startswith("com.example."))

    def test_lab_packages_are_refused(self):
        with mock.patch.object(sys, "argv", ["build.py", "--package", "com.vokativ.phoneagent.authlab"]), \
                mock.patch.object(build, "build") as real_build, mock.patch("sys.stderr", io.StringIO()):
            with self.assertRaises(SystemExit):
                build.main()
            real_build.assert_not_called()

    def test_run_probe_refuses_the_tablet_and_a_missing_serial(self):
        for serial in ("", run_probe.TABLET):
            with mock.patch.dict(os.environ, {"ANDROID_SERIAL": serial}), \
                    mock.patch.object(sys, "argv", ["run_probe.py", "--mode", "play", "--output", "/nonexistent/x.jsonl"]), \
                    mock.patch.object(run_probe, "run") as adb:
                with self.assertRaises(SystemExit) as caught:
                    run_probe.main()
                self.assertIn("never the tablet", str(caught.exception))
                adb.assert_not_called()

    def test_local_mode_needs_an_emulator(self):
        with mock.patch.dict(os.environ, {"ANDROID_SERIAL": "R5CT00000"}), \
                mock.patch.object(sys, "argv", ["run_probe.py", "--mode", "local", "--output", "/nonexistent/x.jsonl"]), \
                mock.patch.object(run_probe, "run") as adb:
            with self.assertRaises(SystemExit) as caught:
                run_probe.main()
            self.assertIn("emulator", str(caught.exception))
            adb.assert_not_called()

    real_run = staticmethod(subprocess.run)

    @staticmethod
    def fake_adb(props):
        """Stands in for subprocess.run: `adb -s S shell SCRIPT` runs SCRIPT in a local sh whose getprop answers from `props` and whose
        am/pm/cat/mkdir only record that an action ran. Returns (fake, actions)."""
        actions = []

        def fake(command, **kwargs):
            assert command[1:4] == ["-s", command[2], "shell"] and len(command) == 5, command   # one shell per action
            prelude = "getprop() { case \"$1\" in " + " ".join(
                f"{key}) echo {value!r};;" for key, value in props.items()) + " *) echo;; esac; }\n"
            prelude += "am() { echo \"am $*\" >>$LOG; }; pm() { echo \"pm $*\" >>$LOG; }; cat() { echo cat >>$LOG; }; chmod() { :; }\n"
            with tempfile.NamedTemporaryFile("r") as log:
                done = GuardTest.real_run(["sh", "-c", prelude + command[4]], capture_output=True, text=True,
                                          stdin=subprocess.DEVNULL, env={**os.environ, "LOG": log.name})
                actions.extend(log.read().splitlines())
            text = kwargs.get("text")
            return subprocess.CompletedProcess(command, done.returncode, done.stdout if text else done.stdout.encode(), done.stderr)
        return fake, actions

    def checked(self, props, serial="emulator-5680", mode="local"):
        fake, actions = self.fake_adb(props)
        patcher = mock.patch.object(run_probe.subprocess, "run", side_effect=fake)
        patcher.start()
        self.addCleanup(patcher.stop)
        self.addCleanup(setattr, run_probe, "GUARD", None)
        return run_probe.check_device(serial, mode), actions

    def test_the_tablet_under_another_transport_name_is_refused_by_its_hardware_serial(self):
        with self.assertRaises(SystemExit) as caught:
            self.checked({"ro.serialno": run_probe.TABLET}, "192.168.1.20:41234", "play")
        self.assertIn("tablet", str(caught.exception))

    def test_a_device_without_a_readable_hardware_serial_is_refused(self):
        with self.assertRaises(SystemExit) as caught:
            self.checked({}, "adb-XYZ._adb-tls-connect._tcp", "play")
        self.assertIn("cannot read", str(caught.exception))

    def test_local_mode_refuses_a_non_emulator_behind_an_emulator_name(self):
        with self.assertRaises(SystemExit) as caught:
            self.checked({"ro.serialno": "SPARE123"})
        self.assertIn("not an emulator", str(caught.exception))

    def test_an_emulator_that_is_not_a_pba_avd_is_refused(self):
        with self.assertRaises(SystemExit) as caught:
            self.checked({"ro.serialno": "EMU1", "ro.kernel.qemu": "1", "ro.boot.qemu.avd_name": "Pixel_10_Pro_Fold"}, "emulator-5554", "play")
        self.assertIn("not a pba- AVD", str(caught.exception))

    def test_a_matching_device_runs_the_action_in_the_same_shell_as_the_check(self):
        props = {"ro.serialno": "EMU1", "ro.kernel.qemu": "1", "ro.boot.qemu.avd_name": "pba-playprobe"}
        _, actions = self.checked(props)
        run_probe.start("a.b", "c.D", step="x")
        run_probe.put(__file__, "/dev/null")
        run_probe.run("pm install-commit 1")
        self.assertEqual([a.split()[0] for a in actions], ["am", "cat", "pm"])

    def test_every_action_aborts_before_acting_when_another_device_answers(self):
        props = {"ro.serialno": "EMU1", "ro.kernel.qemu": "1", "ro.boot.qemu.avd_name": "pba-playprobe"}
        _, actions = self.checked(props)
        # the adb server restarts and the same serial now reaches the tablet, a spare device, or another AVD with the same guest serial
        for change in ({"ro.serialno": run_probe.TABLET}, {"ro.serialno": "OTHER9"}, {"ro.boot.qemu.avd_name": "Pixel_10_Pro_Fold"}):
            props.update(change)
            for action in (lambda: run_probe.start("a.b", "c.D"), lambda: run_probe.shell("pm", "path", "a.b"),
                           lambda: run_probe.put(__file__, "/dev/null"), lambda: run_probe.run("pm install-commit 1")):
                with self.assertRaises(SystemExit) as caught:
                    action()
                self.assertIn("nothing was done", str(caught.exception))
            props.update({"ro.serialno": "EMU1", "ro.boot.qemu.avd_name": "pba-playprobe"})
        self.assertEqual(actions, [])

    def test_the_runner_has_no_host_side_adb_install_push_or_pull(self):
        source = (PROBE / "run_probe.py").read_text()
        for word in ('"push"', '"pull"', '"install"', '"install-multiple"', '"-t"'):
            self.assertNotIn(word, source)
        self.assertEqual(source.count("[str(ADB)"), 2)   # the start-up property read and the one guarded run()

    def test_the_launcher_takes_no_commands(self):
        manifest = build.base_manifest("a.b")
        self.assertIn('android:name="lab.pbaprobe.Driver"', manifest)
        self.assertIn('android:permission="android.permission.DUMP"', manifest)
        java = (PROBE / "src/lab/pbaprobe/ProbeActivity.java").read_text()
        self.assertIn('DRIVER = "lab.pbaprobe.Driver"', java)
        self.assertEqual(run_probe.DRIVER, "lab.pbaprobe.Driver")


if __name__ == "__main__":
    unittest.main()
