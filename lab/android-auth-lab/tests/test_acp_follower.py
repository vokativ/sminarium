"""The phone's follower of an ACP session's events and the link under it on the workstation: src/AcpFollower.java and src/AcpLink.java (docs/ACP.md
sections 4 to 7), run by tests/AcpFollowerCheck.java against a scripted host in memory, with no Android classes and no sockets. It checks the cursor
across a dropped or repeated answer, a gap, a hole, a bad cursor, a session that is gone, an unpaired phone, the growing wait between failures,
waking and stopping, and what the link sends (path per backend, Idempotency-Key, ?client=, not_controller, an answer that may have landed, boolean
options, the clamped wait). Not covered, on purpose: the pinned-TLS connection under it (test_phone_link.py) and the screens.

    python3 -m unittest discover -s lab/android-auth-lab/tests -v

Needs JDK 17 (JAVA_HOME, mise's temurin-17 or PATH); skipped without it.
"""
import sys
import pathlib
import unittest  # noqa: F401

sys.path.insert(0, str(pathlib.Path(__file__).resolve().parent))
import acp_client_runner as runner  # noqa: E402

RUN = runner.Run("AcpFollowerCheck")
setUpModule = RUN.setup
AcpFollowerTest = RUN.test_class("AcpFollowerTest", __name__, 32)

if __name__ == "__main__":
    unittest.main()
