package com.vokativ.phoneagent.authlab;

import java.io.IOException;
import java.io.OutputStream;
import java.nio.charset.StandardCharsets;
import java.util.ArrayDeque;
import java.util.ArrayList;
import java.util.Arrays;
import java.util.Deque;
import java.util.List;
import java.util.Map;
import java.util.Random;
import java.util.concurrent.atomic.AtomicInteger;
import java.util.function.BooleanSupplier;
import java.util.regex.Matcher;
import java.util.regex.Pattern;

/**
 * The follower of a session's events and the link under it (src/AcpFollower.java, src/AcpLink.java, docs/ACP.md sections 4 to 7) on the
 * workstation, over a scripted host in memory: the cursor across a dropped answer, a gap, a hole, a bad cursor, a session that is gone, a phone
 * that is unpaired, the growing wait between failures, waking and stopping; and what the link sends: path prefix per backend, idempotency key,
 * the client id, not_controller, an answer that may have landed, boolean options, the clamped wait. Prints PASS or FAIL per check
 * (tests/test_acp_follower.py reads them), ALL PASS at the end. Only behaviour: no wording is looked at.
 */
public final class AcpFollowerCheck extends AcpKit {
    static final String CLIENT = "c-0123456789abcdefghij";
    static final AtomicInteger NEXT = new AtomicInteger();

    /** A fault for the next events call: serve the events from this seq on again (an answer repeated by a relay). */
    static final class Replay { final long from; Replay(long from) { this.from = from; } }

    /** The host of one session, in memory: an event log, a transcript, the routes of docs/ACP.md section 4 for them, and faults to inject. */
    static final class Host implements AcpLink.Transport {
        final List<Map<String, Object>> log = new ArrayList<>();
        final Deque<Object> faults = new ArrayDeque<>();
        final List<String> calls = new ArrayList<>();
        List<Map<String, Object>> transcript = new ArrayList<>();
        long tail = 1;
        boolean gone, unpaired;

        static PhoneLink.Reply reply(int status, Object body) { return new PhoneLink.Reply(status, Json.write(body).getBytes(StandardCharsets.UTF_8)); }

        synchronized void add(Map<String, Object> event) { log.add(event); notifyAll(); }

        synchronized long head() { return log.isEmpty() ? 0 : AcpValues.lng(log.get(log.size() - 1), "seq", 0); }

        synchronized int calls(String part) {
            int n = 0;
            for (String call : calls) if (call.contains(part)) n++;
            return n;
        }

        @Override public synchronized PhoneLink.Reply call(String method, String path, byte[] body, String idempotencyKey) throws IOException {
            calls.add(method + " " + path);
            if (unpaired) throw new PhoneLink.NotPairedException("not paired");
            if (gone) return reply(404, o("error", "no such session", "code", "not_found"));
            if (path.contains("/transcript")) return reply(200, o("head", head(), "tail", tail, "more", false, "state", "idle", "events", new ArrayList<Object>(transcript)));
            Matcher m = Pattern.compile("after=(\\d+)").matcher(path);
            expect(m.find() && path.contains("/events?"), "an events call: " + path);
            long after = Long.parseLong(m.group(1));
            Object fault = faults.poll();
            if (fault instanceof IOException) throw (IOException) fault;
            if (fault instanceof PhoneLink.Reply) return (PhoneLink.Reply) fault;
            if (after > head()) return reply(400, o("error", "the cursor is past the head", "code", "bad_cursor"));
            if (after + 1 < tail) return reply(200, o("head", head(), "tail", tail, "gap", true, "epoch", 1L, "state", "idle", "events", new ArrayList<Object>()));
            long from = fault instanceof Replay ? ((Replay) fault).from - 1 : after;
            long until = System.nanoTime() + 300_000_000L;
            while (select(from).isEmpty()) { // a long poll: hold it until something is newer, a little longer than the follower's pause for a quick empty answer
                long left = (until - System.nanoTime()) / 1_000_000L;
                if (left <= 0) break;
                try { wait(left); } catch (InterruptedException interrupted) { throw new IOException("interrupted"); }
            }
            return reply(200, o("head", head(), "tail", tail, "gap", false, "epoch", 1L, "state", "idle", "events", new ArrayList<Object>(select(from))));
        }

        private List<Map<String, Object>> select(long after) {
            List<Map<String, Object>> out = new ArrayList<>();
            for (Map<String, Object> event : log) if (AcpValues.lng(event, "seq", 0) > after) out.add(event);
            return out;
        }

        @Override public int download(String path, OutputStream sink) throws IOException {
            calls.add("DOWNLOAD " + path);
            return 200;
        }
    }

    static final class Collect implements AcpFollower.Sink {
        final List<Long> seqs = new ArrayList<>();
        final List<Boolean> resets = new ArrayList<>();
        final List<Long> heads = new ArrayList<>();
        final List<String> states = new ArrayList<>();
        final List<List<Long>> batches = new ArrayList<>();
        final List<AcpFollower.Status> statuses = new ArrayList<>();

        @Override public synchronized void onEvents(List<Map<String, Object>> events, boolean reset, AcpLink.Page page) {
            List<Long> batch = new ArrayList<>();
            for (Map<String, Object> event : events) { seqs.add(AcpValues.lng(event, "seq", 0)); batch.add(AcpValues.lng(event, "seq", 0)); }
            batches.add(batch);
            resets.add(reset);
            heads.add(page.head);
            states.add(page.state);
        }

        @Override public synchronized void onStatus(AcpFollower.Status status) { statuses.add(status); }

        synchronized List<Long> seqs() { return new ArrayList<>(seqs); }

        synchronized List<AcpFollower.Status> statuses() { return new ArrayList<>(statuses); }

        synchronized int resetCount() {
            int n = 0;
            for (Boolean reset : resets) if (reset) n++;
            return n;
        }

        synchronized int phase(AcpFollower.Phase phase) {
            int n = 0;
            for (AcpFollower.Status status : statuses) if (status.phase == phase) n++;
            return n;
        }
    }

    static void until(String what, BooleanSupplier condition) { until(what, 5000, condition); }

    static void until(String what, long millis, BooleanSupplier condition) {
        long end = System.nanoTime() + millis * 1_000_000L;
        while (!condition.getAsBoolean()) {
            if (System.nanoTime() > end) throw new AssertionError("timed out waiting for " + what);
            try { Thread.sleep(5); } catch (InterruptedException interrupted) { throw new AssertionError(interrupted); }
        }
    }

    static void pause(long millis) {
        try { Thread.sleep(millis); } catch (InterruptedException interrupted) { throw new AssertionError(interrupted); }
    }

    static boolean alive(String id) {
        for (Thread thread : Thread.getAllStackTraces().keySet()) if (thread.getName().equals("acp-follow-" + id) && thread.isAlive()) return true;
        return false;
    }

    static List<Long> seqs(long from, long to) {
        List<Long> out = new ArrayList<>();
        for (long i = from; i <= to; i++) out.add(i);
        return out;
    }

    static Map<String, Object> event(long seq) { return chunk(seq, 1, "agent_message_chunk", null, "text " + seq); }

    static AcpFollower follower(Host host, String id, long cursor, Collect sink) {
        return new AcpFollower(new AcpLink(host, "app", CLIENT), id, cursor, new Random(7), new long[] {40, 80, 160}, 1, sink);
    }

    static String id() { return "s" + NEXT.incrementAndGet(); }

    // --- recording transport for the link's own checks -------------------------------------------------------------------------

    static final class Recorder implements AcpLink.Transport {
        final Deque<Object> script = new ArrayDeque<>();
        final List<String> methods = new ArrayList<>(), paths = new ArrayList<>(), keys = new ArrayList<>();
        final List<String> bodies = new ArrayList<>();

        Recorder then(Object... answers) {
            for (Object answer : answers) script.add(answer);
            return this;
        }

        @Override public PhoneLink.Reply call(String method, String path, byte[] body, String idempotencyKey) throws IOException {
            methods.add(method); paths.add(path); keys.add(idempotencyKey); bodies.add(body == null ? null : new String(body, StandardCharsets.UTF_8));
            Object next = script.poll();
            if (next == null) return Host.reply(200, o("ok", true));
            if (next instanceof IOException) throw (IOException) next;
            return (PhoneLink.Reply) next;
        }

        @Override public int download(String path, OutputStream sink) { paths.add("DOWNLOAD " + path); return 200; }

        String last() { return paths.get(paths.size() - 1); }

    }

    static final class FakeClock implements PhoneLink.Clock {
        final List<Long> slept = new ArrayList<>();

        @Override public long now() { return 0; }

        @Override public void sleep(long millis) { slept.add(millis); }
    }

    static PhoneLink.Reply ok(Object body) { return Host.reply(200, body); }

    static PhoneLink.Reply failure(int status, String code) { return Host.reply(status, o("error", "text of " + code, "code", code)); }

    static AcpLink link(Recorder recorder) { return new AcpLink(recorder, "app", CLIENT); }

    static String rep(String piece, int times) {
        StringBuilder out = new StringBuilder();
        for (int i = 0; i < times; i++) out.append(piece);
        return out.toString();
    }

    static final boolean[] cancelRequested = {false};
    static final String[] pinChange = {null};

    static final class MemoryStore implements AcpRecords.Store {
        String text;

        @Override public String get() { return text; }

        @Override public boolean put(String json) { text = json; return true; }
    }

    public static void main(String[] args) {
        check("events arrive in order exactly once across a dropped answer, a repeated answer and later events", () -> {
            Host host = new Host();
            for (long i = 1; i <= 3; i++) host.add(event(i));
            host.faults.add(new IOException("the connection was reset"));
            Collect sink = new Collect();
            String id = id();
            AcpFollower follower = follower(host, id, 0, sink);
            try {
                follower.start();
                until("the first three events", () -> sink.seqs().size() >= 3);
                eq(seqs(1, 3), sink.seqs(), "one drop, no duplicate, no loss");
                eq(1, sink.phase(AcpFollower.Phase.RECONNECTING), "the drop was reported once");
                eq(1L, (long) sink.statuses().get(0).failures, "as the first failure");
                expect(sink.statuses().get(sink.statuses().size() - 1).phase == AcpFollower.Phase.LIVE, "and then it is live");
                host.faults.add(new IOException("dropped after the host had answered"));
                host.add(event(4));
                host.add(event(5));
                until("events 4 and 5", () -> sink.seqs().size() >= 5);
                host.faults.add(new Replay(2));
                host.add(event(6));
                until("event 6", () -> sink.seqs().size() >= 6);
                until("the repeated answer was served", () -> host.faults.isEmpty() && host.calls("after=6") >= 2);
                pause(100);
                eq(seqs(1, 6), sink.seqs(), "in order, once each, also when the host serves old events again");
                eq(6L, follower.cursor(), "the cursor");
            } finally { follower.stop(); }
        });

        check("an empty answer is the host being alive, not a failure", () -> {
            Host host = new Host();
            Collect sink = new Collect();
            AcpFollower follower = follower(host, id(), 0, sink);
            try {
                follower.start();
                until("two empty answers", () -> sink.batches.size() >= 2);
                pause(100);
                eq(0, sink.phase(AcpFollower.Phase.RECONNECTING), "never reconnecting");
                eq(1, sink.phase(AcpFollower.Phase.LIVE), "live once");
                expect(sink.seqs().isEmpty(), "no events");
                eq("idle", sink.states.get(0), "the answer's state reaches the screen with the empty batch");
                eq(0L, sink.heads.get(0), "and its head");
                expect(!sink.resets.get(0), "not a reset");
            } finally { follower.stop(); }
        });

        check("gap: the transcript is fetched, the sink gets a reset, and following goes on from the transcript's head", () -> {
            Host host = new Host();
            for (long i = 10; i <= 20; i++) host.add(event(i));
            host.tail = 10;
            host.transcript = new ArrayList<>(Arrays.asList(chunk(18, 1, "agent_message_chunk", "m", "compacted"), event(20)));
            Collect sink = new Collect();
            AcpFollower follower = follower(host, id(), 2, sink);
            try {
                follower.start();
                until("the reset", () -> sink.resetCount() == 1);
                eq(Arrays.asList(18L, 20L), sink.batches.get(0), "the transcript's events");
                expect(sink.resets.get(0), "as a reset");
                eq(20L, sink.heads.get(0), "with the transcript's head");
                eq(20L, follower.cursor(), "the cursor is the head");
                host.add(event(21));
                until("event 21", () -> sink.seqs().contains(21L));
                eq(Arrays.asList(21L), sink.batches.get(sink.batches.size() - 1), "the live event");
                expect(!sink.resets.get(sink.resets.size() - 1), "not a reset");
                eq(1, host.calls("/transcript"), "one transcript fetch");
                expect(host.calls("after=20") >= 1, "following continues after the head");
                eq(0, sink.phase(AcpFollower.Phase.RECONNECTING), "a gap is not a failure");
            } finally { follower.stop(); }
        });

        check("a hole in the seq numbers is a resync from the transcript", () -> {
            Host host = new Host();
            host.add(event(1));
            host.add(event(2));
            Collect sink = new Collect();
            AcpFollower follower = follower(host, id(), 0, sink);
            try {
                follower.start();
                until("events 1 and 2", () -> sink.seqs().size() == 2);
                host.transcript = new ArrayList<>(Arrays.asList(chunk(6, 1, "agent_message_chunk", "m", "whole")));
                host.add(event(6)); // 3 to 5 were trimmed between two polls
                until("the reset", () -> sink.resetCount() == 1);
                eq(Arrays.asList(6L), sink.batches.get(sink.batches.size() - 1), "the transcript's events");
                eq(Arrays.asList(1L, 2L, 6L), sink.seqs(), "event 6 comes once, from the transcript");
                eq(6L, follower.cursor(), "cursor");
                host.add(event(7));
                until("event 7", () -> sink.seqs().contains(7L));
                eq(1, host.calls("/transcript"), "one fetch");
            } finally { follower.stop(); }
        });

        check("400 bad_cursor (a recreated session) is a resync, not a failure", () -> {
            Host host = new Host();
            for (long i = 1; i <= 3; i++) host.add(event(i));
            host.transcript = new ArrayList<>(Arrays.asList(event(3)));
            Collect sink = new Collect();
            AcpFollower follower = follower(host, id(), 50, sink);
            try {
                follower.start();
                until("the reset", () -> sink.resetCount() == 1);
                eq(3L, follower.cursor(), "cursor from the transcript");
                host.add(event(4));
                until("event 4", () -> sink.seqs().contains(4L));
                eq(0, sink.phase(AcpFollower.Phase.RECONNECTING), "not reported as a failure");
                expect(host.calls("after=50") >= 1 && host.calls("after=3") >= 1, "asked from 50, then from 3");
            } finally { follower.stop(); }
        });

        check("a cursor of -1 starts from the transcript", () -> {
            Host host = new Host();
            host.add(event(1));
            host.add(event(2));
            host.transcript = new ArrayList<>(Arrays.asList(event(1), event(2)));
            Collect sink = new Collect();
            AcpFollower follower = follower(host, id(), -1, sink);
            try {
                follower.start();
                until("the reset", () -> sink.resetCount() == 1);
                expect(host.calls.get(0).contains("/transcript"), "the first call is the transcript: " + host.calls.get(0));
                eq(2L, follower.cursor(), "cursor");
                host.add(event(3));
                until("event 3", () -> sink.seqs().contains(3L));
            } finally { follower.stop(); }
        });

        check("404 is Status GONE and the loop ends for good", () -> {
            Host host = new Host();
            host.gone = true;
            Collect sink = new Collect();
            String id = id();
            AcpFollower follower = follower(host, id, 0, sink);
            try {
                follower.start();
                until("GONE", () -> sink.phase(AcpFollower.Phase.GONE) == 1);
                until("the thread ends", () -> !alive(id));
                int calls = host.calls.size();
                pause(200);
                eq(calls, host.calls.size(), "no further call");
                eq(0, sink.phase(AcpFollower.Phase.RECONNECTING), "it did not try again");
            } finally { follower.stop(); }
        });

        check("a phone that is not paired is Status UNPAIRED and the loop ends", () -> {
            Host host = new Host();
            host.unpaired = true;
            Collect sink = new Collect();
            String id = id();
            AcpFollower follower = follower(host, id, 0, sink);
            try {
                follower.start();
                until("UNPAIRED", () -> sink.phase(AcpFollower.Phase.UNPAIRED) == 1);
                until("the thread ends", () -> !alive(id));
                eq(1, host.calls.size(), "one call only");
                eq(0, sink.phase(AcpFollower.Phase.RECONNECTING), "no retry");
            } finally { follower.stop(); }
        });

        check("failures are RECONNECTING with a growing delay, capped at the last step, and the cursor survives them", () -> {
            Host host = new Host();
            host.add(event(1));
            for (int i = 0; i < 4; i++) host.faults.add(new IOException("down " + i));
            Collect sink = new Collect();
            AcpFollower follower = follower(host, id(), 0, sink);
            try {
                follower.start();
                until("live again", () -> sink.seqs().size() == 1 && sink.phase(AcpFollower.Phase.LIVE) == 1);
                List<AcpFollower.Status> statuses = sink.statuses();
                List<AcpFollower.Status> down = new ArrayList<>();
                for (AcpFollower.Status status : statuses) if (status.phase == AcpFollower.Phase.RECONNECTING) down.add(status);
                eq(4, down.size(), "four failures reported");
                long[] base = {40, 80, 160, 160};
                for (int i = 0; i < 4; i++) {
                    eq(i + 1, down.get(i).failures, "failure count " + i);
                    expect(down.get(i).retryInMillis >= base[i] * 0.8 - 1 && down.get(i).retryInMillis <= base[i] * 1.2 + 1, "delay " + i + " is the step with about 20 % jitter: " + down.get(i).retryInMillis);
                    expect(down.get(i).message.contains("down " + i), "the error's message is carried");
                }
                expect(down.get(0).retryInMillis < down.get(1).retryInMillis && down.get(1).retryInMillis < down.get(2).retryInMillis, "the delay grows");
                eq(AcpFollower.Phase.LIVE, statuses.get(statuses.size() - 1).phase, "live at the end");
                eq(0, statuses.get(statuses.size() - 1).failures, "failures reset");
                eq(seqs(1, 1), sink.seqs(), "event 1 once");
            } finally { follower.stop(); }
        });

        check("a host's retry_after is a floor for the delay", () -> {
            Host host = new Host();
            host.faults.add(Host.reply(503, o("error", "busy", "code", "busy", "retry_after", 0.5)));
            Collect sink = new Collect();
            AcpFollower follower = follower(host, id(), 0, sink);
            try {
                follower.start();
                until("reconnecting", () -> sink.phase(AcpFollower.Phase.RECONNECTING) == 1);
                expect(sink.statuses().get(0).retryInMillis >= 500, "at least 0.5 s: " + sink.statuses().get(0).retryInMillis);
                until("live again", () -> sink.phase(AcpFollower.Phase.LIVE) == 1);
            } finally { follower.stop(); }
        });

        check("a 200 whose body is not JSON, and a 5xx, are failures that are retried", () -> {
            Host host = new Host();
            host.faults.add(new PhoneLink.Reply(200, "<html>proxy error</html>".getBytes(StandardCharsets.UTF_8)));
            host.faults.add(Host.reply(500, o("error", "internal", "code", "internal")));
            host.add(event(1));
            Collect sink = new Collect();
            AcpFollower follower = follower(host, id(), 0, sink);
            try {
                follower.start();
                until("event 1", () -> sink.seqs().size() == 1);
                eq(2, sink.phase(AcpFollower.Phase.RECONNECTING), "two failures");
                eq(0, sink.phase(AcpFollower.Phase.GONE) + sink.phase(AcpFollower.Phase.UNPAIRED), "neither is final");
            } finally { follower.stop(); }
        });

        check("wake() ends a wait between failures at once", () -> {
            Host host = new Host();
            host.add(event(1));
            host.faults.add(Host.reply(503, o("error", "busy", "code", "busy", "retry_after", 30.0)));
            Collect sink = new Collect();
            AcpFollower follower = follower(host, id(), 0, sink);
            try {
                follower.start();
                until("a 30 s wait", () -> sink.phase(AcpFollower.Phase.RECONNECTING) == 1);
                expect(sink.statuses().get(0).retryInMillis >= 30_000, "a long wait: " + sink.statuses().get(0).retryInMillis);
                pause(100);
                eq(0, sink.seqs().size(), "still waiting");
                follower.wake();
                until("the next poll", 2000, () -> sink.seqs().size() == 1);
                eq(1, sink.phase(AcpFollower.Phase.LIVE), "live");
            } finally { follower.stop(); }
        });

        check("stop() ends the thread, also in the middle of a long wait, and nothing is delivered afterwards", () -> {
            Host host = new Host();
            Collect sink = new Collect();
            String id = id();
            AcpFollower follower = follower(host, id, 0, sink);
            follower.start();
            until("running", () -> alive(id) && host.calls.size() >= 1);
            follower.stop();
            until("the thread ends", 3000, () -> !alive(id));
            int delivered = sink.batches.size();
            host.add(event(1));
            pause(400);
            eq(delivered, sink.batches.size(), "no delivery after stop");
            Host slow = new Host();
            slow.faults.add(Host.reply(503, o("error", "busy", "code", "busy", "retry_after", 30.0)));
            Collect slowSink = new Collect();
            String slowId = id();
            AcpFollower waiting = follower(slow, slowId, 0, slowSink);
            waiting.start();
            until("a 30 s wait", () -> slowSink.phase(AcpFollower.Phase.RECONNECTING) == 1);
            waiting.stop();
            until("the thread ends without waiting 30 s", 2000, () -> !alive(slowId));
        });

        // --- the link ------------------------------------------------------------------------------------------------------

        check("the path prefix is /v1/acp for the app and /vm/v1/acp for Linux mode, on every route", () -> {
            Recorder app = new Recorder(), vm = new Recorder();
            AcpLink a = new AcpLink(app, AcpLink.APP, CLIENT), v = new AcpLink(vm, AcpLink.VM, CLIENT);
            for (AcpLink l : new AcpLink[] {a, v}) {
                l.harnesses(false); l.sessions(50); l.snapshot("s1"); l.events("s1", 3, 0, 0); l.transcript("s1", 0, 0); l.attach("s1", "Pixel");
                l.create("omp", "T", null, null, null, "key"); l.rpc("s1", AcpLink.request("r1", "session/prompt", o())); l.close("s1"); l.delete("s1", false); l.files("s1", new java.io.ByteArrayOutputStream());
            }
            for (String path : app.paths) expect(path.startsWith("/v1/acp/") || path.startsWith("DOWNLOAD /v1/acp/"), "app path: " + path);
            for (String path : vm.paths) expect(path.startsWith("/vm/v1/acp/") || path.startsWith("DOWNLOAD /vm/v1/acp/"), "vm path: " + path);
            eq(app.paths.size(), vm.paths.size(), "the same routes");
            eq("/v1/acp/sessions/s1/events?after=3", app.paths.get(3), "events route");
            eq("DOWNLOAD /vm/v1/acp/sessions/s1/files", vm.last(), "files route");
            eq("app", a.backend, "backend");
        });

        check("a client id must be 16 to 64 characters of A-Z a-z 0-9 _ -", () -> {
            Recorder r = new Recorder();
            for (String bad : new String[] {"", "short", "has space 0123456789", "colon:0123456789abcd", "x" + new String(new char[64]).replace('\0', 'y')}) {
                try { new AcpLink(r, "app", bad); throw new AssertionError("accepted <" + bad + ">"); } catch (IllegalArgumentException expected) { /* right */ }
            }
            new AcpLink(r, "app", "0123456789abcdef");
            new AcpLink(r, "app", new String(new char[64]).replace('\0', 'z'));
            expect(AcpLink.newClientId().matches("[A-Za-z0-9_-]{16,64}"), "a made client id is valid");
            expect(!AcpLink.newClientId().equals(AcpLink.newClientId()), "and random");
            eq(12, AcpLink.token(12).length(), "token length");
        });

        check("create sends the Idempotency-Key, and the same key again returns the host's replayed id", () -> {
            Recorder r = new Recorder().then(Host.reply(201, o("id", "0123456789abcdef", "state", "queued")), Host.reply(200, o("id", "0123456789abcdef", "replayed", true)));
            AcpLink link = link(r);
            Map<String, Object> config = o("mode", "plan", "verbose", true);
            Map<String, Object> first = link.create("omp", "My title", config, o("elicitation_form", false), null, "k-abc");
            Map<String, Object> second = link.create("omp", "My title", config, o("elicitation_form", false), null, "k-abc");
            eq("k-abc", r.keys.get(0), "key on the first");
            eq("k-abc", r.keys.get(1), "the same key on the retry");
            eq("POST", r.methods.get(0), "method");
            eq("/v1/acp/sessions", r.paths.get(0), "path");
            eq(r.bodies.get(0), r.bodies.get(1), "the same body");
            Map<String, Object> body = AcpValues.map(Json.parse(r.bodies.get(0)));
            eq("omp", body.get("harness"), "harness");
            eq("My title", body.get("title"), "title");
            eq("plan", AcpValues.map(body, "config").get("mode"), "config");
            eq(Boolean.TRUE, AcpValues.map(body, "config").get("verbose"), "a boolean stays a boolean");
            eq(Boolean.FALSE, AcpValues.map(body, "features").get("elicitation_form"), "features");
            eq("0123456789abcdef", first.get("id"), "id");
            eq(Boolean.TRUE, second.get("replayed"), "replayed");
            eq(first.get("id"), second.get("id"), "no second session");
            link.create("omp", "", null, null, null, "k-2");
            Map<String, Object> bare = AcpValues.map(Json.parse(r.bodies.get(2)));
            eq(Arrays.asList("harness"), new ArrayList<>(bare.keySet()), "empty title, config and features are left out");
        });

        check("upload posts base64 files to .../files?client=<id> once (no repeat), and reads where the host stored them", () -> {
            Recorder r = new Recorder().then(ok(o("files", list(o("name", "a b.txt", "path", "/w/a b.txt", "uri", "file:///w/a%20b.txt", "size", 3L, "renamed", false)))),
                new IOException("no answer"));
            AcpLink link = link(r);
            java.util.Map<String, byte[]> files = new java.util.LinkedHashMap<>();
            files.put("a b.txt", "hey".getBytes(StandardCharsets.UTF_8));
            java.util.List<AcpDocs.Stored> stored = link.upload("s1", files);
            eq("/v1/acp/sessions/s1/files?client=" + CLIENT, r.last(), "the route");
            eq("POST", r.methods.get(0), "a POST");
            eq("aGV5", AcpValues.map(AcpValues.map(Json.parse(r.bodies.get(0))), "files").get("a b.txt"), "base64 of the bytes");
            eq(1, stored.size(), "one file");
            eq("file:///w/a%20b.txt", stored.get(0).uri, "its URI");
            eq("/w/a b.txt", stored.get(0).path, "its path");
            boolean threw = false;
            try { link.upload("s1", files); } catch (IOException expected) { threw = true; }
            expect(threw, "a lost answer is thrown, not repeated");
            eq(2, r.methods.size(), "two requests, no retry");
        });

        check("rpc, close and delete carry ?client=<id>; reads and create do not", () -> {
            Recorder r = new Recorder();
            AcpLink link = link(r);
            link.rpc("s1", AcpLink.request("r1", "session/prompt", o("sessionId", "s1")));
            eq("/v1/acp/sessions/s1/rpc?client=" + CLIENT, r.last(), "rpc");
            eq("r1", AcpValues.map(Json.parse(r.bodies.get(0))).get("id"), "the frame is the body");
            link.close("s1");
            eq("/v1/acp/sessions/s1/close?client=" + CLIENT, r.last(), "close");
            link.delete("s1", false);
            eq("/v1/acp/sessions/s1/delete?client=" + CLIENT, r.last(), "delete");
            eq("delete", AcpValues.map(Json.parse(r.bodies.get(r.bodies.size() - 1))).get("harness_copy"), "the agent's copy goes too unless the user keeps it");
            link.delete("s1", true);
            eq("keep", AcpValues.map(Json.parse(r.bodies.get(r.bodies.size() - 1))).get("harness_copy"), "keep asked for");
            link.snapshot("s1");
            expect(!r.last().contains("client="), "a read has no client");
            link.attach("s1", "Pixel");
            eq(CLIENT, AcpValues.map(Json.parse(r.bodies.get(r.bodies.size() - 1))).get("client"), "attach names the client in its body");
            eq("Pixel", AcpValues.map(Json.parse(r.bodies.get(r.bodies.size() - 1))).get("name"), "and the device name");
        });

        check("409 not_controller is NotController with the controller's map; other errors are plain Failures with status, code and retry_after", () -> {
            Recorder r = new Recorder().then(Host.reply(409, o("error", "another phone controls it", "code", "not_controller", "controller", o("client", "c-other", "name", "Tablet", "since", 5.0))),
                failure(409, "turn_active"), failure(404, "not_found"), Host.reply(503, o("error", "busy", "code", "busy", "retry_after", 2.0)),
                new PhoneLink.Reply(502, "<html>bad gateway</html>".getBytes(StandardCharsets.UTF_8)), new PhoneLink.Reply(200, "nope".getBytes(StandardCharsets.UTF_8)));
            AcpLink link = link(r);
            try { link.rpc("s1", o()); throw new AssertionError("no exception"); } catch (AcpLink.NotController taken) {
                eq(409, taken.status, "status");
                eq("not_controller", taken.code, "code");
                eq("Tablet", taken.controller.get("name"), "controller name");
                eq("c-other", taken.controller.get("client"), "controller client");
                expect(!taken.transientFailure(), "a retry does not help");
            }
            try { link.rpc("s1", o()); throw new AssertionError("no exception"); } catch (AcpLink.Failure other) {
                expect(!(other instanceof AcpLink.NotController), "another 409 is not NotController");
                eq("turn_active", other.code, "code");
            }
            try { link.snapshot("s1"); throw new AssertionError("no exception"); } catch (AcpLink.Failure notFound) {
                eq(404, notFound.status, "404");
                expect(!notFound.transientFailure(), "404 is final");
            }
            try { link.snapshot("s1"); throw new AssertionError("no exception"); } catch (AcpLink.Failure busy) {
                eq(2.0, busy.retryAfter, "retry_after");
                expect(busy.transientFailure(), "503 is transient");
            }
            try { link.snapshot("s1"); throw new AssertionError("no exception"); } catch (AcpLink.Failure html) {
                eq(502, html.status, "a body that is not JSON still has its status");
                expect(html.transientFailure(), "502 is transient");
            }
            try { link.snapshot("s1"); throw new AssertionError("no exception"); } catch (AcpLink.Failure html) {
                throw new AssertionError("a 200 that is not JSON is not a Failure of the host");
            } catch (IOException notUnderstood) { /* right: no answer that can be used */ }
            expect(new AcpLink.Failure(429, "x", "m", 0, o()).transientFailure() && !new AcpLink.Failure(501, "x", "m", 0, o()).transientFailure()
                && !new AcpLink.Failure(400, "x", "m", 0, o()).transientFailure(), "429 transient, 501 and 400 not");
        });

        check("answer(): already_answered after a try that may have landed is accepted-uncertain; on a first try it is a Failure", () -> {
            Recorder first = new Recorder().then(failure(409, "already_answered"));
            try { link(first).answer("s1", "a7", AcpLink.selectedOutcome("ok"), new FakeClock()); throw new AssertionError("a first try that meets already_answered must throw"); }
            catch (AcpLink.Failure failed) { eq("already_answered", failed.code, "code"); eq(1, first.paths.size(), "one call"); }
            FakeClock clock = new FakeClock();
            Recorder dropped = new Recorder().then(new IOException("the answer was lost"), failure(409, "already_answered"));
            Map<String, Object> result = link(dropped).answer("s1", "a7", AcpLink.selectedOutcome("ok"), clock);
            eq(Boolean.TRUE, result.get("already_answered"), "uncertain: already answered");
            expect(result.containsKey("accepted") && result.get("accepted") == null, "and not confirmed accepted");
            eq(Arrays.asList(1000L), clock.slept, "one pause before the second try");
            eq(dropped.bodies.get(0), dropped.bodies.get(1), "the same frame again");
            Map<String, Object> frame = AcpValues.map(Json.parse(dropped.bodies.get(0)));
            eq("a7", frame.get("id"), "the frame answers the request id");
            eq("selected", AcpValues.map(AcpValues.map(frame, "result"), "outcome").get("outcome"), "a permission outcome");
            eq("ok", AcpValues.map(AcpValues.map(frame, "result"), "outcome").get("optionId"), "the option");
            Recorder after5xx = new Recorder().then(failure(503, "busy"), failure(409, "already_answered"));
            eq(Boolean.TRUE, link(after5xx).answer("s1", "a7", AcpLink.selectedOutcome("ok"), new FakeClock()).get("already_answered"), "also after a 5xx");
            Recorder plain = new Recorder().then(new IOException("lost"), Host.reply(202, o("accepted", true, "seq", 9L)));
            eq(Boolean.TRUE, link(plain).answer("s1", "a7", AcpLink.selectedOutcome("ok"), new FakeClock()).get("accepted"), "a retry that lands is accepted");
            Recorder refused = new Recorder().then(failure(400, "bad_option"));
            try { link(refused).answer("s1", "a7", AcpLink.selectedOutcome("zz"), new FakeClock()); throw new AssertionError("no exception"); }
            catch (AcpLink.Failure bad) { eq("bad_option", bad.code, "a 4xx is thrown at once"); eq(1, refused.paths.size(), "without a retry"); }
        });

        check("rpcRepeating retries what may have landed (no answer, 5xx) with growing pauses, and throws a 4xx or an unpaired phone at once", () -> {
            FakeClock clock = new FakeClock();
            Recorder r = new Recorder().then(new IOException("lost"), failure(503, "busy"), Host.reply(202, o("accepted", true, "seq", 4L, "replayed", true)));
            Map<String, Object> done = link(r).rpcRepeating("s1", AcpLink.request("p-1", "session/prompt", o()), 3, clock);
            eq(Boolean.TRUE, done.get("accepted"), "the third try lands");
            eq(Arrays.asList(1000L, 2000L), clock.slept, "pauses");
            eq(1, new java.util.HashSet<>(r.bodies).size(), "the same frame every time (same JSON-RPC id)");
            Recorder allFail = new Recorder().then(new IOException("a"), new IOException("b"), new IOException("c"));
            try { link(allFail).rpcRepeating("s1", o(), 3, new FakeClock()); throw new AssertionError("no exception"); } catch (IOException last) { eq("c", last.getMessage(), "the last error is thrown"); }
            Recorder bad = new Recorder().then(failure(409, "turn_active"));
            try { link(bad).rpcRepeating("s1", o(), 3, new FakeClock()); throw new AssertionError("no exception"); } catch (AcpLink.Failure refused) { eq(1, bad.paths.size(), "a 4xx is not repeated"); }
            Recorder unpaired = new Recorder().then(new PhoneLink.NotPairedException("not paired"));
            try { link(unpaired).rpcRepeating("s1", o(), 3, new FakeClock()); throw new AssertionError("no exception"); } catch (PhoneLink.NotPairedException expected) { eq(1, unpaired.paths.size(), "not repeated"); }
        });

        check("prompt, cancel and set_mode build their frames", () -> {
            Recorder r = new Recorder();
            AcpLink link = link(r);
            link.prompt("s1", "p-abc", AcpLink.textBlocks("hello"), new FakeClock());
            Map<String, Object> prompt = AcpValues.map(Json.parse(r.bodies.get(0)));
            eq("2.0", prompt.get("jsonrpc"), "jsonrpc");
            eq("p-abc", prompt.get("id"), "the caller's id is the idempotency key");
            eq("session/prompt", prompt.get("method"), "method");
            eq("hello", AcpValues.maps(AcpValues.map(prompt, "params").get("prompt")).get(0).get("text"), "the text block");
            link.cancel("s1", new FakeClock(), null);
            Map<String, Object> cancel = AcpValues.map(Json.parse(r.bodies.get(1)));
            eq("session/cancel", cancel.get("method"), "cancel");
            expect(!cancel.containsKey("id"), "a notification has no id");
            link.setMode("s1", "plan", new FakeClock());
            Map<String, Object> mode = AcpValues.map(Json.parse(r.bodies.get(2)));
            eq("session/set_mode", mode.get("method"), "set_mode");
            eq("plan", AcpValues.map(mode, "params").get("modeId"), "mode id");
            expect(!AcpValues.str(mode, "id").isEmpty(), "with an id");
        });

        check("setConfigOption sends type boolean only for a boolean value", () -> {
            Recorder r = new Recorder();
            AcpLink link = link(r);
            link.setConfigOption("s1", "verbose", Boolean.TRUE, new FakeClock());
            Map<String, Object> bool = AcpValues.map(AcpValues.map(Json.parse(r.bodies.get(0))), "params");
            eq("boolean", bool.get("type"), "type");
            eq(Boolean.TRUE, bool.get("value"), "value");
            eq("verbose", bool.get("configId"), "configId");
            link.setConfigOption("s1", "model", "smart", new FakeClock());
            Map<String, Object> select = AcpValues.map(AcpValues.map(Json.parse(r.bodies.get(1))), "params");
            expect(!select.containsKey("type"), "a select option has no type");
            eq("smart", select.get("value"), "value");
            link.setConfigOption("s1", "verbose", Boolean.FALSE, new FakeClock());
            eq("boolean", AcpValues.map(AcpValues.map(Json.parse(r.bodies.get(2))), "params").get("type"), "false is boolean too");
        });

        check("events() clamps wait to 25 and leaves it out at 0 or below; transcript() builds its query", () -> {
            Recorder r = new Recorder();
            AcpLink link = link(r);
            link.events("s1", 7, 99, 0);
            eq("/v1/acp/sessions/s1/events?after=7&wait=25", r.last(), "clamped");
            link.events("s1", 7, 25, 0);
            expect(r.last().endsWith("&wait=25"), "25 stays");
            link.events("s1", 7, 10, 200);
            eq("/v1/acp/sessions/s1/events?after=7&wait=10&limit=200", r.last(), "limit");
            link.events("s1", 7, 0, 0);
            eq("/v1/acp/sessions/s1/events?after=7", r.last(), "no wait");
            link.events("s1", 7, -5, 0);
            eq("/v1/acp/sessions/s1/events?after=7", r.last(), "a negative wait");
            link.transcript("s1", 0, 0);
            eq("/v1/acp/sessions/s1/transcript", r.last(), "newest page");
            link.transcript("s1", 40, 0);
            eq("/v1/acp/sessions/s1/transcript?before=40", r.last(), "before");
            link.transcript("s1", 0, 30);
            eq("/v1/acp/sessions/s1/transcript?limit=30", r.last(), "limit");
            link.transcript("s1", 40, 30);
            eq("/v1/acp/sessions/s1/transcript?before=40&limit=30", r.last(), "both");
        });

        check("a Page reads head, tail, epoch, gap, more, state, the host's clock and the events", () -> {
            Recorder r = new Recorder().then(ok(o("head", 412L, "tail", 3L, "epoch", 2L, "gap", true, "more", true, "state", "running", "now", 1790000000.5,
                "events", list(event(5), "not an event", event(6)))), ok(o()));
            AcpLink.Page page = link(r).events("s1", 0, 0, 0);
            eq(412L, page.head, "head"); eq(3L, page.tail, "tail"); eq(2L, page.epoch, "epoch");
            expect(page.gap && page.more, "gap and more");
            eq("running", page.state, "state");
            eq(1790000000.5, page.now, "now");
            eq(2, page.events.size(), "only the objects among the events");
            AcpLink.Page empty = link(r).events("s1", 0, 0, 0);
            expect(!empty.gap && !empty.more && empty.events.isEmpty() && empty.head == 0 && empty.state.isEmpty() && empty.now == 0, "an empty body is an empty page");
        });

        check("harness-sessions queries built by AcpLink pass the phone's real allow-list: a cursor with slash, plus, equals, space and ampersand; a percent cannot be carried (CLIENT-06)", () -> {
            Recorder r = new Recorder();
            AcpLink link = link(r);
            for (String cursor : new String[] {"abc", "a/b", "a+b", "a=b", "a b", "a&b#c", "p/q+r=s t&u", "~._-@:,/"}) {
                link.harnessSessions("codex", cursor);
                String target = r.last();
                int question = target.indexOf('?');
                expect(PhoneListener.allowed("GET", target.substring(0, question), target.substring(question + 1)), "the door refuses " + target + " for cursor " + cursor);
                eq(cursor, java.net.URLDecoder.decode(target.substring(target.indexOf("cursor=") + 7), "UTF-8"), "the host's one decoding gives the cursor back");
            }
            link.harnessSessions("codex", "a/b");
            eq("/v1/acp/harness-sessions?harness=codex&cursor=a/b", r.last(), "a slash stays a slash");
            int before = r.paths.size();
            for (String bad : new String[] {"100%", "%2F", "caf\u00e9", "line\nbreak"}) {
                try { link.harnessSessions("codex", bad); throw new AssertionError("sent " + bad); } catch (AcpLink.Failure refused) { eq(400, refused.status, "refused in words"); }
            }
            eq(before, r.paths.size(), "nothing was sent for a value the door cannot carry");
        });

        check("send-next, steering, import and fork build the host's frames and routes (docs/ACP.md 6.4 to 6.8)", () -> {
            Recorder r = new Recorder();
            AcpLink link = link(r);
            link.dequeue("s1", "p-9", new FakeClock());
            eq("/v1/acp/sessions/s1/rpc?client=" + CLIENT, r.last(), "dequeue goes through rpc");
            Map<String, Object> dequeue = AcpValues.map(Json.parse(r.bodies.get(0)));
            eq("_phoneagent/dequeue", dequeue.get("method"), "method");
            expect(!dequeue.containsKey("id"), "a notification");
            eq("p-9", AcpValues.map(dequeue, "params").get("requestId"), "the phone's own JSON-RPC id");
            link.steer("s1", "s-1", AcpLink.textBlocks("use tabs"), new FakeClock());
            Map<String, Object> steer = AcpValues.map(Json.parse(r.bodies.get(1)));
            eq("_session/steering", steer.get("method"), "method");
            eq("s-1", steer.get("id"), "a request with the caller's id");
            eq("use tabs", AcpValues.maps(AcpValues.map(steer, "params").get("prompt")).get(0).get("text"), "the blocks");
            link.harnessSessions("codex", "");
            eq("/v1/acp/harness-sessions?harness=codex", r.last(), "list route");
            link.harnessSessions("codex", "a b&c");
            eq("/v1/acp/harness-sessions?harness=codex&cursor=a%20b%26c", r.last(), "cursor is encoded as the phone's front door takes it");
            link.importSession("claude", "abc-1", "T");
            eq("/v1/acp/sessions/import", r.last(), "import route");
            Map<String, Object> imported = AcpValues.map(Json.parse(r.bodies.get(r.bodies.size() - 1)));
            eq("claude", imported.get("harness"), "harness");
            eq("abc-1", imported.get("session_id"), "the agent's own id");
            link.fork("s1", null);
            eq("/v1/acp/sessions/s1/fork?client=" + CLIENT, r.last(), "fork route needs the client");
            eq("{}", r.bodies.get(r.bodies.size() - 1), "no title, no field");
        });

        // --- round 4: the new-task steps, the cancel fence, delete without a takeover, the prompt's size, an answer that may not have landed ---

        check("new task: cancel while the create is in flight keeps the session and sends nothing more; a pairing change holds before and between the steps (S5-01, S5-06)", () -> {
            final boolean[] cancelled = {false};
            final String[] pin = {"pinA"};
            final List<String> calls = new ArrayList<>();
            AcpLink.Transport transport = new AcpLink.Transport() {
                @Override public PhoneLink.Reply call(String method, String path, byte[] body, String key) {
                    calls.add(path);
                    if (path.endsWith("/sessions")) { cancelled[0] = cancelRequested[0]; if (pinChange[0] != null) pin[0] = pinChange[0]; return ok(o("id", "0123456789abcdef")); }
                    return ok(o("accepted", true));
                }
                @Override public int download(String path, OutputStream sink) { return 200; }
            };
            AcpLink acp = new AcpLink(transport, "app", CLIENT);
            AcpRecords records = new AcpRecords(new MemoryStore());
            AcpRecords.PendingCreate start = new AcpRecords.PendingCreate("k-key-0123456789abcdef", "app", "omp", "t", "do it", "p-1", null, 1L, null, "pinA", "");
            records.setPendingCreate(start);
            AcpCreateFlow.Stop stop = new AcpCreateFlow.Stop() { @Override public boolean stopped() { return cancelled[0]; } };
            AcpCreateFlow.Device device = new AcpCreateFlow.Device() { @Override public String pin() { return pin[0]; } };

            cancelRequested[0] = true; pinChange[0] = null;
            AcpCreateFlow flow = new AcpCreateFlow(records, start, stop, device, "phone");
            eq(AcpCreateFlow.Result.STOPPED, flow.step(acp), "cancelled during the create");
            eq(1, calls.size(), "only the create was sent: no attach, no prompt");
            eq("0123456789abcdef", flow.pending.sessionId, "the session that was made is kept");
            eq("0123456789abcdef", records.pendingCreate().sessionId, "and recorded");

            calls.clear(); cancelled[0] = false; cancelRequested[0] = false; pinChange[0] = "pinB"; pin[0] = "pinA";
            AcpRecords.PendingCreate again = new AcpRecords.PendingCreate("k-key-0123456789abcdef", "app", "omp", "t", "do it", "p-1", null, 1L, null, "pinA", "");
            AcpCreateFlow moved = new AcpCreateFlow(records, again, stop, device, "phone");
            eq(AcpCreateFlow.Result.HELD, moved.step(acp), "the phone was paired with another device while the create was in flight");
            for (String path : calls) expect(path.endsWith("/sessions"), "nothing but the create was sent: " + path);

            calls.clear(); pinChange[0] = null; pin[0] = "pinB";
            eq(AcpCreateFlow.Result.HELD, new AcpCreateFlow(records, again, stop, device, "phone").step(acp), "paired with another device when resumed: held");
            eq(0, calls.size(), "nothing sent at all");

            calls.clear(); pin[0] = "pinA";
            AcpCreateFlow done = new AcpCreateFlow(records, again, stop, device, "phone");
            eq(AcpCreateFlow.Result.OPENED, done.step(acp), "the ordinary run");
            eq(3, calls.size(), "create, attach, prompt");
            expect(calls.get(1).endsWith("/attach") && calls.get(2).contains("/rpc"), "in that order: " + calls);
        });

        check("Continue in the Claude app: the create body carries features.continue_native only when it was on at Start, on every try; the setting goes as the notification _phoneagent/remote_control", () -> {
            final List<String> created = new ArrayList<>(), rpcs = new ArrayList<>();
            AcpLink.Transport transport = new AcpLink.Transport() {
                @Override public PhoneLink.Reply call(String method, String path, byte[] body, String key) {
                    String text = body == null ? "" : new String(body, StandardCharsets.UTF_8);
                    if (path.endsWith("/sessions")) { created.add(text); return ok(o("id", "0123456789abcdef")); }
                    if (path.contains("/rpc")) rpcs.add(text);
                    return ok(o("accepted", true));
                }
                @Override public int download(String path, OutputStream sink) { return 200; }
            };
            AcpLink acp = new AcpLink(transport, "app", CLIENT);
            AcpCreateFlow.Stop never = new AcpCreateFlow.Stop() { @Override public boolean stopped() { return false; } };
            AcpCreateFlow.Device device = new AcpCreateFlow.Device() { @Override public String pin() { return "pinA"; } };
            for (boolean on : new boolean[] {true, false}) {
                AcpRecords records = new AcpRecords(new MemoryStore());
                AcpRecords.PendingCreate start = new AcpRecords.PendingCreate("k-key-0123456789abcdef", "app", "claude", "t", "", "p-1", null, 1L, null, "pinA", "", on);
                records.setPendingCreate(start);
                eq(AcpCreateFlow.Result.OPENED, new AcpCreateFlow(records, start, never, device, "phone").step(acp), "made");
                Map<String, Object> features = AcpValues.map(AcpValues.map(Json.parse(created.get(created.size() - 1))), "features");
                eq(on ? Boolean.TRUE : null, features.get("continue_native"), "sent only when on: " + features);
                eq(on, start.continueNative, "the record holds what was chosen at Start");
            }
            acp.continueNative("0123456789abcdef", false, PhoneLink.SYSTEM);
            Map<String, Object> frame = AcpValues.map(Json.parse(rpcs.get(rpcs.size() - 1)));
            eq("_phoneagent/remote_control", frame.get("method"), "the notification");
            eq(Boolean.FALSE, AcpValues.map(frame, "params").get("enabled"), "off");
            expect(!frame.containsKey("id"), "a notification: it has no id");
        });

        check("the first message's retry never follows a new pairing: it is refused, and not one byte of it reaches the other device (FC4-3-01)", () -> {
            final String[] pin = {"pinA"};
            final List<String> sentTo = new ArrayList<>();
            final int[] prompts = {0};
            AcpLink.Transport transport = new AcpLink.Transport() {
                @Override public PhoneLink.Reply call(String method, String path, byte[] body, String key) throws IOException {
                    sentTo.add(pin[0] + " " + path);
                    if (path.endsWith("/sessions")) return ok(o("id", "0123456789abcdef"));
                    if (path.contains("/rpc") && ++prompts[0] == 1) { pin[0] = "pinB"; throw new IOException("lost"); } // the answer is lost; the user pairs with another device meanwhile
                    return ok(o("accepted", true));
                }
                @Override public int download(String path, OutputStream sink) { return 200; }
            };
            AcpRecords records = new AcpRecords(new MemoryStore());
            AcpRecords.PendingCreate start = new AcpRecords.PendingCreate("k-key-0123456789abcdef", "app", "omp", "t", "do it", "p-1", null, 1L, null, "pinA", "");
            records.setPendingCreate(start);
            AcpCreateFlow.Stop never = new AcpCreateFlow.Stop() { @Override public boolean stopped() { return false; } };
            AcpCreateFlow.Device device = new AcpCreateFlow.Device() { @Override public String pin() { return pin[0]; } };
            AcpCreateFlow flow = new AcpCreateFlow(records, start, never, device, "phone");
            eq(AcpCreateFlow.Result.HELD, flow.step(new AcpLink(transport, "app", CLIENT)), "the retry met another pairing: held, not sent");
            eq(1, prompts[0], "the prompt was tried once, on the device it was made for");
            for (String call : sentTo) expect(call.startsWith("pinA "), "nothing reached the other device: " + sentTo);
            eq("0123456789abcdef", records.pendingCreate().sessionId, "the session that was made stays recorded");
            // the bound link itself: any destination that stops holding refuses every call, the first one included
            Recorder r = new Recorder();
            final boolean[] holds = {false};
            try { new AcpLink(r, "app", CLIENT).bound(() -> holds[0]).prompt("s1", "p-1", AcpLink.textBlocks("x"), new FakeClock()); throw new AssertionError("sent"); } catch (AcpLink.DestinationChanged expected) { }
            eq(0, r.paths.size(), "nothing sent");
        });

        check("preferences: the create request carries exactly AGENTS.md at the root and the first message a note block of its own, both from the list frozen at Send", () -> {
            final List<String> bodies = new ArrayList<>();
            AcpLink.Transport transport = new AcpLink.Transport() {
                @Override public PhoneLink.Reply call(String method, String path, byte[] body, String key) {
                    bodies.add(path + " " + new String(body == null ? new byte[0] : body, java.nio.charset.StandardCharsets.UTF_8));
                    if (path.endsWith("/sessions")) return ok(o("id", "0123456789abcdef"));
                    return ok(o("accepted", true));
                }
                @Override public int download(String path, OutputStream sink) { return 200; }
            };
            AcpCreateFlow.Stop never = new AcpCreateFlow.Stop() { @Override public boolean stopped() { return false; } };
            AcpCreateFlow.Device device = new AcpCreateFlow.Device() { @Override public String pin() { return "pinA"; } };
            AcpLink acp = new AcpLink(transport, "app", CLIENT);
            String frozen = "Keep answers short.\nSee @notes.md";
            AcpRecords records = new AcpRecords(new MemoryStore());
            AcpRecords.PendingCreate start = new AcpRecords.PendingCreate("k-key-0123456789abcdef", "app", "omp", "t", "do it", "p-1", null, 1L, null, "pinA", frozen);
            records.setPendingCreate(start);
            eq(AcpCreateFlow.Result.OPENED, new AcpCreateFlow(records, start, never, device, "phone").step(acp), "created and sent");
            String create = bodies.get(0), prompt = bodies.get(2);
            Map<String, Object> made = AcpValues.map(Json.parse(create.substring(create.indexOf(' ') + 1)));
            Map<String, Object> files = AcpValues.map(made, "files");
            eq(1, files.size(), "one file");
            eq("AGENTS.md", files.keySet().iterator().next(), "its name is the one fixed root name");
            eq(Preferences.fileText(frozen), new String(java.util.Base64.getDecoder().decode((String) files.get("AGENTS.md")), java.nio.charset.StandardCharsets.UTF_8), "the file is the frozen list");
            List<Object> blocks = AcpValues.list(AcpValues.map(AcpValues.map(Json.parse(prompt.substring(prompt.indexOf(' ') + 1))), "params"), "prompt");
            eq(2, blocks.size(), "the user's words and the note");
            eq("do it", AcpValues.str(AcpValues.map(blocks.get(0)), "text"), "the words come first, unchanged");
            expect(AcpValues.map(blocks.get(0)).get("_meta") == null, "the user's block carries no mark");
            expect(AcpValues.bool(AcpValues.map(AcpValues.map(blocks.get(1)), "_meta"), Preferences.NOTE_KEY, false), "the note has its own key");
            expect(!AcpValues.bool(AcpValues.map(AcpValues.map(blocks.get(1)), "_meta"), AcpDocs.HINT_KEY, false), "and is not the attached-files hint");
            eq(frozen, records.pad("app/0123456789abcdef").text, "the task remembers what it was sent");
            expect(!records.pad("app/0123456789abcdef").owed, "the note went with the first message");
        });

        check("preferences: a retry after the list was edited sends the same body under the same key; with no list nothing extra is sent (no 422 key_reused)", () -> {
            final List<String> creates = new ArrayList<>();
            final List<String> prompts = new ArrayList<>();
            final int[] lost = {1};
            AcpLink.Transport transport = new AcpLink.Transport() {
                @Override public PhoneLink.Reply call(String method, String path, byte[] body, String key) throws IOException {
                    String text = new String(body == null ? new byte[0] : body, java.nio.charset.StandardCharsets.UTF_8);
                    if (path.endsWith("/sessions")) { creates.add(text); if (lost[0]-- > 0) throw new IOException("lost"); return ok(o("id", "0123456789abcdef")); }
                    if (path.contains("/rpc")) prompts.add(text);
                    return ok(o("accepted", true));
                }
                @Override public int download(String path, OutputStream sink) { return 200; }
            };
            AcpCreateFlow.Stop never = new AcpCreateFlow.Stop() { @Override public boolean stopped() { return false; } };
            AcpCreateFlow.Device device = new AcpCreateFlow.Device() { @Override public String pin() { return "pinA"; } };
            AcpRecords records = new AcpRecords(new MemoryStore());
            Preferences live = new Preferences(new Preferences.Store() { String t; @Override public String get() { return t; } @Override public boolean put(String json) { t = json; return true; } });
            AcpRecords.PendingCreate start = new AcpRecords.PendingCreate("k-key-0123456789abcdef", "app", "omp", "t", "do it", "p-1", null, 1L, null, "pinA", live.snapshot());
            AcpCreateFlow flow = new AcpCreateFlow(records, start, never, device, "phone");
            try { flow.step(new AcpLink(transport, "app", CLIENT)); throw new AssertionError("no failure"); } catch (IOException expected) { }
            live.edit(0, "Something else entirely."); live.toggle(1); // the user edits the list while the create is retrying
            eq(AcpCreateFlow.Result.OPENED, flow.step(new AcpLink(transport, "app", CLIENT)), "the retry goes through");
            eq(2, creates.size(), "two tries");
            eq(creates.get(0), creates.get(1), "the same body both times");
            expect(!creates.get(1).contains("Something else"), "the edit is not in it");
            // no list: no files, no note
            creates.clear(); prompts.clear(); lost[0] = 0;
            AcpRecords.PendingCreate plain = new AcpRecords.PendingCreate("k-key-1123456789abcdef", "app", "omp", "t", "do it", "p-2", null, 1L, null, "pinA", "");
            new AcpCreateFlow(records, plain, never, device, "phone").step(new AcpLink(transport, "app", CLIENT));
            expect(!creates.get(0).contains("files"), "no files key: " + creates.get(0));
            expect(!prompts.get(0).contains(Preferences.NOTE_KEY), "no note");
            expect(records.pad("app/0123456789abcdef") != null, "the first task keeps its record");
        });

        check("preferences: a create cancelled before the first prompt keeps the note owed, and a failed prompt does too; only an accepted prompt pays it", () -> {
            final boolean[] failPrompt = {false};
            AcpLink.Transport transport = new AcpLink.Transport() {
                @Override public PhoneLink.Reply call(String method, String path, byte[] body, String key) throws IOException {
                    if (path.endsWith("/sessions")) return ok(o("id", "0123456789abcdef"));
                    if (path.contains("/rpc") && failPrompt[0]) throw new IOException("lost");
                    return ok(o("accepted", true));
                }
                @Override public int download(String path, OutputStream sink) { return 200; }
            };
            AcpCreateFlow.Device device = new AcpCreateFlow.Device() { @Override public String pin() { return "pinA"; } };
            // cancelled right after the create: the session is kept, no prompt was sent
            final int[] looks = {0};
            AcpCreateFlow.Stop cancelAfterCreate = new AcpCreateFlow.Stop() { @Override public boolean stopped() { return ++looks[0] >= 2; } };
            AcpRecords records = new AcpRecords(new MemoryStore());
            AcpRecords.PendingCreate start = new AcpRecords.PendingCreate("k-key-0123456789abcdef", "app", "omp", "t", "do it", "p-1", null, 1L, null, "pinA", "Be brief.");
            eq(AcpCreateFlow.Result.STOPPED, new AcpCreateFlow(records, start, cancelAfterCreate, device, "phone").step(new AcpLink(transport, "app", CLIENT)), "cancelled");
            expect(records.pad("app/0123456789abcdef").owed, "the kept session still owes the note: its first send carries it");
            // a prompt that fails leaves it owed; the retry that is accepted pays it
            AcpCreateFlow.Stop never = new AcpCreateFlow.Stop() { @Override public boolean stopped() { return false; } };
            AcpRecords second = new AcpRecords(new MemoryStore());
            AcpRecords.PendingCreate again = new AcpRecords.PendingCreate("k-key-1123456789abcdef", "app", "omp", "t", "do it", "p-2", null, 1L, null, "pinA", "Be brief.");
            failPrompt[0] = true;
            AcpCreateFlow flow = new AcpCreateFlow(second, again, never, device, "phone");
            try { flow.step(new AcpLink(transport, "app", CLIENT)); throw new AssertionError("no failure"); } catch (IOException expected) { }
            expect(second.pad("app/0123456789abcdef").owed, "a prompt that was not accepted pays nothing");
            failPrompt[0] = false;
            eq(AcpCreateFlow.Result.OPENED, flow.step(new AcpLink(transport, "app", CLIENT)), "retried");
            expect(!second.pad("app/0123456789abcdef").owed, "accepted: paid");
        });

        check("preferences: the note decision is frozen with the message id, so a retry after a lost reply sends the same frame (no 422 id_reused)", () -> {
            AcpNoteFreeze freeze = new AcpNoteFreeze();
            expect(!freeze.decide("p-1", false), "first look: not owed");
            expect(!freeze.decide("p-1", true), "owed since (a reset arrived while the reply was lost): the retry still sends the first frame");
            expect(freeze.decide("p-2", true), "a new message follows the record");
            expect(freeze.decide("p-2", false), "and then stays");
            freeze.done("p-2");
            expect(!freeze.decide("p-2", false), "accepted: the id is free");
            freeze.restore("p-9", true);
            expect(freeze.decide("p-9", false), "a decision saved with the screen's state comes back with it");
        });

        check("preferences: a reset older than the newest page is found by reading the pages before it, and the log's end or the cursor stops the reading", () -> {
            final List<Long> asked = new ArrayList<>();
            // newest page starts at seq 90; the reset sits at 40, the cursor (what the phone had shown) is 30
            AcpTimeline.Older older = seq -> {
                asked.add(seq);
                List<Object> events = new ArrayList<>();
                long first = Math.max(1, seq - 30);
                for (long s = first; s < seq; s += 10) events.add(s == 40 ? o("seq", s, "kind", "host", "event", o("type", "context_reset")) : o("seq", s, "kind", "client"));
                return new AcpLink.Page(o("events", events, "more", first > 1));
            };
            expect(AcpTimeline.resetInOlderPages(older, 90, true, 30), "found two pages back");
            eq(2, asked.size(), "read until found");
            asked.clear();
            expect(!AcpTimeline.resetInOlderPages(older, 90, true, 40), "a reset the cursor has passed does not count");
            expect(asked.size() <= 2, "and reading stops at the cursor");
            asked.clear();
            expect(!AcpTimeline.resetInOlderPages(older, 90, false, 0), "no earlier page: nothing to read");
            eq(0, asked.size(), "none asked");
            expect(!AcpTimeline.resetInOlderPages(seq -> { throw new IOException("lost"); }, 90, false, 0), "no read when nothing is older");
            try { AcpTimeline.resetInOlderPages(seq -> { throw new IOException("lost"); }, 90, true, 0); throw new AssertionError("no failure"); } catch (IOException expected) { }
        });
        check("new task: a refresh that started before Start, or while a submission or a held request waits, never draws over it", () -> {
            AcpSubmitFence fence = new AcpSubmitFence();
            int resume = fence.ticket();
            expect(fence.allows(resume), "nothing going on: the refresh may draw");
            fence.begin(); // the user taps Start while the refresh is in flight
            expect(!fence.allows(resume), "the refresh must not bring the form (and Start) back");
            int during = fence.ticket();
            expect(!fence.allows(during), "nor one that starts during the submission");
            fence.end(); // it failed: the form is drawn again by the submission itself
            expect(!fence.allows(resume), "the old refresh stays dropped");
            expect(fence.allows(fence.ticket()), "a new refresh may draw");
            int held = fence.ticket();
            fence.begin(); fence.end(); fence.begin(); // a held request, then a decision, then another submission
            expect(!fence.allows(held), "no draw over the held screen");
        });

        check("preferences: an empty first message creates the folder file and leaves the note owed to the first real message", () -> {
            final List<String> paths = new ArrayList<>();
            AcpLink.Transport transport = new AcpLink.Transport() {
                @Override public PhoneLink.Reply call(String method, String path, byte[] body, String key) {
                    paths.add(path);
                    return path.endsWith("/sessions") ? ok(o("id", "0123456789abcdef")) : ok(o("accepted", true));
                }
                @Override public int download(String path, OutputStream sink) { return 200; }
            };
            AcpCreateFlow.Stop never = new AcpCreateFlow.Stop() { @Override public boolean stopped() { return false; } };
            AcpCreateFlow.Device device = new AcpCreateFlow.Device() { @Override public String pin() { return "pinA"; } };
            AcpRecords records = new AcpRecords(new MemoryStore());
            AcpRecords.PendingCreate start = new AcpRecords.PendingCreate("k-key-0123456789abcdef", "app", "omp", "", "", "p-1", null, 1L, null, "pinA", "Be brief.");
            eq(AcpCreateFlow.Result.OPENED, new AcpCreateFlow(records, start, never, device, "phone").step(new AcpLink(transport, "app", CLIENT)), "created");
            for (String path : paths) expect(!path.contains("/rpc"), "no prompt was sent: " + paths);
            expect(records.pad("app/0123456789abcdef").owed, "the note is owed");
            records.padSent("app/0123456789abcdef");
            expect(!records.pad("app/0123456789abcdef").owed, "paid by the first message");
            records.markOwed("app/0123456789abcdef");
            expect(records.pad("app/0123456789abcdef").owed, "a host context reset owes it again");
        });
        check("cancel is repeated only while the turn it was meant for is still the one running (S5-10)", () -> {
            Recorder r = new Recorder().then(new IOException("lost"), Host.reply(202, o("accepted", true)));
            try { link(r).cancel("s1", new FakeClock(), () -> false); throw new AssertionError("no exception"); } catch (IOException expected) { eq(1, r.paths.size(), "the turn is over: no repeat"); }
            Recorder same = new Recorder().then(new IOException("lost"), Host.reply(202, o("accepted", true)));
            link(same).cancel("s1", new FakeClock(), () -> true);
            eq(2, same.paths.size(), "the same turn: repeated");
            AcpTimeline t = new AcpTimeline();
            t.apply(hostEvent(1, 1, "turn_started"));
            final long mark = t.turnMark();
            final int[] tries = {0};
            Recorder timeline = new Recorder().then(new IOException("lost"), new IOException("lost"), Host.reply(202, o("accepted", true)));
            try {
                link(timeline).cancel("s1", new FakeClock(), () -> { if (++tries[0] == 1) { t.apply(hostEvent(2, 1, "turn_ended")); t.apply(hostEvent(3, 1, "turn_started")); } return t.sameTurn(mark); });
                throw new AssertionError("no exception");
            } catch (IOException expected) { eq(1, timeline.paths.size(), "a new turn began after the lost answer: it is not cancelled by the repeat"); }
        });

        check("deleting is tried without taking control; only a chosen takeover attaches first (S5-04)", () -> {
            Recorder refused = new Recorder().then(Host.reply(409, o("error", "x", "code", "not_controller", "controller", o("client", "c-other"))));
            try { link(refused).deleteSession("s1", true, false, "phone"); throw new AssertionError("no exception"); } catch (AcpLink.NotController expected) { }
            eq(1, refused.paths.size(), "one call");
            expect(refused.paths.get(0).contains("/delete"), "the delete, with no attach before it: " + refused.paths);
            Recorder chosen = new Recorder();
            link(chosen).deleteSession("s1", true, true, "phone");
            eq(2, chosen.paths.size(), "attach and delete");
            expect(chosen.paths.get(0).endsWith("/attach") && chosen.paths.get(1).contains("/delete"), "in that order: " + chosen.paths);
        });

        check("the prompt's size is the UTF-8 JSON bytes of the body that is sent (S5-11)", () -> {
            Recorder r = new Recorder();
            java.util.List<Object> blocks = new ArrayList<>(AcpLink.textBlocks("caf\u00e9 \u00e9\u00e9\u00e9 \uD83D\uDE00 " + rep("x", 1000)));
            blocks.add(o("type", "image", "mimeType", "image/jpeg", "data", rep("A", 5000)));
            link(r).prompt("s1", "p-abc", blocks, new FakeClock());
            eq((long) r.bodies.get(0).getBytes(StandardCharsets.UTF_8).length, AcpLink.promptBytes("s1", "p-abc", blocks), "measured as sent");
            expect(AcpLink.promptBytes("s1", "p-abc", blocks) > r.bodies.get(0).length(), "multi-byte characters count by bytes, not characters");
        });

        check("a prompt whose assembled body is larger than the device takes is refused before one request is made, and one at the limit is sent (S5-11)", () -> {
            Recorder r = new Recorder();
            java.util.List<Object> blocks = new ArrayList<>(AcpLink.textBlocks("hello"));
            blocks.add(o("type", "image", "mimeType", "image/jpeg", "data", rep("A", 3000)));
            long size = AcpLink.promptBytes("s1", "p-big", blocks);
            try { link(r).prompt("s1", "p-big", blocks, new FakeClock(), size - 1); throw new AssertionError("sent"); } catch (AcpLink.TooBig refused) { eq(size, refused.bytes, "the size that was measured"); eq(size - 1, refused.limit, "against the limit"); }
            eq(0, r.paths.size(), "nothing was sent");
            link(r).prompt("s1", "p-big", blocks, new FakeClock(), size);
            eq(1, r.paths.size(), "a body of exactly the limit goes out");
            eq(size, (long) r.bodies.get(0).getBytes(StandardCharsets.UTF_8).length, "and is the size that was measured");
        });

        check("an answer that may have landed and meets already_answered is not confirmed; a plain acceptance is (S5-08)", () -> {
            Recorder lost = new Recorder().then(new IOException("lost"), failure(409, "already_answered"));
            Map<String, Object> maybe = link(lost).answer("s1", "a1", o("outcome", o("outcome", "cancelled")), new FakeClock());
            expect(!AcpLink.answerConfirmed(maybe), "the device did not say this answer was applied");
            expect(AcpLink.answerConfirmed(link(new Recorder().then(Host.reply(202, o("accepted", true, "seq", 5L)))).answer("s1", "a1", o(), new FakeClock())), "accepted");
            try { link(new Recorder().then(failure(409, "already_answered"))).answer("s1", "a1", o(), new FakeClock()); throw new AssertionError("no exception"); } catch (AcpLink.Failure refused) { eq("already_answered", refused.code, "a first answer already answered is the other phone's"); }
        });

        finish();
    }
}
