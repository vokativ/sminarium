"""Release build rules (docs/RELEASE_BUILD.md; RELEASE_PLAN.md items 1 and 2): `lab/android-lab-common/release_build.py`.

Pins down, on the workstation:
- the real lab manifest FAILS the release lint (debuggable, six activities exported through DUMP) and the release manifest made from it
  passes, with the launcher as the only exported component and every component still present;
- deliberately broken release manifests (the mutants: an exported activity, service, receiver, provider, alias, a second launcher, a
  debuggable flag, a DUMP "protection", a normal-level permission, an implicit export through an intent filter) each FAIL;
- the same lint on the compiled manifest of a real APK (aapt2) gives the same answers as on the source;
- the applicationIds are frozen: the manifests and the build scripts' constants match `FROZEN_PACKAGES`, and a changed one fails;
- the release key rules: `lab-debug.keystore`, the public password `android`, a copy of the lab key under another name and password, a
  keystore inside the repository and a missing file are refused; a fresh key passes; a signed APK whose signer is the lab key is refused.
The key and APK parts need a JDK and the Android SDK build-tools (they skip, saying why, when those are missing).
"""
import argparse
import contextlib
import importlib.util
import io
import json
import os
import re
import shutil
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

LAB = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(LAB / "android-lab-common"))
import release_build as rb  # noqa: E402

AUTH_MANIFEST = LAB / "android-auth-lab" / "AndroidManifest.xml"
TOOLS_MANIFEST = LAB / "android-tools-lab" / "AndroidManifest.xml"
SDK = Path.home() / "Android/Sdk"
LAUNCHER = "com.vokativ.phoneagent.authlab.FirstRunActivity"


def java_home():
    home = os.environ.get("JAVA_HOME")
    if home and (Path(home) / "bin/keytool").is_file():
        return Path(home)
    found = shutil.which("keytool")
    if found:
        return Path(os.path.realpath(found)).parent.parent
    mise = sorted((Path.home() / ".local/share/mise/installs/java").glob("temurin-17*/bin/keytool"))
    return mise[-1].parent.parent if mise else None


def sdk_tool(name):
    found = sorted((SDK / "build-tools").glob(f"*/{name}"))
    return found[-1] if found else None


def android_jar():
    jar = SDK / "platforms/android-36/android.jar"
    return jar if jar.is_file() else None


def lab_text():
    return AUTH_MANIFEST.read_text(encoding="utf-8")


def release_text():
    return rb.release_manifest_text(lab_text())


def problems(text):
    return rb.lint(rb.parse_manifest_xml(text))


def mutate(text, old, new):
    assert old in text, f"the mutant needs {old!r} in the manifest"
    return text.replace(old, new, 1)


class ManifestRules(unittest.TestCase):
    def test_the_lab_manifest_fails_the_release_lint(self):
        found = problems(lab_text())
        self.assertTrue(any("debuggable" in p for p in found), found)
        exported = {p.split()[1] for p in found if "is exported" in p}
        self.assertEqual({n.rsplit(".", 1)[1] for n in exported},
                         {"AuthLabActivity", "PhoneActivity", "AcpBoardActivity", "AcpSessionActivity", "HostActivity", "HostSettingsActivity",
                          "AwayActivity"}, found)

    def test_the_release_manifest_passes_and_exports_only_the_launcher(self):
        manifest = rb.parse_manifest_xml(release_text())
        self.assertEqual(rb.lint(manifest), [])
        self.assertEqual([(t, n, p) for t, n, p in rb.exported_components(manifest)], [("activity", LAUNCHER, None)])
        self.assertNotIn("debuggable", release_text())
        self.assertNotIn("android.permission.DUMP", release_text())

    def test_the_release_manifest_keeps_every_component_and_permission(self):
        lab, release = rb.parse_manifest_xml(lab_text()), rb.parse_manifest_xml(release_text())
        self.assertEqual([c[:2] for c in rb.components(lab)], [c[:2] for c in rb.components(release)])
        permissions = lambda m: sorted(e.attributes["name"] for e in m.findall("uses-permission"))  # noqa: E731
        self.assertEqual(permissions(lab), permissions(release))
        self.assertEqual(lab.attributes, release.attributes)

    def test_the_lab_manifest_text_is_not_changed_by_making_the_release_one(self):
        before = lab_text()
        release_text()
        self.assertEqual(lab_text(), before)
        self.assertIn('android:debuggable="true"', before)
        self.assertEqual(before.count('android:permission="android.permission.DUMP"'), 7)

    def test_the_tools_lab_and_probe_manifests_have_no_release_mode(self):
        # They stay lab-only: the lint rejects them as they are, and no build script offers --release for them.
        for path in (TOOLS_MANIFEST, *(LAB / n / "AndroidManifest.xml" for n in ("android-omp-probe", "android-pi-node-probe"))):
            self.assertTrue(problems(path.read_text(encoding="utf-8")), path)
        for name in ("android-tools-lab", "android-omp-probe", "android-pi-node-probe"):
            self.assertNotIn("--release", (LAB / name / "build.py").read_text(encoding="utf-8"), name)


class Mutants(unittest.TestCase):
    """Each of these is a release manifest somebody could produce by accident; each must fail, naming the component."""

    def assert_fails(self, text, *words):
        found = problems(text)
        self.assertTrue(found, "the mutant passed the release lint")
        for word in words:
            self.assertTrue(any(word in p for p in found), (word, found))

    def test_a_task_activity_exported_without_a_permission(self):
        self.assert_fails(mutate(release_text(), 'android:name=".TaskActivity" android:exported="false"',
                                 'android:name=".TaskActivity" android:exported="true"'), "TaskActivity", "no permission")

    def test_an_activity_the_lab_guards_with_dump_but_released_that_way(self):
        text = mutate(release_text(), 'android:name=".AcpSessionActivity" android:exported="false"',
                      'android:name=".AcpSessionActivity" android:exported="true" android:permission="android.permission.DUMP"')
        self.assert_fails(text, "AcpSessionActivity", "DUMP")

    def test_the_debuggable_flag(self):
        self.assert_fails(mutate(release_text(), "<application ", '<application android:debuggable="true" '), "debuggable")

    def test_test_only(self):
        self.assert_fails(mutate(release_text(), "<application ", '<application android:testOnly="true" '), "testOnly")

    def test_an_exported_service(self):
        self.assert_fails(mutate(release_text(), 'android:name=".AgentService" android:exported="false"',
                                 'android:name=".AgentService" android:exported="true"'), "service", "AgentService")

    def test_an_exported_receiver(self):
        self.assert_fails(mutate(release_text(), 'android:name=".BootReceiver" android:exported="false"',
                                 'android:name=".BootReceiver" android:exported="true"'), "receiver", "BootReceiver")

    def test_an_implicit_export_through_an_intent_filter(self):
        # No android:exported at all: Android exports a component that has an intent filter.
        self.assert_fails(mutate(release_text(), 'android:name=".BootReceiver" android:exported="false"', 'android:name=".BootReceiver"'),
                          "BootReceiver")

    def test_an_exported_provider(self):
        text = mutate(release_text(), "</application>", '<provider android:name=".Files" android:exported="true" android:authorities="x.y" /></application>')
        self.assert_fails(text, "provider", "Files")

    def test_an_exported_activity_alias(self):
        text = mutate(release_text(), "</application>", '<activity-alias android:name=".Alias" android:targetActivity=".TaskActivity" android:exported="true" /></application>')
        self.assert_fails(text, "activity-alias", "Alias")

    def test_a_second_launcher_entry(self):
        text = mutate(release_text(), 'android:name=".ScanActivity" android:exported="false" android:windowSoftInputMode="adjustResize|stateHidden" />',
                      'android:name=".ScanActivity" android:exported="true"><intent-filter><action android:name="android.intent.action.MAIN" />'
                      '<category android:name="android.intent.category.LAUNCHER" /></intent-filter></activity>')
        self.assert_fails(text, "ScanActivity")

    def test_the_launcher_with_one_more_intent_filter(self):
        text = mutate(release_text(), "</activity>\n        <activity android:name=\".LicencesActivity\"",
                      '<intent-filter><action android:name="android.intent.action.VIEW" /></intent-filter></activity>\n        <activity android:name=".LicencesActivity"')
        self.assert_fails(text, "FirstRunActivity")

    def test_the_launcher_with_a_platform_permission_is_not_on_the_allowlist_form(self):
        text = mutate(release_text(), 'android:name=".FirstRunActivity" android:exported="true"',
                      'android:name=".FirstRunActivity" android:exported="true" android:permission="android.permission.DUMP"')
        self.assert_fails(text, "FirstRunActivity")

    def test_a_resource_reference_as_the_exported_value_fails_closed(self):
        self.assert_fails(mutate(release_text(), 'android:name=".TaskActivity" android:exported="false"',
                                 'android:name=".TaskActivity" android:exported="@bool/maybe"'), "TaskActivity")

    def test_a_custom_normal_level_permission_does_not_protect(self):
        text = mutate(release_text(), "<application ", '<permission android:name="x.y.START" android:protectionLevel="normal" /><application ')
        text = mutate(text, 'android:name=".TaskActivity" android:exported="false"',
                      'android:name=".TaskActivity" android:exported="true" android:permission="x.y.START"')
        self.assert_fails(text, "TaskActivity", "not protectionLevel=signature")

    def test_a_permission_the_manifest_does_not_declare_does_not_protect(self):
        text = mutate(release_text(), 'android:name=".TaskActivity" android:exported="false"',
                      'android:name=".TaskActivity" android:exported="true" android:permission="x.y.START"')
        self.assert_fails(text, "TaskActivity", "does not declare")

    def test_signature_or_privileged_is_not_plain_signature(self):
        text = mutate(release_text(), "<application ", '<permission android:name="x.y.START" android:protectionLevel="signature|privileged" /><application ')
        text = mutate(text, 'android:name=".TaskActivity" android:exported="false"',
                      'android:name=".TaskActivity" android:exported="true" android:permission="x.y.START"')
        self.assert_fails(text, "TaskActivity")

    SIGNATURE = '<permission android:name="x.y.SIG" android:protectionLevel="signature" />'

    def provider(self, attributes="", inside=""):
        text = mutate(release_text(), "<application ", self.SIGNATURE + "<application ")
        return mutate(text, "</application>", f'<provider android:name=".Files" android:authorities="x.y" android:exported="true" {attributes}>{inside}</provider></application>')

    def test_a_provider_with_a_signature_permission_but_a_platform_read_permission_fails(self):
        self.assert_fails(self.provider('android:permission="x.y.SIG" android:readPermission="android.permission.INTERNET"'), "provider", "Files")

    def test_a_provider_with_a_platform_write_permission_fails(self):
        self.assert_fails(self.provider('android:permission="x.y.SIG" android:writePermission="android.permission.INTERNET"'), "Files")

    def test_a_provider_path_permission_that_is_not_signature_fails(self):
        for attribute in ("permission", "readPermission", "writePermission"):
            self.assert_fails(self.provider('android:permission="x.y.SIG"', f'<path-permission android:pathPrefix="/a" android:{attribute}="android.permission.INTERNET" />'), "Files")

    def test_a_provider_that_grants_uri_permissions_fails(self):
        self.assert_fails(self.provider('android:permission="x.y.SIG"', '<grant-uri-permission android:pathPrefix="/a" />'), "grants URI")
        self.assert_fails(self.provider('android:permission="x.y.SIG" android:grantUriPermissions="true"'), "grants URI")

    def test_a_provider_with_only_a_read_permission_leaves_writes_open(self):
        self.assert_fails(self.provider('android:readPermission="x.y.SIG"'), "write access has no permission")

    def test_a_provider_with_only_a_write_permission_leaves_reads_open(self):
        self.assert_fails(self.provider('android:writePermission="x.y.SIG"'), "read access has no permission")

    def test_a_signature_path_permission_alone_leaves_other_paths_open(self):
        self.assert_fails(self.provider("", '<path-permission android:pathPrefix="/a" android:permission="x.y.SIG" />'), "no permission")

    def test_read_and_write_permissions_together_pass_and_permission_covers_both(self):
        self.assertEqual(problems(self.provider('android:readPermission="x.y.SIG" android:writePermission="x.y.SIG"')), [])
        self.assertEqual(problems(self.provider('android:permission="x.y.SIG"')), [])
        self.assert_fails(self.provider('android:permission="x.y.SIG" android:writePermission="android.permission.INTERNET"'), "write permission")

    def test_an_exported_provider_with_no_permission_at_all_fails_and_all_signature_passes(self):
        self.assert_fails(self.provider(), "no permission")
        self.assertEqual(problems(self.provider('android:permission="x.y.SIG" android:readPermission="x.y.SIG" android:writePermission="x.y.SIG"',
                                                '<path-permission android:pathPrefix="/a" android:readPermission="x.y.SIG" />')), [])

    def test_a_signature_permission_does_protect(self):
        text = mutate(release_text(), "<application ", '<permission android:name="x.y.START" android:protectionLevel="signature" /><application ')
        text = mutate(text, 'android:name=".TaskActivity" android:exported="false"',
                      'android:name=".TaskActivity" android:exported="true" android:permission="x.y.START"')
        self.assertEqual(problems(text), [])

    def test_check_manifest_or_raise_raises_with_every_problem(self):
        text = mutate(mutate(release_text(), "<application ", '<application android:debuggable="true" '),
                      'android:name=".TaskActivity" android:exported="false"', 'android:name=".TaskActivity" android:exported="true"')
        with self.assertRaises(rb.ReleaseError) as caught:
            rb.check_manifest_or_raise(rb.parse_manifest_xml(text), "authlab")
        self.assertIn("debuggable", str(caught.exception))
        self.assertIn("TaskActivity", str(caught.exception))


class XmlTreeParser(unittest.TestCase):
    """What `aapt2 dump xmltree` prints (indentation, attribute forms) reads back to the same components."""
    SAMPLE = """N: android=http://schemas.android.com/apk/res/android (line=2)
  E: manifest (line=2)
    A: package="a.b" (Raw: "a.b")
      E: permission (line=3)
        A: http://schemas.android.com/apk/res/android:name(0x01010003)="a.b.P" (Raw: "a.b.P")
        A: http://schemas.android.com/apk/res/android:protectionLevel(0x01010009)=0x00000002
      E: application (line=5)
        A: http://schemas.android.com/apk/res/android:debuggable(0x0101000f)=false
          E: activity (line=6)
            A: http://schemas.android.com/apk/res/android:name(0x01010003)=".Main" (Raw: ".Main")
            A: http://schemas.android.com/apk/res/android:exported(0x01010010)=true
              E: intent-filter (line=7)
                  E: action (line=8)
                    A: http://schemas.android.com/apk/res/android:name(0x01010003)="android.intent.action.MAIN" (Raw: "android.intent.action.MAIN")
                  E: category (line=9)
                    A: http://schemas.android.com/apk/res/android:name(0x01010003)="android.intent.category.LAUNCHER" (Raw: "android.intent.category.LAUNCHER")
          E: service (line=11)
            A: http://schemas.android.com/apk/res/android:name(0x01010003)="a.b.S" (Raw: "a.b.S")
            A: http://schemas.android.com/apk/res/android:exported(0x01010010)=true
            A: http://schemas.android.com/apk/res/android:permission(0x01010006)="a.b.P" (Raw: "a.b.P")
"""

    def test_reads_components_permissions_and_numeric_protection(self):
        manifest = rb.parse_xmltree(self.SAMPLE)
        self.assertEqual(manifest.attributes["package"], "a.b")
        self.assertEqual([(c[0], c[1], c[2], c[3]) for c in rb.components(manifest)],
                         [("activity", "a.b.Main", True, None), ("service", "a.b.S", True, "a.b.P")])
        self.assertEqual(rb.lint(manifest, allowed_launchers={"a.b.Main"}), [])   # a.b.P is protectionLevel 2 = signature
        self.assertTrue(rb.lint(manifest, allowed_launchers=set()))                # the launcher is not on the list

    def test_a_debuggable_true_in_the_compiled_manifest_fails(self):
        self.assertTrue(any("debuggable" in p for p in rb.lint(rb.parse_xmltree(self.SAMPLE.replace("debuggable(0x0101000f)=false", "debuggable(0x0101000f)=true")),
                                                              allowed_launchers={"a.b.Main"})))


class CapturedXmlTree(unittest.TestCase):
    """Captured afresh on 25 November 2026 (PR #177: the outputs viewer, text and PDF activities and the outputs provider) from a real PhoneLab release APK,
    never edited by hand.

    APK SHA-256: 21306559846b76c5877c6bb5ac9377bfa323d33cc0531893f135d7bc5b693f06.
    Build: --release --stream outputs-rel, throwaway release key, run-20261124T180403Z-ebaf4759cf07.
    Tool: build-tools/36.0.0/aapt2, version "Android Asset Packaging Tool (aapt) 2.20-13193326".
    Command: aapt2 dump xmltree <auth-lab-release.apk> --file AndroidManifest.xml.
    Regenerate the whole file from a real APK after a manifest change; do not edit a captured token.
    """
    FIXTURE = Path(__file__).resolve().parent / "fixtures" / "release_manifest_xmltree.txt"

    def test_the_captured_output_reads_like_the_source_and_passes(self):
        text = self.FIXTURE.read_text(encoding="utf-8")
        manifest = rb.parse_xmltree(text)
        self.assertEqual(rb.components(manifest), rb.components(rb.parse_manifest_xml(release_text())))
        self.assertEqual(rb.lint(manifest), [])

    def test_aapt2_prints_exported_only_as_true_or_false(self):
        tokens = set(re.findall(r"exported\(0x[0-9a-f]+\)=(\S+)", self.FIXTURE.read_text(encoding="utf-8")))
        self.assertEqual(tokens, {"true", "false"})

    def test_a_flipped_exported_value_in_the_captured_output_fails(self):
        text = self.FIXTURE.read_text(encoding="utf-8")
        needle = '.TaskActivity" (Raw: ".TaskActivity")\n            A: http://schemas.android.com/apk/res/android:exported(0x01010010)=false'
        self.assertIn(needle, text)
        self.assertTrue(rb.lint(rb.parse_xmltree(text.replace(needle, needle[:-5] + "true"))))


@unittest.skipUnless(sdk_tool("aapt2") and android_jar(), "needs the Android SDK build-tools and platform 36")
class CompiledManifest(unittest.TestCase):
    """The same rules on the manifest inside a real APK, which is what ships."""

    def apk(self, text, name="a.apk"):
        folder = Path(tempfile.mkdtemp(prefix="relbuild-apk-"))
        self.addCleanup(shutil.rmtree, folder, True)
        manifest = folder / "AndroidManifest.xml"
        manifest.write_text(text, encoding="utf-8")
        # the manifest names @mipmap/ic_launcher, so the app's res/ is compiled and linked in, as build.py does
        compiled = folder / "res.zip"
        subprocess.run([str(sdk_tool("aapt2")), "compile", "--dir", str(Path(__file__).resolve().parent.parent / "android-auth-lab" / "res"), "-o", str(compiled)],
                       check=True, capture_output=True)
        subprocess.run([str(sdk_tool("aapt2")), "link", "--manifest", str(manifest), "-I", str(android_jar()), "--min-sdk-version", "30",
                        "--target-sdk-version", "36", "-o", str(folder / name), str(compiled)], check=True, capture_output=True)
        return folder / name

    def test_the_compiled_lab_manifest_fails_and_the_compiled_release_manifest_passes(self):
        aapt2 = sdk_tool("aapt2")
        with self.assertRaises(rb.ReleaseError) as caught:
            rb.check_apk(aapt2, self.apk(lab_text()))
        self.assertIn("debuggable", str(caught.exception))
        facts = rb.check_apk(aapt2, self.apk(release_text()))
        self.assertEqual(facts["package"], "com.vokativ.phoneagent.authlab")
        self.assertFalse(facts["debuggable"])
        self.assertEqual(facts["exported"], [{"kind": "activity", "name": LAUNCHER, "permission": None}])

    def test_the_compiled_manifest_reads_like_the_source(self):
        for text in (lab_text(), release_text()):
            self.assertEqual(rb.components(rb.dump_apk_manifest(sdk_tool("aapt2"), self.apk(text))), rb.components(rb.parse_manifest_xml(text)))

    def test_an_exported_mutant_fails_the_apk_check(self):
        mutant = mutate(release_text(), 'android:name=".TaskActivity" android:exported="false"', 'android:name=".TaskActivity" android:exported="true"')
        with self.assertRaises(rb.ReleaseError) as caught:
            rb.check_apk(sdk_tool("aapt2"), self.apk(mutant))
        self.assertIn("TaskActivity", str(caught.exception))

    def test_the_command_line_exits_1_on_the_mutant_and_0_on_the_release_manifest(self):
        mutant = self.apk(mutate(release_text(), 'android:name=".TaskActivity" android:exported="false"',
                                 'android:name=".TaskActivity" android:exported="true"'), "mutant.apk")
        good = self.apk(release_text(), "good.apk")
        with contextlib.redirect_stderr(io.StringIO()) as err, contextlib.redirect_stdout(io.StringIO()):
            self.assertEqual(rb.main(["check-apk", "--apk", str(mutant), "--sdk", str(SDK)]), 1)
        self.assertIn("TaskActivity", err.getvalue())
        with contextlib.redirect_stdout(io.StringIO()) as out:
            self.assertEqual(rb.main(["check-apk", "--apk", str(good), "--sdk", str(SDK)]), 0)
        self.assertFalse(json.loads(out.getvalue())["debuggable"])

    def test_a_changed_package_name_fails_the_apk_check(self):
        renamed = release_text().replace('package="com.vokativ.phoneagent.authlab"', 'package="com.vokativ.phoneagent.other"')
        with self.assertRaises(rb.ReleaseError) as caught:
            rb.check_apk(sdk_tool("aapt2"), self.apk(renamed))
        self.assertIn("frozen", str(caught.exception))


class PublicName(unittest.TestCase):
    """A release or Play build shows the public name Sminarium (D99); the package names stay (owner, 12 December 2026, D106)."""

    def play_text(self):
        spec = importlib.util.spec_from_file_location("play_build_for_name", LAB / "android-auth-lab" / "play_build.py")
        module = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(module)
        return module.manifest_for(release_text(), rb.FROZEN_PACKAGES["play"], True)

    def test_the_public_name_is_written_out(self):
        self.assertEqual(rb.PUBLIC_NAME, "Sminarium")

    def test_the_release_and_play_manifests_carry_it(self):
        rb.check_manifest_or_raise(rb.parse_manifest_xml(release_text()), "authlab")
        play = rb.parse_manifest_xml(self.play_text())
        rb.check_label(play)
        self.assertEqual(play.attributes.get("package"), "com.vulcanusholdings.phoneisenough")

    def test_another_or_missing_label_fails(self):
        for old, new in (('android:label="Sminarium"', 'android:label="PhoneLab"'), ('android:label="Sminarium"', 'android:label="@string/app_name"'),
                         ('android:label="Sminarium" ', '')):
            with self.subTest(new=new), self.assertRaises(rb.ReleaseError) as caught:
                rb.check_manifest_or_raise(rb.parse_manifest_xml(mutate(release_text(), old, new)), "authlab")
            self.assertIn("Sminarium", str(caught.exception))

    LAUNCHER_ENTRY = 'android:name=".FirstRunActivity"'
    MUTANTS = {"no namespace": ('android:label="Sminarium"', 'label="Sminarium"'),
               "launcher label": (LAUNCHER_ENTRY, LAUNCHER_ENTRY + ' android:label="PhoneLab"'),
               # fix check 1 of PR #216: a plain label next to the Android one must not mask it
               "masked application label": ('android:label="Sminarium"', 'android:label="PhoneLab" label="Sminarium"'),
               "masked launcher label": (LAUNCHER_ENTRY, LAUNCHER_ENTRY + ' android:label="PhoneLab" label="Sminarium"'),
               # review of PR #220: the launcher shows the matching intent filter's own label first
               "launcher filter label": ('<intent-filter>\n                <action android:name="android.intent.action.MAIN"',
                                         '<intent-filter android:label="PhoneLab">\n                <action android:name="android.intent.action.MAIN"')}

    def test_an_unqualified_label_or_a_launcher_label_that_overrides_it_fails(self):
        """Review of PR #216: Android reads only android:label, and the launcher shows the entry's own label first."""
        for name, (old, new) in self.MUTANTS.items():
            with self.subTest(name), self.assertRaises(rb.ReleaseError):
                rb.check_manifest_or_raise(rb.parse_manifest_xml(mutate(release_text(), old, new)), "authlab")
        for extra in (' android:label="Sminarium"', ' label="PhoneLab"'):   # the same name, or a plain label Android ignores
            rb.check_manifest_or_raise(rb.parse_manifest_xml(mutate(release_text(), self.LAUNCHER_ENTRY, self.LAUNCHER_ENTRY + extra)), "authlab")

    @unittest.skipUnless(sdk_tool("aapt2") and android_jar(), "needs the Android SDK build-tools and platform 36")
    def test_the_compiled_apk_reports_the_name_and_a_renamed_one_fails(self):
        compiled = CompiledManifest()
        compiled.addCleanup = self.addCleanup
        self.assertEqual(rb.check_apk(sdk_tool("aapt2"), compiled.apk(release_text()))["label"], "Sminarium")
        mutants = {"renamed": ('android:label="Sminarium"', 'android:label="PhoneLab"'), **self.MUTANTS}
        for name, (old, new) in mutants.items():
            with self.subTest(name), self.assertRaises(rb.ReleaseError):
                rb.check_apk(sdk_tool("aapt2"), compiled.apk(mutate(release_text(), old, new), name.replace(" ", "-") + ".apk"))


class FrozenPackages(unittest.TestCase):
    def test_the_manifests_carry_the_frozen_application_ids(self):
        # The values are written out here on purpose: changing the applicationId must change this file too, in a visible diff.
        self.assertEqual(rb.FROZEN_PACKAGES, {"authlab": "com.vokativ.phoneagent.authlab", "toolslab": "com.vokativ.phoneagent.toolslab",
                                              "play": "com.vulcanusholdings.phoneisenough"})
        for path, key in ((AUTH_MANIFEST, "authlab"), (TOOLS_MANIFEST, "toolslab")):
            rb.check_package(rb.parse_manifest_xml(path.read_text(encoding="utf-8")), key)

    def test_the_build_scripts_use_the_frozen_constants_and_call_the_guard(self):
        for name, key in (("android-auth-lab", "authlab"), ("android-tools-lab", "toolslab")):
            source = (LAB / name / "build.py").read_text(encoding="utf-8")
            self.assertEqual(re.search(r'^PACKAGE = "([^"]+)"', source, re.M).group(1), rb.FROZEN_PACKAGES[key], name)
            self.assertIn(f'release_build.require_frozen_package("{key}", PACKAGE,', source, name)

    def test_a_changed_manifest_package_fails(self):
        with self.assertRaises(rb.ReleaseError) as caught:
            rb.check_package(rb.parse_manifest_xml(mutate(lab_text(), 'package="com.vokativ.phoneagent.authlab"', 'package="com.vokativ.phoneagent.authlab2"')), "authlab")
        self.assertIn("frozen", str(caught.exception))

    def test_a_changed_script_constant_or_manifest_file_fails_every_build_mode(self):
        with tempfile.TemporaryDirectory() as tmp:
            changed = Path(tmp) / "AndroidManifest.xml"
            changed.write_text(mutate(lab_text(), 'package="com.vokativ.phoneagent.authlab"', 'package="x.y"'), encoding="utf-8")
            with self.assertRaises(rb.ReleaseError):
                rb.require_frozen_package("authlab", "com.vokativ.phoneagent.authlab", changed)
        with self.assertRaises(rb.ReleaseError):
            rb.require_frozen_package("authlab", "com.vokativ.phoneagent.authlab2", AUTH_MANIFEST)
        rb.require_frozen_package("authlab", "com.vokativ.phoneagent.authlab", AUTH_MANIFEST)


def load_build(name):
    spec = importlib.util.spec_from_file_location("release_test_" + name.replace("-", "_"), LAB / name / "build.py")
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


class BuildScripts(unittest.TestCase):
    def test_both_build_functions_refuse_a_changed_package_before_doing_anything(self):
        for name in ("android-auth-lab", "android-tools-lab"):
            module = load_build(name)
            with mock.patch.object(module, "PACKAGE", "com.example.renamed"), self.assertRaises(rb.ReleaseError) as caught:
                module.build(argparse.Namespace())   # no other attribute is read: the guard is the first statement
            self.assertIn("frozen", str(caught.exception), name)

    def test_release_flag_needs_the_release_keystore_and_never_the_lab_build_path(self):
        module = load_build("android-auth-lab")
        for argv in (["--release-key-alias", "x"], ["--release"], ["--release-keystore", "/tmp/x.keystore"], ["--release", "--release-keystore", "/tmp/x", "--verify-only"]):
            with mock.patch.object(sys, "argv", ["build.py", *argv]), contextlib.redirect_stderr(io.StringIO()) as err, \
                    self.assertRaises(SystemExit) as caught:
                module.main()
            self.assertEqual(caught.exception.code, 2, argv)
            self.assertIn("--release", err.getvalue())

    def test_release_without_a_keystore_teaches_the_workflow(self):
        module = load_build("android-auth-lab")
        with mock.patch.object(sys, "argv", ["build.py", "--release"]), contextlib.redirect_stderr(io.StringIO()) as err, \
                self.assertRaises(SystemExit):
            module.main()
        for text in ("1Password", "Phone Agent release key", "outside the repository", "~/.config/phone-based-agent/release/release.keystore",
                     "--release-keystore <path>", rb.PASSWORD_VARIABLE, "private-artifacts/release-key/store-password.txt"):
            self.assertIn(text, err.getvalue())


@unittest.skipUnless(java_home(), "needs a JDK (keytool)")
class SigningKeys(unittest.TestCase):
    PASSWORD = "a-real-release-password"

    def setUp(self):
        self.tmp = Path(os.path.realpath(tempfile.mkdtemp(prefix="relbuild-keys-")))
        self.addCleanup(shutil.rmtree, self.tmp, True)
        self.keytool = java_home() / "bin/keytool"
        self.env = {**os.environ, "JAVA_HOME": str(java_home()), "PATH": f"{java_home() / 'bin'}:{os.environ['PATH']}"}
        self.home = self.tmp / "home"
        (self.home / (rb.LAB_ROOT_PREFIX + "auth")).mkdir(parents=True)
        self.lab = self.home / (rb.LAB_ROOT_PREFIX + "auth") / rb.LAB_KEYSTORE_NAME
        subprocess.run([str(self.keytool), "-genkeypair", "-keystore", str(self.lab), "-storetype", "JKS", "-storepass", "android", "-keypass", "android",
                        "-alias", "auth-lab", "-keyalg", "RSA", "-keysize", "2048", "-validity", "3650", "-dname", "CN=Android Auth Lab", "-noprompt"],
                       check=True, capture_output=True, env=self.env)
        self.repository = self.tmp / "repository"
        self.repository.mkdir()

    def release_key(self, name="release.keystore"):
        path = self.tmp / "keys" / name
        return path, rb.new_keystore(path, self.keytool, password=self.PASSWORD, repository=self.repository, key_size=2048)

    def refuse(self, keystore, password):
        return rb.refuse_lab_key(keystore, password, self.keytool, rb.lab_keystores(self.home), self.env, repository=self.repository)

    def test_an_unreadable_lab_keystore_fails_closed_on_the_release_path(self):
        other = self.home / (rb.LAB_ROOT_PREFIX + "tools")
        other.mkdir()
        locked = other / rb.LAB_KEYSTORE_NAME
        shutil.copy(self.lab, locked)
        subprocess.run([str(self.keytool), "-storepasswd", "-keystore", str(locked), "-storepass", "android", "-new", "another-password-1"],
                       check=True, capture_output=True, env=self.env)
        path, _ = self.release_key()
        with self.assertRaises(rb.ReleaseError) as caught:
            self.refuse(path, self.PASSWORD)
        self.assertIn("cannot be opened", str(caught.exception))

    def test_a_lab_certificate_is_refused_from_the_pinned_digest_without_any_lab_keystore_on_disk(self):
        copy = self.tmp / "release.keystore"
        shutil.copy(self.lab, copy)
        subprocess.run([str(self.keytool), "-storepasswd", "-keystore", str(copy), "-storepass", "android", "-new", self.PASSWORD],
                       check=True, capture_output=True, env=self.env)
        digest = next(iter(rb.certificate_digests(self.keytool, copy, "PBA_T", {**self.env, "PBA_T": self.PASSWORD})))
        with mock.patch.dict(rb.PINNED_LAB_CERTIFICATES, {digest: "pinned test"}), self.assertRaises(rb.ReleaseError) as caught:
            rb.refuse_lab_key(copy, self.PASSWORD, self.keytool, [], self.env, repository=self.repository)
        self.assertIn("same certificate", str(caught.exception))

    def test_the_real_auth_lab_certificate_is_pinned(self):
        self.assertIn("db73dbb3608240e8c0e3727be8d4e1d960150c1bcd30e26ea757905a6c786964", rb.PINNED_LAB_CERTIFICATES)

    def test_a_short_release_password_is_refused_by_the_build_check_too(self):
        path, _ = self.release_key()
        with self.assertRaises(rb.ReleaseError) as caught:
            self.refuse(path, "short-pw")
        self.assertIn("shorter", str(caught.exception))

    def test_new_keystore_runs_keytool_under_a_private_umask(self):
        seen = []
        real = rb._generate

        def spy(*args):
            current = os.umask(0)
            os.umask(current)
            seen.append(current)
            return real(*args)
        old = os.umask(0o022)
        try:
            with mock.patch.object(rb, "_generate", spy):
                path, _ = self.release_key("umask.keystore")
        finally:
            os.umask(old)
        self.assertEqual(seen, [0o077])
        self.assertEqual(path.stat().st_mode & 0o777, 0o600)

    def test_the_lab_keystores_are_found(self):
        self.assertEqual(rb.lab_keystores(self.home), [self.lab])

    def test_the_lab_keystore_itself_is_refused(self):
        with self.assertRaises(rb.ReleaseError) as caught:
            self.refuse(self.lab, self.PASSWORD)
        self.assertIn("lab keystore", str(caught.exception))

    def test_a_link_to_the_lab_keystore_under_another_name_is_refused(self):
        link = self.tmp / "release.keystore"
        link.symlink_to(self.lab)
        with self.assertRaises(rb.ReleaseError):
            self.refuse(link, self.PASSWORD)

    def test_the_public_lab_password_is_refused(self):
        path, _ = self.release_key()
        with self.assertRaises(rb.ReleaseError) as caught:
            self.refuse(path, "android")
        self.assertIn("public lab password", str(caught.exception))
        with self.assertRaises(rb.ReleaseError):
            self.refuse(path, "")

    def test_a_copy_of_the_lab_key_under_another_name_and_password_is_refused(self):
        copy = self.tmp / "release.keystore"
        shutil.copy(self.lab, copy)
        subprocess.run([str(self.keytool), "-storepasswd", "-keystore", str(copy), "-storepass", "android", "-new", self.PASSWORD],
                       check=True, capture_output=True, env=self.env)
        with self.assertRaises(rb.ReleaseError) as caught:
            self.refuse(copy, self.PASSWORD)
        self.assertIn("same certificate", str(caught.exception))

    def test_a_keystore_inside_the_repository_is_refused(self):
        path, _ = self.release_key()
        inside = self.repository / "release.keystore"
        shutil.copy(path, inside)
        with self.assertRaises(rb.ReleaseError) as caught:
            self.refuse(inside, self.PASSWORD)
        self.assertIn("inside the repository", str(caught.exception))

    def test_a_missing_keystore_and_a_wrong_password_are_refused(self):
        with self.assertRaises(rb.ReleaseError):
            self.refuse(self.tmp / "nope.keystore", self.PASSWORD)
        path, _ = self.release_key()
        with self.assertRaises(rb.ReleaseError):
            self.refuse(path, "not-the-password-at-all")

    def test_a_missing_keystore_points_at_1password(self):
        with self.assertRaises(rb.ReleaseError) as caught:
            self.refuse(self.tmp / "nope.keystore", self.PASSWORD)
        message = str(caught.exception)
        for text in ("not found", "1Password", "Phone Agent release key", "outside the repository", "--release-keystore <path>"):
            self.assertIn(text, message)

    def test_a_wrong_password_points_at_1password_and_prints_no_password(self):
        path, _ = self.release_key()
        wrong = "not-the-password-at-all"
        with self.assertRaises(rb.ReleaseError) as caught:
            self.refuse(path, wrong)
        message = str(caught.exception)
        self.assertIn("did not unlock the keystore", message)
        self.assertIn("damaged / not a keystore", message)
        self.assertIn("restore the keystore file from 1Password again", message)
        self.assertIn("1Password", message)
        self.assertIn("Phone Agent release key", message)
        self.assertIn(rb.PASSWORD_VARIABLE, message)
        self.assertNotIn(wrong, message)
        self.assertNotIn(self.PASSWORD, message)

    def test_an_unset_password_hands_over_the_one_liner_only_when_the_local_copy_exists(self):
        path, _ = self.release_key()
        with self.assertRaises(rb.ReleaseError) as caught:   # no local copy in the (temporary) repository
            self.refuse(path, "")
        message = str(caught.exception)
        self.assertIn("paste the password from 1Password (item 'Phone Agent release key')", message)
        self.assertNotIn("cat ", message)
        local = self.repository / rb.LOCAL_PASSWORD_COPY
        local.parent.mkdir(parents=True)
        local.write_text("secret-content-never-shown\n")
        with self.assertRaises(rb.ReleaseError) as caught:
            self.refuse(path, "")
        message = str(caught.exception)
        self.assertIn("from the repository root run: export", message)
        self.assertIn('export PBA_RELEASE_STORE_PASSWORD="$(cat private-artifacts/release-key/store-password.txt)"', message)
        self.assertIn("the source of truth is 1Password (item 'Phone Agent release key')", message)
        self.assertNotIn("secret-content-never-shown", message)

    def test_a_fresh_release_key_passes_and_returns_its_certificate(self):
        path, digest = self.release_key()
        self.assertEqual(self.refuse(path, self.PASSWORD), {digest})
        self.assertEqual(oct(path.stat().st_mode & 0o777), "0o600")

    def test_new_keystore_never_overwrites_and_refuses_weak_or_lab_choices(self):
        path, _ = self.release_key()
        before = path.read_bytes()
        for kw in ({"keystore": path, "password": self.PASSWORD},                                    # exists
                   {"keystore": self.tmp / "keys" / "b.keystore", "password": "android"},            # the public password
                   {"keystore": self.tmp / "keys" / "b.keystore", "password": "short"},              # too short
                   {"keystore": self.tmp / "keys" / rb.LAB_KEYSTORE_NAME, "password": self.PASSWORD},  # the lab name
                   {"keystore": self.repository / "x" / "b.keystore", "password": self.PASSWORD}):   # inside the repository
            with self.assertRaises(rb.ReleaseError, msg=str(kw)):
                rb.new_keystore(kw["keystore"], self.keytool, password=kw["password"], repository=self.repository)
        self.assertEqual(path.read_bytes(), before)

    @unittest.skipUnless(sdk_tool("apksigner") and sdk_tool("aapt2") and android_jar(), "needs the Android SDK build-tools and platform 36")
    def test_a_signed_apk_whose_signer_is_the_lab_key_is_refused(self):
        apk = self.tmp / "a.apk"
        manifest = self.tmp / "AndroidManifest.xml"
        manifest.write_text(release_text(), encoding="utf-8")
        compiled = self.tmp / "res.zip"
        subprocess.run([str(sdk_tool("aapt2")), "compile", "--dir", str(Path(__file__).resolve().parent.parent / "android-auth-lab" / "res"), "-o", str(compiled)],
                       check=True, capture_output=True)
        subprocess.run([str(sdk_tool("aapt2")), "link", "--manifest", str(manifest), "-I", str(android_jar()), "--min-sdk-version", "30",
                        "--target-sdk-version", "36", "-o", str(apk), str(compiled)], check=True, capture_output=True)
        release, digest = self.release_key()

        def sign(keystore, alias, password):
            signed = self.tmp / f"signed-{alias}.apk"
            subprocess.run([str(sdk_tool("apksigner")), "sign", "--ks", str(keystore), "--ks-key-alias", alias, "--ks-pass", "env:PBA_TEST_PASSWORD",
                            "--key-pass", "env:PBA_TEST_PASSWORD", "--v4-signing-enabled", "false", "--out", str(signed), str(apk)],
                           check=True, capture_output=True, env={**self.env, "PBA_TEST_PASSWORD": password})
            return signed
        lab_signed = sign(self.lab, "auth-lab", "android")
        with self.assertRaises(rb.ReleaseError) as caught:
            rb.refuse_lab_signed_apk(sdk_tool("apksigner"), lab_signed, self.keytool, rb.lab_keystores(self.home), self.env)
        self.assertIn("signed with the lab key", str(caught.exception))
        self.assertEqual(rb.refuse_lab_signed_apk(sdk_tool("apksigner"), sign(release, rb.DEFAULT_ALIAS, self.PASSWORD), self.keytool,
                                                  rb.lab_keystores(self.home), self.env), [digest])

    def test_every_signer_of_the_apk_is_checked(self):
        text = "Signer #1 certificate SHA-256 digest: " + "11" * 32 + "\nSigner #2 certificate SHA-256 digest: " + "22" * 32 + "\n"
        done = subprocess.CompletedProcess([], 0, stdout=text, stderr="")
        with mock.patch.object(rb.subprocess, "run", return_value=done):
            self.assertEqual(rb.apk_signer_digests("apksigner", "x.apk"), ["11" * 32, "22" * 32])
            with mock.patch.object(rb, "lab_certificates", return_value={"22" * 32: self.lab}), self.assertRaises(rb.ReleaseError):
                rb.refuse_lab_signed_apk("apksigner", "x.apk", self.keytool, [self.lab])


if __name__ == "__main__":
    unittest.main()
