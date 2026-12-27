"""The phone's live view of the agent's browser page, on the workstation with no Android classes (docs/BROWSER.md "Live view and taking the page over"):
src/AcpBrowserPace.java (refresh cadence and back-off, the picture's height, where a touch lands on a letterboxed picture, what a
drag scrolls and how often it may send, the line that says who has the page, text cut to the host's limit) and the four browser routes of src/AcpLink.java over a
stub transport, run by tests/AcpBrowserCheck.java. Not covered, on purpose: the view's drawing and thread (src/AcpBrowserView.java), which phone_client_test.py's
acp_browser_live and acp_browser_takeover scenarios drive on a device or an emulator.

    python3 -m unittest lab/android-auth-lab/tests/test_acp_browser.py -v

Needs JDK 17 (JAVA_HOME, mise's temurin-17 or PATH); skipped without it.
"""
import pathlib
import re
import sys
import unittest

sys.path.insert(0, str(pathlib.Path(__file__).resolve().parent))
import acp_client_runner as runner  # noqa: E402

RUN = runner.Run("AcpBrowserCheck")
setUpModule = RUN.setup
AcpBrowserTest = RUN.test_class("AcpBrowserTest", __name__, 28)

SRC = runner.LAB / "src"


class TypedTextIsNeverLogged(unittest.TestCase):
    """The text of an input goes from the box into one request (AcpBrowserView): no log call may be added to the view or to the rules it uses (docs/BROWSER.md: never logged, stored or put in an event)."""

    def test_no_log_call_in_the_view_or_its_rules(self):
        for name in ("AcpBrowserView", "AcpBrowserPace"):
            source = (SRC / f"{name}.java").read_text(encoding="utf-8")
            self.assertEqual(re.findall(r"\bLog\.\w+\(|System\.(?:out|err)|printStackTrace", source), [], name)


if __name__ == "__main__":
    unittest.main()
