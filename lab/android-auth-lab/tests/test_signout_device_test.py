"""signout_device_test.py on the workstation, without a device: it can only ever address the test-only fixture app (D74, Q3), its paths are the
app's own credential paths, and its port is the fixture's. Evidence label: [ws]."""
import ast
import pathlib
import re
import sys
import unittest

HERE = pathlib.Path(__file__).resolve().parent
LAB = HERE.parent
sys.path.insert(0, str(LAB))
import signout_device_test as device  # noqa: E402


class SignOutDeviceTestRules(unittest.TestCase):
    def test_the_fixture_package_and_port_match_the_app_and_the_build(self):
        server = (LAB / "src" / "JobServer.java").read_text()
        self.assertIn(f'FIXTURE_PACKAGE = "{device.FIXTURE}"', server)
        self.assertIn(f"FIXTURE_PORT = {device.PORT};", server)
        self.assertIn(f'FIXTURE_PACKAGE = "{device.FIXTURE}"', (LAB / "build.py").read_text())
        self.assertNotEqual(device.PORT, int(re.search(r"static final int PORT = (\d+);", server).group(1)))

    def test_the_credential_paths_are_the_vaults(self):
        vault = (LAB / "src" / "Vault.java").read_text()
        for harness, paths in device.CREDENTIAL.items():
            declared = re.search(r'CREDENTIALS\.put\("' + harness + r'", Arrays\.asList\(([^;]*)\)\);', vault, re.S).group(1)
            self.assertEqual(re.findall(r'"([^"]+)"', declared), paths, harness)

    def test_every_device_call_names_only_the_fixture(self):
        tree = ast.parse((LAB / "signout_device_test.py").read_text())
        run_as = [node for node in ast.walk(tree) if isinstance(node, ast.Call) and getattr(node.func, "id", None) == "adb"
                  and node.args and isinstance(node.args[0], ast.Constant) and node.args[0].value == "exec-out"]
        for call in run_as:
            self.assertEqual(ast.unparse(call.args[2]), "FIXTURE")
        source = (LAB / "signout_device_test.py").read_text()
        self.assertNotIn('uninstall", REAL', source)
        self.assertIn('adb("uninstall", FIXTURE', source)
        for line in source.splitlines():  # the real package appears only as the class prefix of the fixture's component name
            if "REAL" in line and "REAL =" not in line:
                self.assertIn("{FIXTURE}/{REAL}.AuthLabActivity", line)


if __name__ == "__main__":
    unittest.main()
