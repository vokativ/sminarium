"""Build 0: agent images that would make an event too big go to <session>/media; the event keeps a reference. Run: python3 -m unittest discover -s lab/linux-vm/agentd/tests"""
import base64
import hashlib
import json
import os
import pathlib
import sys
import tempfile
import threading
import unittest
from unittest import mock

sys.path.insert(0, str(pathlib.Path(__file__).resolve().parent))
sys.path.insert(0, str(pathlib.Path(__file__).resolve().parent.parent))
import acp_broker  # noqa: E402
from test_acp import Env, wait_until  # noqa: E402

PNG = b"\x89PNG\r\n\x1a\n"


def png(size):
    return PNG + os.urandom(size)


def b64(raw):
    return base64.b64encode(raw).decode()


class MediaSpillTest(unittest.TestCase):
    def setUp(self):
        self.env = Env(self)
        self.sid = self.env.create()
        self.proc = self.env.proc(self.sid)
        self.session = self.env.broker.sessions[self.sid]
        self.media = self.session.dir / "media"

    def sent(self, kind="agent_message_chunk", **fields):
        before = self.env.snap(self.sid)["head"]
        self.proc.update(kind, **fields)
        wait_until(lambda: self.env.snap(self.sid)["head"] > before, 5, "the update")
        return [e for e in self.env.all(self.sid) if e["kind"] == "update"][-1]["msg"]["params"]["update"]

    def log_text(self):
        return self.session.log.path.read_bytes().decode()

    def test_a_big_png_is_stored_and_the_event_keeps_a_reference(self):
        raw = png(600 * 1024)
        data = b64(raw)
        update = self.sent(content={"type": "image", "data": data, "mimeType": "image/png", "uri": "https://x/y.png", "_meta": {"k": 1}})
        block = update["content"]
        name = hashlib.sha256(raw).hexdigest()
        self.assertEqual((block["data"], block["uri"], block["mimeType"]), ("", "pba-media:" + name, "image/png"))
        self.assertEqual(block["_meta"], {"k": 1, "phoneagent/bytes": len(raw)})
        self.assertEqual((self.media / name).read_bytes(), raw)
        self.assertNotIn(data[:200], self.log_text())

    def test_the_codex_copy_in_raw_output_is_dropped_too(self):
        raw = png(600 * 1024)
        data = b64(raw)
        update = self.sent("tool_call_update", toolCallId="t1", status="completed",
                           content=[{"type": "content", "content": {"type": "image", "data": data, "mimeType": "image/png"}}],
                           rawOutput={"result": data, "note": "kept"})
        self.assertEqual(update["rawOutput"], {"note": "kept"})
        self.assertTrue(update["content"][0]["content"]["uri"].startswith("pba-media:"))
        self.assertNotIn(data[:200], self.log_text())

    def test_a_small_image_stays_inline(self):
        data = b64(png(1000))
        update = self.sent(content={"type": "image", "data": data, "mimeType": "image/png", "uri": "file:///x.png"})
        self.assertEqual((update["content"]["data"], update["content"]["uri"]), (data, "file:///x.png"))
        self.assertFalse(self.media.exists())

    def test_images_that_cannot_be_stored_lose_their_data_and_uri(self):
        big = 600 * 1024
        encoded = b64(png(big))
        cases = {
            "not base64": ("!" * big, "image/png"),
            "line breaks": (encoded[:4000] + "\n" + encoded[4001:], "image/png"),
            "wrong signature": (b64(b"x" * big), "image/png"),
            "svg": (b64(png(big)), "image/svg+xml"),
            "unpadded": (b64(png(big - 1)).rstrip("="), "image/png"),
        }
        for label, (data, mime) in cases.items():
            with self.subTest(label):
                update = self.sent(content={"type": "image", "data": data, "mimeType": mime, "uri": "https://x/y"})
                block = update["content"]
                self.assertEqual(block["data"], "")
                self.assertNotIn("uri", block)
        self.assertFalse(self.media.exists() and any(self.media.iterdir()))
        self.assertNotIn("A" * 4000, self.log_text())

    def test_blocks_past_the_inline_budget_spill_in_order(self):
        raws = [png(250 * 1024) for _ in range(3)]  # each ~333 KiB of base64: the first stays, the others go
        update = self.sent("tool_call", toolCallId="t2", title="draw",
                           content=[{"type": "content", "content": {"type": "image", "data": b64(r), "mimeType": "image/png"}} for r in raws])
        blocks = [item["content"] for item in update["content"]]
        self.assertNotEqual(blocks[0]["data"], "")
        self.assertEqual([b["data"] for b in blocks[1:]], ["", ""])
        self.assertEqual([b["uri"] for b in blocks[1:]], ["pba-media:" + hashlib.sha256(r).hexdigest() for r in raws[1:]])
        self.assertEqual(blocks[1]["_meta"], {"phoneagent/bytes": len(raws[1])})

    def test_a_media_directory_that_is_a_link_is_not_written_through(self):
        outside = pathlib.Path(tempfile.mkdtemp())
        self.addCleanup(lambda: __import__("shutil").rmtree(outside, True))
        os.symlink(outside, self.media)
        update = self.sent(content={"type": "image", "data": b64(png(600 * 1024)), "mimeType": "image/png"})
        self.assertEqual(update["content"]["data"], "")
        self.assertNotIn("uri", update["content"])
        self.assertEqual(list(outside.iterdir()), [])

    def test_a_pending_request_and_other_updates_are_not_touched(self):
        data = b64(png(2000))
        self.env.start_turn(self.sid)
        self.proc.ask("ask1", params={"sessionId": self.proc.acp_id, "toolCall": {"toolCallId": "tc1", "title": "run",
                                      "content": [{"type": "content", "content": {"type": "image", "data": data, "mimeType": "image/png"}}]},
                                      "options": [{"optionId": "allow", "name": "Allow", "kind": "allow_once"}]})
        wait_until(lambda: self.env.snap(self.sid).get("pending"), 5, "the pending request")
        self.assertIn(data, self.log_text())
        update = self.sent(content={"type": "text", "text": "hello"})
        self.assertEqual(update["content"]["text"], "hello")


class StoreMediaTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.dir = pathlib.Path(self.tmp.name)
        self.media = self.dir / "media"

    def test_the_directory_holds_256_files_oldest_first_and_other_names_stay(self):
        first = acp_broker.store_media(self.dir, png(10))
        os.utime(self.media / first, (1, 1))
        (self.media / "notes.txt").write_text("mine")
        names = [acp_broker.store_media(self.dir, png(10)) for _ in range(acp_broker.MEDIA_FILES)]
        self.assertTrue(all(names))
        files = [p.name for p in self.media.iterdir()]
        self.assertNotIn(first, files)
        self.assertIn("notes.txt", files)
        self.assertEqual(len([n for n in files if acp_broker.MEDIA_NAME.fullmatch(n)]), acp_broker.MEDIA_FILES)

    def test_the_byte_limit_evicts_the_oldest(self):
        acp_broker.MEDIA_LIMIT, saved = 1000, acp_broker.MEDIA_LIMIT
        self.addCleanup(setattr, acp_broker, "MEDIA_LIMIT", saved)
        a = acp_broker.store_media(self.dir, os.urandom(600))
        os.utime(self.media / a, (1, 1))
        b = acp_broker.store_media(self.dir, os.urandom(600))
        self.assertEqual(sorted(p.name for p in self.media.iterdir()), [b])
        self.assertIsNone(acp_broker.store_media(self.dir, os.urandom(2000)))

    def test_a_failed_write_at_the_cap_leaves_the_earlier_pictures_in_place(self):
        """Review of #175: the oldest picture was deleted before the new one was written, so a failed write lost both."""
        names = [acp_broker.store_media(self.dir, png(10)) for _ in range(acp_broker.MEDIA_FILES)]
        self.assertTrue(all(names))
        before = sorted(p.name for p in self.media.iterdir())
        with mock.patch.object(acp_broker.os, "fsync", side_effect=OSError("disk full")):
            self.assertIsNone(acp_broker.store_media(self.dir, png(10)))
        self.assertEqual(sorted(p.name for p in self.media.iterdir()), before)  # nothing evicted, no stray temporary file
        newest = acp_broker.store_media(self.dir, png(10))  # and the next one still evicts the oldest, after it is in place
        self.assertTrue(newest)
        files = [p.name for p in self.media.iterdir() if acp_broker.MEDIA_NAME.fullmatch(p.name)]
        self.assertEqual(len(files), acp_broker.MEDIA_FILES)
        self.assertIn(newest, files)

    def test_load_media_reads_only_a_regular_file_that_matches_its_name(self):
        raw = png(100)
        name = acp_broker.store_media(self.dir, raw)
        self.assertEqual(acp_broker.load_media(self.dir, name), raw)
        self.assertIsNone(acp_broker.load_media(self.dir, "0" * 64))
        self.assertIsNone(acp_broker.load_media(self.dir, "../x"))
        (self.media / name).write_bytes(b"changed")
        self.assertIsNone(acp_broker.load_media(self.dir, name), "the content no longer hashes to the name")
        os.symlink(self.dir, self.media / ("a" * 64))
        self.assertIsNone(acp_broker.load_media(self.dir, "a" * 64))

    def test_a_media_entry_that_is_a_fifo_is_unavailable_and_does_not_block(self):
        """Review of #180: the open for reading waited for a writer, under the broker's lock during a fork."""
        self.media.mkdir()
        name = "b" * 64
        os.mkfifo(self.media / name)
        answer = []
        worker = threading.Thread(target=lambda: answer.append(acp_broker.load_media(self.dir, name)), daemon=True)
        worker.start()
        worker.join(5)
        if worker.is_alive():  # the old behaviour: free the blocked reader (a non-blocking writer never waits), then fail
            try:
                os.close(os.open(self.media / name, os.O_WRONLY | os.O_NONBLOCK))
            except OSError:
                pass
            worker.join(5)
            self.fail("load_media waited for a writer on a FIFO")
        self.assertEqual(answer, [None])

    def fill(self):
        names = [acp_broker.store_media(self.dir, png(10)) for _ in range(acp_broker.MEDIA_FILES)]
        for number, name in enumerate(names):  # a known order, oldest first
            os.utime(self.media / name, (1000 + number, 1000 + number))
        return names

    def test_a_failed_removal_still_counts_toward_the_cap_and_the_next_file_is_tried(self):
        """Review of #180: a failed unlink was subtracted as if it had worked, so 257 files could stay with a successful store."""
        names = self.fill()
        real = os.unlink

        def unlink(path, *args, **kwargs):
            if path == names[0]:
                raise OSError("stuck")
            return real(path, *args, **kwargs)

        with mock.patch.object(acp_broker.os, "unlink", side_effect=unlink):
            newest = acp_broker.store_media(self.dir, png(10))
        self.assertTrue(newest)
        files = sorted(p.name for p in self.media.iterdir() if acp_broker.MEDIA_NAME.fullmatch(p.name))
        self.assertEqual(len(files), acp_broker.MEDIA_FILES)  # not 257
        self.assertIn(names[0], files)  # the one that could not be deleted
        self.assertNotIn(names[1], files)  # the next oldest went instead
        self.assertIn(newest, files)

    def test_when_the_cap_cannot_be_restored_the_new_picture_goes_too(self):
        names = self.fill()
        real = os.unlink

        def unlink(path, *args, **kwargs):
            if path in names:
                raise OSError("stuck")
            return real(path, *args, **kwargs)

        with mock.patch.object(acp_broker.os, "unlink", side_effect=unlink):
            self.assertIsNone(acp_broker.store_media(self.dir, png(10)))
        files = sorted(p.name for p in self.media.iterdir() if acp_broker.MEDIA_NAME.fullmatch(p.name))
        self.assertEqual(files, sorted(names), "every earlier picture is there, nothing is over the cap, the new one was removed")

    def test_a_picture_left_over_the_cap_by_a_failed_rollback_is_trimmed_when_it_is_stored_again(self):
        """Review of #180: the same-digest fast path returned a reused picture without looking at the caps."""
        names = self.fill()
        raw = png(10)
        with mock.patch.object(acp_broker.os, "unlink", side_effect=OSError("stuck")):
            self.assertIsNone(acp_broker.store_media(self.dir, raw))  # not even the new picture could be taken back
        name = hashlib.sha256(raw).hexdigest()
        self.assertEqual(len([p for p in self.media.iterdir() if acp_broker.MEDIA_NAME.fullmatch(p.name)]), acp_broker.MEDIA_FILES + 1)
        self.assertEqual(acp_broker.store_media(self.dir, raw), name)  # deletions work again: the caps are restored before the reused URI is returned
        files = sorted(p.name for p in self.media.iterdir() if acp_broker.MEDIA_NAME.fullmatch(p.name))
        self.assertEqual(len(files), acp_broker.MEDIA_FILES)
        self.assertIn(name, files)
        self.assertNotIn(names[0], files)

    def test_a_reused_picture_is_not_returned_while_the_cap_cannot_be_restored_and_stays(self):
        names = self.fill()
        raw = png(10)
        name = hashlib.sha256(raw).hexdigest()
        with mock.patch.object(acp_broker.os, "unlink", side_effect=OSError("stuck")):
            self.assertIsNone(acp_broker.store_media(self.dir, raw))
            self.assertIsNone(acp_broker.store_media(self.dir, raw))  # reused: still over the cap, still not reported stored
        self.assertTrue((self.media / name).exists(), "a picture that was already there is never deleted by a failed check")

    def test_a_blob_whose_size_is_not_its_contents_is_written_again_not_reused(self):
        """Review of #180 (check 2): a cut-short or grown blob was reused, counted by the incoming size, and its URI returned."""
        raw = png(300)
        name = acp_broker.store_media(self.dir, raw)
        for damage in (b"cut", raw + b"extra"):
            (self.media / name).write_bytes(damage)
            self.assertIsNone(acp_broker.load_media(self.dir, name))
            self.assertEqual(acp_broker.store_media(self.dir, raw), name)
            self.assertEqual((self.media / name).read_bytes(), raw, "repaired, not reused as it was")
            self.assertEqual(acp_broker.load_media(self.dir, name), raw)

    def test_a_session_directory_that_is_a_link_is_refused(self):
        real = self.dir / "real"
        real.mkdir()
        link = self.dir / "link"
        os.symlink(real, link)
        self.assertIsNone(acp_broker.store_media(link, png(10)))
        self.assertEqual(list(real.iterdir()), [])


class BoundedEventTest(unittest.TestCase):
    def test_an_oversized_event_is_replaced_in_place(self):
        event = {"seq": 7, "t": 1.5, "epoch": 2, "kind": "update", "msg": {"params": {"update": {"x": "a" * 5000}}}}
        small = acp_broker.bounded_event(event, 2000)
        self.assertEqual(small, {"seq": 7, "t": 1.5, "epoch": 2, "kind": "host", "event": {"type": "oversized_event_omitted"}})
        self.assertIs(acp_broker.bounded_event({"seq": 1, "kind": "host"}, 2000)["seq"], 1)
        line = acp_broker.encode_event(event)
        self.assertEqual(json.loads(acp_broker.bounded_line(line, 2000)), small)
        self.assertEqual(acp_broker.bounded_line(line, 10000), line)

    def test_an_event_page_never_carries_a_line_over_the_limit(self):
        env = Env(self, page_bytes=4000)
        sid = env.create()
        session = env.broker.sessions[sid]
        before = env.snap(sid)["head"]
        with env.broker.lock:
            env.broker.emit(session, "update", msg={"jsonrpc": "2.0", "method": "session/update",
                                                    "params": {"update": {"sessionUpdate": "agent_message_chunk",
                                                                          "content": {"type": "text", "text": "z" * 9000}}}})
        events = env.events(sid, after=before)["events"]
        self.assertEqual(events[-1]["event"], {"type": "oversized_event_omitted"})
        self.assertLess(len(json.dumps(events[-1])), 4000)
        transcript = env.ok("GET", f"/v1/acp/sessions/{sid}/transcript")
        self.assertEqual(transcript["events"][-1]["event"], {"type": "oversized_event_omitted"})


if __name__ == "__main__":
    unittest.main()
