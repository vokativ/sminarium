"""The phone's board of ACP sessions on the workstation: src/AcpBoard.java (docs/ACP.md section 8), run by tests/AcpBoardCheck.java with no
Android classes. It checks the group and reason of a session for every row of the rule table, which rows are unseen and the time they show, the order
inside each group, the relative time and the clock skew, and the board row of the one-shot task (src/TaskRecord.java) in each of its states. Not covered,
on purpose: the words of a row (AcpWording, test_wording.py) and the screen.

    python3 -m unittest discover -s lab/android-auth-lab/tests -v

Needs JDK 17 (JAVA_HOME, mise's temurin-17 or PATH); skipped without it.
"""
import sys
import pathlib
import unittest  # noqa: F401

sys.path.insert(0, str(pathlib.Path(__file__).resolve().parent))
import acp_client_runner as runner  # noqa: E402

RUN = runner.Run("AcpBoardCheck")
setUpModule = RUN.setup
AcpBoardTest = RUN.test_class("AcpBoardTest", __name__, 19)

if __name__ == "__main__":
    unittest.main()
