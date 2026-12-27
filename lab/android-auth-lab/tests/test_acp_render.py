"""What the phone's screens show of an agent's text and files, on the workstation with no Android classes: Markdown (src/AcpMarkdown.java: blocks,
fenced code with an unclosed fence while streaming, lists, tables, inline markup, unclosed and escaped markers, snake_case), line diffs (AcpDiff: context
windows, gap lines, counts, the 1500-line fallback) and the work directory's tar (AcpTar over tars built in memory by tests/AcpRenderCheck.java:
names, sizes, offsets, text or binary, a dropped connection, GNU long names, pax records, directories, corrupt sizes). Not covered, on purpose: how
the screen draws the spans.

    python3 -m unittest discover -s lab/android-auth-lab/tests -v

Needs JDK 17 (JAVA_HOME, mise's temurin-17 or PATH); skipped without it.
"""
import sys
import pathlib
import unittest  # noqa: F401

sys.path.insert(0, str(pathlib.Path(__file__).resolve().parent))
import acp_client_runner as runner  # noqa: E402

RUN = runner.Run("AcpRenderCheck")
setUpModule = RUN.setup
AcpRenderTest = RUN.test_class("AcpRenderTest", __name__, 29)

if __name__ == "__main__":
    unittest.main()
