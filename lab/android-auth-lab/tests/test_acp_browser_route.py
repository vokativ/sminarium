"""The live view of the agent's browser page and the user's turn at it (docs/BROWSER.md "Live view and taking the page over", 7 December 2026) on the app
backend, on the workstation: GET .../browser/frame and POST .../browser/hold, .../release and .../input through the broker (src/AcpBroker.java) and the job
server, over the fake host of tests/AcpServe.java (--browser MODE: pictures drawn on the JVM, a call log, a counter of the inputs it took). What this proves is the
broker's side: the routes, the control rules, the strict reading of an input, the snapshot's `browser`, the two events, and that no typed text reaches any file
under the host's root or its output. The real page (BrowserHost.live: a WebView on a device) is run by lab/android-auth-lab/browser_test.py; the door's allow-list
and its 404 on /vm are tests/PhoneAcpCheck.java and tests/AcpFilesCheck.java.

    python3 -m unittest lab/android-auth-lab/tests/test_acp_browser_route.py -v

Needs JDK 17 and the SDK's android-36 android.jar (as test_acp_broker.py) and python3 for the fake agent. No tablet, no harness, no network, no quota.
"""
import base64
import json
import os
import pathlib
import shutil
import struct
import sys
import time
import threading
import unittest

HERE = pathlib.Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))
import acp_testlib as lib  # noqa: E402
from acp_testlib import Server, cid, new_session  # noqa: E402

CLASSES = None
READY = bool(lib.BIN and lib.JAR)
CANARY = "CANARY-typed-7f3a91c2e5"


def setUpModule():
    global CLASSES
    if READY:
        CLASSES = lib.compile_classes()


def tearDownModule():
    if CLASSES:
        shutil.rmtree(CLASSES, ignore_errors=True)


def jpeg_size(data):
    """(width, height) from the first start-of-frame marker of a JPEG."""
    assert data[:2] == b"\xff\xd8", "not a JPEG"
    at = 2
    while at < len(data):
        assert data[at] == 0xFF, "marker expected"
        marker, length = data[at + 1], struct.unpack(">H", data[at + 2:at + 4])[0]
        if marker in (0xC0, 0xC1, 0xC2):
            height, width = struct.unpack(">HH", data[at + 5:at + 9])
            return width, height
        at += 2 + length
    raise AssertionError("no start of frame")


@unittest.skipUnless(READY, "needs JDK 17 and the SDK's android-36 android.jar")
class BrowserRouteTest(unittest.TestCase):
    A, B = cid("alice"), cid("bob")

    def serve(self, *args, page=False):
        """A server with the given AcpServe arguments, one session attached by A. page: the fake agent's page.html exists in its folder."""
        server = Server(CLASSES, args=Server.DEFAULT + args)
        self.addCleanup(server.close)
        handle = new_session(server)
        self.assertEqual(handle.attach(self.A, "Alice's phone")[0], 200)
        if page:
            self.write_page(handle)
        return server, handle

    @staticmethod
    def write_page(handle):
        work = pathlib.Path(handle.snapshot()["work_dir"])
        work.mkdir(parents=True, exist_ok=True)
        (work / "page.html").write_text("<p>hi</p>")

    def frame(self, server, handle, since=0, client=None):
        query = f"since={since}" + (f"&client={client}" if client else "")
        return server.get(handle.base + f"/browser/frame?{query}")

    def route(self, server, handle, name, body=None, client="default", raw=None):
        client = self.A if client == "default" else client
        query = f"?client={client}" if client else ""
        return server.post(handle.base + f"/browser/{name}{query}", body, raw=raw)

    def hold(self, server, handle, client=None, name="Alice's phone"):
        return self.route(server, handle, "hold", {"name": name}, client=client or self.A)

    def tap(self, server, handle, y, x=0.5, client=None, version=None):
        """A tap on the picture the phone has now: version None is the page's current one (from the snapshot, which asks the host nothing the call log would show)."""
        if version is None:
            version = handle.snapshot()["browser"]["version"]
        return self.route(server, handle, "input", {"type": "tap", "x": x, "y": y, "version": version}, client=client or self.A)

    @staticmethod
    def calls(server):
        log = server.dir / "browser-calls.log"
        return [json.loads(line) for line in log.read_text().splitlines()] if log.exists() else []

    @staticmethod
    def host_events(handle, kind):
        return [e["event"] for e in handle.all_events() if e["kind"] == "host" and e["event"]["type"] == kind]

    # --- the picture ---------------------------------------------------------------------------------------------------------------

    def test_a_frame_is_a_jpeg_of_the_size_it_says_and_the_same_version_is_unchanged(self):
        server, handle = self.serve("--browser", "always")
        status, body = self.frame(server, handle, 0)
        self.assertEqual(status, 200, body)
        self.assertEqual(body["mime"], "image/jpeg")
        jpeg = base64.b64decode(body["data"], validate=True)
        self.assertEqual(jpeg_size(jpeg), (body["width"], body["height"]))
        self.assertEqual((body["width"], body["height"], body["css_width"], body["css_height"]), (780, 1688, 390, 844))
        self.assertEqual((body["editable"], body["password"], body["state"]["state"]), (False, False, "idle"))
        self.assertIsInstance(body["url"], str)
        self.assertIsInstance(body["title"], str)
        self.assertNotIn("unchanged", body)
        status, same = self.frame(server, handle, body["version"])
        self.assertEqual(status, 200)
        self.assertEqual((same["version"], same["unchanged"], same["state"]["state"]), (body["version"], True, "idle"))
        self.assertNotIn("data", same)

    def test_since_is_required_and_a_whole_number_and_client_must_have_its_shape(self):
        server, handle = self.serve("--browser", "always")
        for query in ("", "since=", "since=abc", "since=-1", "since=1.5", "since=1e3", "since=0&client=short", "since=" + "9" * 19):
            status, body = server.get(handle.base + "/browser/frame" + ("?" + query if query else ""))
            self.assertEqual((status, body["code"]), (400, "bad_request"), query)
        self.assertEqual(self.frame(server, handle, 0, client=self.A)[0], 200)
        self.assertEqual(self.calls(server)[-1]["client"], self.A)

    def test_a_wrong_method_or_name_is_the_ordinary_404(self):
        server, handle = self.serve("--browser", "always")
        self.assertEqual(server.post(handle.base + f"/browser/frame?since=0&client={self.A}", {})[0], 404)
        for name in ("hold", "release", "input", "other"):
            self.assertEqual(server.get(handle.base + f"/browser/{name}?client={self.A}")[0], 404, name)
        self.assertEqual(self.route(server, handle, "other", {})[0], 404)

    def test_a_session_with_no_page_has_no_frame_and_no_hold(self):
        server, handle = self.serve("--browser", "nopage")
        self.assertNotIn("browser", handle.snapshot())
        for status_body in (self.frame(server, handle, 0), self.hold(server, handle)):
            self.assertEqual((status_body[0], status_body[1]["code"]), (404, "no_page"))
        self.assertEqual(self.route(server, handle, "input", {"type": "key", "key": "Enter"})[1]["code"], "no_page")
        self.write_page(handle)  # the snapshot says a page is open, but this fake mode cannot draw it: the frame still answers no_page
        self.assertEqual(self.frame(server, handle, 0)[1]["code"], "no_page")

    def test_without_a_browser_the_routes_answer_501_and_the_snapshot_has_no_browser(self):
        server, handle = self.serve()
        self.write_page(handle)
        snapshot = handle.snapshot()
        self.assertNotIn("browser", snapshot)
        self.assertNotIn("browser_available", snapshot)
        for status_body in (self.frame(server, handle, 0), self.hold(server, handle), self.route(server, handle, "release", {}),
                            self.route(server, handle, "input", {"type": "key", "key": "Enter"})):
            self.assertEqual((status_body[0], status_body[1]["code"]), (501, "browser_unavailable"))

    # --- the snapshot --------------------------------------------------------------------------------------------------------------

    def test_the_snapshot_advertises_the_live_view_before_a_page_is_open(self):
        server, handle = self.serve("--browser", "slowhold")
        snapshot = handle.snapshot()
        self.assertIs(snapshot["browser_available"], True)
        self.assertNotIn("browser", snapshot, "no page.html yet")
        status, frame = self.frame(server, handle)
        self.assertEqual((status, frame["code"]), (404, "no_page"))
        self.write_page(handle)
        snapshot = handle.snapshot()
        self.assertIs(snapshot["browser_available"], True)
        browser = snapshot["browser"]
        self.assertEqual(browser["state"], "idle")
        self.assertIsInstance(browser["version"], int)
        self.assertEqual(browser["url"], "https://fake.example/page.html")
        self.assertEqual(browser["title"], "Fake page")
        self.assertNotIn("holder", browser)
        self.assertNotIn("lease_expires", browser)

        page_path = pathlib.Path(handle.snapshot()["work_dir"]) / "page.html"
        page_path.write_text("<!-- url: https://nav.example/step --><title>Step Two</title><html></html>")
        nav_browser = handle.snapshot()["browser"]
        self.assertGreater(nav_browser["version"], browser["version"])
        self.assertEqual(nav_browser["url"], "https://nav.example/step")
        self.assertEqual(nav_browser["title"], "Step Two")

    def test_only_the_full_snapshot_shows_the_holder_and_its_lease(self):
        server, handle = self.serve("--browser", "always")
        self.assertEqual(handle.snapshot()["browser"]["state"], "idle")
        self.assertEqual(self.hold(server, handle)[0], 200)
        browser = handle.snapshot()["browser"]
        self.assertEqual(browser["state"], "held")
        self.assertEqual((browser["holder"]["client"], browser["holder"]["name"]), (self.A, "Alice's phone"))
        self.assertGreater(browser["lease_expires"], browser["holder"]["since"])
        listed = [s for s in server.ok(server.get("/v1/acp/sessions"))["sessions"] if s["id"] == handle.id][0]
        self.assertNotIn("browser_available", listed)
        self.assertNotIn("browser", listed)

    # --- hold and release ----------------------------------------------------------------------------------------------------------

    def test_hold_and_release_are_idempotent_and_each_change_is_one_event(self):
        server, handle = self.serve("--browser", "always")
        status, first = self.hold(server, handle)
        self.assertEqual(status, 200, first)
        self.assertEqual((first["state"]["state"], first["state"]["holder"]["client"]), ("held", self.A))
        self.assertEqual(self.hold(server, handle)[0], 200, "a second hold by the holder renews it")
        self.assertEqual(self.host_events(handle, "browser_hold"), [{"type": "browser_hold", "client": self.A, "name": "Alice's phone"}])
        status, released = self.route(server, handle, "release", {})
        self.assertEqual((status, released["state"]["state"]), (200, "idle"))
        self.assertEqual(self.route(server, handle, "release", {})[0], 200, "no hold: not an error")
        self.assertEqual(self.host_events(handle, "browser_release"), [{"type": "browser_release", "why": "user"}])
        self.assertEqual(self.hold(server, handle)[0], 200, "it can be taken again")
        self.assertEqual(len(self.host_events(handle, "browser_hold")), 2)

    def test_a_session_that_does_not_own_the_shared_browser_is_never_told_the_owners_page(self):
        server, a = self.serve("--browser", "shared")
        b = new_session(server)
        self.assertEqual(b.attach(self.B, "Bob's phone")[0], 200)
        self.assertEqual(self.frame(server, a, 0)[0], 200)
        status, mine = self.route(server, a, "release", {})
        self.assertEqual((status, mine["state"]["url"]), (200, "https://fake.example/page.html"), "the owner is told its own page")
        status, frame = self.frame(server, b, 0)
        self.assertEqual(status, 200, frame)  # B now owns the one browser; A's page is gone
        self.assertEqual(self.hold(server, b, client=self.B, name="Bob's phone")[0], 200)
        status, late = self.route(server, a, "release", {})
        self.assertEqual(status, 200, late)
        self.assertEqual(late["state"]["state"], "idle")
        self.assertNotIn("url", late["state"])
        self.assertNotIn("title", late["state"])
        self.assertNotIn("holder", late["state"])
        self.assertNotIn("browser", a.snapshot(), "the snapshot of a session without the page has no browser, so no address or title of another's")
        owner = b.snapshot()["browser"]
        self.assertEqual((owner["url"], owner["title"], owner["state"]), ("https://fake.example/page.html", "Fake page", "held"))

    def test_the_name_of_a_hold_is_text_of_at_most_80_characters_and_optional(self):
        server, handle = self.serve("--browser", "always")
        for body in ({"name": "x" * 81}, {"name": 5}, {"name": ["a"]}):
            self.assertEqual(server.post(handle.base + f"/browser/hold?client={self.A}", body)[0], 400, body)
        self.assertEqual(server.post(handle.base + f"/browser/hold?client={self.A}", raw=b"[1]")[0], 400)
        self.assertEqual(self.hold(server, handle, name="n" * 80)[0], 200)

    def test_the_mutating_routes_need_a_client_of_the_right_shape(self):
        server, handle = self.serve("--browser", "always")
        for name, body in (("hold", {}), ("release", {}), ("input", {"type": "key", "key": "Enter"})):
            for client in (None, "short", "x" * 65):
                status, answer = self.route(server, handle, name, body, client=client)
                self.assertEqual((status, answer["code"]), (400, "bad_request"), f"{name} {client}")

    def test_only_the_controller_holds_and_attach_takes_the_page_with_the_control(self):
        server, handle = self.serve("--browser", "always")
        status, body = self.hold(server, handle, client=self.B, name="Bob's tablet")
        self.assertEqual((status, body["code"], body["controller"]["client"]), (409, "not_controller", self.A))
        self.assertEqual(self.route(server, handle, "release", {}, client=self.B)[1]["code"], "not_controller")
        self.assertEqual(self.route(server, handle, "input", {"type": "key", "key": "Enter"}, client=self.B)[1]["code"], "not_controller")
        self.assertEqual(self.hold(server, handle)[0], 200)
        self.assertEqual(handle.attach(self.B, "Bob's tablet")[0], 200, "control moves on attach")
        self.assertEqual(handle.snapshot()["browser"]["state"], "idle", "the attach ended A's hold: the page comes with the control")
        self.assertEqual([e["why"] for e in self.host_events(handle, "browser_release")], ["user"])
        status, body = self.hold(server, handle, client=self.B, name="Bob's tablet")
        self.assertEqual(status, 200, body)
        self.assertEqual(self.tap(server, handle, 0.5)[1]["code"], "not_controller", "A lost control with the attach and cannot touch the page")
        self.assertEqual(handle.attach(self.A, "Alice's phone")[0], 200)
        self.assertEqual(self.hold(server, handle)[0], 200, "A takes the page back the same way")
        self.assertEqual(self.route(server, handle, "release", {}, client=self.B)[1]["code"], "not_controller")
        self.assertEqual([e["client"] for e in self.host_events(handle, "browser_hold")], [self.A, self.B, self.A])
        self.assertEqual([e["why"] for e in self.host_events(handle, "browser_release")], ["user", "user"])

    def test_a_page_held_by_one_phone_is_not_held_by_another_even_without_a_controller(self):
        """Nobody has attached, so both phones may control: the hold itself is the only thing between them (409 held names the holder)."""
        server, _ = self.serve("--browser", "always")
        handle = new_session(server)
        self.assertEqual(self.hold(server, handle)[0], 200)
        status, body = self.hold(server, handle, client=self.B, name="Bob's tablet")
        self.assertEqual((status, body["code"]), (409, "held"))
        self.assertEqual((body["holder"]["client"], body["holder"]["name"]), (self.A, "Alice's phone"), "the answer says whose turn it is")
        self.assertEqual(self.frame(server, handle, 0, client=self.B)[1]["state"]["state"], "held")
        self.assertEqual(self.route(server, handle, "release", {}, client=self.B)[0], 200, "a release by a phone that does not hold the page changes nothing")
        self.assertEqual(self.frame(server, handle, 0, client=self.B)[1]["state"]["holder"]["client"], self.A)
        self.assertEqual(self.host_events(handle, "browser_release"), [], "and tells nothing")
        self.assertEqual(self.route(server, handle, "release", {})[0], 200)
        self.assertEqual([e["why"] for e in self.host_events(handle, "browser_release")], ["user"])
        self.assertEqual(self.hold(server, handle, client=self.B, name="Bob's tablet")[0], 200, "free again")
        self.assertEqual([e["client"] for e in self.host_events(handle, "browser_hold")], [self.A, self.B])

    def test_a_hold_waits_for_a_call_under_way_and_gives_up_at_the_deadline_with_busy_agent(self):
        server, handle = self.serve("--browser", "slowhold", "--browser-seconds", "1", page=True)
        started = time.monotonic()
        status, body = self.hold(server, handle)
        self.assertEqual((status, body["code"]), (504, "busy_agent"), body)
        self.assertLess(time.monotonic() - started, 2.9, "the call's own deadline, not the agent's")
        self.assertEqual(self.host_events(handle, "browser_hold"), [])
        self.assertNotIn("holder", handle.snapshot()["browser"])
        server2, handle2 = self.serve("--browser", "slowhold", page=True)
        started = time.monotonic()
        self.assertEqual(self.hold(server2, handle2)[0], 200)
        self.assertGreaterEqual(time.monotonic() - started, 2.5, "it waited for the agent's call")

    def test_a_hold_that_lapses_by_its_lease_or_its_limit_is_one_event_with_the_reason(self):
        for flags, why in ((("--browser-lease", "1"), "lease"), (("--browser-limit", "1"), "limit")):
            server, handle = self.serve("--browser", "always", *flags)
            self.assertEqual(self.hold(server, handle)[0], 200)
            event = handle.wait_host("browser_release", timeout=10)
            self.assertEqual(handle.snapshot()["browser"]["state"], "idle")
            self.assertEqual(self.tap(server, handle, 0.5)[1]["code"], "not_held", "a lapsed hold takes no more input")
            self.assertEqual(self.route(server, handle, "release", {})[0], 200)
            self.assertEqual(len(self.host_events(handle, "browser_release")), 1, "the user's late release adds nothing")
            self.assertEqual(self.host_events(handle, "browser_release")[0]["why"], why)

    def test_a_lease_that_lapses_as_the_holder_gives_back_is_one_release_event(self):
        """The lapse and the release call race for the same hold: whichever takes it tells the broker, and the other finds nothing to end. Release calls placed around
        the 1 s lease's end (before it, on it, after it) each leave exactly one browser_release for their hold, never two and never none."""
        server, handle = self.serve("--browser", "always", "--browser-lease", "1")
        delays = (0.5, 0.9, 0.95, 0.98, 1.0, 1.02, 1.05, 1.1, 1.3)
        for delay in delays:
            self.assertEqual(self.hold(server, handle)[0], 200)
            time.sleep(delay)
            self.assertEqual(self.route(server, handle, "release", {})[0], 200)
            time.sleep(0.2)  # the timer's sweep runs every 50 ms: a second report, if there were one, has come by now
        holds, releases = self.host_events(handle, "browser_hold"), self.host_events(handle, "browser_release")
        self.assertEqual(len(holds), len(delays))
        self.assertEqual(len(releases), len(delays), "one end for each hold")
        self.assertTrue({r["why"] for r in releases} <= {"user", "lease"}, releases)
        self.assertEqual(handle.snapshot()["browser"]["state"], "idle")

    def test_control_transfer_waits_for_and_revokes_an_under_way_browser_request(self):
        """A browser request that cleared control before B's attach may finish (B answers after it), but never executes after B's attach reply."""
        server, handle = self.serve("--browser", "slowhold", "--browser-hold-delay", "2", page=True)
        self.assertEqual(self.hold(server, handle)[0], 200)
        late = []

        def holding():  # a renewal of A's hold: it clears control, then waits 2 s inside the fake host
            late.append(self.hold(server, handle, name="Alice again"))

        first = threading.Thread(target=holding)
        first.start()
        time.sleep(0.3)  # the slow hold has cleared controlCheck and is waiting in the fake host
        attached = threading.Thread(target=lambda: late.append(handle.attach(self.B, "Bob's tablet")))
        attached.start()
        time.sleep(0.3)  # the attach is now queued behind the hold on the session's browser gate
        attached.join(10)
        first.join(10)
        for status, body in late:
            self.assertEqual(status, 200, body)
        self.assertEqual(handle.snapshot()["controller"]["client"], self.B)
        self.assertEqual(handle.snapshot()["browser"]["state"], "idle", "B's attach ended A's completed hold")
        self.assertEqual([e["why"] for e in self.host_events(handle, "browser_release")], ["user"])
        self.assertEqual(self.hold(server, handle, name="Alice once more")[1]["code"], "not_controller", "after the handoff the old controller cannot touch the page")

    def test_the_frames_of_a_stale_controller_neither_renew_nor_take_back_the_page(self):
        """B's attach ends A's hold; A's frames must not renew or re-acquire it even on a lease that would have lapsed many times over."""
        server, handle = self.serve("--browser", "always", "--browser-lease", "1")
        self.assertEqual(self.hold(server, handle)[0], 200)
        handle.attach(self.B, "Bob's tablet")  # control moves to B, which does not take the page; the attach ends A's hold
        for _ in range(8):  # 4 s of frames from the old controller on a 1 s lease
            time.sleep(0.5)
            status, body = self.frame(server, handle, 0, client=self.A)
            self.assertEqual(status, 200, body)  # a stale controller can still look at the page
            self.assertEqual(body["state"]["state"], "idle")
        self.assertEqual(handle.snapshot()["browser"]["state"], "idle")
        self.assertEqual(self.host_events(handle, "browser_release"), [{"type": "browser_release", "why": "user"}], "the attach ended the hold; the frames renewed nothing")

    def test_a_holders_frames_and_inputs_keep_its_lease_alive(self):
        server, handle = self.serve("--browser", "always", "--browser-lease", "1.5")
        self.assertEqual(self.hold(server, handle)[0], 200)
        for turn in range(6):
            time.sleep(0.5)
            if turn % 2:
                self.assertEqual(self.frame(server, handle, 0, client=self.A)[0], 200)
            else:
                self.assertEqual(self.route(server, handle, "input", {"type": "scroll", "x": 0.5, "y": 0.5, "dx": 0, "dy": 0.1})[0], 200)
        self.assertEqual(handle.snapshot()["browser"]["state"], "held", "3 s of work on a 1.5 s lease")
        self.assertEqual(self.host_events(handle, "browser_release"), [])

    def test_a_deleted_session_leaves_nothing_held(self):
        server, handle = self.serve("--browser", "always")
        self.assertEqual(self.hold(server, handle)[0], 200)
        self.assertEqual(handle.delete(self.A)[0], 200)
        self.assertEqual(server.get(handle.base)[0], 404)
        self.assertEqual(self.frame(server, handle, 0)[0], 404)

    # --- input ---------------------------------------------------------------------------------------------------------------------

    def test_taps_scrolls_keys_and_text_reach_the_page_and_the_picture_says_what_is_focused(self):
        server, handle = self.serve("--browser", "always")
        self.assertEqual(self.route(server, handle, "input", {"type": "key", "key": "Enter"})[1]["code"], "not_held", "input needs the hold")
        self.assertEqual(self.hold(server, handle)[0], 200)
        seen = self.frame(server, handle, 0, client=self.A)[1]["version"]
        status, body = self.tap(server, handle, 0.5, x=0.25)
        self.assertEqual(status, 200, body)
        self.assertGreater(body["version"], seen)
        frame = self.frame(server, handle, seen, client=self.A)[1]
        self.assertEqual((frame["version"], frame["editable"], frame["password"]), (body["version"], False, True), "the fake's password field")
        for refused in ({"type": "text", "text": "blocked"}, {"type": "key", "key": "Enter"}):
            status, answer = self.route(server, handle, "input", refused)
            self.assertEqual((status, answer["code"]), (400, "bad_input"))
        self.assertTrue(self.frame(server, handle, frame["version"])[1]["unchanged"], "refused input did not change the page")
        self.assertEqual(self.tap(server, handle, 0.35)[0], 200)
        frame = self.frame(server, handle, 0, client=self.A)[1]
        self.assertEqual((frame["editable"], frame["password"]), (True, False), "the plain field")
        self.assertEqual(self.tap(server, handle, 0.9)[0], 200)
        frame = self.frame(server, handle, 0, client=self.A)[1]
        self.assertEqual((frame["editable"], frame["password"]), (False, False), "a tap elsewhere unfocuses")
        self.assertEqual(self.tap(server, handle, 0.35)[0], 200, "back to the plain field: text needs a focused field")
        for body in ({"type": "scroll", "x": 0.5, "y": 0.5, "dx": 0, "dy": -0.5}, {"type": "key", "key": "Backspace"}, {"type": "text", "text": "hello"},
                     {"type": "text", "text": "x" * 1000}):
            self.assertEqual(self.route(server, handle, "input", body)[0], 200, body)
        self.assertEqual(self.tap(server, handle, 1, x=0)[0], 200, "a tap on the version the phone sees")
        sent = [c for c in self.calls(server) if c["call"] == "input"]
        # the fake logs every call it takes, including the ones it refuses (the not_held key, the password field); the broker's own refusals never reach it
        self.assertEqual([c["type"] for c in sent], ["key", "tap", "text", "key", "tap", "tap", "tap", "scroll", "key", "text", "text", "tap"])
        self.assertEqual((sent[1]["x"], sent[1]["y"]), (0.25, 0.5), "the password tap")
        self.assertEqual((sent[7]["dx"], sent[7]["dy"]), (0, -0.5))
        self.assertEqual((sent[8]["key"], sent[9]["text_len"], sent[10]["text_len"]), ("Backspace", 5, 1000))
        self.assertEqual({c["client"] for c in sent}, {self.A})
        picture = base64.b64decode(self.frame(server, handle, 0)[1]["data"])
        self.assertEqual(jpeg_size(picture), (780, 1688))

    def test_an_input_the_contract_does_not_allow_is_400_bad_input_and_never_reaches_the_host(self):
        server, handle = self.serve("--browser", "always")
        self.assertEqual(self.hold(server, handle)[0], 200)
        bad = [
            {"type": "swipe", "x": 0.5, "y": 0.5}, {"x": 0.5, "y": 0.5}, {"type": 5}, {"type": "tap", "x": 0.5}, {"type": "tap", "y": 0.5},
            {"type": "tap", "x": 1.01, "y": 0.5}, {"type": "tap", "x": 0.5, "y": -0.01}, {"type": "tap", "x": "0.5", "y": 0.5}, {"type": "tap", "x": None, "y": 0.5},
            {"type": "tap", "x": 0.5, "y": 0.5, "text": "no"}, {"type": "tap", "x": 0.5, "y": 0.5}, {"type": "tap", "x": 0.5, "y": 0.5, "version": -1},
            {"type": "tap", "x": 0.5, "y": 0.5, "version": 1.5}, {"type": "scroll", "x": 0.5, "y": 0.5, "dx": 0}, {"type": "scroll", "x": 2, "y": 0.5, "dx": 0, "dy": 0},
            {"type": "scroll", "x": 0.5, "y": 0.5, "dx": 0, "dy": 11}, {"type": "text"}, {"type": "text", "text": ""}, {"type": "text", "text": "x" * 1001},
            {"type": "text", "text": 5}, {"type": "text", "text": "a", "x": 0.5}, {"type": "key"}, {"type": "key", "key": "F5"}, {"type": "key", "key": "enter"},
            {"type": "key", "key": "Enter", "text": "a"}, {"type": "key", "key": ["Enter"]},
        ]
        for body in bad:
            status, answer = self.route(server, handle, "input", body)
            self.assertEqual((status, answer["code"]), (400, "bad_input"), body)
        for raw in (b"", b"not json", b"[1]", b'"tap"', b"null", b'{"type":"tap","x":0.5,"y":0.5} trailing', b"\xff\xfe", b'{"type":"text","text":"\xff"}', b'{"type":"tap","x":1e999,"y":0.5}'):
            status, answer = self.route(server, handle, "input", raw=raw)
            self.assertEqual((status, answer["code"]), (400, "bad_input"), raw)
        self.assertEqual([c for c in self.calls(server) if c["call"] == "input"], [], "the host was never asked")

    def test_a_tap_needs_the_version_of_its_picture_as_a_whole_number_of_1_or_more_and_the_host_is_never_asked(self):
        server, handle = self.serve("--browser", "always")
        self.assertEqual(self.hold(server, handle)[0], 200)
        tap = {"type": "tap", "x": 0.5, "y": 0.5}
        for body in ({**tap, "version": 0}, tap, {**tap, "version": -1}, {**tap, "version": 1.5}, {**tap, "version": "1"}, {**tap, "version": None}, {**tap, "version": True}):
            status, answer = self.route(server, handle, "input", body)
            self.assertEqual((status, answer["code"], answer["error"]), (400, "bad_input", "a tap needs the version of the picture it was made on"), body)
        self.assertEqual([c for c in self.calls(server) if c["call"] == "input"], [], "the host was never asked")
        self.assertEqual(self.tap(server, handle, 0.5, version=1)[0], 200, "version 1 is the first picture's")
        self.assertEqual(len([c for c in self.calls(server) if c["call"] == "input"]), 1)

    def test_a_tap_made_on_a_superseded_picture_is_409_stale_frame_and_changes_nothing(self):
        server, handle = self.serve("--browser", "always")
        self.assertEqual(self.hold(server, handle)[0], 200)
        seen = handle.snapshot()["browser"]["version"]
        status, body = self.tap(server, handle, 0.35, version=seen)
        self.assertEqual(status, 200, body)
        self.assertGreater(body["version"], seen)
        for old in (seen, 1, body["version"] + 1):
            status, answer = self.tap(server, handle, 0.35, version=old)
            self.assertEqual((status, answer["code"]), (409, "stale_frame"), old)
            self.assertEqual(answer["error"], "The page changed. Wait for the new picture and tap again.")
        self.assertEqual(handle.snapshot()["browser"]["version"], body["version"], "a refused tap changed nothing")
        self.assertEqual(handle.snapshot()["browser"]["state"], "held", "and the hold stands")
        self.assertEqual(self.tap(server, handle, 0.35, version=body["version"])[0], 200, "on the new picture it is taken")

    def test_a_text_of_1000_characters_counts_utf16_units_and_the_body_is_at_most_4_kib(self):
        server, handle = self.serve("--browser", "always")
        self.assertEqual(self.hold(server, handle)[0], 200)
        self.assertEqual(self.tap(server, handle, 0.35)[0], 200)
        accented = json.dumps({"type": "text", "text": "\u00e9" * 1000}, ensure_ascii=False).encode()  # 2 bytes each: UTF-8, not \u00e9 escapes, so it fits in 4 KiB
        self.assertEqual(self.route(server, handle, "input", raw=accented)[0], 200)
        emoji = json.dumps({"type": "text", "text": "\U0001F600" * 501}, ensure_ascii=False).encode()
        self.assertEqual(self.route(server, handle, "input", raw=emoji)[1]["code"], "bad_input", "1002 UTF-16 units")
        at_limit = json.dumps({"type": "text", "text": "x" * 990}).encode()
        self.assertLessEqual(len(at_limit), 4096)
        self.assertEqual(self.route(server, handle, "input", raw=at_limit)[0], 200)
        padded = b'{"type":"key","key":"Enter"}' + b" " * (4096 - len(b'{"type":"key","key":"Enter"}'))
        self.assertEqual(len(padded), 4096)
        self.assertEqual(self.route(server, handle, "input", raw=padded)[0], 200, "4,096 bytes is allowed")
        status, answer = self.route(server, handle, "input", raw=padded + b" ")
        self.assertEqual((status, answer["code"]), (413, "too_large"))
        status, answer = self.route(server, handle, "input", raw=b'{"type":"text","text":"' + b"x" * 5000 + b'"}')
        self.assertEqual((status, answer["code"]), (413, "too_large"))

    # --- what the user types stays on the phone and the page -----------------------------------------------------------------------

    def test_typed_text_is_in_no_event_no_transcript_no_answer_no_file_and_no_log(self):
        server, handle = self.serve("--browser", "always")
        self.assertEqual(self.hold(server, handle)[0], 200)
        self.assertEqual(self.tap(server, handle, 0.35)[0], 200)
        status, body = self.route(server, handle, "input", {"type": "text", "text": CANARY})
        self.assertEqual(status, 200, body)
        seen = [json.dumps(body), json.dumps(self.frame(server, handle, 0, client=self.A)[1])]
        seen.append(json.dumps(self.route(server, handle, "release", {})[1]))
        seen.append(json.dumps(handle.snapshot()))
        seen.append(json.dumps(handle.all_events()))
        seen.append(json.dumps(handle.transcript()))
        self.assertFalse([s for s in seen if CANARY in s], "an answer carried the typed text")
        self.assertEqual([c["text_len"] for c in self.calls(server) if c["type"] == "text"], [len(CANARY)], "the fake's call log has the length only")
        # a refused input is not echoed either
        status, answer = self.route(server, handle, "input", {"type": "text", "text": CANARY * 100})
        self.assertEqual(status, 400)
        self.assertNotIn(CANARY, json.dumps(answer))
        status, answer = self.route(server, handle, "input", raw=b'{"type":"text","text":"' + CANARY.encode() * 500 + b'"}')
        self.assertEqual(status, 413)
        self.assertNotIn(CANARY, json.dumps(answer))
        self.assertEqual(self.route(server, handle, "input", raw=b'{"type":"text","text":"' + CANARY.encode() + b'", broken')[0], 400)
        needle = CANARY.encode()
        found = []
        for folder, _, names in os.walk(server.dir):
            for name in names:
                path = pathlib.Path(folder) / name
                try:
                    if needle in path.read_bytes():
                        found.append(str(path.relative_to(server.dir)))
                except OSError:
                    pass
        self.assertEqual(found, [], "the typed text was written under the host's root")
        self.assertFalse([line for line in server.log if CANARY in line], "the host's output has the typed text")
        handle.close(self.A)
        self.assertFalse([line for line in server.log if CANARY in line])


if __name__ == "__main__":
    unittest.main()
