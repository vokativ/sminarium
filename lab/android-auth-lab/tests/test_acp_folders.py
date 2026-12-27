"""The Files screen's folder view on the workstation: src/AcpFolders.java (the host's flat list as one folder at a time: folders first with recursive
counts, files newest first, breadcrumbs, type filters, task-wide name search with non-ASCII names, generated and cache folders kept out until shown),
src/AcpPointed.java (which listed files the agent pointed to in the turn's last message, and what changed this turn) and src/AcpFilesWording.java
(sizes, ages and the sentences of the empty states), run by tests/AcpFoldersCheck.java with no Android classes. Not covered, on purpose: how the
screen draws any of it (src/AcpFilesActivity.java, src/AcpChangedLine.java).

    python3 -m unittest discover -s lab/android-auth-lab/tests -v

Needs JDK 17 (JAVA_HOME, mise's temurin-17 or PATH); skipped without it.
"""
import pathlib
import re
import sys
import unittest

sys.path.insert(0, str(pathlib.Path(__file__).resolve().parent))
import acp_client_runner as runner  # noqa: E402

RUN = runner.Run("AcpFoldersCheck", extra=("AcpFolders", "AcpPointed", "AcpFilesWording", "AcpTransfer"))
setUpModule = RUN.setup
AcpFoldersTest = RUN.test_class("AcpFoldersTest", __name__, 40)


class NoiseFolders(unittest.TestCase):
    def test_the_phone_names_the_folders_the_host_keeps_out_of_its_list(self):
        """A link into one of them asks the host's list with the generated folders at once (AcpFolders.NOISE); the host's own list is AcpWorkFiles.NOISE."""
        def names(file, constant):
            text = (runner.LAB / "src" / file).read_text(encoding="utf-8")
            return set(re.findall(r'"([^"]+)"', re.search(constant + r".*?Arrays\.asList\(([^)]*)\)", text, re.S).group(1)))
        host = names("AcpWorkFiles.java", r"static final Set<String> NOISE")
        self.assertTrue(host, "the host's list was not found")
        self.assertEqual(names("AcpFolders.java", r"static final Set<String> NOISE"), host)

if __name__ == "__main__":
    unittest.main()
