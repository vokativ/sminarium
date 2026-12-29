"""The small pure parts of the phone's ACP client on the workstation, run by tests/AcpClientCoreCheck.java with no Android classes: reading frames
without casts that fail (src/AcpValues.java), the permission card's option order and weights (AcpPermission), elicitation forms and the checking of
their answers with the exact Java types they produce (AcpElicit), the risk of a mode on the real ids of docs/ACP.md section 13.1 (AcpModes), what
the phone keeps over an in-memory store (AcpRecords: client id, cursor, the pending create, a failed write, pruning, damaged text) and the backends a
device offers (AcpBackends). Not covered, on purpose: the words the screens say (AcpWording, test_wording.py).

    python3 -m unittest discover -s lab/android-auth-lab/tests -v

Needs JDK 17 (JAVA_HOME, mise's temurin-17 or PATH); skipped without it.
"""
import sys
import pathlib
import unittest  # noqa: F401

sys.path.insert(0, str(pathlib.Path(__file__).resolve().parent))
import acp_client_runner as runner  # noqa: E402

RUN = runner.Run("AcpClientCoreCheck")
setUpModule = RUN.setup
AcpClientCoreTest = RUN.test_class("AcpClientCoreTest", __name__, 58)


class ReportIntentWiringTest(unittest.TestCase):
    """The Java core check exercises the form body and the draft values; this pins how the screens use them.

    Workstation source check, not an Android runtime check (the emulator and device evidence is separate).
    """

    SRC = pathlib.Path(__file__).resolve().parent.parent / "src"

    def _method(self, file, signature):
        src = (self.SRC / file).read_text(encoding="utf-8")
        start = src.find(signature)
        self.assertGreater(start, 0, f"{signature} found in {file}")
        open_brace = src.find("{", start)
        self.assertGreater(open_brace, start)
        depth = 1
        i = open_brace + 1
        while depth > 0 and i < len(src):
            if src[i] == "{":
                depth += 1
            elif src[i] == "}":
                depth -= 1
            i += 1
        return src[start:i]

    def test_open_draft_passes_only_the_tested_draft_to_email(self):
        method = self._method("ReportSheet.java", "static void openDraft(")
        self.assertIn("AcpWording.reportDraft(sessionId, agent, System.currentTimeMillis(), reason, note)", method)
        self.assertIn("new Intent(draft.action, android.net.Uri.parse(draft.uri))", method)
        self.assertIn(".putExtra(Intent.EXTRA_EMAIL, new String[] {draft.to})", method)
        self.assertIn(".putExtra(Intent.EXTRA_SUBJECT, draft.subject)", method)
        self.assertIn(".putExtra(Intent.EXTRA_TEXT, draft.body)", method)
        self.assertEqual(method.count(".putExtra("), 3, "no attachments or other session data go into the intent")
        self.assertIn("activity.startActivity(mail)", method)
        self.assertNotIn("transcript", method)
        self.assertNotIn("message", method)

    def test_the_sheet_sends_only_the_tested_body_to_the_form_off_the_ui_thread(self):
        method = self._method("ReportSheet.java", "private void send(")
        self.assertIn("ReportForm.body(reason, note.getText().toString(), agent, sessionId, appVersion())", method)
        self.assertIn("ReportForm.send(ReportForm.URL, body, ReportForm.CONNECT_TIMEOUT_MS, ReportForm.READ_TIMEOUT_MS)", method)
        self.assertIn("new Thread(", method)
        self.assertLess(method.index("new Thread("), method.index("ReportForm.send("), "the POST runs on the worker thread")
        self.assertNotIn("dialog.dismiss();\n                        if (sent)", method)
        failed = method[method.index("} else {"):]
        self.assertIn("email.setVisibility(View.VISIBLE)", failed, "a failed send keeps the sheet and offers the email")
        self.assertNotIn("dismiss", failed, "a failed send never closes the sheet the user filled in")
        self.assertNotIn("setCancelable(false)", method, "the sheet can be left while the report is on its way")

    def test_both_screens_pass_only_the_agent_and_the_id(self):
        session = (self.SRC / "AcpSessionActivity.java").read_text(encoding="utf-8")
        self.assertIn('ReportSheet.show(AcpSessionActivity.this, snapshot == null ? null : AcpValues.str(snapshot, "harness"), id);', session)
        task = (self.SRC / "TaskActivity.java").read_text(encoding="utf-8")
        self.assertIn("ReportSheet.show(TaskActivity.this, askedHarness, jobId)", task)
        for name in ("AcpSessionActivity.java", "TaskActivity.java", "AcpSuperpowersSheet.java"):
            src = (self.SRC / name).read_text(encoding="utf-8")
            self.assertNotIn("reportDraft(", src, f"{name}: the draft is built only by ReportSheet's fallback")
            self.assertNotIn("ReportForm.", src, f"{name}: the form is used only through ReportSheet")

    def test_acp_views_sanitizes_agent_paths_in_accessibility_descriptions(self):
        views = (self.SRC / "AcpViews.java").read_text(encoding="utf-8")
        self.assertIn("AcpWording.toolSummary(kindWord, AcpWording.toolStatus(tool.status), plain(tool.title))", views)
        self.assertIn("AcpWording.diffSummary(shorten(content.path), counts[0], counts[1])", views)
        self.assertIn("AcpWording.planEntry(entry.status, text)", views)
        self.assertNotIn("AcpWording.toolSummary(kindWord, AcpWording.toolStatus(tool.status), tool.title)", views)
        self.assertNotIn("AcpWording.diffSummary(content.path,", views)
        self.assertNotIn("AcpWording.planEntry(entry.status, entry.content)", views)


if __name__ == "__main__":
    unittest.main()
