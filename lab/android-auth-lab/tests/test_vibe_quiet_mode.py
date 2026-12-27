"""Mistral Vibe's wide permission, the middle mode (#147 review; owner, 21 November 2026: option C, D71): the agent profile HarnessLaunch writes into
$VIBE_HOME/agents is valid TOML and keeps Vibe's own workdir boundary while it auto-runs tools. The profile is read from the Java source
(HarnessLaunch.vibeQuietAgent) the way the app builds it; Vibe itself is not run here (its runtime is arm64)."""
import pathlib
import re
import tomllib
import unittest

PACKAGE = "com.vokativ.phoneagent.authlab"
SRC = pathlib.Path(__file__).resolve().parent.parent / "src" / "HarnessLaunch.java"


def profile():
    body = re.search(r"static String vibeQuietAgent\(String packageName\) \{(.*?)\n    \}", SRC.read_text(encoding="utf-8"), re.S).group(1)
    body = body.replace('" + packageName + "', PACKAGE)   # the application id of the install (HarnessLaunch.Platform.packageName)
    names = {m.group(1): m.group(2).replace('\\"', '"') for m in re.finditer(r'String (\w+) = "(.*?)";', body)}
    text = "".join(names[m.group(2)] if m.group(2) else m.group(1).replace("\\n", "\n").replace('\\"', '"')
                   for m in re.finditer(r'"((?:[^"\\]|\\.)*)"|\b(' + "|".join(names) + r')\b', body.split("return", 1)[1]))
    return tomllib.loads(text)


class QuietProfileTest(unittest.TestCase):
    def test_it_keeps_the_boundary_and_never_bypasses(self):
        p = profile()
        self.assertEqual("deny", p["outside_workdir"], "outside the task folder is refused, not asked")
        self.assertNotIn("bypass_tool_permissions", p, "auto-approve's bypass is exactly what this mode avoids")
        self.assertNotEqual("yolo", p["safety"], "a yolo profile is switched off where auto-approve is disabled")

    def test_benign_tools_run_without_a_prompt(self):
        p = profile()
        for tool in ("bash", "read_file", "grep", "write_file", "edit"):
            self.assertEqual("always", p["tools"][tool]["permission"], tool)

    def test_only_program_folders_are_granted_outside_the_task(self):
        grants = profile()["tools"]["bash"]["allowlist"]
        self.assertIn("/usr/*", grants, "ls /usr/bin (the owner's first prompt) needs no prompt")
        self.assertEqual(["/usr/*", "/system/*", "/bin/*"], grants, "the shell gets read-only system folders only, never the app's writable toolset tree")
        for grant in profile()["tools"]["read_file"]["allowlist"]:
            self.assertTrue(grant.endswith("/usr/*") or grant in ("/system/*", "/bin/*"), grant)
            self.assertTrue(grant.startswith("/"), "a path grant must be absolute: " + grant)
            self.assertNotIn("harness", grant, "never another agent's home")


if __name__ == "__main__":
    unittest.main()
