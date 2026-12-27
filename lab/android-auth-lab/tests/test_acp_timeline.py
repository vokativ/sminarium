"""The phone's ACP session timeline on the workstation: src/AcpTimeline.java (docs/ACP.md section 5), run by tests/AcpTimelineCheck.java with no
Android classes. It checks how chunks merge (messageId, adjacency, epoch), tool calls merging by toolCallId, a replayed event changing
nothing, the transcript giving the same view as the raw events, plans per turn, pending requests and their reconciliation with a snapshot,
older pages in front, and the notes a turn's end leaves. Not covered, on purpose: how the screen draws any of it.

    python3 -m unittest discover -s lab/android-auth-lab/tests -v

Needs JDK 17 (JAVA_HOME, mise's temurin-17 or PATH); skipped without it.
"""
import sys
import pathlib
import unittest  # noqa: F401

sys.path.insert(0, str(pathlib.Path(__file__).resolve().parent))
import acp_client_runner as runner  # noqa: E402

RUN = runner.Run("AcpTimelineCheck")
setUpModule = RUN.setup
AcpTimelineTest = RUN.test_class("AcpTimelineTest", __name__, 43)

if __name__ == "__main__":
    unittest.main()
