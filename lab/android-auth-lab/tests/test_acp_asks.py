"""The asks flag of the phone client and of the app's broker on the workstation: src/AcpAsks.java (the classifier and the text of a running turn),
src/AcpAsksLog.java (the shadow review's taps), and the asks branch of src/AcpBoard.java (docs/ACP.md section 8A), run by tests/AcpAsksCheck.java with no
Android classes. It checks the shared cases that agentd's classifier is run through too (lab/client/tests/acp_asks_cases.json), the labelled corpus as
content-free feature vectors (lab/client/tests/acp_asks_corpus_vectors.json), the shadow mode (a flag moves nothing), the board with the promotion switch
flipped inside the test, the order inside Needs you, the taps and what they keep. The end of a turn in the app's broker is in test_acp_broker.py
(AsksTest). Not covered, on purpose: the screens (the row menu and the sub-lane label are drawn by BoardViews and AcpBoardActivity, on the emulator).

    python3 -m unittest discover -s lab/android-auth-lab/tests -p 'test_acp_asks.py' -v

Needs JDK 17 (JAVA_HOME, mise's temurin-17 or PATH); skipped without it.
"""
import pathlib
import sys
import unittest  # noqa: F401

HERE = pathlib.Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))
import acp_client_runner as runner  # noqa: E402

CLIENT_TESTS = HERE.parent.parent / "client" / "tests"
RUN = runner.Run("AcpAsksCheck", args=(CLIENT_TESTS / "acp_asks_cases.json", CLIENT_TESTS / "acp_asks_corpus_vectors.json"))
setUpModule = RUN.setup
AcpAsksTest = RUN.test_class("AcpAsksTest", __name__, 18)

if __name__ == "__main__":
    unittest.main()
