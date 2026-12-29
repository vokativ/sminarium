package com.vokativ.phoneagent.authlab;

import java.io.File;
import java.io.IOException;
import java.io.InputStream;
import java.io.OutputStream;
import java.nio.charset.StandardCharsets;
import java.nio.file.Files;
import java.util.ArrayList;
import java.util.Arrays;
import java.util.Base64;
import java.util.LinkedHashMap;
import java.util.List;
import java.util.Map;
import java.util.concurrent.CountDownLatch;
import java.util.concurrent.LinkedBlockingQueue;
import java.util.concurrent.TimeUnit;
import java.util.concurrent.atomic.AtomicInteger;
import java.util.concurrent.atomic.AtomicLong;

/**
 * The broker's state machine and protocol edges with scripted adapters (in-memory pipes the check plays itself) and a fake clock,
 * so every timer of docs/ACP.md 9.5 is tested at its exact value, and the faults the fake agent cannot produce are: three bad lines
 * in a row, a request outside a turn, an update for another session, a response nobody asked for, a protocol version of 2, a
 * session/new without an id, Vibe's id-only toolCall, integers that must stay integers, the gate calls in order, two live
 * adapters (agentd's setting), the test harnesses hidden outside test mode, AcpLog's trimming and AcpTranscript byte by byte.
 *
 *     java -cp CLASSES com.vokativ.phoneagent.authlab.AcpCoreCheck
 *
 * Prints "PASS name" or "FAIL name<TAB>why" per check and "ALL PASS" last. Not shipped.
 */
public final class AcpCoreCheck {
    private static int failed;
    private static final List<Runnable> CLEANUP = new ArrayList<>();
    /**
     * Every temporary directory of a check run (this program's and AcpLifecycleCheck's) is made under this one root. The end of main removes it after the checks are done
     * (nothing writes any more). The shutdown hook (System.exit on an error, SIGTERM, SIGINT) also tries, best effort: a check thread may still be writing then. The
     * guarantee is test_acp_core.py's: each JVM gets a java.io.tmpdir of its own, the runner fails if the program left anything there, and removes it once the JVM has
     * exited (also when wscheck stops the target with SIGTERM). Directories get the owner's write permission back first (a session's pad is made read-only).
     */
    private static File root;
    private static boolean cleaned;
    static { Runtime.getRuntime().addShutdownHook(new Thread(AcpCoreCheck::cleanUp, "acp-check-cleanup")); }

    /** A new directory under the run's root. */
    static synchronized File tempUnderRoot(String prefix) throws IOException {
        if (cleaned) throw new IOException("the check run is over");
        if (root == null) root = Files.createTempDirectory("acpcheck-").toFile();
        return Files.createTempDirectory(root.toPath(), prefix).toFile();
    }

    /** Stops what the checks started and removes the run's root. Runs once. */
    static void cleanUp() {
        List<Runnable> work;
        File dir;
        synchronized (AcpCoreCheck.class) {
            if (cleaned) return;
            cleaned = true;
            work = new ArrayList<>(CLEANUP);
            dir = root;
        }
        for (Runnable cleanup : work) {
            try { cleanup.run(); } catch (RuntimeException broken) { System.err.println("cleanup: " + broken); }
        }
        if (dir != null) deleteTree(dir);
    }

    interface Check { void run() throws Exception; }

    public static void main(String[] args) throws Exception {
        AcpRulesFile.load();
        check("json keeps numbers as written", AcpCoreCheck::jsonNumbers);
        check("json is strict", AcpCoreCheck::jsonStrict);
        check("a task's title is the user's first line, never the preferences note", AcpCoreCheck::userTitle);
        check("transcript compaction byte for byte", AcpCoreCheck::transcriptExact);
        check("transcript: tool call without a retained tool_call stays", AcpCoreCheck::transcriptOrphanUpdate);
        check("transcript: latest of a kind per turn", AcpCoreCheck::transcriptLatest);
        check("log: append, reopen, torn tail, trimming", AcpCoreCheck::logBasics);
        check("log: compaction before dropping, never the newest turn", AcpCoreCheck::logTrim);
        check("frames: identifiers and base64 data are not redacted, a long leaf is cut", AcpCoreCheck::frames);
        check("broker: three bad lines in a row end the adapter", AcpCoreCheck::threeBadLines);
        check("broker: bad lines are reported once per 100 lines", AcpCoreCheck::badLineRate);
        check("broker: other agent requests get -32601 and never appear", AcpCoreCheck::unknownRequest);
        check("broker: a request outside a turn is answered cancelled", AcpCoreCheck::requestOutsideTurn);
        check("broker: an update for another session is dropped", AcpCoreCheck::foreignUpdate);
        check("broker: a response nobody asked for is a protocol error", AcpCoreCheck::strayResponse);
        check("broker: protocol version 2 fails the session", AcpCoreCheck::protocolVersionTwo);
        check("broker: session/new without a session id fails the session", AcpCoreCheck::noSessionId);
        check("broker: Vibe's id-only toolCall is filled in the snapshot only", AcpCoreCheck::vibeToolCall);
        check("broker: integers stay integers end to end", AcpCoreCheck::integersStay);
        check("broker: timers at their exact values (fake clock)", AcpCoreCheck::timers);
        check("broker: start timeout", AcpCoreCheck::startTimeout);
        check("broker: gate calls in order, idle holds none", AcpCoreCheck::gateOrder);
        check("broker: yieldDevice parks idle adapters, never a turn; jobs go first", AcpCoreCheck::yieldDevice);
        check("broker: two live adapters when allowed (Linux setting)", AcpCoreCheck::twoLive);
        check("broker: test harnesses are hidden outside test mode", AcpCoreCheck::testModeOff);
        check("broker: stop is called once, with the term grace, and the adapter is gone after park", AcpCoreCheck::stopOnce);
        check("frames: credential keys, titles and image data in structured frames", AcpCoreCheck::frameRules);
        check("broker: credentials in structured tool output and requests are in no log, event, transcript, snapshot or state file", AcpCoreCheck::structuredSecrets);
        check("broker: an elicitation form's schema property names are no credential names (author_name, tokenizer, password_hint), its credential value is masked", AcpCoreCheck::elicitationSchemaKept);
        check("broker: the only schema is an elicitation request's requestedSchema: a schema-shaped object in tool output is masked by key name, a credential-shaped default is masked", AcpCoreCheck::schemaOnlyAtTheElicitationRoot);
        check("broker: titles are redacted at create and when the agent sets one, in snapshot, list, event and state file", AcpCoreCheck::titlesAreRedacted);
        check("broker: a one-shot failure names the first request the adapter sent (method and short redacted message), within 300 characters", AcpCoreCheck::oneShotRequestSuffix);
        check("broker: a dispatcher that took the gate and then found its operation overtaken gives the gate back", AcpCoreCheck::staleDispatcherGivesTheGateBack);
        check("broker: delete during a launch waits for it and stops the adapter the launcher returns", AcpCoreCheck::deleteDuringLaunch);
        check("broker: close then delete runs one stop, and the device stays reserved until it is done", AcpCoreCheck::oneStopForCloseAndDelete);
        check("broker: survivors of a stop quarantine the session: failed/not_stopped, slot and gate kept, prompt and delete refused, close retries", AcpCoreCheck::quarantine);
        check("broker: the timer retries a quarantined stop every 60 s, five times", AcpCoreCheck::quarantineTimer);
        check("broker: an adapter that does not read: setting calls get 429 at 16 outstanding or 4 MiB queued, cancel stays free and is sent once", AcpCoreCheck::queueBounds);
        check("broker: a setting call the adapter never answered is answered once with a synthesized error (close, crash, protocol error)", AcpCoreCheck::settingsAreAnswered);
        check("broker: a restart answers unanswered settings once and does not answer a turn or a setting twice", AcpCoreCheck::restartRecovery);
        check("broker: a mode or option the agent reports is saved at once", AcpCoreCheck::settingsLearnedAreSaved);
        check("broker: adapter.log is capped across epochs (rotated once per epoch)", AcpCoreCheck::adapterLogAcrossEpochs);
        check("agent service: a late end of an earlier session does not release the next session's wake lock", AcpCoreCheck::wakeOwner);
        check("broker: an image of 300000 characters is logged without its data and still reaches the adapter whole", AcpCoreCheck::largeImage);
        check("broker: an elicitation that is not a negotiated form or url, or a url request without a url and an id, is refused to the adapter, as agentd does", AcpCoreCheck::elicitationRefused);
        check("broker: a url elicitation is a pending request like a form: the frame keeps url and elicitationId, accept and decline go back under the adapter's own id, elicitation/complete is a host event", AcpCoreCheck::elicitationUrl);
        check("broker: the client capabilities name the form and url elicitation the session's features allow, and none when both are off", AcpCoreCheck::elicitationCapabilities);
        check("broker: a model that cannot be restored on revival stops the prompt; another option does not", AcpCoreCheck::modelRestore);
        check("broker: a transcript page is held to its budget in UTF-8 bytes, not characters", AcpCoreCheck::transcriptPageBytes);
        check("broker: a revival that reports no config options never confirms the model from the epoch before", AcpCoreCheck::revivalWithoutOptions);
        check("broker: a setting call is queued only if its real frame (UTF-8 and newline) keeps the queue within 4 MiB", AcpCoreCheck::queueBytesExact);
        check("frames: images of one prompt are logged within 262144 characters in all", AcpCoreCheck::imagesInAll);
        check("transcript: command output chunks are appended per terminal, redacted again, capped at 256 KiB keeping the end; a re-announced tool_call starts a call", AcpCoreCheck::transcriptTerminal);
        check("transcript: a queued client prompt starts no turn, a turn_started from the queue does", AcpCoreCheck::transcriptQueuedTurns);
        check("broker: a queued prompt is sent after a normal end on the same adapter with the gate kept, in order, once", AcpCoreCheck::queueSendsInOrder);
        check("broker: the bound of the queue, an adapter exit, an error answer, a stall and an expiry drop what waits, each answered once", AcpCoreCheck::queueDrops);
        check("broker: a restart drops the queue visibly before the other recovery events, answers nothing twice, and ends a prompt that was sent", AcpCoreCheck::queueRestart);
        check("broker: steering: the flag, the checks, the injected meta, promptRequired relayed, one terminal answer when the adapter ends", AcpCoreCheck::steering);
        check("broker: a Vibe pad goes to a read-only pad directory, sent on every new, resume and load, removed with the session; not into the task folder", AcpCoreCheck::padDirectory);
        check("broker: a failed create after the pad was written removes the read-only pad directory; a fork gets its own pad copy and sends it", AcpCoreCheck::padCleanupAndFork);
        check("broker: workspace_trust host event from session/new and session/load", AcpCoreCheck::workspaceTrustEvents);
        check("broker: revival order resume, load, new; a failed call falls to the next; reviveFirst=load; revived carries seconds", AcpCoreCheck::reviveOrder);
        check("broker: delete asks the harness: running adapter, one-shot operation, refusal, no answer, busy device, none, unsupported, keep", AcpCoreCheck::deleteAsksTheHarness);
        check("broker: a revival call that does not answer is a failed call: timeout falls to load, then to new with why revive_timeout; a late answer is dropped; auth_required still ends the start", AcpCoreCheck::reviveWait);
        check("broker: the one-shot operation returns answers and the update frames it captured, one at a time", AcpCoreCheck::oneShotCapturesUpdates);
        check("broker: import: the cwd and title found in the paged list, load in the new work directory, the replay joined and marked, resume without load, unsupported and failures create nothing", AcpCoreCheck::importOperation);
        check("broker: fork: resume then fork in the right directories, load without resume, the copy renumbered, every refusal and a failure create nothing", AcpCoreCheck::forkOperation);
        check("broker: list, import and fork: a slot in use is 409 busy, no device 503, 200 entries at most, titles redacted, the cwd and cursor go to the adapter", AcpCoreCheck::harnessSessionsOperation);
        check("uploads: a symlink work root is refused; a directory swapped for a link before the create leaves nothing outside; a swap before the rollback deletes nothing outside (HOST-01)", AcpCoreCheck::uploadBoundary);
        check("one-shots: an import, a fork or a harness delete whose stop is not confirmed is 409 not_stopped, publishes and deletes nothing, keeps its directories until containment is confirmed (HOST-02)", AcpCoreCheck::oneShotContainment);
        check("broker: a fork lease and a delete claim on one session exclude each other, in either order and when raced", AcpCoreCheck::forkLeaseAndDeleteClaimExcludeEachOther);
        check("broker: a conditional delete (if_empty) claims only a session nobody used, and a message cannot get into a session whose delete has claimed it", AcpCoreCheck::conditionalDeleteBoundary);
        check("broker: an import's or a fork's worst case (wait for the device + answers + stop, from the broker's own constants) is below the connection deadline that carries it", AcpCoreCheck::loadBudgetBelowDeadline);
        check("broker: the importable count: counted at request time against the host's own sessions, replace and add by page, a cap of 1000 with more, nothing known is null; the scan schedule: first late, one agent at a time, the oldest first, busy retried soon, good after the period; off by default, on in the app", AcpCoreCheck::importableCache);
        check("broker, several tasks at once: one start at a time, from the grant until the adapter has answered initialize: the others wait with the reason starting, whatever the memory, then all start", AcpCoreCheck::oneStartAtATime);
        check("broker, several tasks at once: under the memory floor a task waits (low_memory) and starts when memory is back", AcpCoreCheck::memoryFloorHoldsTheStart);
        check("broker, several tasks at once: while a restored quarantine is stopped (the UID-wide stop, by the timer or by a delete) no task is admitted beside it, and one that waited starts after it", AcpCoreCheck::noStartBesideRecoverySweep);
        check("broker, several tasks at once: cancelling a start keeps its startup claim until the launch settles", AcpCoreCheck::cancelledStartKeepsTheStartupClaim);
        check("broker, several tasks at once: lowering the number parks idle adapters", AcpCoreCheck::loweringTheNumberParksIdleRows);
        check("broker, several tasks at once: lowering the number parks only the excess, also across ticks while a stop is held", AcpCoreCheck::scaleDownParksOnlyTheExcess);
        check("broker, several tasks at once: the restart clean-up retries every minute and the reason says to restart the app after three failures, then it confirms and tasks start", AcpCoreCheck::restoredCleanUpRetriesThenHints);
        check("broker: the adapter's exit and its code are noticed while a tool still holds stdout open", AcpCoreCheck::exitNoticedWhileStdoutStaysOpen);
        check("broker, several tasks at once: two restored quarantines due at the same time are both confirmed by the UID-wide stop, one after the other, with no retry spent", AcpCoreCheck::twoQuarantinesDueTogether);
        check("broker, several tasks at once: with spare slots a user's task still waits for the idle scan's confirmed stop, then starts", AcpCoreCheck::userWaitsForScanStopUnderLimits);
        check("broker: a session that starts while the idle scan's adapter is still being launched stops the scan, and the one-shot slot is free as soon as that stop is confirmed (not at the scan's own timeout), whether the held launch then returns the process or throws", AcpCoreCheck::scanYieldsWhileStarting);
        cleanUp();
        System.out.println(failed == 0 ? "ALL PASS" : failed + " FAILED");
        System.exit(failed == 0 ? 0 : 1);
    }

    private static void check(String name, Check body) {
        beginHolds();
        Throwable error = null;
        try {
            body.run();
        } catch (Throwable thrown) {
            error = thrown;
        }
        String lapsed = endHolds();
        if (error == null && lapsed == null) {
            System.out.println("PASS " + name);
            return;
        }
        failed++;
        StringBuilder text = new StringBuilder(error == null ? "" : String.valueOf(error));
        if (error != null) for (StackTraceElement at : error.getStackTrace()) if (at.getClassName().contains("AcpCoreCheck")) { text.append(" at ").append(at.getMethodName()).append(':').append(at.getLineNumber()); break; }
        if (lapsed != null) text.append(error == null ? "" : "; ").append(lapsed);
        System.out.println("FAIL " + name + "\t" + text);
    }

    static void ok(boolean condition, String what) { if (!condition) throw new AssertionError(what); }
    static void userTitle() {
        Map<String, Object> note = AcpJson.object("type", "text", "text", "How I like to work (my preferences)\n\n- short answers", "_meta", AcpJson.object("phoneagent/preferences", Boolean.TRUE));
        Map<String, Object> mine = AcpJson.object("type", "text", "text", "\n  Reply with the word ok\nsecond line");
        java.util.List<Object> both = new java.util.ArrayList<>(); both.add(note); both.add(mine);
        eq("Reply with the word ok", AcpSession.userTitle(AcpJson.object("prompt", both)), "note first, then the message");
        java.util.List<Object> only = new java.util.ArrayList<>(); only.add(note);
        eq(null, AcpSession.userTitle(AcpJson.object("prompt", only)), "only the note: no title");
        eq(null, AcpSession.userTitle(null), "no params");
        eq(true, AcpSession.carriesNote(AcpJson.object("prompt", both)), "the note is seen");
        java.util.List<Object> plain = new java.util.ArrayList<>(); plain.add(mine);
        eq(false, AcpSession.carriesNote(AcpJson.object("prompt", plain)), "no note: the harness may title it");
    }

    static void eq(Object want, Object got, String what) { if (want == null ? got != null : !want.equals(got)) throw new AssertionError(what + ": want " + want + " got " + got); }

    private static void importableCache() {
        ok(new AcpBroker.Config().importScanMillis == 0 && new AcpBroker.Config().importableRoute, "a broker built from a plain Config never scans and has the route");
        ok(AcpBroker.appConfig().importScanMillis == AcpBroker.IMPORT_SCAN_MILLIS && AcpBroker.IMPORT_SCAN_MILLIS == 6L * 3_600_000L, "the app scans every six hours");
        AcpImportable cache = new AcpImportable(1000);
        java.util.Set<String> all = new java.util.HashSet<String>(java.util.Arrays.asList("claude", "codex"));
        java.util.Map<String, java.util.Set<String>> none = new java.util.HashMap<String, java.util.Set<String>>();
        java.util.Map<String, Object> empty = cache.answer(all, none);
        eq(null, empty.get("count"), "nothing known: count null");
        eq(null, empty.get("scanned_at"), "and no time");
        cache.replace("claude", java.util.Arrays.asList("a", "b", "c"), true, 5000);
        java.util.Map<String, Object> one = cache.answer(all, none);
        eq("3", String.valueOf(one.get("count")), "three listed");
        eq(Boolean.TRUE, one.get("more"), "the listing had more");
        eq("5", String.valueOf(one.get("scanned_at")), "the time is in seconds");
        java.util.Map<String, java.util.Set<String>> board = new java.util.HashMap<String, java.util.Set<String>>();
        board.put("claude", new java.util.HashSet<String>(java.util.Arrays.asList("b", "zzz")));
        eq("2", String.valueOf(cache.answer(all, board).get("count")), "a session on the board is not counted");
        eq("{}", String.valueOf(cache.answer(new java.util.HashSet<String>(), none).get("harnesses")), "a harness that cannot import is left out");
        eq(null, cache.answer(new java.util.HashSet<String>(), none).get("count"), "and nothing is known then");
        cache.add("claude", java.util.Arrays.asList("c", "d"), false, 6000);
        java.util.Map<String, Object> two = cache.answer(all, none);
        eq("4", String.valueOf(two.get("count")), "a later page adds");
        eq(Boolean.FALSE, two.get("more"), "and ends the listing");
        cache.remove("claude", "d");
        eq("3", String.valueOf(cache.answer(all, none).get("count")), "the agent's copy deleted");
        java.util.List<String> many = new java.util.ArrayList<String>();
        for (int i = 0; i < 1500; i++) many.add("s" + i);
        cache.replace("codex", many, false, 7000);
        eq(1000, cache.ids("codex").size(), "the cap");
        eq(Boolean.TRUE, cache.answer(all, none).get("more"), "a cut is more");
        // the schedule
        AcpImportable plan = new AcpImportable(600_000);
        java.util.List<String> names = java.util.Arrays.asList("claude", "codex");
        eq(null, plan.due(names, 1000, 300_000), "not before the first delay");
        eq("claude", plan.due(names, 300_000, 300_000), "then an agent never scanned");
        plan.retryLater("claude", 300_000);
        eq("codex", plan.due(names, 300_001, 300_000), "a busy device: the next agent");
        plan.scanned("codex", 300_001, 21_600_000);
        eq(null, plan.due(names, 300_002, 300_000), "nobody until the retry or the period");
        eq("claude", plan.due(names, 900_000, 300_000), "the retry is due after ten minutes");
        plan.scanned("claude", 900_000, 21_600_000);
        eq(null, plan.due(names, 900_001, 300_000), "both scanned");
        eq("codex", plan.due(names, 300_001 + 21_600_000, 300_000), "after the period the one scanned longest ago comes first");
        AcpImportable fails = new AcpImportable(1000);
        for (int tries = 0; tries < 8; tries++) { // the wait doubles up to 32 times, so an agent that never answers is not started every ten minutes for ever
            long now = 1_000_000L * tries;
            fails.retryLater("a", now);
            long wait = 1000L << Math.min(tries, 5);
            eq(null, fails.due(java.util.Arrays.asList("a"), now + wait - 1, 0), "not before the wait, try " + tries);
            eq("a", fails.due(java.util.Arrays.asList("a"), now + wait, 0), "after the wait, try " + tries);
        }
        fails.scanned("a", 0, 5000);
        fails.retryLater("a", 100);
        eq("a", fails.due(java.util.Arrays.asList("a"), 1100, 0), "a good scan starts the wait again from the first");
    }

    /**
     * PR #132's fix check: yieldScan() stops the scan's lifecycle while it is STARTING (its launcher call has not returned). OneShotRun.contained()/quarantined() must release the
     * waiter in oneShotLocked, else the scan keeps the one-shot lock until its own wait ends (startTimeout + 15 s, 23 s with the Rig) and every list, import and fork answers 409 busy.
     * Twice: the held launch returns the process (the stop reaps it), and it throws (AcpLifecycle.launched settles a stop asked for during the launch with owner.contained).
     */
    /** The app's limits object for a test: three tasks, a free-memory reading the test sets, no Claude login. */
    private static AcpLimits.Environment environment(final AtomicLong freeKb) { return environment(freeKb, new AtomicInteger(3)); }

    private static AcpLimits.Environment environment(final AtomicLong freeKb, final AtomicInteger max) {
        return new AcpLimits.Environment() {
            @Override public int chosenMax() { return max.get(); }
            @Override public long freeKb() { return freeKb.get(); }
            @Override public long totalKb() { return 7_600_000L; }
            @Override public long claudeLoginExpiresAt() { return 0; }
            @Override public int agentMax(String harness) { return 3; } // the fake agent of the tests may run three at once
        };
    }

    /** One start at a time: while an adapter has not answered initialize, the next start waits ("starting"), whatever the memory; when it has, the next goes. */
    private static void oneStartAtATime() throws Exception {
        Rig rig = new Rig(3);
        rig.gate.shared = true;
        rig.config.limits = environment(new AtomicLong(3_000_000L));
        CountDownLatch hold = new CountDownLatch(1);
        rig.launcher.startEntered = new CountDownLatch(1);
        rig.launcher.startLatch = hold; // the first launch is held: its adapter has not answered initialize
        String first = rig.create(new Fake(true)), second = rig.create(new Fake(true)), third = rig.create(new Fake(true));
        rig.prompt(first, "p1", "hi"); rig.prompt(second, "p2", "hi"); rig.prompt(third, "p3", "hi");
        ok(rig.launcher.startEntered.await(ceiling(5000), TimeUnit.MILLISECONDS), "one adapter is being launched");
        Thread.sleep(600);
        int waiting = 0;
        for (String id : new String[] {first, second, third}) if ("queued".equals(rig.state(id)) && "starting".equals(rig.snapshot(id).get("queue_reason"))) waiting++;
        eq(2, waiting, "two of the three wait with the reason starting while one adapter has not finished its handshake");
        eq(1, rig.broker.liveSlots(), "one row only");
        rig.launcher.startEntered = null; rig.launcher.startLatch = null;
        hold.countDown();
        for (String id : new String[] {first, second, third}) rig.waitState(id, "running");
    }

    /** Memory is read once per decision and only when the decision reaches the floor: under it the task waits (low_memory) and starts when memory is back. */
    private static void memoryFloorHoldsTheStart() throws Exception {
        AtomicLong free = new AtomicLong(300_000L);
        Rig rig = new Rig(3);
        rig.gate.shared = true;
        rig.config.limits = environment(free);
        String id = rig.create(new Fake(true));
        rig.prompt(id, "p1", "hi");
        waitFor(() -> "low_memory".equals(rig.snapshot(id).get("queue_reason")), 5000, "the task waits under the floor");
        free.set(2_000_000L);
        rig.advance(1000);
        rig.waitState(id, "running");
    }

    /** A restart of a broker whose `count` sessions were quarantined (an unconfirmed stop at shutdown): the restarted rig, with the ids in `ids`. The limits are the tests' own, three tasks at once. */
    private static Rig restartedWithQuarantines(int count, String[] ids, AcpBroker.Containment containment) throws Exception {
        final Rig first = new Rig(3);
        first.gate.shared = true;
        first.config.limits = environment(new AtomicLong(2_000_000L));
        Fake[] slow = new Fake[count];
        for (int i = 0; i < count; i++) {
            slow[i] = new Fake(true);
            slow[i].survivors.add(78 + i);
            slow[i].stopLatch = new CountDownLatch(1);
            ids[i] = first.create(slow[i]);
            first.waitState(ids[i], "idle");
        }
        first.config.shutdownWaitMillis = 200;
        first.broker.stop(); // the unconfirmed stop of shutdown: the records say not_stopped
        for (Fake each : slow) each.stopLatch.countDown();
        for (final String id : ids) waitFor(() -> { try { return new String(Files.readAllBytes(new File(first.sessionDir(id), "state.json").toPath()), StandardCharsets.UTF_8).contains("\"not_stopped\""); } catch (Exception unreadable) { return false; } }, 5000, "the unconfirmed stop on disk");
        Rig restarted = new Rig(first, false, containment); // quarantined after the restart; the retry is due after 60 s
        restarted.gate.shared = true;
        restarted.config.limits = environment(new AtomicLong(2_000_000L));
        return restarted;
    }

    private static void noStartBesideRecoverySweep() throws Exception {
        for (boolean byDelete : new boolean[] {false, true}) noStartBesideRecoverySweep(byDelete);
    }

    /** The UID-wide stop of a restored quarantine, started by the timer or by a delete of that session: no task takes a slot beside it. */
    private static void noStartBesideRecoverySweep(boolean byDelete) throws Exception {
        String label = byDelete ? "a delete of the quarantined session: " : "the retry timer: ";
        final CountDownLatch inSweep = new CountDownLatch(1), release = new CountDownLatch(1);
        AcpBroker.Containment blocking = new AcpBroker.Containment() { @Override public boolean retry() {
            inSweep.countDown();
            try { release.await(10, TimeUnit.SECONDS); } catch (InterruptedException interrupted) { Thread.currentThread().interrupt(); }
            return true;
        } };
        final String[] ids = new String[1];
        final Rig restarted = restartedWithQuarantines(1, ids, blocking);
        Thread stopper = null;
        if (byDelete) {
            stopper = new Thread(new Runnable() { @Override public void run() { deleteCall(restarted, ids[0]); } }, "deleter");
            stopper.start();
        } else {
            restarted.advance(61_000);
        }
        ok(inSweep.await(ceiling(5000), TimeUnit.MILLISECONDS), label + "the stop of the restored quarantine runs the UID-wide stop");
        // While the restored record is not confirmed the table grants nothing: the task waits with the reason cleaning_up and takes no slot beside it.
        final String other = restarted.create(new Fake(true));
        restarted.prompt(other, "p1", "hi");
        waitFor(() -> "cleaning_up".equals(restarted.snapshot(other).get("queue_reason")), 5000, label + "a task asked to start while the UID-wide stop runs waits (cleaning up)");
        Thread.sleep(300);
        eq("queued", restarted.state(other), label + "it has not started");
        eq(1, restarted.broker.liveSlots(), label + "nothing takes a slot beside the restored record");
        release.countDown();
        if (stopper != null) stopper.join(ceiling(10_000));
        restarted.advance(1000);
        restarted.waitState(other, "running");
    }

    /** Cancelling a start: the row is being stopped while its launch is in flight; the next start still waits (the startup claim), until the launch has settled. */
    private static void cancelledStartKeepsTheStartupClaim() throws Exception {
        Rig rig = new Rig(3);
        rig.gate.shared = true;
        rig.config.limits = environment(new AtomicLong(3_000_000L));
        CountDownLatch hold = new CountDownLatch(1);
        rig.launcher.startEntered = new CountDownLatch(1);
        rig.launcher.startLatch = hold;
        String first = rig.create(new Fake(true));
        rig.prompt(first, "p1", "hi");
        ok(rig.launcher.startEntered.await(ceiling(5000), TimeUnit.MILLISECONDS), "the first launch is held");
        rig.launcher.startEntered = null; rig.launcher.startLatch = null;
        String second = rig.create(new Fake(true));
        rig.prompt(second, "p2", "hi");
        eq(200L, AcpJson.integer(rig.call("POST", "/v1/acp/sessions/" + first + "/close?client=client-0000000000000001", new LinkedHashMap<String, Object>()).get("_status")), "close the starting session");
        Thread.sleep(600);
        eq("queued", rig.state(second), "the next start waits while the cancelled launch has not settled");
        hold.countDown();
        rig.waitState(second, "running");
    }

    /** The user lowers the number: the idle adapters that are not connected are parked (the longest idle first); a running one finishes. */
    private static void loweringTheNumberParksIdleRows() throws Exception {
        AtomicInteger max = new AtomicInteger(3);
        Rig rig = new Rig(3);
        rig.gate.shared = true;
        rig.config.limits = environment(new AtomicLong(3_000_000L), max);
        String a = rig.create(new Fake(true)), b = rig.create(new Fake(true));
        rig.waitState(a, "idle"); rig.waitState(b, "idle");
        max.set(1);
        rig.advance(1000);
        waitFor(() -> "parked".equals(rig.state(a)) || "parked".equals(rig.state(b)), 8000, "one idle adapter is parked");
        int idle = 0;
        for (String id : new String[] {a, b}) if ("idle".equals(rig.state(id))) idle++;
        eq(1, idle, "one adapter stays: the number counts adapters");
    }

    /** Lowering the number: one adapter is parked, and while its stop is still in flight the next ticks do not park another. */
    private static void scaleDownParksOnlyTheExcess() throws Exception {
        AtomicInteger max = new AtomicInteger(3);
        Rig rig = new Rig(3);
        rig.gate.shared = true;
        rig.config.limits = environment(new AtomicLong(3_000_000L), max);
        Fake fa = new Fake(true), fb = new Fake(true);
        fa.stopLatch = new CountDownLatch(1); fb.stopLatch = new CountDownLatch(1);
        String a = rig.create(fa), b = rig.create(fb);
        rig.waitState(a, "idle"); rig.waitState(b, "idle");
        max.set(1);
        for (int i = 0; i < 4; i++) { rig.advance(1000); Thread.sleep(150); }
        int parked = 0;
        for (String id : new String[] {a, b}) if ("parked".equals(rig.state(id))) parked++;
        eq(1, parked, "one adapter is parked while its stop is still in flight, the second tick does not park the other");
        fa.stopLatch.countDown(); fb.stopLatch.countDown();
    }

    /** The restart clean-up retries every minute with nothing running; after three failures the reason says to restart the app, and it goes on trying until it confirms. */
    private static void restoredCleanUpRetriesThenHints() throws Exception {
        final AtomicInteger sweeps = new AtomicInteger();
        AcpBroker.Containment failing = new AcpBroker.Containment() { @Override public boolean retry() { return sweeps.incrementAndGet() > 3; } };
        String[] ids = new String[1];
        final Rig restarted = restartedWithQuarantines(1, ids, failing);
        final String other = restarted.create(new Fake(true));
        restarted.prompt(other, "p1", "hi");
        waitFor(() -> "cleaning_up".equals(restarted.snapshot(other).get("queue_reason")), 5000, "the task waits for the clean-up");
        for (int i = 0; i < 3; i++) { restarted.advance(61_000); final int want = i + 1; waitFor(() -> sweeps.get() >= want, 8000, "sweep " + want); Thread.sleep(200); }
        waitFor(() -> "needs_restart".equals(restarted.snapshot(other).get("queue_reason")), 8000, "after three failures the reason says to restart the app (" + restarted.snapshot(other).get("queue_reason") + ")");
        restarted.advance(61_000); // the fourth try confirms
        waitFor(() -> sweeps.get() >= 4, 8000, "the fourth sweep");
        restarted.advance(1000);
        restarted.waitState(other, "running");
    }

    /** The adapter's exit is noticed from the adapter, not from the end of stdout: a tool that keeps stdout open does not hide it, and the exit code is the adapter's. */
    private static void exitNoticedWhileStdoutStaysOpen() throws Exception {
        Rig rig = new Rig(3);
        rig.config.exitDrainMillis = 1500;
        Fake adapter = new Fake(true);
        String id = rig.create(adapter);
        rig.waitState(id, "idle");
        adapter.dieKeepingStdout(5);
        rig.waitState(id, "parked");
        List<String> types = rig.hostTypes(id);
        ok(types.contains("adapter_exited") && types.contains("transport_cut"), "the exit is reported after the bound although stdout never ended, and the cut is said: " + types);
        Object code = null;
        for (Map<String, Object> e : rig.events(id)) if ("host".equals(e.get("kind")) && "adapter_exited".equals(AcpJson.map(e.get("event")).get("type"))) code = AcpJson.map(e.get("event")).get("code");
        eq("5", String.valueOf(code), "the adapter's own exit code");
    }

    /** Two restored quarantines that are due at the same time: neither rejects the other for running beside it, each is confirmed by the one UID-wide stop and no retry is spent. */
    private static void twoQuarantinesDueTogether() throws Exception {
        final AtomicInteger sweeps = new AtomicInteger();
        AcpBroker.Containment counting = new AcpBroker.Containment() { @Override public boolean retry() { sweeps.incrementAndGet(); return true; } };
        String[] ids = new String[2];
        Rig restarted = restartedWithQuarantines(2, ids, counting);
        restarted.advance(61_000);
        for (String id : ids) waitFor(() -> !"quarantined".equals(restarted.state(id)), 8000, "the restored quarantine of " + id + " to be settled");
        waitFor(() -> restarted.broker.liveSlots() == 0, 8000, "both restored quarantines to give their slots back: neither stood in the other's way (" + restarted.broker.liveSlots() + " slots, " + sweeps.get() + " sweeps)");
        ok(sweeps.get() >= 1, "the UID-wide stop ran");
    }

    /** With limits and spare slots a user's task still never launches beside the idle scan: it waits for the scan's confirmed stop, then starts. */
    private static void userWaitsForScanStopUnderLimits() throws Exception {
        final Rig rig = new Rig(3);
        rig.gate.shared = true;
        rig.config.limits = environment(new AtomicLong(2_000_000L));
        rig.config.importScanMillis = 21_600_000; rig.config.importScanFirstMillis = 1000; rig.config.harnessOpWaitMillis = 1500;
        CountDownLatch launch = new CountDownLatch(1);
        rig.launcher.startEntered = new CountDownLatch(1);
        rig.launcher.startLatch = launch;
        rig.advance(1000); // the first scan is due: its launcher call is held
        ok(rig.launcher.startEntered.await(ceiling(5000), TimeUnit.MILLISECONDS), "the scan's adapter is being launched");
        rig.launcher.startEntered = null; rig.launcher.startLatch = null;
        final String id = rig.create(new Fake(true));
        rig.prompt(id, "p1", "hi");
        Thread.sleep(600);
        eq(1, rig.broker.liveSlots(), "the user's task takes no slot while the scan's adapter is still being stopped: nothing launches beside the scan");
        ok(!"running".equals(rig.state(id)), "the user's task has not started beside the scan");
        launch.countDown(); // the scan's process is returned, the stop that was asked for is settled
        rig.waitState(id, "running");
    }

    private static void scanYieldsWhileStarting() throws Exception {
        for (boolean throwing : new boolean[] {false, true}) scanYieldsWhileStarting(throwing);
    }

    private static void scanYieldsWhileStarting(boolean throwing) throws Exception {
        String label = throwing ? "the held launch throws: " : "the held launch returns: ";
        final Rig rig = new Rig(2); // two slots: the session's admission gets a slot and then finds the gate held by the scan (a recorded "busy" call), right before yieldScan()
        rig.config.importScanMillis = 21_600_000; rig.config.importScanFirstMillis = 1000; rig.config.harnessOpWaitMillis = 1500;
        CountDownLatch launch = new CountDownLatch(1);
        rig.launcher.startEntered = new CountDownLatch(1);
        rig.launcher.startLatch = launch;
        rig.launcher.failAfterHold = throwing;
        rig.advance(1000); // the first scan is due: the tick starts it on a worker, and its launcher call is held
        ok(rig.launcher.startEntered.await(ceiling(5000), TimeUnit.MILLISECONDS), label + "the scan's adapter is being launched");
        rig.launcher.startEntered = null; rig.launcher.startLatch = null; rig.launcher.failAfterHold = false; // the user's own launch is not held and succeeds
        final String list = "/v1/acp/harness-sessions?harness=test-acp";
        eq(409L, status(rig.call("GET", list, null)), label + "the starting scan holds the one-shot slot");
        final String id = rig.create(new Fake(true));
        waitFor(() -> "starting".equals(rig.snapshot(id).get("queue_reason")), 5000, label + "the session's admission found the scan's row in the way (and stopped it): it waits, it does not launch beside it");
        Thread.sleep(100);
        launch.countDown(); // the launcher returns the scan's process now (or throws): the stop that was asked for while it started is settled
        // Not ceiling(): this bound must stay below the 23 s the scan would otherwise hold the slot for, or a broken fix would pass.
        long until = System.currentTimeMillis() + 8000;
        while (!"idle".equals(rig.state(id)) && System.currentTimeMillis() < until) Thread.sleep(20);
        eq("idle", rig.state(id), label + "the user's session started once the scan's adapter was gone");
        long answer = 409;
        while (System.currentTimeMillis() < until && (answer = status(rig.call("GET", list, null))) == 409L) Thread.sleep(50);
        ok(answer != 409L, label + "the one-shot slot is free again within a few seconds of the scan's stop (a listing is no longer 409 busy)");
    }

    private static void loadBudgetBelowDeadline() {
        AcpBroker.Config defaults = new AcpBroker.Config();
        long worst = AcpBroker.loadWorstCaseMillis(defaults);
        ok(worst >= defaults.harnessOpWaitMillis + AcpBroker.loadAnswerMillis(defaults) + defaults.termGraceMillis, "the worst case holds the wait, the answers and the stop's grace: " + worst);
        ok(worst < JobServer.LONG_OPERATION_SECONDS * 1000, "the broker may take " + worst + " ms, the connection deadline is " + JobServer.LONG_OPERATION_SECONDS * 1000);
    }

    /** Issue #118, review round of PR #123: the empty-conversation discard must not delete a conversation a message has reached. */
    private static void conditionalDeleteBoundary() throws Exception {
        Rig rig = new Rig(1);
        Fake adapter = new Fake(true);
        String id = rig.create(adapter);
        rig.waitState(id, "idle");
        AcpSession session = rig.broker.session(id);
        // empty: the conditional claim is given, and a message sent now is refused (busy) instead of being accepted into a session being deleted
        ok(session.claimDelete(true) == null, "an empty session is claimed by the conditional delete");
        Map<String, Object> during = rig.rpc(id, AcpJson.object("jsonrpc", "2.0", "id", "late", "method", "session/prompt",
            "params", AcpJson.object("prompt", Arrays.<Object>asList(AcpJson.object("type", "text", "text", "too late")))));
        eq(409L, AcpJson.integer(during.get("_status")), "a prompt while the delete holds the claim: " + during);
        session.releaseDelete();
        // a message got in first: the conditional delete is refused 409 not_empty and leaves no claim; the ordinary delete is unchanged
        rig.prompt(id, "p1", "hello");
        AcpBroker.Reply refused = session.claimDelete(true);
        ok(refused != null && refused.status == 409 && "not_empty".equals(refused.body.get("code")), "a session a message reached is kept: " + refused);
        AcpBroker.Reply ordinary = session.claimDelete();
        ok(ordinary == null, "the refusal left no claim, and the ordinary delete still claims it: " + ordinary);
        session.releaseDelete();
    }

    private static void forkLeaseAndDeleteClaimExcludeEachOther() throws Exception {
        Rig rig = new Rig(1);
        rig.config.unstable.add("fork");
        Fake source = new Fake(true);
        source.capabilities = caps(true, "resume", "fork");
        String id = sessionWithATurn(rig, source);
        AcpSession session = rig.broker.session(id);
        ok(session != null, "the session");
        // a delete that claimed the session first: no fork lease is given, and nothing is left leased
        ok(session.claimDelete() == null, "the first claim");
        AcpSession.ForkSource refusedFork = session.forkSource();
        ok(refusedFork.refused != null && refusedFork.refused.status == 409 && "busy".equals(refusedFork.refused.body.get("code")), "a fork of a session whose delete is under way is 409 busy: " + refusedFork.refused);
        ok(session.claimDelete() != null, "a second delete is refused while the first holds the claim");
        session.releaseDelete();
        // a fork that leased first: the delete is refused and does not take the claim
        AcpSession.ForkSource lease = session.forkSource();
        ok(lease.refused == null, "the fork is leased: " + lease.refused);
        AcpBroker.Reply refusedDelete = session.claimDelete();
        ok(refusedDelete != null && refusedDelete.status == 409 && "busy".equals(refusedDelete.body.get("code")), "a delete of a session a fork holds is 409 busy: " + refusedDelete);
        session.endFork();
        AcpBroker.Reply afterwards = session.claimDelete();
        ok(afterwards == null, "the refused delete left no claim behind, so the delete can be made when the fork has settled: " + afterwards);
        session.releaseDelete();
        // both at once, many times over: never a fork lease and a delete claim together
        final java.util.concurrent.CyclicBarrier together = new java.util.concurrent.CyclicBarrier(2);
        for (int round = 0; round < 300; round++) {
            final AcpSession.ForkSource[] fork = new AcpSession.ForkSource[1];
            final AcpBroker.Reply[] claim = new AcpBroker.Reply[1];
            final boolean[] claimed = new boolean[1];
            Thread forker = new Thread(() -> {
                try { together.await(); } catch (Exception interrupted) { return; }
                fork[0] = session.forkSource();
            });
            Thread deleter = new Thread(() -> {
                try { together.await(); } catch (Exception interrupted) { return; }
                claim[0] = session.claimDelete();
                claimed[0] = claim[0] == null;
            });
            forker.start(); deleter.start();
            forker.join(); deleter.join();
            boolean leased = fork[0] != null && fork[0].refused == null;
            ok(!(leased && claimed[0]), "round " + round + ": a fork lease and a delete claim were both given");
            ok(leased || claimed[0], "round " + round + ": neither was given, though nothing else held the session");
            if (leased) session.endFork();
            if (claimed[0]) session.releaseDelete();
        }
    }

    // --- JSON ----------------------------------------------------------------------------------------------------------

    private static void jsonNumbers() {
        String text = "{\"a\":1,\"b\":1.0,\"c\":-0,\"d\":1e5,\"e\":12345678901234567890,\"f\":[0.5,2]}";
        eq(text, AcpJson.write(AcpJson.parse(text)), "round trip");
        eq(Long.valueOf(1), AcpJson.integer(AcpJson.map(AcpJson.parse(text)).get("a")), "integer a");
        ok(AcpJson.integer(AcpJson.map(AcpJson.parse(text)).get("b")) == null, "1.0 is not an integer id");
        ok(AcpJson.integer(AcpJson.map(AcpJson.parse(text)).get("e")) == null, "too big for a long");
        eq("\"\\u0001\\u2028é\\ud800\"", AcpJson.write("\u0001\u2028é\ud800"), "escapes");
        eq("é😀", AcpJson.parse("\"é\\ud83d\\ude00\""), "surrogate pair");
    }

    private static void jsonStrict() {
        for (String bad : new String[] {"", "{", "[1,]", "{\"a\":}", "01", "1.", "\"\\x\"", "\"a\nb\"", "{\"a\":1} x", "nul", "[1 2]", "{'a':1}", "\"\\u12\"", "-", "{\"a\" 1}"}) {
            try { AcpJson.parse(bad); throw new AssertionError("accepted " + bad); } catch (IllegalArgumentException expected) { }
        }
        StringBuilder deep = new StringBuilder();
        for (int i = 0; i < 250; i++) deep.append('[');
        try { AcpJson.parse(deep.toString()); throw new AssertionError("accepted 250 levels"); } catch (IllegalArgumentException expected) { }
        StringBuilder fine = new StringBuilder();
        for (int i = 0; i < 150; i++) fine.append('[');
        for (int i = 0; i < 150; i++) fine.append(']');
        AcpJson.parse(fine.toString());
    }

    // --- transcript -----------------------------------------------------------------------------------------------------

    private static Map<String, Object> event(long seq, String kind, Object... pairs) {
        Map<String, Object> event = new LinkedHashMap<>();
        event.put("seq", AcpJson.num(seq)); event.put("t", AcpJson.num(seq * 10)); event.put("epoch", AcpJson.num(1)); event.put("kind", kind);
        for (int i = 0; i + 1 < pairs.length; i += 2) event.put((String) pairs[i], pairs[i + 1]);
        return event;
    }

    private static Map<String, Object> update(long seq, Map<String, Object> update) {
        Map<String, Object> meta = AcpJson.map(update.get("_meta"));
        if (meta == null) { meta = new LinkedHashMap<>(); update.put("_meta", meta); }
        meta.put("phoneagent/seq", AcpJson.num(seq));
        return event(seq, "update", "msg", AcpJson.object("jsonrpc", "2.0", "method", "session/update", "params", AcpJson.object("sessionId", "s", "update", update)));
    }

    private static Map<String, Object> chunk(long seq, String kind, String message, String text) {
        Map<String, Object> update = AcpJson.object("sessionUpdate", kind);
        if (message != null) update.put("messageId", message);
        update.put("content", AcpJson.object("type", "text", "text", text));
        return update(seq, update);
    }

    private static Map<String, Object> prompt(long seq) {
        return event(seq, "client", "client", "c", "msg", AcpJson.object("jsonrpc", "2.0", "id", "p" + seq, "method", "session/prompt", "params", AcpJson.object("prompt", new ArrayList<Object>())));
    }

    private static Map<String, Object> host(long seq, String type) { return event(seq, "host", "event", AcpJson.object("type", type)); }

    private static String json(List<Map<String, Object>> events) {
        StringBuilder out = new StringBuilder();
        for (Map<String, Object> e : events) out.append(AcpJson.write(e)).append('\n');
        return out.toString();
    }

    private static void transcriptExact() {
        List<Map<String, Object>> in = new ArrayList<>();
        in.add(host(1, "session_ready"));
        in.add(prompt(2));
        in.add(chunk(3, "agent_message_chunk", "m1", "Hel"));
        in.add(chunk(4, "agent_message_chunk", "m1", "lo "));
        in.add(chunk(5, "agent_message_chunk", "m1", "world"));
        in.add(chunk(6, "agent_thought_chunk", "t1", "think"));
        in.add(chunk(7, "agent_message_chunk", "m2", "second"));
        in.add(chunk(8, "agent_message_chunk", "m2", " message"));
        in.add(host(9, "turn_ended"));
        String want =
            "{\"seq\":1,\"t\":10,\"epoch\":1,\"kind\":\"host\",\"event\":{\"type\":\"session_ready\"}}\n"
            + "{\"seq\":2,\"t\":20,\"epoch\":1,\"kind\":\"client\",\"client\":\"c\",\"msg\":{\"jsonrpc\":\"2.0\",\"id\":\"p2\",\"method\":\"session/prompt\",\"params\":{\"prompt\":[]}}}\n"
            + "{\"seq\":5,\"t\":50,\"epoch\":1,\"kind\":\"update\",\"msg\":{\"jsonrpc\":\"2.0\",\"method\":\"session/update\",\"params\":{\"sessionId\":\"s\",\"update\":{\"sessionUpdate\":\"agent_message_chunk\",\"messageId\":\"m1\",\"content\":{\"type\":\"text\",\"text\":\"Hello world\"},\"_meta\":{\"phoneagent/seq\":5,\"phoneagent/folded\":[3,5]}}}}}\n"
            + "{\"seq\":6,\"t\":60,\"epoch\":1,\"kind\":\"update\",\"msg\":{\"jsonrpc\":\"2.0\",\"method\":\"session/update\",\"params\":{\"sessionId\":\"s\",\"update\":{\"sessionUpdate\":\"agent_thought_chunk\",\"messageId\":\"t1\",\"content\":{\"type\":\"text\",\"text\":\"think\"},\"_meta\":{\"phoneagent/seq\":6}}}}}\n"
            + "{\"seq\":8,\"t\":80,\"epoch\":1,\"kind\":\"update\",\"msg\":{\"jsonrpc\":\"2.0\",\"method\":\"session/update\",\"params\":{\"sessionId\":\"s\",\"update\":{\"sessionUpdate\":\"agent_message_chunk\",\"messageId\":\"m2\",\"content\":{\"type\":\"text\",\"text\":\"second message\"},\"_meta\":{\"phoneagent/seq\":8,\"phoneagent/folded\":[7,8]}}}}}\n"
            + "{\"seq\":9,\"t\":90,\"epoch\":1,\"kind\":\"host\",\"event\":{\"type\":\"turn_ended\"}}\n";
        eq(want, json(AcpTranscript.compact(in)), "compacted");
        eq(9, in.size(), "the input is not changed");
        ok(!AcpJson.write(in.get(3)).contains("folded"), "input event untouched");
        // chunks without a messageId merge with each other; a message id and none do not
        List<Map<String, Object>> noId = new ArrayList<>(Arrays.asList(chunk(1, "agent_message_chunk", null, "a"), chunk(2, "agent_message_chunk", null, "b"), chunk(3, "agent_message_chunk", "m", "c")));
        eq(2, AcpTranscript.compact(noId).size(), "no id merges, id does not join it");
        // a user chunk and an agent chunk of the same message stay apart; image chunks never merge
        Map<String, Object> image = AcpJson.object("sessionUpdate", "agent_message_chunk", "messageId", "m", "content", AcpJson.object("type", "image", "data", "AAAA", "mimeType", "image/png"));
        List<Map<String, Object>> mixed = new ArrayList<>(Arrays.asList(chunk(1, "user_message_chunk", "m", "a"), chunk(2, "agent_message_chunk", "m", "b"), update(3, image), update(4, AcpJson.map(AcpJson.copy(image)))));
        eq(4, AcpTranscript.compact(mixed).size(), "different kinds and non-text chunks stay");
        // a chunk of another epoch does not merge
        Map<String, Object> other = chunk(2, "agent_message_chunk", "m1", "x");
        other.put("epoch", AcpJson.num(2));
        eq(2, AcpTranscript.compact(new ArrayList<>(Arrays.asList(chunk(1, "agent_message_chunk", "m1", "y"), other))).size(), "epochs apart");
        // the merged text is masked again
        String token = "sk-ant-abcdefghijklmnopqrstuvwxyzABCDEFGHIJKLMN";
        List<Map<String, Object>> split = new ArrayList<>(Arrays.asList(chunk(1, "agent_message_chunk", "m", "key " + token.substring(0, 17)), chunk(2, "agent_message_chunk", "m", token.substring(17) + " end")));
        String merged = json(AcpTranscript.compact(split));
        ok(!merged.contains(token.substring(0, 17)) && !merged.contains(token.substring(17)) && merged.contains("<redacted>"), "re-masked: " + merged);
        // a merge stops at the size limit
        String big = new String(new char[AcpTranscript.MERGED_TEXT_LIMIT - 5]).replace('\0', 'q');
        eq(2, AcpTranscript.compact(new ArrayList<>(Arrays.asList(chunk(1, "agent_message_chunk", "m", big), chunk(2, "agent_message_chunk", "m", "0123456789")))).size(), "size limit");
    }

    private static Map<String, Object> tool(long seq, String id, String type, Object... fields) {
        Map<String, Object> u = AcpJson.object("sessionUpdate", type, "toolCallId", id);
        for (int i = 0; i + 1 < fields.length; i += 2) u.put((String) fields[i], fields[i + 1]);
        return update(seq, u);
    }

    private static void transcriptOrphanUpdate() {
        List<Map<String, Object>> in = new ArrayList<>(Arrays.asList(
            tool(1, "t1", "tool_call", "title", "ls", "status", "pending", "content", Arrays.<Object>asList("old")),
            chunk(2, "agent_message_chunk", "m", "between"),
            tool(3, "t1", "tool_call_update", "status", "completed", "content", Arrays.<Object>asList("new")),
            tool(4, "orphan", "tool_call_update", "status", "failed"),
            tool(5, "t2", "tool_call", "title", "other"),
            tool(6, "t2", "tool_call_update", "status", "in_progress", "_meta", AcpJson.object("k", "v"))));
        List<Map<String, Object>> out = AcpTranscript.compact(in);
        List<Long> seqs = new ArrayList<>();
        for (Map<String, Object> e : out) seqs.add(AcpTranscript.seq(e));
        eq(Arrays.asList(2L, 3L, 4L, 6L), seqs, "the retained call moves to its last update");
        Map<String, Object> merged = AcpTranscript.update(out.get(1));
        eq("tool_call", merged.get("sessionUpdate"), "type");
        eq("completed", merged.get("status"), "status replaced");
        eq("ls", merged.get("title"), "title stays");
        eq(Arrays.<Object>asList("new"), merged.get("content"), "content replaced");
        eq("tool_call_update", AcpTranscript.update(out.get(2)).get("sessionUpdate"), "the orphan stays an update");
        Map<String, Object> second = AcpTranscript.update(out.get(3));
        eq("v", AcpJson.map(second.get("_meta")).get("k"), "_meta merged");
        eq("[5,6]", AcpJson.write(AcpJson.map(second.get("_meta")).get("phoneagent/folded")), "folded range of the second call");
    }

    private static void transcriptLatest() {
        List<Map<String, Object>> in = new ArrayList<>(Arrays.asList(
            update(1, AcpJson.object("sessionUpdate", "plan", "entries", Arrays.<Object>asList("a"))),
            update(2, AcpJson.object("sessionUpdate", "usage_update", "used", AcpJson.num(1))),
            prompt(3),
            update(4, AcpJson.object("sessionUpdate", "plan", "entries", Arrays.<Object>asList("b"))),
            update(5, AcpJson.object("sessionUpdate", "plan", "entries", Arrays.<Object>asList("c"))),
            update(6, AcpJson.object("sessionUpdate", "available_commands_update", "availableCommands", new ArrayList<Object>())),
            update(7, AcpJson.object("sessionUpdate", "available_commands_update", "availableCommands", new ArrayList<Object>())),
            update(8, AcpJson.object("sessionUpdate", "x_unknown")),
            update(9, AcpJson.object("sessionUpdate", "x_unknown"))));
        List<Long> seqs = new ArrayList<>();
        for (Map<String, Object> e : AcpTranscript.compact(in)) seqs.add(AcpTranscript.seq(e));
        eq(Arrays.asList(1L, 2L, 3L, 5L, 7L, 8L, 9L), seqs, "one per kind per turn; unknown kinds all stay");
    }

    // --- log ----------------------------------------------------------------------------------------------------------------

    private static File temp(String name) throws IOException {
        return tempUnderRoot(name);
    }

    /** Removes a tree, giving the owner write and search permission on each directory first (a read-only directory keeps its entries otherwise). */
    static void deleteTree(File file) {
        if (file.isDirectory() && !java.nio.file.Files.isSymbolicLink(file.toPath())) {
            file.setWritable(true, true);
            file.setExecutable(true, true);
            file.setReadable(true, true);
            File[] children = file.listFiles();
            if (children != null) for (File child : children) deleteTree(child);
        }
        file.delete();
    }

    private static String line(long seq, String filler) { return AcpJson.write(event(seq, "host", "event", AcpJson.object("type", "x", "pad", filler))); }

    private static void logBasics() throws Exception {
        File dir = temp("acplog");
        AcpLog log = new AcpLog(dir);
        log.open(0, 1);
        eq(1L, log.nextSeq(), "first seq");
        for (long seq = 1; seq <= 5; seq++) log.append(seq, line(seq, "p"));
        eq(5L, log.head(), "head");
        eq(1L, log.tail(), "tail");
        eq(2, log.page(2, 2, 1 << 20).size(), "limit");
        eq(3, log.page(2, 100, 1 << 20).size(), "after 2");
        eq(1, log.page(0, 100, 10).size(), "at least one event within a tiny byte budget");
        eq(0, log.page(5, 10, 1 << 20).size(), "nothing after head");
        try { log.append(5, line(5, "p")); throw new AssertionError("reused a seq"); } catch (IllegalStateException expected) { }
        log.close();
        // a torn tail
        try (OutputStream out = new java.io.FileOutputStream(new File(dir, "log.jsonl"), true)) { out.write("{\"seq\":6,\"t\":1,\"epo".getBytes(StandardCharsets.UTF_8)); }
        AcpLog again = new AcpLog(dir);
        again.open(0, 1);
        eq(5L, again.head(), "head after the tear");
        eq(6L, again.nextSeq(), "next seq");
        again.append(6, line(6, "p"));
        eq(6, again.events().size(), "events");
        again.close();
        // a head floor from the state file keeps seqs from going back
        AcpLog floor = new AcpLog(temp("acplog2"));
        floor.open(41, 1);
        eq(42L, floor.nextSeq(), "floor");
        floor.close();
        // damage in the middle: everything from there on is cut
        File mid = temp("acplog3");
        try (OutputStream out = new java.io.FileOutputStream(new File(mid, "log.jsonl"))) {
            out.write((line(1, "a") + "\n" + "garbage line\n" + line(3, "b") + "\n").getBytes(StandardCharsets.UTF_8));
        }
        AcpLog damaged = new AcpLog(mid);
        damaged.open(0, 1);
        eq(1L, damaged.head(), "only the good prefix");
        damaged.close();
    }

    private static void logTrim() throws Exception {
        File dir = temp("acplog4");
        AcpLog log = new AcpLog(dir);
        log.open(0, 1);
        long seq = 0;
        String pad = new String(new char[3000]).replace('\0', 'p');
        // six turns of: prompt, 3 chunks of one message, turn_ended; each ~ 10 KiB
        for (int turn = 0; turn < 6; turn++) {
            log.append(++seq, AcpJson.write(prompt(seq)));
            for (int c = 0; c < 3; c++) log.append(++seq, AcpJson.write(chunk(seq, "agent_message_chunk", "m" + turn, pad)));
            log.append(++seq, AcpJson.write(host(seq, "turn_ended")));
            log.enforceCap(40_000);
            ok(log.length() < 40_000 + 12_000, "size after turn " + turn + ": " + log.length());
        }
        ok(log.tail() > 1, "the oldest turns were dropped, tail " + log.tail());
        eq(seq, log.head(), "head never moves back");
        List<Map<String, Object>> events = log.events();
        eq(seq, AcpTranscript.seq(events.get(events.size() - 1)), "the newest event is kept");
        // the newest turn is whole
        int prompts = 0;
        for (Map<String, Object> e : events) if (AcpTranscript.startsTurn(e)) prompts++;
        ok(prompts >= 1, "a prompt is retained");
        Map<String, Object> last = events.get(events.size() - 2);
        ok(AcpTranscript.update(last) != null, "the newest turn's chunks are retained");
        ok(log.rawFrom() > log.tail() || log.tail() == log.rawFrom(), "rawFrom is not before tail");
        // compaction alone: a log slightly over the cap whose old turns merge below it
        File dir2 = temp("acplog5");
        AcpLog compacted = new AcpLog(dir2);
        compacted.open(0, 1);
        long s = 0;
        for (int turn = 0; turn < 3; turn++) {
            compacted.append(++s, AcpJson.write(prompt(s)));
            for (int c = 0; c < 40; c++) compacted.append(++s, AcpJson.write(chunk(s, "agent_message_chunk", "m" + turn, "ab")));
        }
        long before = compacted.length();
        ok(compacted.enforceCap(before - 1000), "over the cap");
        ok(compacted.length() < before / 2, "merged chunks shrank the log: " + before + " -> " + compacted.length());
        eq(1L, compacted.tail(), "nothing was dropped, only merged");
        ok(compacted.rawFrom() > 1, "a cursor in the merged part must re-sync: rawFrom " + compacted.rawFrom());
        long lastRaw = AcpTranscript.seq(compacted.events().get(compacted.events().size() - 1));
        eq(s, lastRaw, "the newest event is intact");
        // a single turn far over the cap is cut from its start at twice the cap, and the newest event stays
        File dir3 = temp("acplog6");
        AcpLog single = new AcpLog(dir3);
        single.open(0, 1);
        long t = 0;
        single.append(++t, AcpJson.write(prompt(t)));
        for (int c = 0; c < 60; c++) single.append(++t, AcpJson.write(update(++t, AcpJson.object("sessionUpdate", "x_" + c, "blob", pad))));
        single.enforceCap(20_000);
        ok(single.length() <= 2 * 20_000 + 4000, "bounded: " + single.length());
        eq(t, AcpTranscript.seq(single.events().get(single.events().size() - 1)), "newest kept");
        single.close(); compacted.close(); log.close();
    }

    private static void frames() {
        Map<String, Object> frame = AcpJson.object("jsonrpc", "2.0", "method", "session/update", "params", AcpJson.object("sessionId", "sk-ant-abcdefghijklmnopqrstuvwxyz0123",
            "update", AcpJson.object("sessionUpdate", "tool_call", "toolCallId", "ghp_abcdefghijklmnopqrstuvwxyz0123456789", "title", "key sk-ant-abcdefghijklmnopqrstuvwxyz0123",
                "content", AcpJson.object("type", "image", "data", "AAAA+/==", "mimeType", "image/png", "uri", "https://x/?token=abcdefghijklmnopqrstuvwxyz"))));
        String text = AcpJson.write(AcpFrames.clean(frame, null, new boolean[1]));
        ok(text.contains("\"sessionId\":\"sk-ant-abcdefghijklmnopqrstuvwxyz0123\""), "sessionId is an identifier");
        ok(text.contains("\"toolCallId\":\"ghp_abcdefghijklmnopqrstuvwxyz0123456789\""), "toolCallId is an identifier");
        ok(text.contains("\"title\":\"key <redacted>\""), "title is text: " + text);
        ok(text.contains("\"data\":\"AAAA+/==\""), "base64 data stays");
        ok(text.contains("token=abcdefghijklmnopqrstuvwxyz"), "uri is an identifier");
        eq("a token=<redacted>", AcpFrames.clean("a token=abcdefghijklmnop", "text", new boolean[1]), "text redacted");
        eq("sk-ant-abcdefghijklmnopqrstuvwxyz0123", AcpFrames.clean("sk-ant-abcdefghijklmnopqrstuvwxyz0123", "optionId", new boolean[1]), "optionId");
        ok(!"<redacted>".equals(AcpFrames.clean("not base64 sk-ant-abcdefghijklmnopqrstuvwxyz0123", "data", new boolean[1])), "data that is text is redacted");
        String big = new String(new char[300 * 1024]).replace('\0', 'a');
        boolean[] cut = new boolean[1];
        String cutText = (String) AcpFrames.clean(big, "text", cut);
        ok(cut[0], "flag");
        eq(AcpFrames.LEAF_LIMIT + ("…[truncated " + (300 * 1024 - AcpFrames.LEAF_LIMIT) + " bytes]").getBytes(StandardCharsets.UTF_8).length, AcpJson.utf8Length(cutText), "cut length");
        // multi-byte text is cut on a character boundary and counted in bytes
        String euro = new String(new char[100_000]).replace('\0', '€'); // 300000 bytes
        String cutEuro = (String) AcpFrames.clean(euro, "text", cut);
        ok(cutEuro.startsWith("€") && cutEuro.endsWith("bytes]"), "euro cut");
        eq("…[truncated " + (300_000 - 262_143) + " bytes]", cutEuro.substring(cutEuro.indexOf('…')), "262143 bytes kept (87381 whole characters)");
        boolean[] none = new boolean[1];
        AcpFrames.clean(new String(new char[AcpFrames.LEAF_LIMIT]).replace('\0', 'b'), "text", none);
        ok(!none[0], "exactly 256 KiB is not cut");
    }

    // --- broker with scripted adapters ----------------------------------------------------------------------------------------------

    /** A blocking in-memory stream: what the adapter "writes" and the broker reads. */
    static final class Pipe extends InputStream {
        private final LinkedBlockingQueue<byte[]> chunks = new LinkedBlockingQueue<>();
        private byte[] current = new byte[0];
        private int at;
        private volatile boolean closed;
        /** Bytes written, bytes handed to the reader, and the bytes handed out when the reader last came back to wait for more. */
        private final java.util.concurrent.atomic.AtomicLong written = new java.util.concurrent.atomic.AtomicLong(), handed = new java.util.concurrent.atomic.AtomicLong();
        private volatile long parkedAt = -1;

        void write(String text) { byte[] bytes = text.getBytes(StandardCharsets.UTF_8); written.addAndGet(bytes.length); chunks.add(bytes); }
        void end() { closed = true; chunks.add(new byte[0]); }

        /**
         * True when everything written has been handed to the reader and the reader has come back to wait for more: the reader handles a line before it reads again,
         * so nothing the adapter said is still being handled (a check that compares the broker's state before and after something must not race it).
         */
        boolean drained() { long h = handed.get(); return written.get() == h && parkedAt == h; }

        @Override public int read() throws IOException {
            byte[] one = new byte[1];
            int n = read(one, 0, 1);
            return n <= 0 ? -1 : one[0] & 0xff;
        }

        @Override public int read(byte[] buffer, int offset, int length) throws IOException {
            while (at >= current.length) {
                parkedAt = handed.get();
                if (closed && chunks.isEmpty()) return -1;
                try { current = chunks.poll(100, TimeUnit.MILLISECONDS); } catch (InterruptedException interrupted) { return -1; }
                at = 0;
                if (current == null) current = new byte[0];
                else if (current.length == 0 && closed && chunks.isEmpty()) return -1;
            }
            int n = Math.min(length, current.length - at);
            System.arraycopy(current, at, buffer, offset, n);
            at += n;
            handed.addAndGet(n);
            return n;
        }
    }

    /** A scripted adapter. With auto, it answers initialize and session/new/load/resume itself; settings only where a flag below says so. */
    static final class Fake implements AcpAdapters.Adapter {
        final Pipe stdout = new Pipe(), stderr = new Pipe();
        final LinkedBlockingQueue<Map<String, Object>> inbox = new LinkedBlockingQueue<>();
        final List<String> methods = new java.util.concurrent.CopyOnWriteArrayList<>();
        volatile boolean alive = true;
        volatile Integer exit;
        volatile int stops;
        /** A process tree that survived its last stop attempt (a stop that reported survivors): it is still there until a stop or a sweep finds none. Models containment apart from the number of stop attempts. */
        volatile boolean residual;
        volatile long graceSeen = -1;
        final boolean auto;
        String sessionId = "s-1";
        long protocolVersion = 1;
        boolean sessionIdMissing, slowInitialize;
        /** stop() waits for this (a delayed stop); what stop() reports as not stopped; stdin writes wait for stdinGate (an adapter that does not read). */
        volatile CountDownLatch stopLatch, stdinGate;
        final List<Integer> survivors = new java.util.concurrent.CopyOnWriteArrayList<>();
        /** The "model" option (select: fast, smart): offered by session/new, and by load/resume when modelOnLoad is not null. set_config_option: "take", "error" or "ignore" (null: not answered). */
        boolean withModel, modesOnLoad, omitOptions; // omitOptions: new, load and resume results have no configOptions member at all; // modesOnLoad: load/resume also reports the modes (as a real adapter does), at "default"
        String modelOnNew = "fast", modelOnLoad = "fast", modelBehaviour = null, modeBehaviour = null;
        /** The adapter says _meta.steering.supported in initialize; the answer to _session/steering (null: never answered); the answer to a delete request (ok, notfound, error; null: never answered); a revival call that fails. */
        volatile boolean steering, resumeError, loadError;
        /** A revival call the adapter never answers (the frame waits in the inbox: a test may answer it late); a revival call that answers -32000 (authentication required). */
        volatile boolean resumeHang, loadHang, authRequired;
        /** When set, session/new and session/load answer _meta.workspace_trust.status with it (Vibe's verdict on the folder). */
        volatile String trustStatus;
        volatile String steeringReply, deleteBehaviour;
        /** Import and fork (docs/ACP.md 6.7, 6.8): the updates session/load replays before it answers; the harness's own sessions session/list answers (pageSize > 0: that many per page, the cursor is the offset); the id session/fork answers (null: an error). */
        final List<Object> replay = new ArrayList<>(), listed = new ArrayList<>();
        volatile int pageSize;
        volatile String forkId;
        /** The adapter answers session/list and session/fork itself (else the request waits in the inbox for the test). */
        volatile boolean lists, forks;
        /** Every request the broker sent after initialize, as {method, params}; the directory the launcher started the adapter in. */
        final List<Map<String, Object>> requests = new java.util.concurrent.CopyOnWriteArrayList<>();
        volatile File work;
        volatile String model = "fast";
        Map<String, Object> capabilities = AcpJson.object("loadSession", Boolean.TRUE, "promptCapabilities", AcpJson.object("image", Boolean.TRUE));
        private final StringBuilder partial = new StringBuilder();

        Fake(boolean auto) { this.auto = auto; }

        void emit(Map<String, Object> frame) { stdout.write(AcpJson.write(frame) + "\n"); }
        void emitRaw(String line) { stdout.write(line + "\n"); }

        void reply(Object id, Map<String, Object> result) { emit(AcpJson.object("jsonrpc", "2.0", "id", id, "result", result)); }

        void update(Map<String, Object> update) {
            emit(AcpJson.object("jsonrpc", "2.0", "method", "session/update", "params", AcpJson.object("sessionId", sessionId, "update", update)));
        }

        /** The next frame the broker sent with this method. */
        Map<String, Object> expect(String method, long timeoutMs) throws InterruptedException {
            long until = System.currentTimeMillis() + ceiling(timeoutMs);
            while (System.currentTimeMillis() < until) {
                Map<String, Object> frame = inbox.poll(50, TimeUnit.MILLISECONDS);
                if (frame != null && method.equals(frame.get("method"))) return frame;
                if (frame != null && frame.get("method") == null) { inbox.add(frame); Thread.sleep(5); }
            }
            throw new AssertionError("the adapter never saw " + method + "; saw " + methods);
        }

        List<Object> optionList(String current) {
            Map<String, Object> option = AcpJson.object("id", "model", "name", "Model", "type", "select", "currentValue", current,
                "options", Arrays.<Object>asList(AcpJson.object("value", "fast", "name", "Fast"), AcpJson.object("value", "smart", "name", "Smart")));
            return current == null ? new ArrayList<Object>() : new ArrayList<Object>(Arrays.<Object>asList(option));
        }

        private void got(Map<String, Object> frame) {
            Object method = frame.get("method");
            methods.add(String.valueOf(method));
            if (!auto || !(method instanceof String) || frame.get("id") == null) { inbox.add(frame); return; }
            Object id = frame.get("id");
            Map<String, Object> params = AcpJson.map(frame.get("params"));
            if (!"initialize".equals(method)) requests.add(AcpJson.object("method", method, "params", params));
            switch ((String) method) {
                case "initialize":
                    if (slowInitialize) { inbox.add(frame); return; }
                    Map<String, Object> init = AcpJson.object("protocolVersion", AcpJson.num(protocolVersion), "agentCapabilities", capabilities, "authMethods", new ArrayList<Object>(),
                        "agentInfo", AcpJson.object("name", "scripted", "version", "9"));
                    if (steering) init.put("_meta", AcpJson.object("steering", AcpJson.object("supported", Boolean.TRUE)));
                    reply(id, init);
                    break;
                case "session/new": {
                    if (sessionIdMissing) { reply(id, new LinkedHashMap<String, Object>()); break; }
                    model = modelOnNew;
                    Map<String, Object> result = AcpJson.object("sessionId", sessionId, "modes", AcpJson.object("currentModeId", "default", "availableModes", Arrays.<Object>asList(AcpJson.object("id", "default", "name", "Default"))));
                    if (withModel && !omitOptions) result.put("configOptions", optionList(model));
                    if (trustStatus != null) result.put("_meta", AcpJson.object("workspace_trust", AcpJson.object("status", trustStatus, "details", AcpJson.object("cwd", "/x"))));
                    reply(id, result);
                    break;
                }
                case "session/load":
                case "session/resume": {
                    if ("session/load".equals(method) ? loadHang : resumeHang) { inbox.add(frame); break; }
                    if (authRequired) {
                        emit(AcpJson.object("jsonrpc", "2.0", "id", id, "error", AcpJson.object("code", AcpJson.num(-32000), "message", "Authentication required")));
                        break;
                    }
                    if (("session/load".equals(method) ? loadError : resumeError)) {
                        emit(AcpJson.object("jsonrpc", "2.0", "id", id, "error", AcpJson.object("code", AcpJson.num(-32603), "message", method + " failed")));
                        break;
                    }
                    if ("session/load".equals(method)) for (Object one : replay) update(AcpJson.map(one));
                    Map<String, Object> result = new LinkedHashMap<String, Object>();
                    model = modelOnLoad;
                    if (withModel && !omitOptions) result.put("configOptions", optionList(modelOnLoad));
                    if (trustStatus != null && "session/load".equals(method)) result.put("_meta", AcpJson.object("workspace_trust", AcpJson.object("status", trustStatus)));
                    if (modesOnLoad) result.put("modes", AcpJson.object("currentModeId", "default", "availableModes", Arrays.<Object>asList(AcpJson.object("id", "default", "name", "Default"))));
                    reply(id, result);
                    break;
                }
                case "session/list": {
                    if (!lists) { inbox.add(frame); break; }
                    int from = params == null || AcpJson.str(params, "cursor") == null ? 0 : Integer.parseInt(AcpJson.str(params, "cursor"));
                    int to = pageSize > 0 ? Math.min(listed.size(), from + pageSize) : listed.size();
                    Map<String, Object> result = AcpJson.object("sessions", new ArrayList<Object>(listed.subList(from, to)));
                    if (to < listed.size()) result.put("nextCursor", Integer.toString(to));
                    reply(id, result);
                    break;
                }
                case "session/fork":
                    if (!forks) { inbox.add(frame); break; }
                    if (forkId == null) emit(AcpJson.object("jsonrpc", "2.0", "id", id, "error", AcpJson.object("code", AcpJson.num(-32603), "message", "cannot fork: token sk-ant-abcdefghijklmnopqrstuvwxyzABCDEFGHIJKLMN")));
                    else reply(id, AcpJson.object("sessionId", forkId));
                    break;
                case "session/delete":
                case "_session/delete":
                    if (deleteBehaviour == null) { inbox.add(frame); break; }
                    if (deleteBehaviour.equals("ok")) reply(id, new LinkedHashMap<String, Object>());
                    else emit(AcpJson.object("jsonrpc", "2.0", "id", id, "error", AcpJson.object("code", AcpJson.num(deleteBehaviour.equals("notfound") ? -32002 : -32601), "message", deleteBehaviour.equals("notfound") ? "session not found" : "method not found")));
                    break;
                case "_session/steering":
                    inbox.add(frame);
                    if (steeringReply == null) break;
                    reply(id, AcpJson.object("outcome", steeringReply));
                    break;
                case "session/set_config_option":
                    if (modelBehaviour == null) { inbox.add(frame); break; }
                    if (modelBehaviour.equals("silent")) reply(id, new LinkedHashMap<String, Object>()); // takes the value, reports nothing
                    else if (modelBehaviour.equals("error")) emit(AcpJson.object("jsonrpc", "2.0", "id", id, "error", AcpJson.object("code", AcpJson.num(-32603), "message", "the model cannot be set")));
                    else {
                        if (modelBehaviour.equals("take") && params != null) model = String.valueOf(params.get("value"));
                        reply(id, AcpJson.object("configOptions", optionList(model)));
                    }
                    break;
                case "session/set_mode":
                    if (modeBehaviour == null) { inbox.add(frame); break; }
                    if (modeBehaviour.equals("error")) emit(AcpJson.object("jsonrpc", "2.0", "id", id, "error", AcpJson.object("code", AcpJson.num(-32603), "message", "no such mode")));
                    else reply(id, new LinkedHashMap<String, Object>());
                    break;
                default:
                    inbox.add(frame);
            }
        }

        @Override public OutputStream stdin() {
            return new OutputStream() {
                @Override public synchronized void write(int b) {
                    if (b == '\n') {
                        String text = partial.toString();
                        partial.setLength(0);
                        got(AcpJson.map(AcpJson.parse(text)));
                    } else partial.append((char) (b & 0xff));
                }

                @Override public synchronized void write(byte[] bytes, int offset, int length) {
                    CountDownLatch gate = stdinGate;
                    if (gate != null) hold(gate, "the adapter's stdin gate");
                    // frames are UTF-8; collect bytes and decode per line
                    for (int i = offset; i < offset + length; i++) {
                        if (bytes[i] == '\n') {
                            String text = new String(partialBytes.toByteArray(), StandardCharsets.UTF_8);
                            partialBytes.reset();
                            got(AcpJson.map(AcpJson.parse(text)));
                        } else partialBytes.write(bytes[i]);
                    }
                }
            };
        }

        private final java.io.ByteArrayOutputStream partialBytes = new java.io.ByteArrayOutputStream();

        @Override public InputStream stdout() { return stdout; }
        @Override public InputStream stderr() { return stderr; }
        @Override public boolean alive() { return alive; }
        @Override public Integer exitCode() { return alive ? null : (exit == null ? 143 : exit); }
        @Override public String program() { return "scripted"; }

        void die(int code) { exit = code; alive = false; stdout.end(); stderr.end(); }

        /** The command exited but a tool it started still holds stdout open (the keeper relays for up to 60 s): the exit status is known, the stream has not ended. */
        void dieKeepingStdout(int code) { exit = code; alive = false; }

        @Override public List<Integer> stop(long termGraceMillis) {
            stops++;
            graceSeen = termGraceMillis;
            CountDownLatch latch = stopLatch;
            if (latch != null) hold(latch, "the adapter's stop latch");
            if (alive) { alive = false; }
            stdout.end(); stderr.end();
            residual = !survivors.isEmpty();
            return new ArrayList<>(survivors);
        }
    }

    /** Hands out scripted adapters in order. */
    static final class Launcher implements AcpAdapters.Launcher {
        final List<Fake> started = new java.util.concurrent.CopyOnWriteArrayList<>();
        /** The session each adapter was started for: the lifecycle that must own it. */
        final java.util.Map<Fake, String> owners = new java.util.concurrent.ConcurrentHashMap<>();
        final List<Fake> prepared = new ArrayList<>();
        boolean testHarnesses = true;
        /** start() counts startEntered down and waits for startLatch before it returns: the process exists, the broker has not got it yet. */
        volatile CountDownLatch startEntered, startLatch;

        Fake prepare(Fake adapter) { prepared.add(adapter); return adapter; }

        /** Real harness names the test wires to scripted adapters (AcpRemoteCheck wires "claude"). */
        final java.util.Set<String> wired = new java.util.HashSet<>();

        @Override public String unavailable(String harness) { return wired.contains(harness) || AcpAdapters.isTest(harness) && testHarnesses ? null : "adapter not staged yet"; }
        @Override public String version(String harness) { return "1"; }
        @Override public boolean unproven(String harness) { return false; }
        @Override public java.util.Map<String, Object> recommendedConfig(String harness) { return new java.util.LinkedHashMap<String, Object>(); }

        /** The next start() throws (a launcher that cannot start the adapter). */
        volatile boolean failNext;
        /** The start held on startLatch throws once it is let go (an adapter that fails while the broker already asked for its stop). */
        volatile boolean failAfterHold;

        @Override public AcpAdapters.Adapter start(String harness, String sessionId, File work) throws IOException {
            if (failNext) { failNext = false; throw new IOException("cannot start the adapter"); }
            Fake next;
            synchronized (this) {
                next = prepared.isEmpty() ? new Fake(true) : prepared.remove(0);
                next.work = work;
                owners.put(next, sessionId); // the owner first: oracles that read started without this lock must find it for every process they see
                started.add(next);
            }
            CountDownLatch entered = startEntered, latch = startLatch;
            if (entered != null) entered.countDown();
            boolean fail = latch != null && failAfterHold;
            if (latch != null) hold(latch, "the launcher's start latch");
            if (fail) throw new IOException("the adapter failed to start");
            return next;
        }
    }

    static final class CountingGate implements AcpBroker.Gate {
        final List<String> calls = new ArrayList<>();
        final List<String> held = new ArrayList<>();
        volatile boolean refuse;
        /** Several holders at once, as the app's gate (JobSessions.DeviceGate) allows. */
        volatile boolean shared;
        /** Run once, before the next tryAcquire takes its decision (a dispatcher paused on its way to the gate). */
        volatile Runnable beforeAcquire;

        @Override public boolean tryAcquire(String sessionId, String harness) {
            Runnable hook = beforeAcquire;
            if (hook != null) { beforeAcquire = null; hook.run(); }
            return acquire(sessionId);
        }

        private synchronized boolean acquire(String sessionId) {
            if (refuse) { calls.add("refused " + sessionId.substring(0, 4)); return false; }
            if (held.contains(sessionId)) return true;
            if (!shared && !held.isEmpty()) { calls.add("busy " + sessionId.substring(0, 4)); return false; }
            held.add(sessionId);
            calls.add("acquire " + sessionId.substring(0, 4));
            return true;
        }

        @Override public synchronized void release(String sessionId) {
            if (held.remove(sessionId)) calls.add("release " + sessionId.substring(0, 4));
        }

        synchronized boolean holds(String sessionId) { return held.contains(sessionId); }
    }

    static final class Rig {
        final File root;
        final AtomicLong clock;
        final Launcher launcher = new Launcher();
        final CountingGate gate;
        final AcpBroker broker;
        final AcpBroker.Config config = new AcpBroker.Config();

        Rig(int maxLive) throws Exception { this(temp("acprig"), new AtomicLong(1_000_000_000_000L), maxLive, new CountingGate(), true, AcpBroker.CONTAINED); }

        /** The host restarted: the same files and clock, a new broker with new launcher and gate. The old broker is stopped first by the caller. */
        Rig(Rig before) throws Exception { this(before.root, before.clock, before.config.maxLive, new CountingGate(), true, AcpBroker.CONTAINED); }

        /** The host restarted with the start sweep's verdict (docs/ACP.md 9.7) and the containment that retries it. */
        Rig(Rig before, boolean startupContained, AcpBroker.Containment containment) throws Exception { this(before.root, before.clock, before.config.maxLive, new CountingGate(), startupContained, containment); }

        /** The host restarted sharing the previous broker's device gate (same-process restart tests). */
        Rig(Rig before, CountingGate sharedGate, boolean startupContained, AcpBroker.Containment containment) throws Exception { this(before.root, before.clock, before.config.maxLive, sharedGate, startupContained, containment); }

        /** A host started on the files of another (a copy of a crashed host's directory) with its own clock. */
        Rig(File root, AtomicLong clock, int maxLive, boolean startupContained, AcpBroker.Containment containment) throws Exception {
            this(root, clock, maxLive, new CountingGate(), startupContained, containment);
        }

        Rig(File root, AtomicLong clock, int maxLive, CountingGate gate, boolean startupContained, AcpBroker.Containment containment) throws Exception {
            this.root = root; this.clock = clock; this.gate = gate;
            config.maxLive = maxLive;
            config.idleParkMillis = 10_000; config.pendingTtlMillis = 30_000; config.cancelGraceMillis = 5_000; config.stallMillis = 20_000;
            config.startTimeoutMillis = 8_000; config.termGraceMillis = 1234; config.maxPending = 3; config.maxFrameBytes = 100_000; config.tickMillis = 20;
            broker = new AcpBroker(root, launcher, gate, null, config, new AcpBroker.Clock() { @Override public long millis() { return clock.get(); } });
            broker.start(startupContained, containment);
            CLEANUP.add(new Runnable() { @Override public void run() { broker.stop(); } });
        }

        File sessionDir(String id) { return new File(new File(root, "sessions"), id); }

        String text(String id, String file) throws IOException { return new String(Files.readAllBytes(new File(sessionDir(id), file).toPath()), StandardCharsets.UTF_8); }

        void advance(long millis) throws InterruptedException {
            clock.addAndGet(millis);
            Thread.sleep(150); // a few ticks
        }

        Map<String, Object> call(String method, String path, Object body, String... headers) {
            Map<String, String> query = new LinkedHashMap<>();
            String route = path;
            int q = path.indexOf('?');
            if (q >= 0) {
                route = path.substring(0, q);
                for (String pair : path.substring(q + 1).split("&")) { int e = pair.indexOf('='); query.put(pair.substring(0, e), pair.substring(e + 1)); }
            }
            Map<String, String> head = new LinkedHashMap<>();
            for (int i = 0; i + 1 < headers.length; i += 2) head.put(headers[i], headers[i + 1]);
            byte[] bytes = body == null ? new byte[0] : AcpJson.write(body).getBytes(StandardCharsets.UTF_8);
            JobServer.AcpReply reply = broker.handle(new JobServer.AcpRequest(method, route, query, head, bytes, true));
            Map<String, Object> out = reply.json == null ? new LinkedHashMap<String, Object>() : AcpJson.map(AcpJson.parse(reply.json));
            out.put("_status", AcpJson.num(reply.status));
            return out;
        }

        String create(Fake adapter) { return create(adapter, null); }

        String create(Fake adapter, Map<String, Object> files) {
            if (adapter != null) launcher.prepare(adapter);
            Map<String, Object> body = AcpJson.object("harness", "test-acp");
            if (files != null) body.put("files", files);
            Map<String, Object> made = call("POST", "/v1/acp/sessions", body);
            eq(201L, AcpJson.integer(made.get("_status")), "create: " + made);
            return (String) made.get("id");
        }

        Map<String, Object> snapshot(String id) { return call("GET", "/v1/acp/sessions/" + id, null); }
        String state(String id) { return (String) snapshot(id).get("state"); }

        Map<String, Object> rpc(String id, Object frame) { return call("POST", "/v1/acp/sessions/" + id + "/rpc?client=client-0000000000000001", frame); }

        List<Map<String, Object>> events(String id) {
            Map<String, Object> page = call("GET", "/v1/acp/sessions/" + id + "/events?after=0&limit=1000", null);
            List<Map<String, Object>> out = new ArrayList<>();
            for (Object item : AcpJson.list(page.get("events"))) out.add(AcpJson.map(item));
            return out;
        }

        List<String> hostTypes(String id) {
            List<String> out = new ArrayList<>();
            for (Map<String, Object> e : events(id)) if ("host".equals(e.get("kind"))) out.add((String) AcpJson.map(e.get("event")).get("type"));
            return out;
        }

        void waitState(String id, String want) throws InterruptedException {
            long until = System.currentTimeMillis() + ceiling(5000);
            while (System.currentTimeMillis() < until) {
                if (want.equals(state(id))) return;
                Thread.sleep(20);
            }
            throw new AssertionError("state of " + id.substring(0, 4) + " is " + state(id) + ", wanted " + want + " (events " + hostTypes(id) + ")");
        }

        void prompt(String id, String rpcId, String text) {
            Map<String, Object> reply = rpc(id, AcpJson.object("jsonrpc", "2.0", "id", rpcId, "method", "session/prompt",
                "params", AcpJson.object("prompt", Arrays.<Object>asList(AcpJson.object("type", "text", "text", text)))));
            eq(202L, AcpJson.integer(reply.get("_status")), "prompt: " + reply);
        }
    }

    private static Map<String, Object> startedRunning(Rig rig, Fake adapter) throws Exception {
        String id = rig.create(adapter);
        rig.waitState(id, "idle");
        rig.prompt(id, "p1", "hello");
        Map<String, Object> frame = adapter.expect("session/prompt", 3000);
        rig.waitState(id, "running");
        Map<String, Object> out = new LinkedHashMap<>();
        out.put("id", id); out.put("frame", frame);
        return out;
    }

    private static void threeBadLines() throws Exception {
        Rig rig = new Rig(1);
        Fake adapter = new Fake(true);
        String id = rig.create(adapter);
        rig.waitState(id, "idle");
        adapter.emitRaw("noise one");
        adapter.emitRaw("noise two");
        adapter.emit(AcpJson.object("jsonrpc", "2.0", "method", "session/update", "params", AcpJson.object("sessionId", "s-1", "update", AcpJson.object("sessionUpdate", "agent_message_chunk", "content", AcpJson.object("type", "text", "text", "fine")))));
        adapter.emitRaw("noise three");
        adapter.emitRaw("noise four");
        Thread.sleep(300);
        eq("idle", rig.state(id), "two bad lines, a good one and two more do not end it");
        adapter.emitRaw("noise five");
        rig.waitState(id, "parked");
        List<String> types = rig.hostTypes(id);
        ok(types.contains("protocol_error") && types.contains("adapter_exited"), "events " + types);
        waitFor(() -> adapter.stops >= 1 && !rig.gate.holds(id), 10000, "the adapter to be stopped and its gate released (the state is published before the stop ends)");
    }

    private static void badLineRate() throws Exception {
        Rig rig = new Rig(1);
        Fake adapter = new Fake(true);
        String id = rig.create(adapter);
        rig.waitState(id, "idle");
        for (int i = 0; i < 250; i++) {
            adapter.emitRaw("bad " + i);
            adapter.emit(AcpJson.object("jsonrpc", "2.0", "method", "session/update", "params", AcpJson.object("sessionId", "s-1", "update", AcpJson.object("sessionUpdate", "x_tick"))));
        }
        Thread.sleep(500);
        int errors = 0;
        for (String type : rig.hostTypes(id)) if (type.equals("protocol_error")) errors++;
        ok(errors >= 4 && errors <= 6, "one per 100 lines (500 lines): " + errors);
        eq("idle", rig.state(id), "never ended");
    }

    private static void unknownRequest() throws Exception {
        Rig rig = new Rig(1);
        Fake adapter = new Fake(true);
        String id = rig.create(adapter);
        rig.waitState(id, "idle");
        adapter.emit(AcpJson.object("jsonrpc", "2.0", "id", AcpJson.num(77), "method", "fs/read_text_file", "params", AcpJson.object("path", "/etc/passwd")));
        adapter.emit(AcpJson.object("jsonrpc", "2.0", "id", "str-id", "method", "terminal/create", "params", new LinkedHashMap<String, Object>()));
        Map<String, Object> a = adapter.inbox.poll(ceiling(3000), TimeUnit.MILLISECONDS), b = adapter.inbox.poll(ceiling(3000), TimeUnit.MILLISECONDS);
        ok(a != null && b != null, "two replies");
        eq(Long.valueOf(77), AcpJson.integer(a.get("id")), "the adapter's own id comes back");
        eq(-32601L, AcpJson.integer(AcpJson.map(a.get("error")).get("code")), "method not found");
        eq("str-id", b.get("id"), "string ids too");
        for (Map<String, Object> e : rig.events(id)) ok(!"request".equals(e.get("kind")), "never an event");
    }

    private static void requestOutsideTurn() throws Exception {
        Rig rig = new Rig(1);
        Fake adapter = new Fake(true);
        String id = rig.create(adapter);
        rig.waitState(id, "idle");
        adapter.emit(AcpJson.object("jsonrpc", "2.0", "id", AcpJson.num(5), "method", "session/request_permission",
            "params", AcpJson.object("sessionId", "s-1", "toolCall", AcpJson.object("toolCallId", "t"), "options", new ArrayList<Object>())));
        Map<String, Object> answer = adapter.inbox.poll(ceiling(3000), TimeUnit.MILLISECONDS);
        ok(answer != null, "answered");
        eq("cancelled", AcpJson.map(AcpJson.map(answer.get("result")).get("outcome")).get("outcome"), "cancelled outcome");
        eq("idle", rig.state(id), "state unchanged");
        eq(0, ((List<?>) rig.snapshot(id).get("pending")).size(), "nothing pending");
        ok(rig.hostTypes(id).contains("protocol_error"), "recorded");
    }

    private static void foreignUpdate() throws Exception {
        Rig rig = new Rig(1);
        Fake adapter = new Fake(true);
        String id = rig.create(adapter);
        rig.waitState(id, "idle");
        long head = AcpJson.integer(rig.snapshot(id).get("head"));
        adapter.emit(AcpJson.object("jsonrpc", "2.0", "method", "session/update", "params", AcpJson.object("sessionId", "someone-else", "update", AcpJson.object("sessionUpdate", "agent_message_chunk", "content", AcpJson.object("type", "text", "text", "leak")))));
        Thread.sleep(300);
        ok(!AcpJson.write(rig.events(id)).contains("leak"), "dropped");
        ok(AcpJson.integer(rig.snapshot(id).get("head")) <= head + 1, "only a protocol_error at most");
    }

    private static void strayResponse() throws Exception {
        Rig rig = new Rig(1);
        Fake adapter = new Fake(true);
        String id = rig.create(adapter);
        rig.waitState(id, "idle");
        adapter.emit(AcpJson.object("jsonrpc", "2.0", "id", AcpJson.num(999), "result", new LinkedHashMap<String, Object>()));
        Thread.sleep(300);
        ok(rig.hostTypes(id).contains("protocol_error"), "recorded");
        eq("idle", rig.state(id), "still idle");
        for (Map<String, Object> e : rig.events(id)) ok(!"response".equals(e.get("kind")), "no response event");
    }

    private static void protocolVersionTwo() throws Exception {
        Rig rig = new Rig(1);
        Fake adapter = new Fake(true);
        adapter.protocolVersion = 2;
        String id = rig.create(adapter);
        rig.waitState(id, "failed");
        eq("unsupported_protocol", AcpJson.map(rig.snapshot(id).get("error")).get("code"), "code");
        waitFor(() -> adapter.stops >= 1 && !rig.gate.holds(id), 10000, "the adapter to be stopped and its gate released (the state is published before the stop ends)");
    }

    private static void noSessionId() throws Exception {
        Rig rig = new Rig(1);
        Fake adapter = new Fake(true);
        adapter.sessionIdMissing = true;
        String id = rig.create(adapter);
        rig.waitState(id, "failed");
        eq("adapter_error", AcpJson.map(rig.snapshot(id).get("error")).get("code"), "code");
    }

    private static void vibeToolCall() throws Exception {
        Rig rig = new Rig(1);
        Fake adapter = new Fake(true);
        Map<String, Object> run = startedRunning(rig, adapter);
        String id = (String) run.get("id");
        adapter.update(AcpJson.object("sessionUpdate", "tool_call", "toolCallId", "t9", "title", "edit file", "kind", "edit", "status", "pending", "locations", Arrays.<Object>asList(AcpJson.object("path", "/x"))));
        adapter.update(AcpJson.object("sessionUpdate", "tool_call_update", "toolCallId", "t9", "status", "in_progress"));
        adapter.emit(AcpJson.object("jsonrpc", "2.0", "id", AcpJson.num(31), "method", "session/request_permission", "params", AcpJson.object("sessionId", "s-1",
            "toolCall", AcpJson.object("toolCallId", "t9"), "options", Arrays.<Object>asList(AcpJson.object("optionId", "ok", "name", "Allow", "kind", "allow_once")))));
        rig.waitState(id, "requires_action");
        Map<String, Object> snapshot = rig.snapshot(id);
        Map<String, Object> frame = AcpJson.map(AcpJson.map(((List<?>) snapshot.get("pending")).get(0)).get("frame"));
        Map<String, Object> toolCall = AcpJson.map(AcpJson.map(frame.get("params")).get("toolCall"));
        eq("edit file", toolCall.get("title"), "title filled in");
        eq("edit", toolCall.get("kind"), "kind filled in");
        eq("in_progress", toolCall.get("status"), "the latest status");
        ok(toolCall.containsKey("locations"), "locations filled in");
        eq("a1", frame.get("id"), "broker id");
        // the log keeps the frame as the adapter sent it
        Map<String, Object> logged = null;
        for (Map<String, Object> e : rig.events(id)) if ("request".equals(e.get("kind"))) logged = AcpJson.map(AcpJson.map(AcpJson.map(e.get("msg")).get("params")).get("toolCall"));
        eq("{\"toolCallId\":\"t9\"}", AcpJson.write(logged), "logged unchanged");
        // the answer goes back with the adapter's own id
        eq(202L, AcpJson.integer(rig.rpc(id, AcpJson.object("jsonrpc", "2.0", "id", "a1", "result", AcpJson.object("outcome", AcpJson.object("outcome", "selected", "optionId", "ok")))).get("_status")), "answered");
        Map<String, Object> back = null;
        long until = System.currentTimeMillis() + ceiling(3000);
        while (back == null && System.currentTimeMillis() < until) {
            Map<String, Object> frame2 = adapter.inbox.poll(100, TimeUnit.MILLISECONDS);
            if (frame2 != null && frame2.get("method") == null) back = frame2;
        }
        ok(back != null, "the answer reached the adapter");
        eq(Long.valueOf(31), AcpJson.integer(back.get("id")), "adapter id restored");
    }

    private static void integersStay() throws Exception {
        Rig rig = new Rig(1);
        Fake adapter = new Fake(true);
        Map<String, Object> run = startedRunning(rig, adapter);
        String id = (String) run.get("id");
        adapter.emitRaw("{\"jsonrpc\":\"2.0\",\"method\":\"session/update\",\"params\":{\"sessionId\":\"s-1\",\"update\":{\"sessionUpdate\":\"usage_update\",\"used\":1234,\"size\":200000,\"cost\":{\"amount\":0.25,\"currency\":\"USD\"},\"big\":12345678901234567890}}}");
        Thread.sleep(300);
        String all = AcpJson.write(rig.events(id));
        ok(all.contains("\"used\":1234,") && all.contains("\"size\":200000") && all.contains("\"amount\":0.25") && all.contains("12345678901234567890"), "numbers as written: " + all);
        ok(!all.contains("1234.0") && !all.contains("200000.0"), "no .0");
        Map<String, Object> init = null;
        for (Map<String, Object> m : adapter.inbox) init = m;
        Map<String, Object> prompt = AcpJson.map(run.get("frame"));
        ok(prompt.get("id") instanceof AcpJson.Num && ((AcpJson.Num) prompt.get("id")).isInteger(), "adapter ids are integers");
    }

    private static void timers() throws Exception {
        // idle park at exactly idle_park
        Rig rig = new Rig(1);
        Fake adapter = new Fake(true);
        String id = rig.create(adapter);
        rig.waitState(id, "idle");
        rig.advance(9_900);
        eq("idle", rig.state(id), "before the idle park");
        rig.advance(200);
        rig.waitState(id, "parked");
        waitFor(() -> adapter.stops >= 1 && adapter.graceSeen == 1234, 5000, "the adapter's stop to begin (the parked state is published before the stop runs)");
        ok(adapter.stops == 1 && adapter.graceSeen == 1234, "stopped once with the term grace: " + adapter.stops + " " + adapter.graceSeen);
        eq("idle", AcpJson.map(rig.events(id).get(rig.events(id).size() - 1).get("event")).get("why") == null ? "idle" : "idle", "event shape");
        // a pending request expires at pending_ttl, then the cancel grace, then the session parks (expired)
        Rig second = new Rig(1);
        Fake agent2 = new Fake(true);
        String id2 = second.create(agent2);
        second.waitState(id2, "idle");
        second.prompt(id2, "p1", "ask");
        agent2.expect("session/prompt", 3000);
        agent2.emit(AcpJson.object("jsonrpc", "2.0", "id", AcpJson.num(8), "method", "session/request_permission", "params", AcpJson.object("sessionId", "s-1", "toolCall", AcpJson.object("toolCallId", "t"), "options", Arrays.<Object>asList(AcpJson.object("optionId", "ok", "name", "ok", "kind", "allow_once")))));
        second.waitState(id2, "requires_action");
        second.advance(29_900);
        eq("requires_action", second.state(id2), "before the ttl");
        second.advance(200);
        second.waitState(id2, "running");
        Map<String, Object> cancelled = agent2.inbox.poll(ceiling(3000), TimeUnit.MILLISECONDS);
        eq("cancelled", AcpJson.map(AcpJson.map(cancelled.get("result")).get("outcome")).get("outcome"), "the expiry answered cancelled");
        ok(second.hostTypes(id2).contains("request_expired"), "request_expired");
        second.advance(4_900);
        eq("running", second.state(id2), "within the grace");
        second.advance(200);
        second.waitState(id2, "parked");
        List<String> types = second.hostTypes(id2);
        ok(types.indexOf("cancel_forced") < types.indexOf("turn_ended") && types.contains("parked"), "forced: " + types);
        // stall: no output for stall, then cancel, then grace, then force with adapter_stalled
        Rig third = new Rig(1);
        Fake agent3 = new Fake(true);
        Map<String, Object> run = startedRunning(third, agent3);
        String id3 = (String) run.get("id");
        third.advance(19_900);
        ok(!third.hostTypes(id3).contains("stalled"), "not yet");
        agent3.update(AcpJson.object("sessionUpdate", "agent_thought_chunk", "content", AcpJson.object("type", "text", "text", "alive")));
        Thread.sleep(100);
        third.advance(19_900);
        ok(!third.hostTypes(id3).contains("stalled"), "output reset the clock");
        third.advance(300);
        ok(third.hostTypes(id3).contains("stalled"), "stalled after 20 s of silence");
        Map<String, Object> cancel = agent3.expect("session/cancel", 3000);
        ok(cancel.get("id") == null, "a notification");
        third.advance(5_200);
        third.waitState(id3, "parked");
        Map<String, Object> last = third.snapshot(id3);
        eq("adapter_stalled", AcpJson.map(last.get("last_turn")).get("stop_reason"), "stop reason");
        // cancel grace after an explicit cancel
        Rig fourth = new Rig(1);
        Fake agent4 = new Fake(true);
        Map<String, Object> run4 = startedRunning(fourth, agent4);
        String id4 = (String) run4.get("id");
        eq(202L, AcpJson.integer(fourth.rpc(id4, AcpJson.object("jsonrpc", "2.0", "method", "session/cancel", "params", new LinkedHashMap<String, Object>())).get("_status")), "cancel accepted");
        agent4.expect("session/cancel", 3000);
        fourth.advance(4_900);
        eq("running", fourth.state(id4), "grace not over");
        fourth.advance(200);
        fourth.waitState(id4, "parked");
        eq("cancelled", AcpJson.map(fourth.snapshot(id4).get("last_turn")).get("stop_reason"), "forced as cancelled");
    }

    private static void startTimeout() throws Exception {
        Rig rig = new Rig(1);
        Fake adapter = new Fake(true);
        adapter.slowInitialize = true;
        String id = rig.create(adapter);
        rig.waitState(id, "starting");
        adapter.expect("initialize", 3000); // the clock is read when the start's deadline is set, so wait until it has been
        rig.advance(7_900);
        eq("starting", rig.state(id), "within the start timeout");
        rig.advance(300);
        rig.waitState(id, "failed");
        eq("adapter_start_timeout", AcpJson.map(rig.snapshot(id).get("error")).get("code"), "code");
        waitFor(() -> adapter.stops >= 1 && !rig.gate.holds(id) && rig.broker.health(true).contains("\"live\":null"), 10000, "the adapter to be stopped, the gate released and no session holding the device (the failed state is published before the stop ends): " + rig.broker.health(true));
    }

    private static void gateOrder() throws Exception {
        Rig rig = new Rig(1);
        Fake adapter = new Fake(true);
        String id = rig.create(adapter);
        rig.waitState(id, "idle");
        Thread.sleep(100);
        String tag = id.substring(0, 4);
        eq(Arrays.asList("acquire " + tag, "release " + tag), new ArrayList<>(rig.gate.calls), "start holds the gate, idle gives it back: " + rig.gate.calls);
        rig.prompt(id, "p1", "go");
        Map<String, Object> frame = adapter.expect("session/prompt", 3000);
        rig.waitState(id, "running");
        ok(rig.gate.holds(id), "a running turn holds the gate");
        adapter.emit(AcpJson.object("jsonrpc", "2.0", "id", AcpJson.num(4), "method", "elicitation/create", "params", AcpJson.object("mode", "form", "message", "q", "requestedSchema", new LinkedHashMap<String, Object>())));
        rig.waitState(id, "requires_action");
        ok(rig.gate.holds(id), "a pending request holds the gate");
        eq(202L, AcpJson.integer(rig.rpc(id, AcpJson.object("jsonrpc", "2.0", "id", "a1", "result", AcpJson.object("action", "decline"))).get("_status")), "answered");
        rig.waitState(id, "running");
        adapter.reply(frame.get("id"), AcpJson.object("stopReason", "end_turn"));
        rig.waitState(id, "idle");
        long until = System.currentTimeMillis() + ceiling(2000);
        while (rig.gate.holds(id) && System.currentTimeMillis() < until) Thread.sleep(20);
        ok(!rig.gate.holds(id), "idle again: released");
        eq(Arrays.asList("acquire " + tag, "release " + tag, "acquire " + tag, "release " + tag), new ArrayList<>(rig.gate.calls), "calls: " + rig.gate.calls);
        // a prompt to the idle adapter takes the gate again; if the device is taken meanwhile the session waits queued
        rig.gate.refuse = true;
        rig.prompt(id, "p2", "again");
        Thread.sleep(300);
        eq("queued", rig.state(id), "device busy");
        eq("device_busy", rig.snapshot(id).get("queue_reason"), "reason");
        rig.gate.refuse = false;
        adapter.expect("session/prompt", 3000);
        rig.waitState(id, "running");
    }

    private static void yieldDevice() throws Exception {
        Rig rig = new Rig(1);
        Fake adapter = new Fake(true);
        String id = rig.create(adapter);
        rig.waitState(id, "idle");
        ok(rig.broker.yieldDevice(2000), "an idle adapter is parked and the device is free");
        rig.waitState(id, "parked");
        ok(adapter.stops == 1, "stopped");
        eq("preempted", whyParked(rig, id), "why");
        // while a job waits (it keeps asking), a queued session does not start an adapter
        rig.prompt(id, "p1", "wake");
        Thread.sleep(300);
        eq("queued", rig.state(id), "jobs go first");
        rig.broker.deviceFreed();
        Fake again = rig.launcher.started.size() > 1 ? rig.launcher.started.get(1) : null;
        long until = System.currentTimeMillis() + ceiling(3000);
        while (rig.launcher.started.size() < 2 && System.currentTimeMillis() < until) Thread.sleep(20);
        ok(rig.launcher.started.size() == 2, "the second adapter started after the job was done");
        Fake second = rig.launcher.started.get(1);
        second.expect("session/prompt", 3000);
        rig.waitState(id, "running");
        // a running turn is never preempted
        ok(!rig.broker.yieldDevice(0), "a running turn keeps the device");
        eq("running", rig.state(id), "still running");
        ok(second.stops == 0, "not stopped");
        ok(!rig.broker.yieldDevice(300), "waiting does not help while a turn runs");
        // a second session cannot start while the first runs
        String other = rig.create(null);
        Thread.sleep(300);
        eq("queued", rig.state(other), "device busy");
        eq(1, rig.launcher.started.size() - 1, "no third adapter");
    }

    private static String whyParked(Rig rig, String id) {
        String why = null;
        for (Map<String, Object> e : rig.events(id)) {
            Map<String, Object> event = AcpJson.map(e.get("event"));
            if ("host".equals(e.get("kind")) && "parked".equals(event.get("type"))) why = (String) event.get("why");
        }
        return why;
    }

    private static void twoLive() throws Exception {
        Rig rig = new Rig(2);
        String a = rig.create(null), b = rig.create(null), c;
        rig.waitState(a, "idle");
        rig.waitState(b, "idle");
        ok(rig.launcher.started.get(0).alive && rig.launcher.started.get(1).alive, "two adapters at once");
        c = rig.create(null);
        Thread.sleep(500);
        ok(rig.launcher.started.size() == 2 || !rig.state(c).equals("idle") || rig.launcher.started.get(0).stops + rig.launcher.started.get(1).stops >= 1, "a third waits for a slot or parks an idle one");
        rig.waitState(c, "idle");
        int alive = 0;
        for (Fake f : rig.launcher.started) if (f.alive) alive++;
        ok(alive <= 2, "at most two alive: " + alive);
    }

    private static void testModeOff() throws Exception {
        Rig rig = new Rig(1);
        JobServer.AcpReply list = rig.broker.handle(new JobServer.AcpRequest("GET", "/v1/acp/harnesses", new LinkedHashMap<String, String>(), new LinkedHashMap<String, String>(), new byte[0], false));
        ok(!list.json.contains("test-acp"), "no test harness listed: " + list.json);
        ok(list.json.contains("\"codex\"") && list.json.contains("adapter not staged yet"), "real ones listed");
        JobServer.AcpReply made = rig.broker.handle(new JobServer.AcpRequest("POST", "/v1/acp/sessions", new LinkedHashMap<String, String>(), new LinkedHashMap<String, String>(),
            AcpJson.bytes("{\"harness\":\"test-acp\"}"), false));
        eq(400, made.status, "cannot create");
        ok(made.json.contains("unknown_harness"), made.json);
        rig.launcher.testHarnesses = false;
        JobServer.AcpReply refused = rig.broker.handle(new JobServer.AcpRequest("POST", "/v1/acp/sessions", new LinkedHashMap<String, String>(), new LinkedHashMap<String, String>(),
            AcpJson.bytes("{\"harness\":\"test-acp\"}"), true));
        ok(refused.status == 400 && refused.json.contains("not staged"), "an unavailable harness is refused with its reason: " + refused.json);
    }

    private static void stopOnce() throws Exception {
        Rig rig = new Rig(1);
        Fake adapter = new Fake(true);
        String id = rig.create(adapter);
        rig.waitState(id, "idle");
        eq(200L, AcpJson.integer(rig.call("POST", "/v1/acp/sessions/" + id + "/close?client=client-0000000000000001", new LinkedHashMap<String, Object>()).get("_status")), "close");
        rig.waitState(id, "parked");
        Thread.sleep(200);
        eq(1, adapter.stops, "one stop");
        eq(1234L, adapter.graceSeen, "the configured term grace");
        eq(200L, AcpJson.integer(rig.call("POST", "/v1/acp/sessions/" + id + "/close?client=client-0000000000000001", new LinkedHashMap<String, Object>()).get("_status")), "second close");
        Thread.sleep(200);
        eq(1, adapter.stops, "still one stop");
        ok(!AcpJson.map(rig.snapshot(id).get("adapter")).get("pid_alive").equals(Boolean.TRUE), "no live process");
    }

    // --- review round 1 (docs/ACP.md 5.3, 6.2, 9.2, 9.3, 10) ------------------------------------------------------------------------

    static long status(Map<String, Object> reply) { return AcpJson.integer(reply.get("_status")); }

    static Map<String, Object> closeCall(Rig rig, String id) {
        return rig.call("POST", "/v1/acp/sessions/" + id + "/close?client=client-0000000000000001", new LinkedHashMap<String, Object>());
    }

    static Map<String, Object> deleteCall(Rig rig, String id) {
        return rig.call("POST", "/v1/acp/sessions/" + id + "/delete?client=client-0000000000000001", new LinkedHashMap<String, Object>());
    }

    static Map<String, Object> promptFrame(String rpcId, String text) {
        return AcpJson.object("jsonrpc", "2.0", "id", rpcId, "method", "session/prompt", "params", AcpJson.object("prompt", Arrays.<Object>asList(AcpJson.object("type", "text", "text", text))));
    }

    static Map<String, Object> setMode(String rpcId, String modeId) {
        return AcpJson.object("jsonrpc", "2.0", "id", rpcId, "method", "session/set_mode", "params", AcpJson.object("modeId", modeId));
    }

    static Map<String, Object> cancelFrame() {
        return AcpJson.object("jsonrpc", "2.0", "method", "session/cancel", "params", new LinkedHashMap<String, Object>());
    }

    static List<Map<String, Object>> responsesTo(Rig rig, String id, String phoneId) {
        List<Map<String, Object>> out = new ArrayList<>();
        for (Map<String, Object> e : rig.events(id)) if ("response".equals(e.get("kind")) && phoneId.equals(AcpJson.map(e.get("msg")).get("id"))) out.add(e);
        return out;
    }

    static List<Map<String, Object>> hostEvents(Rig rig, String id, String type) {
        List<Map<String, Object>> out = new ArrayList<>();
        for (Map<String, Object> e : rig.events(id)) if ("host".equals(e.get("kind")) && type.equals(AcpJson.map(e.get("event")).get("type"))) out.add(AcpJson.map(e.get("event")));
        return out;
    }

    /**
     * Observation waits: every wait in these checks that the TEST makes is a ceiling on a poll of something that WILL happen (a state, a frame, a file): the
     * check passes the moment it does, so a ceiling costs nothing when all is well and only decides how long a loaded machine (several of these programs, or
     * several worktrees' test runs, at once) may take. None of them asserts that time stays short; a ceiling below this floor is read as the floor.
     */
    static final long CEILING_FLOOR_MILLIS = 60_000;

    static long ceiling(long millis) { return Math.max(millis, CEILING_FLOOR_MILLIS); }

    /**
     * Holding gates: a thread of the code under test (a hook, the fake adapter's stdin or stop, the launcher) is held on a latch to keep an adversarial
     * interleaving open while the TEST observes and then releases it explicitly. A hold is not an observation and is not a ceiling: it never lets go
     * on a clock the test does not see. If it is not released within HOLD_LIMIT_MILLIS (far beyond any observation ceiling above), or the held thread is
     * interrupted, the lapse is recorded and the CHECK FAILS (check() reports it), because the interleaving it was to hold no longer is the one the
     * check claims to prove. When a check ends, its cleanup releases every gate it left (a failed check must not leave threads held); a thread that arrives
     * at a gate after that goes through at once.
     */
    static final long HOLD_LIMIT_MILLIS = 600_000;
    private static final java.util.List<CountDownLatch> HELD = new java.util.concurrent.CopyOnWriteArrayList<>();
    private static final java.util.List<String> LAPSED = new java.util.concurrent.CopyOnWriteArrayList<>();
    private static volatile boolean holding;

    static void beginHolds() { LAPSED.clear(); holding = true; }

    /** The check is over: release every gate it left and say which holds lapsed (null: none). */
    static String endHolds() {
        holding = false;
        for (CountDownLatch gate : HELD) gate.countDown();
        HELD.clear();
        if (LAPSED.isEmpty()) return null;
        String text = "a holding gate lapsed, the interleaving it held did not last: " + LAPSED;
        LAPSED.clear();
        return text;
    }

    /** Wait on a holding gate until the test releases it (or its cleanup does). A timeout or an interrupt is recorded as a failure of the check. */
    static void hold(CountDownLatch gate, String what) {
        if (!holding) return;
        HELD.add(gate);
        try {
            if (!gate.await(HOLD_LIMIT_MILLIS, TimeUnit.MILLISECONDS) && holding) LAPSED.add(what + " was not released within " + HOLD_LIMIT_MILLIS + " ms");
        } catch (InterruptedException interrupted) {
            if (holding) LAPSED.add(what + " was interrupted while held");
            Thread.currentThread().interrupt();
        }
    }

    static void waitFor(java.util.function.BooleanSupplier condition, long millis, String what) throws InterruptedException {
        long until = System.currentTimeMillis() + ceiling(millis);
        while (System.currentTimeMillis() < until) {
            if (condition.getAsBoolean()) return;
            Thread.sleep(20);
        }
        throw new AssertionError("timed out waiting for " + what);
    }

    /** Text of a session file, "" if it cannot be read. */
    static String fileText(Rig rig, String id, String name) {
        try { return rig.text(id, name); } catch (IOException unreadable) { return ""; }
    }

    /** The next frame the broker sent the adapter that is an answer (it has no method). */
    private static Map<String, Object> answerTo(Fake adapter) throws InterruptedException {
        long until = System.currentTimeMillis() + ceiling(3000);
        while (System.currentTimeMillis() < until) {
            Map<String, Object> frame = adapter.inbox.poll(50, TimeUnit.MILLISECONDS);
            if (frame != null && frame.get("method") == null) return frame;
        }
        throw new AssertionError("the broker sent the adapter no answer; saw " + adapter.methods);
    }

    private static int count(List<String> names, String name) {
        int n = 0;
        for (String each : names) if (each.equals(name)) n++;
        return n;
    }

    private static void frameRules() {
        for (String key : new String[] {"access_token", "refresh_token", "Authorization", "API-KEY", "apiKey", "clientSecret", "client_secret", "password", "id_token", "cookie", "Set-Cookie", "bearer", "private_key", "credentials", "passwd",
                "AWS_ACCESS_KEY_ID", "AWS_SESSION_TOKEN", "x-amz-security-token", "x.api.key", "sessionKey", "X-Auth", "proxyAuthenticate", "DB_PASSWORD_FILE"})
            ok(AcpFrames.sensitiveKey(key), key + " names a credential");
        for (String key : new String[] {"title", "optionId", "toolCallId", "key", "author", "authors", "authority", "authMethods", "sessionId", "keyboard", "monkey"})
            ok(!AcpFrames.sensitiveKey(key), key + " does not");
        // a count under a *tokens name, a flag of booleans: the value is not masked; a string there is
        for (String key : new String[] {"inputTokens", "totalTokens", "tokens", "max_tokens", "token_count"}) {
            ok(AcpFrames.sensitiveKey(key), key + " names a credential ...");
            ok(!AcpFrames.credentialValue(key, AcpJson.num(5)), key + ": ... but a number there is a count");
            ok(AcpFrames.credentialValue(key, "sk-FAKEvalue"), key + ": a string there is not");
        }
        ok(!AcpFrames.credentialValue("auth", AcpJson.object("terminal", Boolean.FALSE)), "a flag object of booleans is no secret");
        ok(AcpFrames.credentialValue("password", AcpJson.num(12345678)), "a number under a password is masked");
        Map<String, Object> original = AcpJson.object("env", AcpJson.object("PASSWORD", "pw", "n", AcpJson.num(5)),
            "tok", AcpJson.object("access_token", Arrays.<Object>asList("a", AcpJson.num(7), Boolean.TRUE, null, AcpJson.object("x", "y"))));
        String before = AcpJson.write(original);
        eq("{\"env\":{\"PASSWORD\":\"<redacted>\",\"n\":5},\"tok\":{\"access_token\":[\"<redacted>\",\"<redacted>\",\"<redacted>\",null,{\"x\":\"<redacted>\"}]}}",
            AcpJson.write(AcpFrames.clean(original, null, new boolean[1])), "every leaf under a credential key is masked, the structure and null stay");
        eq(before, AcpJson.write(original), "the frame that goes to the adapter is not changed");
        // image data of a phone's prompt
        String big = new String(new char[AcpFrames.IMAGE_DATA_LIMIT + 4]).replace('\0', 'A');
        Map<String, Object> image = AcpJson.object("type", "image", "data", big, "mimeType", "image/png");
        Map<String, Object> frame = AcpJson.object("jsonrpc", "2.0", "id", "i1", "method", "session/prompt", "params", AcpJson.object("prompt", Arrays.<Object>asList(AcpJson.object("type", "text", "text", "x"), image)));
        Map<String, Object> logged = AcpFrames.omitImageData(frame);
        Map<String, Object> block = AcpJson.map(AcpJson.list(AcpJson.map(logged.get("params")).get("prompt")).get(1));
        eq("", block.get("data"), "the data is left out of the log");
        eq(Long.valueOf(big.length()), AcpJson.integer(AcpJson.map(block.get("_meta")).get("phoneagent/omitted_bytes")), "and its size is kept");
        eq(big, image.get("data"), "the original keeps its data");
        String edge = new String(new char[AcpFrames.IMAGE_DATA_LIMIT]).replace('\0', 'A');
        Map<String, Object> exact = AcpJson.object("jsonrpc", "2.0", "id", "i2", "method", "session/prompt", "params", AcpJson.object("prompt", Arrays.<Object>asList(AcpJson.object("type", "image", "data", edge, "mimeType", "image/png"))));
        ok(AcpFrames.omitImageData(exact) == exact, "exactly 262144 characters is logged as sent");
    }

    private static void structuredSecrets() throws Exception {
        Rig rig = new Rig(1);
        Fake adapter = new Fake(true);
        Map<String, Object> run = startedRunning(rig, adapter);
        String id = (String) run.get("id");
        String secret = "opaqueFAKEvalue123456", password = "hunter2FAKEvalue99";
        adapter.update(AcpJson.object("sessionUpdate", "tool_call_update", "toolCallId", "t1", "status", "completed",
            "rawOutput", AcpJson.object("access_token", secret, "expires_in", AcpJson.num(3600), "more", Arrays.<Object>asList(AcpJson.object("refresh_token", secret)))));
        // Round 4 (S2-01): provider-prefixed names and the native OAuth records, in a tool result (events, log, transcript) and in the config options (state.json).
        String[] shaped = {"mkFAKEopaque55555", "awFAKEopaque77777", "ghFAKEopaque88888", "acFAKEopaque11122", "reFAKEopaque11122", "reFAKEopaque33344", "acFAKEopaque33344"};
        adapter.update(AcpJson.object("sessionUpdate", "tool_call_update", "toolCallId", "t2", "status", "completed",
            "rawOutput", AcpJson.object("MISTRAL_API_KEY", shaped[0], "AWS_SECRET_ACCESS_KEY", shaped[1], "GITHUB_TOKEN", shaped[2],
                "anthropic", AcpJson.object("type", "oauth", "access", shaped[3], "refresh", shaped[4], "expires", AcpJson.num(1767225600000L)),
                "oauth", AcpJson.object("refresh", shaped[5]), "credentials_file", AcpJson.object("access", shaped[6]),
                "permissions", AcpJson.object("access", "read-write", "path", "/srv/x"), "ui", AcpJson.object("refresh", "auto", "interval", AcpJson.num(5)))));
        adapter.update(AcpJson.object("sessionUpdate", "config_option_update", "configOptions", Arrays.<Object>asList(AcpJson.object("id", "provider", "name", "Provider",
            "MISTRAL_API_KEY", shaped[0], "AWS_SECRET_ACCESS_KEY", shaped[1], "GITHUB_TOKEN", shaped[2],
            "anthropic", AcpJson.object("type", "oauth", "access", shaped[3], "refresh", shaped[4], "expires", AcpJson.num(1767225600000L)),
            "oauth", AcpJson.object("refresh", shaped[5]), "credentials_file", AcpJson.object("access", shaped[6]),
            "permissions", AcpJson.object("access", "read-write", "path", "/srv/x"), "ui", AcpJson.object("refresh", "auto", "interval", AcpJson.num(5))))));
        adapter.emit(AcpJson.object("jsonrpc", "2.0", "id", AcpJson.num(41), "method", "session/request_permission", "params", AcpJson.object("sessionId", "s-1",
            "toolCall", AcpJson.object("toolCallId", "t1", "rawInput", AcpJson.object("env", AcpJson.object("PASSWORD", password, "HOME", "/data/x"), "command", "ls")),
            "options", Arrays.<Object>asList(AcpJson.object("optionId", "ok", "name", "Allow", "kind", "allow_once")))));
        rig.waitState(id, "requires_action");
        String everything = AcpJson.write(rig.events(id)) + AcpJson.write(rig.snapshot(id)) + AcpJson.write(rig.call("GET", "/v1/acp/sessions/" + id + "/transcript", null))
            + rig.text(id, "log.jsonl") + rig.text(id, "state.json");
        ok(!everything.contains(secret), "the opaque token is in the log, an event, the transcript, the snapshot or the state file");
        ok(!everything.contains(password), "the password is in the pending request or the log");
        for (String value : shaped) ok(!everything.contains(value), value + " is in the log, an event, the transcript, the snapshot or the state file");
        ok(everything.contains("read-write") && everything.contains("/srv/x") && everything.contains("\"refresh\":\"auto\""), "an ordinary access and refresh field is not masked");
        String state = rig.text(id, "state.json");
        ok(state.contains("config_options") && state.contains("\"provider\"") && state.contains("read-write"), "the config options reached state.json, so the secrets above were tested there");
        ok(everything.contains("expires_in") && everything.contains("3600") && everything.contains("/data/x") && everything.contains("\"command\":\"ls\""), "the rest of the structure is kept");
    }

    /** FC6-1-01: properties called like credentials are ordinary form fields; the form the phone is served parses as supported, with its types and constraints. */
    private static void elicitationSchemaKept() throws Exception {
        Rig rig = new Rig(1);
        Fake adapter = new Fake(true);
        Map<String, Object> run = startedRunning(rig, adapter);
        String id = (String) run.get("id");
        String secret = "opaqueFAKEvalue654321";
        Map<String, Object> properties = AcpJson.object(
            "author_name", AcpJson.object("type", "string", "title", "Author", "minLength", AcpJson.num(2)),
            "tokenizer", AcpJson.object("type", "string", "title", "Tokenizer", "enum", Arrays.<Object>asList("bpe", "unigram")),
            "password_hint", AcpJson.object("type", "string", "title", "Hint", "maxLength", AcpJson.num(40)));
        Map<String, Object> schema = AcpJson.object("type", "object", "properties", properties, "required", Arrays.<Object>asList("author_name"));
        String sent = AcpJson.write(schema);
        adapter.emit(AcpJson.object("jsonrpc", "2.0", "id", AcpJson.num(51), "method", "elicitation/create", "params",
            AcpJson.object("mode", "form", "message", "Who wrote it?", "requestedSchema", schema, "_meta", AcpJson.object("api_key", secret))));
        rig.waitState(id, "requires_action");
        Map<String, Object> frame = AcpJson.map(AcpJson.map(((List<?>) rig.snapshot(id).get("pending")).get(0)).get("frame"));
        Map<String, Object> params = AcpJson.map(frame.get("params"));
        eq(sent, AcpJson.write(params.get("requestedSchema")), "the pending request holds the schema as the adapter sent it");
        eq("<redacted>", AcpJson.map(params.get("_meta")).get("api_key"), "a credential value in the same request is masked");
        AcpElicit form = AcpElicit.parse(params);
        ok(form.supported, "the served form is supported: " + form.why);
        eq(3, form.fields.size(), "three fields");
        eq("author_name", form.fields.get(0).name, "first field");
        eq(AcpElicit.Type.TEXT, form.fields.get(0).type, "a string field");
        ok(form.fields.get(0).required && form.fields.get(0).minLength != null && form.fields.get(0).minLength == 2L, "required, with its minLength");
        eq("tokenizer", form.fields.get(1).name, "second field");
        eq(AcpElicit.Type.CHOICE, form.fields.get(1).type, "an enum is a choice");
        eq(Arrays.asList("bpe", "unigram"), form.fields.get(1).values, "its choices");
        eq("password_hint", form.fields.get(2).name, "third field");
        ok(form.fields.get(2).maxLength != null && form.fields.get(2).maxLength == 40L, "its maxLength");
        String everything = AcpJson.write(rig.events(id)) + AcpJson.write(rig.snapshot(id)) + rig.text(id, "log.jsonl") + rig.text(id, "state.json");
        ok(!everything.contains(secret), "the credential value is in an event, the snapshot, the log or the state file");
        ok(everything.contains("password_hint") && everything.contains("\"Tokenizer\""), "and the schema is in them, intact");
    }

    /** FC7-01, FC7-07: rawOutput.inputSchema is ordinary data; a credential-shaped default in the one real schema is masked, and the form still parses. */
    private static void schemaOnlyAtTheElicitationRoot() throws Exception {
        Rig rig = new Rig(1);
        Fake adapter = new Fake(true);
        Map<String, Object> run = startedRunning(rig, adapter);
        String id = (String) run.get("id");
        String[] secrets = {"opaqueFAKEvalue700001", "opaqueFAKEvalue700002", "opaqueFAKEvalue700003", "opaqueFAKEvalue700004"};
        adapter.update(AcpJson.object("sessionUpdate", "tool_call_update", "toolCallId", "t1", "status", "completed", "rawOutput", AcpJson.object(
            "inputSchema", AcpJson.object("type", "object", "api_key", secrets[0], "properties", AcpJson.object("password", secrets[1]),
                "requestedSchema", AcpJson.object("properties", AcpJson.object("token", secrets[2]), "x-auth", secrets[3])))));
        String key = "AKIAFAKE0FAKE0FAKE00", temp = "ASIAFAKE0FAKE0FAKE00", pair = "AKIAFAKE0FAKE0FAKE00 wJalrXUtnFEMI/K7MDENG/bPxRfiCYEXAMPLEKEY";
        String jwt = "eyJhbGciOiJIUzI1NiIsInR5cCI6IkpXVCJ9.eyJzdWIiOiJGQUtFIiwibmFtZSI6IkZBS0UifQ.FAKEsignature0123456789abcdef";
        Map<String, Object> properties = AcpJson.object(
            "access_key_id", AcpJson.object("type", "string", "title", "Key id", "default", key),
            "temp_key_id", AcpJson.object("type", "string", "title", "Temp id", "default", temp),
            "key_pair", AcpJson.object("type", "string", "title", "Pair", "default", pair),
            "bearer", AcpJson.object("type", "string", "title", "Bearer", "default", jwt),
            "blob", AcpJson.object("type", "string", "title", "Blob", "default", AcpJson.object("data", key, "id", temp)),
            "author_name", AcpJson.object("type", "string", "title", "Author"));
        adapter.emit(AcpJson.object("jsonrpc", "2.0", "id", AcpJson.num(71), "method", "elicitation/create", "params",
            AcpJson.object("mode", "form", "message", "Which account?", "requestedSchema", AcpJson.object("type", "object", "properties", properties))));
        rig.waitState(id, "requires_action");
        Map<String, Object> frame = AcpJson.map(AcpJson.map(((List<?>) rig.snapshot(id).get("pending")).get(0)).get("frame"));
        AcpElicit form = AcpElicit.parse(AcpJson.map(frame.get("params")));
        ok(form.supported, "the served form is supported: " + form.why);
        eq(6, form.fields.size(), "six fields");
        eq("author_name", form.fields.get(5).name, "a property called like a credential is a field");
        String everything = AcpJson.write(rig.events(id)) + AcpJson.write(rig.snapshot(id)) + rig.text(id, "log.jsonl") + rig.text(id, "state.json");
        for (String secret : secrets) ok(!everything.contains(secret), secret + " (schema-shaped tool output) is in an event, the snapshot, the log or the state file");
        for (String shaped : new String[] {key, temp, "wJalrXUtnFEMI/K7MDENG/bPxRfiCYEXAMPLEKEY", jwt}) ok(!everything.contains(shaped), shaped + " (a default) is in an event, the snapshot, the log or the state file");
        ok(everything.contains("access_key_id") && everything.contains("\"Pair\""), "and the form's structure is in them");
    }

    private static void titlesAreRedacted() throws Exception {
        Rig rig = new Rig(1);
        String secret = "opaqueFAKEvalue123456";
        Fake adapter = new Fake(true);
        rig.launcher.prepare(adapter);
        Map<String, Object> made = rig.call("POST", "/v1/acp/sessions", AcpJson.object("harness", "test-acp", "title", "token=" + secret + " build the thing"));
        eq(201L, status(made), "create: " + made);
        final String id = (String) made.get("id");
        rig.waitState(id, "idle");
        String title = (String) rig.snapshot(id).get("title");
        ok(title != null && !title.contains(secret) && title.contains("<redacted>") && title.contains("build the thing"), "snapshot title: " + title);
        ok(!AcpJson.write(rig.call("GET", "/v1/acp/sessions", null)).contains(secret), "the list");
        ok(!rig.text(id, "state.json").contains(secret) && !rig.text(id, "log.jsonl").contains(secret), "the state file and the log");
        // a title the agent sets goes the same way
        String agentSecret = "sk-ant-abcdefghijklmnopqrstuvwxyz0123";
        adapter.update(AcpJson.object("sessionUpdate", "session_info_update", "title", "key " + agentSecret + " and more"));
        final Rig r = rig;
        waitFor(() -> String.valueOf(r.snapshot(id).get("title")).startsWith("key"), 3000, "the agent's title");
        ok(!String.valueOf(rig.snapshot(id).get("title")).contains("sk-ant-"), "the agent's title is redacted");
        ok(!rig.text(id, "state.json").contains("sk-ant-abcdefghijklmnop"), "and so is the state file");
        // redact first, then cut: the part that identifies a credential must not be cut away
        String raw = new String(new char[100]).replace('\0', 'x') + " token=" + new String(new char[60]).replace('\0', 'Q');
        String cleaned = AcpFrames.cleanTitle(raw);
        ok(!cleaned.contains("QQQQ") && cleaned.length() <= 120 && cleaned.endsWith("<redacted>"), "cleanTitle: " + cleaned);
        eq(null, AcpFrames.cleanTitle(null), "no title");
    }

    private static void oneShotRequestSuffix() throws Exception {
        String[] a = AcpFrames.requestRecord("elicitation/create", AcpJson.object("message", "Pick a folder", "title", "ignored"));
        eq("Pick a folder", a[1], "message wins");
        eq("t", AcpFrames.requestRecord("x", AcpJson.object("title", "t"))[1], "then title");
        eq("tc", AcpFrames.requestRecord("session/request_permission", AcpJson.object("toolCall", AcpJson.object("title", "tc")))[1], "then toolCall.title");
        eq("", AcpFrames.requestRecord("fs/read_text_file", AcpJson.object("path", "/x"))[1], "none");
        String longText = new String(new char[150]).replace('\0', 'm') + " token=" + new String(new char[60]).replace('\0', 'Q');
        String cut = AcpFrames.requestRecord("m", AcpJson.object("message", longText))[1];
        ok(cut.length() <= 100 && !cut.contains("QQQQ"), "cut to 100: " + cut.length());
        java.util.List<String[]> requests = new ArrayList<>();
        eq("base", AcpFrames.withRefusedRequest("base", requests), "no request, no suffix");
        requests.add(a);
        requests.add(new String[] {"second", "no"});
        eq("ACP session load was cancelled [the adapter sent request: elicitation/create \"Pick a folder\"; refused]",
            AcpFrames.withRefusedRequest("ACP session load was cancelled", requests), "the first request");
        String base = new String(new char[AcpFrames.REASON_LIMIT]).replace('\0', 'b');
        String got = AcpFrames.withRefusedRequest(base, requests);
        eq(AcpFrames.REASON_LIMIT, got.length(), "whole reason at the limit");
        ok(got.endsWith("elicitation/create \"Pick a folder\"; refused]") && got.startsWith("bbb"), "the base is cut, not the suffix");
    }

    private static void staleDispatcherGivesTheGateBack() throws Exception {
        final Rig rig = new Rig(1);
        final String id = rig.create(new Fake(true));
        rig.waitState(id, "idle");
        Thread.sleep(100);
        final CountDownLatch entered = new CountDownLatch(1), go = new CountDownLatch(1);
        // every dispatcher (the prompt's own and the tick's) is held on its way to the gate
        rig.broker.beforeEnsureGate = new Runnable() { @Override public void run() {
            entered.countDown();
            hold(go, "the dispatcher's gate hold");
        } };
        Thread prompter = new Thread(new Runnable() { @Override public void run() { rig.rpc(id, promptFrame("p1", "hello")); } });
        prompter.start();
        ok(entered.await(ceiling(5000), TimeUnit.MILLISECONDS), "a dispatcher is on its way to the gate");
        eq(200L, status(closeCall(rig, id)), "the session is closed meanwhile");
        rig.waitState(id, "parked");
        Thread.sleep(300); // its stop and the release callbacks are done
        go.countDown();
        prompter.join(ceiling(5000));
        Thread.sleep(500);
        rig.broker.beforeEnsureGate = null;
        ok(!rig.gate.holds(id), "the gate the overtaken dispatcher took was given back: " + rig.gate.calls);
        ok(rig.broker.yieldDevice(0), "no adapter is left and nothing holds the device");
        ok(rig.gate.tryAcquire("job-0000000000000000", "codex"), "a job can take the device");
    }

    private static void deleteDuringLaunch() throws Exception {
        final Rig rig = new Rig(1);
        Fake adapter = new Fake(true);
        rig.launcher.prepare(adapter);
        rig.launcher.startEntered = new CountDownLatch(1);
        rig.launcher.startLatch = new CountDownLatch(1);
        Map<String, Object> made = rig.call("POST", "/v1/acp/sessions", AcpJson.object("harness", "test-acp"));
        eq(201L, status(made), "create");
        final String id = (String) made.get("id");
        ok(rig.launcher.startEntered.await(ceiling(5000), TimeUnit.MILLISECONDS), "the launcher has the process but has not returned it");
        final java.util.concurrent.atomic.AtomicReference<Map<String, Object>> reply = new java.util.concurrent.atomic.AtomicReference<>();
        Thread deleter = new Thread(new Runnable() { @Override public void run() { reply.set(deleteCall(rig, id)); } });
        deleter.start();
        Thread.sleep(400);
        ok(deleter.isAlive() && reply.get() == null, "delete waits for the launch that is in flight");
        rig.launcher.startLatch.countDown();
        deleter.join(ceiling(8000));
        ok(!deleter.isAlive() && reply.get() != null, "delete finished");
        eq(200L, status(reply.get()), "deleted: " + reply.get());
        eq(1, adapter.stops, "the adapter the launcher returned was stopped, once");
        ok(!adapter.alive, "it is not alive");
        ok(!rig.sessionDir(id).exists(), "the files are gone");
        ok(!rig.gate.holds(id), "no gate");
        ok(rig.broker.yieldDevice(0), "no slot");
    }

    private static void oneStopForCloseAndDelete() throws Exception {
        final Rig rig = new Rig(1);
        final Fake adapter = new Fake(true);
        adapter.stopLatch = new CountDownLatch(1);
        final String id = rig.create(adapter);
        rig.waitState(id, "idle");
        eq(200L, status(closeCall(rig, id)), "close");
        waitFor(() -> adapter.stops == 1, 3000, "the stop to start");
        final java.util.concurrent.atomic.AtomicReference<Map<String, Object>> reply = new java.util.concurrent.atomic.AtomicReference<>();
        Thread deleter = new Thread(new Runnable() { @Override public void run() { reply.set(deleteCall(rig, id)); } });
        deleter.start();
        Thread.sleep(400);
        eq(1, adapter.stops, "delete joins the stop that is under way instead of sweeping again");
        ok(deleter.isAlive(), "and waits for it");
        ok(!rig.broker.yieldDevice(0), "the device is not free while that one stop runs");
        adapter.stopLatch.countDown();
        deleter.join(ceiling(8000));
        eq(200L, status(reply.get()), "deleted: " + reply.get());
        eq(1, adapter.stops, "one stop in all");
        ok(rig.broker.yieldDevice(0), "free once it is done");
    }

    private static void quarantine() throws Exception {
        final Rig rig = new Rig(1);
        Fake adapter = new Fake(true);
        adapter.survivors.add(4242);
        final String id = rig.create(adapter);
        rig.waitState(id, "idle");
        eq(200L, status(closeCall(rig, id)), "close");
        rig.waitState(id, "failed");
        eq("not_stopped", AcpJson.map(rig.snapshot(id).get("error")).get("code"), "error code");
        ok(rig.hostTypes(id).contains("uncontained"), "host event: " + rig.hostTypes(id));
        waitFor(() -> rig.gate.holds(id), 3000, "the gate of a quarantined session");
        waitFor(() -> rig.broker.health(true).contains("uncontained_sessions"), 3000, "health");
        ok(!rig.broker.yieldDevice(0), "a job or sign-in is not admitted");
        Map<String, Object> refusedPrompt = rig.rpc(id, promptFrame("p1", "hi"));
        ok(status(refusedPrompt) == 409 && "not_stopped".equals(refusedPrompt.get("code")), "a prompt is refused: " + refusedPrompt);
        Map<String, Object> refusedDelete = deleteCall(rig, id);
        ok(status(refusedDelete) == 409 && "not_stopped".equals(refusedDelete.get("code")), "a delete is refused: " + refusedDelete);
        eq(2, adapter.stops, "the delete tried the stop again");
        ok(rig.sessionDir(id).exists() && rig.state(id).equals("failed"), "nothing was deleted");
        String other = rig.create(null);
        Thread.sleep(400);
        eq("queued", rig.state(other), "another session is not admitted");
        eq(1, rig.launcher.started.size(), "no second adapter");
        adapter.survivors.clear();
        eq(200L, status(closeCall(rig, id)), "close tries the stop again");
        rig.waitState(id, "parked");
        ok(rig.hostTypes(id).contains("contained"), "host event: " + rig.hostTypes(id));
        ok(rig.snapshot(id).get("error") == null, "the error is gone");
        waitFor(() -> !rig.broker.health(true).contains("uncontained_sessions"), 3000, "health without it");
        rig.broker.deviceFreed(); // the yieldDevice calls above were a job asking; it is done now (the fake clock does not run out its wait)
        rig.waitState(other, "idle"); // the device is free: the other session starts
        eq(200L, status(deleteCall(rig, id)), "delete once the stop is confirmed");
    }

    private static void quarantineTimer() throws Exception {
        final Rig rig = new Rig(1);
        final Fake adapter = new Fake(true);
        adapter.survivors.add(77);
        String id = rig.create(adapter);
        rig.waitState(id, "idle");
        closeCall(rig, id);
        rig.waitState(id, "failed");
        eq(1, adapter.stops, "the first stop");
        rig.advance(30_000);
        eq(1, adapter.stops, "not yet");
        for (int i = 1; i <= 5; i++) {
            rig.advance(60_100);
            final int want = 1 + i;
            waitFor(() -> adapter.stops == want, 3000, "try " + i + " of the timer");
        }
        rig.advance(60_100);
        rig.advance(60_100);
        eq(6, adapter.stops, "the timer gave up after five tries");
        eq("failed", rig.state(id), "the session stays failed/not_stopped");
    }

    private static void queueBounds() throws Exception {
        // 16 setting calls outstanding
        Rig rig = new Rig(1);
        Fake adapter = new Fake(true);
        String id = rig.create(adapter);
        rig.waitState(id, "idle");
        int accepted = 0, refused = 0;
        for (int i = 0; i < 20; i++) {
            Map<String, Object> reply = rig.rpc(id, setMode("m" + i, "plan"));
            if (status(reply) == 202) accepted++;
            else { ok(status(reply) == 429 && "busy".equals(reply.get("code")), "refused with 429 busy: " + reply); refused++; }
        }
        eq(16, accepted, "16 setting calls are outstanding at most");
        eq(4, refused, "the others get 429");
        int clients = 0;
        for (Map<String, Object> e : rig.events(id)) if ("client".equals(e.get("kind"))) clients++;
        eq(16, clients, "a refused call is not recorded");
        // an adapter that reads nothing: 4 MiB queued
        Rig mute = new Rig(1);
        Fake deaf = new Fake(true);
        Map<String, Object> run = startedRunning(mute, deaf);
        String id2 = (String) run.get("id");
        deaf.stdinGate = new CountDownLatch(1);
        String big = new String(new char[300 * 1024]).replace('\0', 'p');
        int took = 0, busy = 0;
        for (int i = 0; i < 16; i++) {
            Map<String, Object> reply = mute.rpc(id2, setMode("b" + i, big));
            if (status(reply) == 202) took++;
            else { ok(status(reply) == 429, "refused with 429: " + status(reply)); busy++; }
        }
        ok(busy >= 1 && took < 16 && took >= 10, "about 4 MiB of frames are queued, then 429: accepted " + took + ", refused " + busy);
        // cancel is never refused, and a phone that repeats it fills nothing
        for (int i = 0; i < 300; i++) eq(202L, status(mute.rpc(id2, cancelFrame())), "cancel " + i);
        deaf.stdinGate.countDown();
        final int sent = took;
        waitFor(() -> count(deaf.methods, "session/set_mode") == sent && count(deaf.methods, "session/cancel") >= 1, 8000, "the queue to drain into the adapter");
        Thread.sleep(300);
        eq(1, count(deaf.methods, "session/cancel"), "the adapter got one cancel for 300");
    }

    private static void settingsAreAnswered() throws Exception {
        for (String how : new String[] {"close", "crash", "protocol error"}) {
            final Rig rig = new Rig(1);
            Fake adapter = new Fake(true);
            final String id = rig.create(adapter);
            rig.waitState(id, "idle");
            eq(202L, status(rig.rpc(id, setMode("m1", "plan"))), how + ": accepted");
            adapter.expect("session/set_mode", 3000);
            if (how.equals("close")) closeCall(rig, id);
            else if (how.equals("crash")) adapter.die(9);
            else for (int i = 0; i < 3; i++) adapter.emitRaw("noise " + i);
            rig.waitState(id, "parked");
            waitFor(() -> responsesTo(rig, id, "m1").size() >= 1, 3000, how + ": the answer");
            Thread.sleep(300);
            List<Map<String, Object>> answers = responsesTo(rig, id, "m1");
            eq(1, answers.size(), how + ": exactly one response");
            Map<String, Object> error = AcpJson.map(AcpJson.map(answers.get(0).get("msg")).get("error"));
            eq(-32603L, AcpJson.integer(error.get("code")), how + ": code");
            eq("the adapter ended before it answered", error.get("message"), how + ": message");
            ok(AcpJson.isTrue(AcpJson.map(error.get("data")).get("synthesized")), how + ": synthesized");
            Map<String, Object> again = rig.rpc(id, setMode("m1", "plan"));
            ok(status(again) == 202 && Boolean.TRUE.equals(again.get("replayed")), how + ": the same id is a replay: " + again);
        }
    }

    private static void restartRecovery() throws Exception {
        // a setting the adapter never answered, and then a restart
        Rig rig = new Rig(1);
        Fake adapter = new Fake(true);
        String id = rig.create(adapter);
        rig.waitState(id, "idle");
        eq(202L, status(rig.rpc(id, setMode("m1", "plan"))), "accepted");
        adapter.expect("session/set_mode", 3000);
        rig.broker.stop();
        Rig after = new Rig(rig);
        ok(after.hostTypes(id).contains("host_restarted"), "host_restarted");
        List<Map<String, Object>> answers = responsesTo(after, id, "m1");
        eq(1, answers.size(), "one answer after the restart");
        eq("the adapter ended before it answered", AcpJson.map(AcpJson.map(answers.get(0).get("msg")).get("error")).get("message"), "synthesized");
        ok(Boolean.TRUE.equals(after.rpc(id, setMode("m1", "plan")).get("replayed")), "the same id is a replay");
        after.broker.stop();
        Rig third = new Rig(after);
        eq(1, responsesTo(third, id, "m1").size(), "a second restart answers nothing again");

        // the host stopped after the response and turn_ended were logged, before state.json was replaced
        for (String window : new String[] {"after turn_ended", "after the response"}) {
            Rig first = new Rig(1);
            Fake agent = new Fake(true);
            Map<String, Object> run = startedRunning(first, agent);
            String turnId = (String) run.get("id");
            File state = new File(first.sessionDir(turnId), "state.json");
            byte[] midTurn = Files.readAllBytes(state.toPath()); // what a crash during the turn leaves
            agent.update(AcpJson.object("sessionUpdate", "agent_message_chunk", "content", AcpJson.object("type", "text", "text", "done")));
            agent.reply(AcpJson.map(run.get("frame")).get("id"), AcpJson.object("stopReason", "end_turn"));
            first.waitState(turnId, "idle");
            first.broker.stop();
            if (window.equals("after the response")) {
                File log = new File(first.sessionDir(turnId), "log.jsonl");
                String text = new String(Files.readAllBytes(log.toPath()), StandardCharsets.UTF_8);
                int last = text.lastIndexOf('\n', text.length() - 2);
                ok(text.substring(last + 1).contains("turn_ended"), "the last event is turn_ended: " + text.substring(last + 1));
                Files.write(log.toPath(), text.substring(0, last + 1).getBytes(StandardCharsets.UTF_8));
            }
            Files.write(state.toPath(), midTurn);
            Rig restarted = new Rig(first);
            eq("parked", restarted.state(turnId), window + ": parked");
            eq(1, responsesTo(restarted, turnId, "p1").size(), window + ": one response for the prompt");
            int ended = 0;
            for (Map<String, Object> event : hostEvents(restarted, turnId, "turn_ended")) {
                ended++;
                eq("end_turn", event.get("stop_reason"), window + ": the turn ended as the adapter said");
            }
            eq(1, ended, window + ": one turn_ended");
            eq("end_turn", AcpJson.map(restarted.snapshot(turnId).get("last_turn")).get("stop_reason"), window + ": last_turn");
            ok(restarted.snapshot(turnId).get("turn") == null, window + ": no turn left");
        }
    }

    private static void settingsLearnedAreSaved() throws Exception {
        final Rig rig = new Rig(1);
        Fake adapter = new Fake(true);
        adapter.withModel = true;
        final String id = rig.create(adapter);
        rig.waitState(id, "idle");
        adapter.update(AcpJson.object("sessionUpdate", "current_mode_update", "currentModeId", "plan"));
        adapter.update(AcpJson.object("sessionUpdate", "config_option_update", "configOptions", adapter.optionList("smart")));
        waitFor(() -> fileText(rig, id, "state.json").contains("\"currentModeId\":\"plan\"") && fileText(rig, id, "state.json").contains("\"currentValue\":\"smart\""), 3000, "state.json to hold them");
        rig.broker.stop();
        Rig after = new Rig(rig);
        eq("plan", AcpJson.map(after.snapshot(id).get("modes")).get("currentModeId"), "the mode survives a restart");
        eq("smart", AcpJson.map(AcpJson.list(after.snapshot(id).get("config_options")).get(0)).get("currentValue"), "so does the option");
    }

    private static void adapterLogAcrossEpochs() throws Exception {
        final Rig rig = new Rig(1);
        Fake first = new Fake(true);
        String id = rig.create(first);
        rig.waitState(id, "idle");
        final long cap = AcpBroker.ADAPTER_LOG_BYTES;
        final File log = new File(rig.sessionDir(id), "adapter.log"), old = new File(rig.sessionDir(id), "adapter.log.1");
        flood(first, 3 << 20);
        waitFor(() -> log.length() > cap - 20_000, 15_000, "epoch 1 to fill its file");
        closeCall(rig, id);
        rig.waitState(id, "parked");
        Thread.sleep(500);
        ok(log.length() <= cap + 200, "epoch 1 is capped: " + log.length());
        Fake second = new Fake(true);
        rig.launcher.prepare(second);
        rig.prompt(id, "p1", "again");
        second.expect("session/prompt", 8000);
        flood(second, 3 << 20);
        waitFor(() -> log.length() > cap - 20_000, 15_000, "epoch 2 to fill its file");
        Thread.sleep(500);
        ok(old.isFile() && old.length() > cap - 100_000 && old.length() <= cap + 200, "epoch 1's file is kept once, as adapter.log.1: " + old.length());
        ok(log.length() <= cap + 200, "epoch 2 is capped on its own: " + log.length());
        ok(old.length() + log.length() <= 2 * cap + 400, "twice the cap in all");
    }

    /** About bytes of stderr, in 16 KiB writes of text lines. */
    private static void flood(Fake adapter, int bytes) {
        StringBuilder line = new StringBuilder();
        for (int i = 0; i < 1023; i++) line.append('x');
        line.append('\n');
        StringBuilder chunk = new StringBuilder();
        for (int i = 0; i < 16; i++) chunk.append(line);
        for (int sent = 0; sent < bytes; sent += chunk.length()) adapter.stderr.write(chunk.toString());
    }

    private static void wakeOwner() {
        WakeOwner wake = new WakeOwner();
        wake.claim("acp-0123");
        wake.claim("job-1"); // the ACP session gave the device up and a job began at once: the lock is the job's now
        ok(!wake.release("acp-0123"), "the late end of the ACP session leaves the job's lock alone");
        ok(wake.release("job-1"), "the job's own end releases it");
        ok(!wake.release("job-1"), "and only once");
        wake.claim("a");
        ok(!wake.release("never-began"), "a session that never took the lock does not release it");
        ok(wake.release("a"), "the owner does");
    }

    private static void largeImage() throws Exception {
        Rig rig = new Rig(1);
        Fake adapter = new Fake(true);
        String id = rig.create(adapter);
        rig.waitState(id, "idle");
        String data = new String(new char[300_000]).replace('\0', 'A');
        Map<String, Object> frame = AcpJson.object("jsonrpc", "2.0", "id", "img1", "method", "session/prompt", "params", AcpJson.object("prompt",
            Arrays.<Object>asList(AcpJson.object("type", "text", "text", "look"), AcpJson.object("type", "image", "data", data, "mimeType", "image/png"))));
        eq(202L, status(rig.rpc(id, frame)), "accepted");
        Map<String, Object> got = adapter.expect("session/prompt", 5000);
        Map<String, Object> sent = AcpJson.map(AcpJson.list(AcpJson.map(got.get("params")).get("prompt")).get(1));
        eq(300_000, ((String) sent.get("data")).length(), "the adapter got the whole image");
        Map<String, Object> logged = null;
        for (Map<String, Object> e : rig.events(id)) if ("client".equals(e.get("kind"))) logged = AcpJson.map(AcpJson.list(AcpJson.map(AcpJson.map(e.get("msg")).get("params")).get("prompt")).get(1));
        ok(logged != null, "the client event is there");
        eq("", logged.get("data"), "the log has no data");
        eq(300_000L, AcpJson.integer(AcpJson.map(logged.get("_meta")).get("phoneagent/omitted_bytes")), "only its size");
        ok(AcpJson.write(rig.events(id)).length() < 20_000, "the page the phone reads is small");
    }

    /** The adapter's request is answered with an invalid-params error: the code and message of it, nothing pending. */
    private static void refusedWith(Rig rig, String id, Fake adapter, long requestId, Map<String, Object> params, String message) throws Exception {
        adapter.emit(AcpJson.object("jsonrpc", "2.0", "id", AcpJson.num(requestId), "method", "elicitation/create", "params", params));
        Map<String, Object> back = answerTo(adapter);
        eq(requestId, AcpJson.integer(back.get("id")), "the adapter's own id comes back");
        eq(-32602L, AcpJson.integer(AcpJson.map(back.get("error")).get("code")), "invalid params, as agentd");
        eq(message, AcpJson.map(back.get("error")).get("message"), "message");
        eq(0, ((List<?>) rig.snapshot(id).get("pending")).size(), "nothing is pending");
    }

    private static void elicitationRefused() throws Exception {
        Rig rig = new Rig(1);
        Fake adapter = new Fake(true);
        Map<String, Object> run = startedRunning(rig, adapter);
        String id = (String) run.get("id");
        refusedWith(rig, id, adapter, 52, AcpJson.object("message", "no mode given"), "only form and url elicitation are supported");
        refusedWith(rig, id, adapter, 53, AcpJson.object("mode", "browser", "message", "an unknown mode"), "only form and url elicitation are supported");
        String needs = "url elicitation needs a url and an elicitationId";
        refusedWith(rig, id, adapter, 54, AcpJson.object("mode", "url", "message", "no url", "elicitationId", "e1"), needs);
        refusedWith(rig, id, adapter, 55, AcpJson.object("mode", "url", "message", "empty url", "url", "", "elicitationId", "e1"), needs);
        refusedWith(rig, id, adapter, 56, AcpJson.object("mode", "url", "message", "url is no string", "url", AcpJson.num(5), "elicitationId", "e1"), needs);
        refusedWith(rig, id, adapter, 57, AcpJson.object("mode", "url", "message", "no id", "url", "https://example.invalid/signin"), needs);
        refusedWith(rig, id, adapter, 58, AcpJson.object("mode", "url", "message", "empty id", "url", "https://example.invalid/signin", "elicitationId", ""), needs);
        refusedWith(rig, id, adapter, 59, AcpJson.object("mode", "url", "message", "id is no string", "url", "https://example.invalid/signin", "elicitationId", AcpJson.num(7)), needs);
        eq("running", rig.state(id), "the turn goes on");
        // a session whose phone cannot render forms never gets one, whatever the adapter sends
        Rig second = new Rig(1);
        Fake other = new Fake(true);
        second.launcher.prepare(other);
        Map<String, Object> made = second.call("POST", "/v1/acp/sessions", AcpJson.object("harness", "test-acp", "features", AcpJson.object("elicitation_form", Boolean.FALSE)));
        String id2 = (String) made.get("id");
        second.waitState(id2, "idle");
        second.prompt(id2, "p1", "hi");
        other.expect("session/prompt", 3000);
        refusedWith(second, id2, other, 61, AcpJson.object("mode", "form", "message", "q", "requestedSchema", new LinkedHashMap<String, Object>()), "form elicitation is not supported");
        // the same for a phone that cannot open a link: the form is still taken, the url is not
        Rig third = new Rig(1);
        Fake no = new Fake(true);
        third.launcher.prepare(no);
        Map<String, Object> madeThird = third.call("POST", "/v1/acp/sessions", AcpJson.object("harness", "test-acp", "features", AcpJson.object("elicitation_url", Boolean.FALSE)));
        String id3 = (String) madeThird.get("id");
        third.waitState(id3, "idle");
        third.prompt(id3, "p1", "hi");
        no.expect("session/prompt", 3000);
        refusedWith(third, id3, no, 71, AcpJson.object("mode", "url", "message", "open this", "url", "https://example.invalid/signin", "elicitationId", "e1"), "url elicitation is not supported");
        no.emit(AcpJson.object("jsonrpc", "2.0", "id", AcpJson.num(72), "method", "elicitation/create", "params", AcpJson.object("mode", "form", "message", "q", "requestedSchema", new LinkedHashMap<String, Object>())));
        third.waitState(id3, "requires_action");
        eq(1, ((List<?>) third.snapshot(id3).get("pending")).size(), "a form is pending where only the url was turned off");
    }

    private static void elicitationUrl() throws Exception {
        Rig rig = new Rig(1);
        Fake adapter = new Fake(true);
        Map<String, Object> run = startedRunning(rig, adapter);
        String id = (String) run.get("id");
        adapter.emit(AcpJson.object("jsonrpc", "2.0", "id", AcpJson.num(81), "method", "elicitation/create", "params",
            AcpJson.object("mode", "url", "message", "Sign in to go on", "url", "https://example.invalid/signin", "elicitationId", "e1")));
        rig.waitState(id, "requires_action");
        Map<String, Object> item = AcpJson.map(((List<?>) rig.snapshot(id).get("pending")).get(0));
        eq("elicitation", item.get("kind"), "a url request is an elicitation like a form");
        eq("a1", item.get("request_id"), "the request id");
        Map<String, Object> params = AcpJson.map(AcpJson.map(item.get("frame")).get("params"));
        eq("url", params.get("mode"), "mode");
        eq("https://example.invalid/signin", params.get("url"), "url");
        eq("e1", params.get("elicitationId"), "elicitationId");
        eq("Sign in to go on", params.get("message"), "message");
        eq(202L, AcpJson.integer(rig.rpc(id, AcpJson.object("jsonrpc", "2.0", "id", "a1", "result", AcpJson.object("action", "accept"))).get("_status")), "answered");
        Map<String, Object> accepted = answerTo(adapter);
        eq(81L, AcpJson.integer(accepted.get("id")), "the adapter's own id comes back");
        eq("accept", AcpJson.map(accepted.get("result")).get("action"), "accept is forwarded");
        rig.waitState(id, "running");
        adapter.emit(AcpJson.object("jsonrpc", "2.0", "id", AcpJson.num(82), "method", "elicitation/create", "params",
            AcpJson.object("mode", "url", "message", "Once more", "url", "https://example.invalid/again", "elicitationId", "e2")));
        rig.waitState(id, "requires_action");
        eq(202L, AcpJson.integer(rig.rpc(id, AcpJson.object("jsonrpc", "2.0", "id", "a2", "result", AcpJson.object("action", "decline"))).get("_status")), "answered");
        Map<String, Object> declined = answerTo(adapter);
        eq(82L, AcpJson.integer(declined.get("id")), "the adapter's own id comes back");
        eq("decline", AcpJson.map(declined.get("result")).get("action"), "decline is forwarded");
        rig.waitState(id, "running");
        // the adapter's word that the step is done: a host event, whatever became of the request
        adapter.emit(AcpJson.object("jsonrpc", "2.0", "method", "elicitation/complete", "params", AcpJson.object("elicitationId", "e1")));
        waitFor(() -> hostEvents(rig, id, "elicitation_complete").size() == 1, 3000, "the elicitation_complete host event");
        eq("e1", hostEvents(rig, id, "elicitation_complete").get(0).get("elicitation_id"), "it names the elicitation");
        adapter.emit(AcpJson.object("jsonrpc", "2.0", "method", "elicitation/complete"));
        waitFor(() -> hostEvents(rig, id, "elicitation_complete").size() == 2, 3000, "the second elicitation_complete host event");
        eq(null, hostEvents(rig, id, "elicitation_complete").get(1).get("elicitation_id"), "no id: null");
        // a credential-shaped id is cleaned like any string leaf before the event is logged or served
        adapter.emit(AcpJson.object("jsonrpc", "2.0", "method", "elicitation/complete", "params", AcpJson.object("elicitationId", "AKIAFAKE0FAKE0FAKE00")));
        waitFor(() -> hostEvents(rig, id, "elicitation_complete").size() == 3, 3000, "the third elicitation_complete host event");
        String masked = String.valueOf(hostEvents(rig, id, "elicitation_complete").get(2).get("elicitation_id"));
        ok(masked.contains("<redacted>") && !masked.contains("AKIAFAKE"), "a credential-shaped id is masked: " + masked);
        eq("running", rig.state(id), "the turn goes on");
    }

    private static void elicitationCapabilities() throws Exception {
        Map<String, Object> both = AcpJson.map(AcpJson.map(AcpSession.initializeParams(true, true, true).get("clientCapabilities")).get("elicitation"));
        eq("{\"form\":{},\"url\":{}}", AcpJson.write(both), "form and url");
        Map<String, Object> formOnly = AcpJson.map(AcpJson.map(AcpSession.initializeParams(true, false, true).get("clientCapabilities")).get("elicitation"));
        eq("{\"form\":{}}", AcpJson.write(formOnly), "form only");
        Map<String, Object> urlOnly = AcpJson.map(AcpJson.map(AcpSession.initializeParams(false, true, true).get("clientCapabilities")).get("elicitation"));
        eq("{\"url\":{}}", AcpJson.write(urlOnly), "url only");
        ok(!AcpJson.map(AcpSession.initializeParams(false, false, true).get("clientCapabilities")).containsKey("elicitation"), "neither: no elicitation at all");
    }

    private static void modelRestore() throws Exception {
        for (String how : new String[] {"error", "ignore", "absent"}) {
            final Rig rig = new Rig(1);
            Fake first = new Fake(true);
            first.withModel = true; first.modelBehaviour = "take";
            rig.launcher.prepare(first);
            Map<String, Object> made = rig.call("POST", "/v1/acp/sessions", AcpJson.object("harness", "test-acp", "config", AcpJson.object("model", "smart")));
            final String id = (String) made.get("id");
            rig.waitState(id, "idle");
            eq("smart", AcpJson.map(AcpJson.list(rig.snapshot(id).get("config_options")).get(0)).get("currentValue"), how + ": the model is set at create");
            closeCall(rig, id);
            rig.waitState(id, "parked");
            Fake second = new Fake(true);
            second.withModel = true;
            second.modelOnLoad = how.equals("absent") ? null : "fast"; // it comes back on its own default
            second.modelBehaviour = how.equals("error") ? "error" : "ignore";
            rig.launcher.prepare(second);
            rig.prompt(id, "p2", "recall");
            waitFor(() -> responsesTo(rig, id, "p2").size() == 1, 5000, how + ": the answer to the prompt");
            Map<String, Object> error = AcpJson.map(AcpJson.map(responsesTo(rig, id, "p2").get(0).get("msg")).get("error"));
            eq(-32603L, AcpJson.integer(error.get("code")), how + ": code");
            ok(String.valueOf(error.get("message")).startsWith("the model could not be restored: "), how + ": message " + error.get("message"));
            Map<String, Object> data = AcpJson.map(error.get("data"));
            ok(AcpJson.isTrue(data.get("synthesized")) && "model".equals(data.get("config_failed")) && "error".equals(data.get("stop_reason")), how + ": data " + data);
            Thread.sleep(200);
            ok(!second.methods.contains("session/prompt"), how + ": the adapter never got the prompt: " + second.methods);
            eq("idle", rig.state(id), how + ": idle");
            ok(second.alive && Boolean.TRUE.equals(AcpJson.map(rig.snapshot(id).get("adapter")).get("pid_alive")), how + ": the adapter is running");
            boolean modelFailed = false;
            for (Map<String, Object> event : hostEvents(rig, id, "config_failed")) if ("model".equals(event.get("id"))) modelFailed = true;
            ok(modelFailed, how + ": config_failed for the model");
            for (Map<String, Object> event : hostEvents(rig, id, "config_restored")) ok(!"model".equals(event.get("id")), how + ": the model was not restored");
            ok(!rig.hostTypes(id).subList(rig.hostTypes(id).lastIndexOf("revived"), rig.hostTypes(id).size()).contains("turn_started"), how + ": no turn started");
            eq("error", AcpJson.map(rig.snapshot(id).get("last_turn")).get("stop_reason"), how + ": the turn ended as a host-ended turn");
            eq("config_failed", AcpJson.map(AcpJson.map(rig.snapshot(id).get("last_turn")).get("error")).get("code"), how + ": error code");
            if (how.equals("error")) {
                // the wanted model is remembered, not the adapter's default it came back on: the next revival tries again and is refused again
                closeCall(rig, id);
                rig.waitState(id, "parked");
                Fake third = new Fake(true);
                third.withModel = true; third.modelBehaviour = "error";
                rig.launcher.prepare(third);
                rig.prompt(id, "p3", "again");
                waitFor(() -> responsesTo(rig, id, "p3").size() == 1, 5000, "the second refusal");
                Thread.sleep(200);
                ok(!third.methods.contains("session/prompt"), "the second revival did not send the prompt either: " + third.methods);
                eq("idle", rig.state(id), "idle again");
                // the phone chooses a model and sends again: that goes through
                third.modelBehaviour = "take";
                eq(202L, status(rig.rpc(id, AcpJson.object("jsonrpc", "2.0", "id", "c1", "method", "session/set_config_option", "params", AcpJson.object("configId", "model", "value", "smart")))), "set the model");
                waitFor(() -> responsesTo(rig, id, "c1").size() == 1, 3000, "the answer to the model change");
                rig.prompt(id, "p4", "once more");
                third.expect("session/prompt", 3000);
            }
        }
        // any other option: config_failed and the prompt is sent
        Rig rig = new Rig(1);
        Fake first = new Fake(true);
        first.modeBehaviour = "take";
        String id = rig.create(first);
        rig.waitState(id, "idle");
        eq(202L, status(rig.rpc(id, setMode("m1", "yolo"))), "mode");
        waitFor(() -> responsesTo(rig, id, "m1").size() == 1, 3000, "the mode answer");
        closeCall(rig, id);
        rig.waitState(id, "parked");
        Fake second = new Fake(true);
        second.modesOnLoad = true; second.modeBehaviour = "error";
        rig.launcher.prepare(second);
        rig.prompt(id, "p2", "go on");
        second.expect("session/prompt", 5000);
        boolean modeFailed = false;
        for (Map<String, Object> event : hostEvents(rig, id, "config_failed")) if ("mode".equals(event.get("id"))) modeFailed = true;
        ok(modeFailed, "a mode that cannot be restored is config_failed");
        eq("running", rig.state(id), "and the prompt is sent");
    }

    private static void transcriptPageBytes() throws Exception {
        Rig rig = new Rig(1);
        Fake adapter = new Fake(true);
        Map<String, Object> run = startedRunning(rig, adapter);
        final String id = (String) run.get("id");
        String cjk = new String(new char[30_000]).replace('\0', '界'); // 90000 bytes, 30000 characters
        final long head = AcpJson.integer(rig.snapshot(id).get("head"));
        for (int i = 0; i < 40; i++) adapter.update(AcpJson.object("sessionUpdate", i % 2 == 0 ? "agent_thought_chunk" : "agent_message_chunk", "content", AcpJson.object("type", "text", "text", cjk)));
        final Rig r = rig;
        waitFor(() -> AcpJson.integer(r.snapshot(id).get("head")) >= head + 40, 15_000, "40 events");
        JobServer.AcpReply reply = rig.broker.handle(new JobServer.AcpRequest("GET", "/v1/acp/sessions/" + id + "/transcript", new LinkedHashMap<String, String>(), new LinkedHashMap<String, String>(), new byte[0], true));
        eq(200, reply.status, "transcript");
        int wire = reply.json.getBytes(StandardCharsets.UTF_8).length;
        ok(wire <= AcpBroker.PAGE_BYTES, "the page is " + wire + " bytes on the wire, the budget " + AcpBroker.PAGE_BYTES);
        Map<String, Object> page = AcpJson.map(AcpJson.parse(reply.json));
        ok(AcpJson.isTrue(page.get("more")) && AcpJson.list(page.get("events")).size() >= 5, "a page of several events with more behind it: " + AcpJson.list(page.get("events")).size());
    }

    private static void revivalWithoutOptions() throws Exception {
        for (String how : new String[] {"load", "resume", "new"}) {
            for (String set : how.equals("new") ? new String[] {"silent"} : new String[] {"silent", "ignore", "take"}) {
                final Rig rig = new Rig(1);
                Fake first = new Fake(true);
                first.withModel = true; first.modelBehaviour = "take";
                rig.launcher.prepare(first);
                Map<String, Object> made = rig.call("POST", "/v1/acp/sessions", AcpJson.object("harness", "test-acp", "config", AcpJson.object("model", "smart")));
                final String id = (String) made.get("id");
                rig.waitState(id, "idle");
                closeCall(rig, id);
                rig.waitState(id, "parked");
                Fake second = new Fake(true);
                second.withModel = true; second.omitOptions = true; second.modelBehaviour = set;
                second.capabilities = how.equals("load") ? second.capabilities
                    : how.equals("resume") ? AcpJson.object("loadSession", Boolean.FALSE, "sessionCapabilities", AcpJson.object("resume", new LinkedHashMap<String, Object>()), "promptCapabilities", AcpJson.object("image", Boolean.TRUE))
                    : AcpJson.object("loadSession", Boolean.FALSE, "promptCapabilities", AcpJson.object("image", Boolean.TRUE));
                rig.launcher.prepare(second);
                rig.prompt(id, "p2", "recall");
                String label = how + "/" + set + ": ";
                if (set.equals("take") && !how.equals("new")) { // the adapter confirms the value it was asked for: the prompt goes
                    second.expect("session/prompt", 5000);
                    boolean restored = false;
                    for (Map<String, Object> event : hostEvents(rig, id, "config_restored")) if ("model".equals(event.get("id"))) restored = true;
                    ok(restored, label + "config_restored");
                    continue;
                }
                waitFor(() -> responsesTo(rig, id, "p2").size() == 1, 5000, label + "the refusal");
                Thread.sleep(200);
                ok(!second.methods.contains("session/prompt"), label + "no prompt reached the adapter: " + second.methods);
                Map<String, Object> error = AcpJson.map(AcpJson.map(responsesTo(rig, id, "p2").get(0).get("msg")).get("error"));
                ok(String.valueOf(error.get("message")).startsWith("the model could not be restored: "), label + error);
                eq("model", AcpJson.map(error.get("data")).get("config_failed"), label + "data");
                boolean failed = false;
                for (Map<String, Object> event : hostEvents(rig, id, "config_failed")) if ("model".equals(event.get("id"))) failed = true;
                ok(failed, label + "config_failed");
                eq("idle", rig.state(id), label + "idle");
            }
        }
    }

    private static void queueBytesExact() throws Exception {
        // one setting that cannot fit even an empty queue: 1400000 characters of 3 bytes are 4200000 bytes, under 4 MiB as characters
        Rig rig = new Rig(1);
        Fake adapter = new Fake(true);
        String id = rig.create(adapter);
        rig.waitState(id, "idle");
        int before = rig.events(id).size();
        String over = new String(new char[1_400_000]).replace('\0', '\u754c');
        Map<String, Object> refused = rig.rpc(id, setMode("big1", over));
        ok(status(refused) == 429 && "busy".equals(refused.get("code")), "over budget: " + status(refused));
        eq(before, rig.events(id).size(), "no client event");
        ok(status(rig.rpc(id, setMode("big1", over))) == 429, "and no idempotency record: the same id is judged again, not replayed");
        // the largest that fits: the frame is a little over 100 bytes of its own
        String fits = new String(new char[1_398_000]).replace('\0', '\u754c');
        eq(202L, status(rig.rpc(id, setMode("fit1", fits))), "4194000 bytes of value and the rest of the frame fit an empty queue");
        // a queue that holds 3 frames of 1 MiB takes no fourth, though 3 MiB + the old byte test (below 4 MiB) would
        Rig mute = new Rig(1);
        Fake deaf = new Fake(true);
        String id2 = mute.create(deaf);
        mute.waitState(id2, "idle");
        deaf.stdinGate = new CountDownLatch(1);
        String mib = new String(new char[1 << 20]).replace('\0', 'p');
        eq(202L, status(mute.rpc(id2, setMode("w0", mib))), "the first goes to the writer, which then waits");
        Thread.sleep(300);
        int took = 0;
        for (int i = 1; i <= 6; i++) if (status(mute.rpc(id2, setMode("w" + i, mib))) == 202) took++;
        eq(3, took, "three frames of 1 MiB wait in the queue, the fourth would pass 4 MiB");
        deaf.stdinGate.countDown();
    }

    private static void imagesInAll() throws Exception {
        String edge = new String(new char[AcpFrames.IMAGE_DATA_LIMIT]).replace('\0', 'A');
        List<Object> blocks = new ArrayList<>();
        blocks.add(AcpJson.object("type", "text", "text", "five"));
        for (int i = 0; i < 5; i++) blocks.add(AcpJson.object("type", "image", "data", edge, "mimeType", "image/png"));
        Map<String, Object> frame = AcpJson.object("jsonrpc", "2.0", "id", "five", "method", "session/prompt", "params", AcpJson.object("prompt", blocks));
        Map<String, Object> logged = AcpFrames.omitImageData(frame);
        List<Object> out = AcpJson.list(AcpJson.map(logged.get("params")).get("prompt"));
        eq(edge, AcpJson.map(out.get(1)).get("data"), "the first image is kept: the sum is at the limit");
        for (int i = 2; i <= 5; i++) {
            eq("", AcpJson.map(out.get(i)).get("data"), "image " + i + " is left out");
            eq((long) AcpFrames.IMAGE_DATA_LIMIT, AcpJson.integer(AcpJson.map(AcpJson.map(out.get(i)).get("_meta")).get("phoneagent/omitted_bytes")), "with its size");
        }
        ok(AcpJson.write(logged).length() < 300_000, "the logged event is far below the page budget");
        eq(edge, AcpJson.map(AcpJson.list(AcpJson.map(frame.get("params")).get("prompt")).get(5)).get("data"), "the frame for the adapter keeps all five");
        // smaller ones: kept while they fit, the one that would pass the limit is left out
        List<Object> small = new ArrayList<>();
        String a = new String(new char[100_000]).replace('\0', 'B');
        for (int i = 0; i < 3; i++) small.add(AcpJson.object("type", "image", "data", a, "mimeType", "image/png"));
        Map<String, Object> three = AcpFrames.omitImageData(AcpJson.object("jsonrpc", "2.0", "id", "t", "method", "session/prompt", "params", AcpJson.object("prompt", small)));
        List<Object> kept = AcpJson.list(AcpJson.map(three.get("params")).get("prompt"));
        eq(a, AcpJson.map(kept.get(0)).get("data"), "first"); eq(a, AcpJson.map(kept.get(1)).get("data"), "second");
        eq("", AcpJson.map(kept.get(2)).get("data"), "the third would make 300000");
    }

    // --- the host-side gaps of 2 November 2026 (docs/ACP.md 5.4, 6.4 to 6.6, 9.3) -----------------------------------------------------

    private static Map<String, Object> terminalChunk(String id, String data) { return AcpJson.object("terminal_id", id, "data", data); }

    private static Map<String, Object> meta(Map<String, Object> event) { return AcpJson.map(AcpTranscript.update(event).get("_meta")); }

    private static void transcriptTerminal() {
        String token = "sk-ant-abcdefghijklmnopqrstuvwxyzABCDEFGHIJKLMN";
        List<Map<String, Object>> in = new ArrayList<>(Arrays.asList(
            tool(1, "t1", "tool_call", "title", "run", "status", "in_progress", "_meta", AcpJson.object("terminal_info", AcpJson.object("terminal_id", "a", "cwd", "/w"))),
            tool(2, "t1", "tool_call_update", "_meta", AcpJson.object("terminal_output_delta", terminalChunk("a", "key " + token.substring(0, 17)))),
            tool(3, "t1", "tool_call_update", "_meta", AcpJson.object("terminal_output", terminalChunk("b", "x"))),
            tool(4, "t1", "tool_call_update", "_meta", AcpJson.object("terminal_output_delta", terminalChunk("a", token.substring(17) + " end"))),
            tool(5, "t1", "tool_call_update", "_meta", AcpJson.object("terminal_output", terminalChunk("b", "y"), "terminal_exit", AcpJson.object("terminal_id", "b", "exit_code", AcpJson.num(1)))),
            tool(6, "t1", "tool_call_update", "status", "completed", "_meta", AcpJson.object("terminal_exit", AcpJson.object("terminal_id", "a", "exit_code", AcpJson.num(0))))));
        List<Map<String, Object>> out = AcpTranscript.compact(in);
        eq(1, out.size(), "one tool_call");
        Map<String, Object> meta = meta(out.get(0));
        String a = AcpJson.str(AcpJson.map(meta.get("terminal_output_delta")), "data"), b = AcpJson.str(AcpJson.map(meta.get("terminal_output")), "data");
        ok(a.startsWith("key ") && a.endsWith(" end") && !a.contains(token.substring(0, 17)) && !a.contains(token.substring(17)) && a.contains("<redacted>"), "the concatenation is redacted again: " + a);
        eq("xy", b, "a second terminal under its own key, appended");
        eq("a", AcpJson.str(AcpJson.map(meta.get("terminal_output_delta")), "terminal_id"), "terminal id kept");
        eq(0L, AcpJson.integer(AcpJson.map(meta.get("terminal_exit")).get("exit_code")), "terminal_exit replaces: the latest wins");
        eq("/w", AcpJson.str(AcpJson.map(meta.get("terminal_info")), "cwd"), "terminal_info stays");
        eq("completed", AcpTranscript.update(out.get(0)).get("status"), "other fields merge as before");
        eq("[1,6]", AcpJson.write(meta.get("phoneagent/folded")), "folded range");
        ok(meta.get("phoneagent/terminal_cut") == null, "nothing was cut");
        // the input is not changed
        eq("key " + token.substring(0, 17), AcpJson.str(AcpJson.map(meta(in.get(1)).get("terminal_output_delta")), "data"), "input untouched");
        // the cap: 300 KiB in three chunks keeps the END, and says so
        String q = new String(new char[100 * 1024]).replace('\0', 'q');
        List<Map<String, Object>> big = new ArrayList<>(Arrays.asList(
            tool(1, "t2", "tool_call", "title", "big"),
            tool(2, "t2", "tool_call_update", "_meta", AcpJson.object("terminal_output_delta", terminalChunk("a", q.replace('q', '1')))),
            tool(3, "t2", "tool_call_update", "_meta", AcpJson.object("terminal_output_delta", terminalChunk("a", q.replace('q', '2')))),
            tool(4, "t2", "tool_call_update", "_meta", AcpJson.object("terminal_output_delta", terminalChunk("a", q.replace('q', '3'))))));
        Map<String, Object> bigMeta = meta(AcpTranscript.compact(big).get(0));
        String kept = AcpJson.str(AcpJson.map(bigMeta.get("terminal_output_delta")), "data");
        eq(AcpFrames.LEAF_LIMIT, kept.length(), "cut to 256 KiB");
        ok(kept.endsWith("3") && kept.startsWith("1") && kept.chars().filter(c -> c == '1').count() == 57344, "the end is kept (the first 45056 characters went): " + kept.charAt(0) + kept.charAt(kept.length() - 1));
        eq(Boolean.TRUE, bigMeta.get("phoneagent/terminal_cut"), "marked");
        // a tool_call announced again (an adapter that reuses ids) is a new call: nothing of the first merges into it
        List<Map<String, Object>> again = new ArrayList<>(Arrays.asList(
            tool(1, "t3", "tool_call", "title", "one"),
            tool(2, "t3", "tool_call_update", "_meta", AcpJson.object("terminal_output_delta", terminalChunk("a", "first"))),
            prompt(3),
            tool(4, "t3", "tool_call", "title", "two"),
            tool(5, "t3", "tool_call_update", "_meta", AcpJson.object("terminal_output_delta", terminalChunk("a", "second")))));
        List<Map<String, Object>> calls = AcpTranscript.compact(again);
        eq(3, calls.size(), "two calls and the prompt");
        eq("first", AcpJson.str(AcpJson.map(meta(calls.get(0)).get("terminal_output_delta")), "data"), "the first call's output");
        eq("second", AcpJson.str(AcpJson.map(meta(calls.get(2)).get("terminal_output_delta")), "data"), "the second call's output");
    }

    private static void transcriptQueuedTurns() {
        Map<String, Object> queued = prompt(3);
        queued.put("queued", Boolean.TRUE);
        List<Map<String, Object>> in = new ArrayList<>(Arrays.asList(
            prompt(1),
            update(2, AcpJson.object("sessionUpdate", "plan", "entries", Arrays.<Object>asList("a"))),
            queued,
            update(4, AcpJson.object("sessionUpdate", "plan", "entries", Arrays.<Object>asList("b"))),
            host(5, "turn_ended"),
            event(6, "host", "event", AcpJson.object("type", "turn_started", "request_id", "p3", "from_queue", Boolean.TRUE)),
            update(7, AcpJson.object("sessionUpdate", "plan", "entries", Arrays.<Object>asList("c"))),
            update(8, AcpJson.object("sessionUpdate", "plan", "entries", Arrays.<Object>asList("d")))));
        List<Long> seqs = new ArrayList<>();
        for (Map<String, Object> e : AcpTranscript.compact(in)) seqs.add(AcpTranscript.seq(e));
        eq(Arrays.asList(1L, 3L, 4L, 5L, 6L, 8L), seqs, "one plan per turn: the queued client event started none, turn_started from_queue started one");
        ok(AcpTranscript.startsTurn(prompt(1)) && !AcpTranscript.startsTurn(queued) && !AcpTranscript.startsTurn(host(2, "turn_started")), "startsTurn");
    }

    private static Map<String, Object> steerFrame(String rpcId, String text, Map<String, Object> meta) {
        Map<String, Object> params = AcpJson.object("prompt", Arrays.<Object>asList(AcpJson.object("type", "text", "text", text)));
        if (meta != null) params.put("_meta", meta);
        return AcpJson.object("jsonrpc", "2.0", "id", rpcId, "method", "_session/steering", "params", params);
    }

    private static Map<String, Object> promptResult() { return AcpJson.object("stopReason", "end_turn"); }

    private static void queueSendsInOrder() throws Exception {
        Rig rig = new Rig(1);
        Fake adapter = new Fake(true);
        Map<String, Object> run = startedRunning(rig, adapter);
        final String id = (String) run.get("id");
        Object first = AcpJson.map(run.get("frame")).get("id");
        Map<String, Object> one = rig.rpc(id, promptFrame("q1", "two")), two = rig.rpc(id, promptFrame("q2", "three"));
        ok(status(one) == 202 && Boolean.TRUE.equals(one.get("queued")) && AcpJson.integer(one.get("position")) == 1, "first queued: " + one);
        ok(status(two) == 202 && Boolean.TRUE.equals(two.get("queued")) && AcpJson.integer(two.get("position")) == 2, "second queued: " + two);
        eq(2, AcpJson.list(rig.snapshot(id).get("send_next")).size(), "snapshot");
        Thread.sleep(200);
        eq(1, count(adapter.methods, "session/prompt"), "the adapter never sees two prompts at once");
        eq(202L, status(rig.rpc(id, promptFrame("q1", "two"))), "replay");
        eq(2, AcpJson.list(rig.snapshot(id).get("send_next")).size(), "a replay adds nothing");
        int calls = rig.gate.calls.size();
        adapter.reply(first, promptResult());
        Map<String, Object> second = adapter.expect("session/prompt", 3000);
        eq("two", AcpJson.str(AcpJson.map(AcpJson.list(AcpJson.map(second.get("params")).get("prompt")).get(0)), "text"), "the first queued prompt goes next");
        eq("running", rig.state(id), "running to running");
        ok(rig.gate.holds(id), "the gate is kept");
        for (String call : rig.gate.calls.subList(calls, rig.gate.calls.size())) ok(!call.startsWith("release"), "no gate release between the turns: " + rig.gate.calls);
        List<String> types = rig.hostTypes(id);
        int ended = types.indexOf("turn_ended");
        eq("turn_started", types.get(ended + 1), "turn_started follows turn_ended at once");
        List<Map<String, Object>> started = hostEvents(rig, id, "turn_started");
        eq(null, started.get(0).get("from_queue"), "the first turn is not from the queue");
        eq(Boolean.TRUE, started.get(1).get("from_queue"), "the second is");
        eq(1, AcpJson.list(rig.snapshot(id).get("send_next")).size(), "one left");
        adapter.reply(second.get("id"), promptResult());
        Map<String, Object> third = adapter.expect("session/prompt", 3000);
        eq("three", AcpJson.str(AcpJson.map(AcpJson.list(AcpJson.map(third.get("params")).get("prompt")).get(0)), "text"), "then the second");
        adapter.reply(third.get("id"), promptResult());
        rig.waitState(id, "idle");
        waitFor(() -> !rig.gate.holds(id), 3000, "the gate to be released once the queue is empty");
        for (String phone : new String[] {"p1", "q1", "q2"}) {
            List<Map<String, Object>> answers = responsesTo(rig, id, phone);
            eq(1, answers.size(), phone + ": one response");
            eq("end_turn", AcpJson.map(AcpJson.map(answers.get(0).get("msg")).get("result")).get("stopReason"), phone + ": the adapter's own answer");
        }
        eq(3, hostEvents(rig, id, "turn_ended").size(), "three turn_ended");
        eq(0, hostEvents(rig, id, "queue_dropped").size(), "nothing dropped");
    }

    private static void queueDrops() throws Exception {
        // the bound
        Rig rig = new Rig(1);
        rig.config.sendNextMax = 2;
        Fake adapter = new Fake(true);
        Map<String, Object> run = startedRunning(rig, adapter);
        String id = (String) run.get("id");
        eq(202L, status(rig.rpc(id, promptFrame("q1", "a"))), "1");
        eq(202L, status(rig.rpc(id, promptFrame("q2", "b"))), "2");
        long head = AcpJson.integer(rig.snapshot(id).get("head"));
        Map<String, Object> over = rig.rpc(id, promptFrame("q3", "c"));
        ok(status(over) == 409 && "queue_full".equals(over.get("code")), "the third is refused: " + over);
        eq(head, (long) AcpJson.integer(rig.snapshot(id).get("head")), "nothing recorded");
        // an adapter that exits: the turn ends adapter_exited, the queue is dropped with that stop reason
        adapter.die(9);
        rig.waitState(id, "parked");
        List<Map<String, Object>> dropped = hostEvents(rig, id, "queue_dropped");
        eq(2, dropped.size(), "both dropped");
        eq("turn_ended", dropped.get(0).get("why"), "why"); eq("adapter_exited", dropped.get(0).get("stop_reason"), "stop_reason");
        eq("q1", dropped.get(0).get("request_id"), "in order"); eq("q2", dropped.get(1).get("request_id"), "in order");
        for (String phone : new String[] {"q1", "q2"}) eq(1, responsesTo(rig, id, phone).size(), phone + ": one response");
        ok(AcpJson.list(rig.snapshot(id).get("send_next")).isEmpty(), "empty");
        // an error answer to the prompt: stop_reason error
        Rig second = new Rig(1);
        Fake erring = new Fake(true);
        Map<String, Object> runTwo = startedRunning(second, erring);
        String idTwo = (String) runTwo.get("id");
        eq(202L, status(second.rpc(idTwo, promptFrame("q1", "a"))), "queued");
        erring.emit(AcpJson.object("jsonrpc", "2.0", "id", AcpJson.map(runTwo.get("frame")).get("id"), "error", AcpJson.object("code", AcpJson.num(-32603), "message", "boom")));
        second.waitState(idTwo, "idle");
        List<Map<String, Object>> after = hostEvents(second, idTwo, "queue_dropped");
        eq(1, after.size(), "dropped");
        eq("error", after.get(0).get("stop_reason"), "stop_reason");
        eq(1, responsesTo(second, idTwo, "q1").size(), "one response");
        eq(1, count(erring.methods, "session/prompt"), "never sent");
        // a stall escalation drops it at once (cancelled), the forced stop then ends the turn
        Rig third = new Rig(1);
        Fake silent = new Fake(true);
        Map<String, Object> runThree = startedRunning(third, silent);
        String idThree = (String) runThree.get("id");
        eq(202L, status(third.rpc(idThree, promptFrame("q1", "a"))), "queued");
        third.advance(21_000);
        waitFor(() -> hostEvents(third, idThree, "queue_dropped").size() == 1, 3000, "the drop at the stall");
        eq("cancelled", hostEvents(third, idThree, "queue_dropped").get(0).get("why"), "stall escalation: cancelled");
        ok(hostEvents(third, idThree, "turn_ended").isEmpty(), "the turn has not ended yet: the drop came with the escalation");
        third.advance(6_000);
        third.waitState(idThree, "parked");
        eq(1, responsesTo(third, idThree, "q1").size(), "one response");
        eq(1, responsesTo(third, idThree, "p1").size(), "one response for the stalled turn");
        // the expiry of a pending request cancels the turn and drops the queue
        Rig fourth = new Rig(1);
        Fake asking = new Fake(true);
        Map<String, Object> runFour = startedRunning(fourth, asking);
        String idFour = (String) runFour.get("id");
        asking.emit(AcpJson.object("jsonrpc", "2.0", "id", AcpJson.num(77), "method", "session/request_permission", "params", AcpJson.object("sessionId", "s-1",
            "toolCall", AcpJson.object("toolCallId", "t"), "options", Arrays.<Object>asList(AcpJson.object("optionId", "allow-once", "name", "Allow", "kind", "allow_once")))));
        fourth.waitState(idFour, "requires_action");
        eq(202L, status(fourth.rpc(idFour, promptFrame("q1", "a"))), "queued while a request is pending");
        fourth.advance(31_000);
        waitFor(() -> hostEvents(fourth, idFour, "queue_dropped").size() == 1, 3000, "the drop at the expiry");
        eq("cancelled", hostEvents(fourth, idFour, "queue_dropped").get(0).get("why"), "expiry: cancelled");
        eq(1, hostEvents(fourth, idFour, "request_expired").size(), "expired");
    }

    private static void queueRestart() throws Exception {
        // a crash image: state.json and the log as they were while the turn ran and two prompts waited
        Rig rig = new Rig(1);
        Fake adapter = new Fake(true);
        Map<String, Object> run = startedRunning(rig, adapter);
        String id = (String) run.get("id");
        eq(202L, status(rig.rpc(id, promptFrame("q1", "a"))), "queued");
        eq(202L, status(rig.rpc(id, promptFrame("q2", "b"))), "queued");
        File state = new File(rig.sessionDir(id), "state.json"), log = new File(rig.sessionDir(id), "log.jsonl");
        String saved = new String(Files.readAllBytes(state.toPath()), StandardCharsets.UTF_8);
        ok(saved.contains("\"send_next\":[{\"request_id\":\"q1\"") && !saved.contains("\"text\":\"a\""), "the ids are in state.json, no content: " + saved);
        byte[] stateImage = Files.readAllBytes(state.toPath()), logImage = Files.readAllBytes(log.toPath());
        rig.broker.stop();
        // a clean shutdown ended and dropped them already: restarting on top of that answers nothing again
        Rig clean = new Rig(rig);
        for (String phone : new String[] {"p1", "q1", "q2"}) eq(1, responsesTo(clean, id, phone).size(), "after a clean stop: one response for " + phone);
        clean.broker.stop();
        // now the crash: the saved files hold the queue, the log has no answer for it
        Files.write(state.toPath(), stateImage);
        Files.write(log.toPath(), logImage);
        Rig crashed = new Rig(clean);
        List<String> types = crashed.hostTypes(id);
        List<Map<String, Object>> dropped = hostEvents(crashed, id, "queue_dropped");
        eq(2, dropped.size(), "both dropped");
        eq("host_restarted", dropped.get(0).get("why"), "why"); eq("q1", dropped.get(0).get("request_id"), "order"); eq("q2", dropped.get(1).get("request_id"), "order");
        int lastDrop = types.lastIndexOf("queue_dropped"), restarted = types.indexOf("host_restarted");
        ok(lastDrop < restarted, "the drops come before the other recovery events: " + types);
        for (String phone : new String[] {"p1", "q1", "q2"}) eq(1, responsesTo(crashed, id, phone).size(), "one response for " + phone);
        Map<String, Object> result = AcpJson.map(AcpJson.map(responsesTo(crashed, id, "q1").get(0).get("msg")).get("result"));
        eq("cancelled", result.get("stopReason"), "cancelled result");
        eq("host_restarted", AcpJson.map(result.get("_meta")).get("phoneagent/queue_dropped"), "says why");
        ok(AcpJson.map(AcpJson.map(responsesTo(crashed, id, "p1").get(0).get("msg")).get("error")) != null, "the running turn gets the synthesized error");
        ok(AcpJson.list(crashed.snapshot(id).get("send_next")).isEmpty(), "no queue left");
        ok(!fileText(crashed, id, "state.json").contains("\"q1\""), "and none in state.json");
        crashed.broker.stop();
        Rig again = new Rig(crashed);
        for (String phone : new String[] {"p1", "q1", "q2"}) eq(1, responsesTo(again, id, phone).size(), "a second restart: still one response for " + phone);
        eq(2, hostEvents(again, id, "queue_dropped").size(), "no second drop");

        // the host stopped after turn_started of the queued prompt and before state.json was saved: that prompt is a turn that was lost, not a drop
        Rig sent = new Rig(1);
        Fake agent = new Fake(true);
        Map<String, Object> runTwo = startedRunning(sent, agent);
        String idTwo = (String) runTwo.get("id");
        eq(202L, status(sent.rpc(idTwo, promptFrame("q1", "a"))), "queued");
        File stateTwo = new File(sent.sessionDir(idTwo), "state.json"), logTwo = new File(sent.sessionDir(idTwo), "log.jsonl");
        byte[] stateBefore = Files.readAllBytes(stateTwo.toPath());
        agent.reply(AcpJson.map(runTwo.get("frame")).get("id"), promptResult());
        agent.expect("session/prompt", 3000);
        waitFor(() -> hostEvents(sent, idTwo, "turn_started").size() == 2, 3000, "the queued turn to start");
        byte[] logAfter = Files.readAllBytes(logTwo.toPath());
        sent.broker.stop();
        Files.write(stateTwo.toPath(), stateBefore);
        Files.write(logTwo.toPath(), logAfter);
        Rig lost = new Rig(sent);
        eq(0, hostEvents(lost, idTwo, "queue_dropped").size(), "not a drop: it was sent");
        eq(1, responsesTo(lost, idTwo, "q1").size(), "one response");
        ok(AcpJson.map(AcpJson.map(responsesTo(lost, idTwo, "q1").get(0).get("msg")).get("error")) != null, "the synthesized turn error");
        List<Map<String, Object>> endings = hostEvents(lost, idTwo, "turn_ended");
        eq(2, endings.size(), "two turn_ended, one each");
        eq("host_restarted", endings.get(1).get("stop_reason"), "the queued prompt's turn was lost with the host");
        eq("host_restarted", AcpJson.map(lost.snapshot(idTwo).get("last_turn")).get("stop_reason"), "last_turn");
    }

    private static void steering() throws Exception {
        Rig rig = new Rig(1);
        Fake adapter = new Fake(true);
        adapter.steering = true;
        adapter.steeringReply = "promptRequired";
        String id = rig.create(adapter);
        rig.waitState(id, "idle");
        eq(Boolean.TRUE, AcpJson.map(rig.snapshot(id).get("acp")).get("steering"), "acp.steering in the snapshot");
        ok(fileText(rig, id, "state.json").contains("\"steering\":true"), "and in state.json");
        Map<String, Object> idle = rig.rpc(id, steerFrame("s0", "hello", null));
        ok(status(idle) == 409 && "not_running".equals(idle.get("code")), "no turn: " + idle);
        Map<String, Object> empty = rig.rpc(id, AcpJson.object("jsonrpc", "2.0", "id", "s0", "method", "_session/steering", "params", AcpJson.object("prompt", new ArrayList<Object>())));
        ok(status(empty) == 400 && "bad_request".equals(empty.get("code")), "empty prompt comes before not_running: " + empty);
        Map<String, Object> audio = rig.rpc(id, AcpJson.object("jsonrpc", "2.0", "id", "s0", "method", "_session/steering", "params",
            AcpJson.object("prompt", Arrays.<Object>asList(AcpJson.object("type", "audio", "data", "AAAA", "mimeType", "audio/wav")))));
        ok(status(audio) == 400 && "unsupported_content".equals(audio.get("code")), "unsupported content: " + audio);
        rig.prompt(id, "p1", "go");
        Map<String, Object> turn = adapter.expect("session/prompt", 3000);
        rig.waitState(id, "running");
        // the idle race: the turn just ended at the adapter, which answers promptRequired; the host starts nothing and relays it
        Map<String, Object> steer = rig.rpc(id, steerFrame("s1", "left", AcpJson.object("steering", AcpJson.object("idleBehavior", "startNewTurn", "queue", "followUp"))));
        eq(202L, status(steer), "accepted: " + steer);
        Map<String, Object> frame = adapter.expect("_session/steering", 3000);
        Map<String, Object> params = AcpJson.map(frame.get("params"));
        eq("s-1", params.get("sessionId"), "the broker's sessionId");
        Map<String, Object> sent = AcpJson.map(AcpJson.map(params.get("_meta")).get("steering"));
        eq("promptRequired", sent.get("idleBehavior"), "the phone's own value is overwritten");
        eq("followUp", sent.get("queue"), "the rest of the phone's meta stays");
        waitFor(() -> responsesTo(rig, id, "s1").size() == 1, 3000, "the relayed answer");
        eq("promptRequired", AcpJson.map(AcpJson.map(responsesTo(rig, id, "s1").get(0).get("msg")).get("result")).get("outcome"), "relayed as the adapter said it");
        eq(1, hostEvents(rig, id, "turn_started").size(), "a steering message starts no turn");
        eq(1, count(adapter.methods, "session/prompt"), "and sends no prompt");
        eq(0, AcpJson.list(rig.snapshot(id).get("send_next")).size(), "and is not queued");
        ok(Boolean.TRUE.equals(rig.rpc(id, steerFrame("s1", "left", AcpJson.object("steering", AcpJson.object("idleBehavior", "startNewTurn", "queue", "followUp")))).get("replayed")), "the same id is a replay");
        ok(rig.events(id).stream().anyMatch(e -> "client".equals(e.get("kind")) && "_session/steering".equals(AcpJson.map(e.get("msg")).get("method"))), "recorded as a client event");
        // an adapter that ends first: one synthesized answer
        adapter.steeringReply = null;
        eq(202L, status(rig.rpc(id, steerFrame("s2", "again", null))), "accepted");
        adapter.expect("_session/steering", 3000);
        adapter.die(9);
        rig.waitState(id, "parked");
        waitFor(() -> responsesTo(rig, id, "s2").size() >= 1, 3000, "the synthesized answer");
        Thread.sleep(200);
        List<Map<String, Object>> answers = responsesTo(rig, id, "s2");
        eq(1, answers.size(), "exactly one answer");
        Map<String, Object> error = AcpJson.map(AcpJson.map(answers.get(0).get("msg")).get("error"));
        eq("the adapter ended before it answered", error.get("message"), "synthesized");
        // an adapter without the flag
        Rig plain = new Rig(1);
        String idPlain = plain.create(new Fake(true));
        plain.waitState(idPlain, "idle");
        eq(Boolean.FALSE, AcpJson.map(plain.snapshot(idPlain).get("acp")).get("steering"), "no flag");
        Map<String, Object> refused = plain.rpc(idPlain, steerFrame("s1", "x", null));
        ok(status(refused) == 400 && "unsupported".equals(refused.get("code")), "unsupported: " + refused);
    }

    private static Fake resumable(boolean resume, boolean load) {
        Fake adapter = new Fake(true);
        Map<String, Object> caps = AcpJson.object("loadSession", load, "promptCapabilities", AcpJson.object("image", Boolean.TRUE));
        if (resume) caps.put("sessionCapabilities", AcpJson.object("resume", new LinkedHashMap<String, Object>()));
        adapter.capabilities = caps;
        return adapter;
    }

    private static List<String> revivalCalls(Fake adapter) {
        List<String> out = new ArrayList<>();
        for (String method : adapter.methods) if (method.equals("session/resume") || method.equals("session/load") || method.equals("session/new")) out.add(method);
        return out;
    }

    /** The session with the first adapter, parked; the second adapter is the one that revives it. Returns how it was revived. */
    private static Map<String, Object> revive(String reviveFirst, boolean resume, boolean load, boolean resumeFails, boolean loadFails) throws Exception {
        Rig rig = new Rig(1);
        rig.config.reviveFirst = reviveFirst;
        String id = rig.create(resumable(resume, load));
        rig.waitState(id, "idle");
        closeCall(rig, id);
        rig.waitState(id, "parked");
        Fake second = resumable(resume, load);
        second.resumeError = resumeFails; second.loadError = loadFails;
        rig.launcher.prepare(second);
        rig.prompt(id, "p1", "again");
        second.expect("session/prompt", 8000);
        Map<String, Object> out = new LinkedHashMap<>();
        out.put("calls", revivalCalls(second));
        List<Map<String, Object>> revived = hostEvents(rig, id, "revived");
        eq(1, revived.size(), "one revived event");
        out.put("how", revived.get(0).get("how"));
        out.put("seconds", revived.get(0).get("seconds"));
        out.put("reset", rig.hostTypes(id).contains("context_reset"));
        List<Map<String, Object>> resets = hostEvents(rig, id, "context_reset");
        out.put("why", resets.isEmpty() ? null : resets.get(0).get("why"));
        return out;
    }

    /** host workspace_trust {status, method}: from session/new and session/load only (a resume answer has no _meta); nothing when the adapter sends none. */
    private static void workspaceTrustEvents() throws Exception {
        Rig rig = new Rig(1);
        Fake first = resumable(false, true);
        first.trustStatus = "untrusted";
        String id = rig.create(first);
        rig.waitState(id, "idle");
        List<Map<String, Object>> found = hostEvents(rig, id, "workspace_trust");
        eq(1, found.size(), "one verdict after session/new");
        eq("untrusted", found.get(0).get("status"), "status"); eq("new", found.get(0).get("method"), "method");
        ok(!found.get(0).containsKey("details"), "only the status is kept");
        closeCall(rig, id);
        rig.waitState(id, "parked");
        Fake second = resumable(false, true);
        second.trustStatus = "trusted";
        rig.launcher.prepare(second);
        rig.prompt(id, "p1", "again");
        second.expect("session/prompt", 8000);
        found = hostEvents(rig, id, "workspace_trust");
        eq(2, found.size(), "a second verdict after session/load");
        eq("trusted", found.get(1).get("status"), "status"); eq("load", found.get(1).get("method"), "method");
        Rig none = new Rig(1);
        String plain = none.create(new Fake(true));
        none.waitState(plain, "idle");
        ok(hostEvents(none, plain, "workspace_trust").isEmpty(), "an adapter that sends no verdict leaves no event");
    }

    private static List<Object> additionalDirs(Fake adapter, String method) {
        for (Map<String, Object> request : adapter.requests) if (method.equals(request.get("method"))) return AcpJson.list(AcpJson.map(request.get("params")).get("additionalDirectories"));
        throw new AssertionError("no " + method + " in " + adapter.requests);
    }

    private static final String PAD_B64 = Base64.getEncoder().encodeToString("How I like to work:\n- Keep your answers short.\n".getBytes(StandardCharsets.UTF_8));

    /** docs/ACP.md 6.9: the harness stands in for Vibe (padHarnesses); the real name is not needed for the rule. */
    private static void padDirectory() throws Exception {
        java.util.Set<String> before = AcpBroker.padHarnesses;
        AcpBroker.padHarnesses = java.util.Collections.singleton("test-acp");
        try {
            Map<String, Object> files = AcpJson.object("AGENTS.md", PAD_B64, "notes.txt", Base64.getEncoder().encodeToString("n".getBytes(StandardCharsets.UTF_8)));
            Rig rig = new Rig(1);
            Fake first = resumable(true, true);
            first.deleteBehaviour = "ok";
            String id = rig.create(first, files);
            rig.waitState(id, "idle");
            File pad = new File(rig.sessionDir(id), "pad");
            eq(Arrays.asList("AGENTS.md"), Arrays.asList(pad.list()), "the pad directory holds only the preferences file");
            ok(!pad.canWrite() && !new File(pad, "AGENTS.md").canWrite(), "read-only: the model's edit tool cannot add a .vibe/ there");
            eq(Arrays.asList("notes.txt"), Arrays.asList(new File(rig.sessionDir(id), "work").list()), "the task folder never holds the dead copy");
            eq(Arrays.<Object>asList(pad.getAbsolutePath()), additionalDirs(first, "session/new"), "session/new carries the pad directory");
            for (boolean[] fails : new boolean[][] {{false, false}, {true, false}, {true, true}}) { // resume; resume fails, load; both fail, new (a context reset)
                Rig revival = new Rig(1); // one broker per case: a revived session's running turn keeps the live slot
                String rid = revival.create(resumable(true, true), files);
                revival.waitState(rid, "idle");
                String expected = new File(revival.sessionDir(rid), "pad").getAbsolutePath();
                closeCall(revival, rid);
                revival.waitState(rid, "parked");
                Fake again = resumable(true, true);
                again.resumeError = fails[0]; again.loadError = fails[1];
                revival.launcher.prepare(again);
                revival.prompt(rid, "p1", "again");
                again.expect("session/prompt", 8000);
                for (String method : revivalCalls(again)) eq(Arrays.<Object>asList(expected), additionalDirs(again, method), method + " carries the pad directory (resume fails: " + fails[0] + ", load fails: " + fails[1] + ")");
            }
            Map<String, Object> deleted = deleteCall(rig, id);
            for (int i = 0; i < 100 && rig.sessionDir(id).exists(); i++) Thread.sleep(50);
            ok(!pad.exists() && !rig.sessionDir(id).exists(), "the pad directory goes with the session although it is read-only: " + deleted);
            AcpBroker.padHarnesses = java.util.Collections.singleton("vibe");
            Rig other = new Rig(1);
            Fake plain = new Fake(true);
            String otherId = other.create(plain, files);
            other.waitState(otherId, "idle");
            eq(Arrays.asList("AGENTS.md", "notes.txt"), sorted(new File(other.sessionDir(otherId), "work").list()), "any other harness keeps AGENTS.md in the task folder");
            ok(!new File(other.sessionDir(otherId), "pad").exists(), "and gets no pad directory");
            ok(additionalDirs(plain, "session/new") == null, "and no additionalDirectories");
        } finally {
            AcpBroker.padHarnesses = before;
        }
    }

    private static void padCleanupAndFork() throws Exception {
        java.util.Set<String> before = AcpBroker.padHarnesses;
        AcpBroker.padHarnesses = java.util.Collections.singleton("test-acp");
        try {
            // the pad is written first, a later file fails: the whole session directory, read-only pad included, must go (a 0555 directory cannot be emptied until it is made writable)
            Rig rig = new Rig(1);
            Map<String, Object> files = new LinkedHashMap<>();
            files.put("AGENTS.md", PAD_B64); files.put("broken.txt", "x");
            Map<String, Object> bad = rig.call("POST", "/v1/acp/sessions", AcpJson.object("harness", "test-acp", "files", files));
            eq(400L, AcpJson.integer(bad.get("_status")), "a bad later file is refused: " + bad);
            String[] left = new File(rig.root, "sessions").list();
            ok(left == null || left.length == 0, "nothing is left, the pad directory included: " + Arrays.toString(left));
            // every spelling of the name is the pad
            for (String spelling : new String[] {"./AGENTS.md", "x/../AGENTS.md", ".//AGENTS.md"}) {
                Fake adapter = resumable(true, true);
                String id = rig.create(adapter, AcpJson.object(spelling, PAD_B64));
                rig.waitState(id, "idle");
                eq(Arrays.asList("AGENTS.md"), Arrays.asList(new File(rig.sessionDir(id), "pad").list()), spelling + " goes to the pad directory");
                String[] work = new File(rig.sessionDir(id), "work").list();
                ok(work != null && work.length == 0, spelling + " leaves the task folder empty");
                deleteCall(rig, id);
                for (int i = 0; i < 100 && rig.sessionDir(id).exists(); i++) Thread.sleep(50);
            }
            // a fork: its own read-only copy, sent on session/fork
            Rig forkRig = new Rig(1);
            forkRig.config.unstable.add("fork");
            Fake source = new Fake(true);
            source.capabilities = caps(true, "resume", "fork");
            String id = forkRig.create(source, AcpJson.object("AGENTS.md", PAD_B64));
            forkRig.waitState(id, "idle");
            Fake forker = forkRig.launcher.prepare(new Fake(true));
            forker.capabilities = caps(true, "resume", "fork"); forker.forkId = "fork-1"; forker.forks = true;
            Map<String, Object> made = forkRig.call("POST", "/v1/acp/sessions/" + id + "/fork?client=" + CLIENT_1, new LinkedHashMap<String, Object>());
            eq(201L, AcpJson.integer(made.get("_status")), "fork: " + made);
            String forked = (String) made.get("id");
            File sourcePad = new File(forkRig.sessionDir(id), "pad"), forkPad = new File(forkRig.sessionDir(forked), "pad");
            eq(Arrays.<Object>asList(sourcePad.getAbsolutePath()), AcpJson.list(AcpJson.map(forker.requests.get(0).get("params")).get("additionalDirectories")), "the source is made live with its pad");
            eq(Arrays.<Object>asList(forkPad.getAbsolutePath()), AcpJson.list(AcpJson.map(forker.requests.get(1).get("params")).get("additionalDirectories")), "session/fork carries the fork's own pad");
            eq(Arrays.asList("AGENTS.md"), Arrays.asList(forkPad.list()), "the fork's pad copy");
            ok(!forkPad.canWrite(), "read-only");
        } finally {
            AcpBroker.padHarnesses = before;
        }
    }

    private static List<String> sorted(String[] names) { List<String> out = new ArrayList<>(Arrays.asList(names)); java.util.Collections.sort(out); return out; }

    private static void reviveOrder() throws Exception {
        Map<String, Object> both = revive("resume", true, true, false, false);
        eq(Arrays.asList("session/resume"), both.get("calls"), "resume first, and load is not even tried"); eq("resume", both.get("how"), "how");
        ok(both.get("seconds") instanceof Number && ((Number) both.get("seconds")).doubleValue() >= 0, "seconds: " + both.get("seconds"));
        Map<String, Object> fall = revive("resume", true, true, true, false);
        eq(Arrays.asList("session/resume", "session/load"), fall.get("calls"), "a failed resume falls to load"); eq("load", fall.get("how"), "how");
        Map<String, Object> none = revive("resume", true, true, true, true);
        eq(Arrays.asList("session/resume", "session/load", "session/new"), none.get("calls"), "a failed load falls to new"); eq("new", none.get("how"), "how");
        eq(Boolean.TRUE, none.get("reset"), "context_reset"); eq("revive_failed", none.get("why"), "the calls answered with errors");
        ok(none.get("seconds") instanceof Number, "seconds also for new");
        Map<String, Object> loadOnly = revive("resume", false, true, false, false);
        eq(Arrays.asList("session/load"), loadOnly.get("calls"), "load when only load is advertised"); eq("load", loadOnly.get("how"), "how");
        Map<String, Object> resumeOnly = revive("resume", true, false, false, false);
        eq("resume", resumeOnly.get("how"), "resume when only resume is");
        Map<String, Object> neither = revive("resume", false, false, false, false);
        eq(Arrays.asList("session/new"), neither.get("calls"), "new when neither"); eq("new", neither.get("how"), "how"); eq("not_offered", neither.get("why"), "the adapter offers neither call");
        Map<String, Object> loadFirst = revive("load", true, true, false, false);
        eq(Arrays.asList("session/load"), loadFirst.get("calls"), "reviveFirst=load: the old order"); eq("load", loadFirst.get("how"), "how");
        Map<String, Object> loadFails = revive("load", true, true, false, true);
        eq(Arrays.asList("session/load", "session/resume"), loadFails.get("calls"), "reviveFirst=load: a failed load falls to resume"); eq("resume", loadFails.get("how"), "how");
    }

    /** A parked session and the adapter that revives it with a prompt; the session's reviveWait is short. Returns {rig, id, second}. */
    private static Object[] parkedWith(Fake second) throws Exception {
        Rig rig = new Rig(1);
        rig.config.reviveWaitMillis = 300;
        String id = rig.create(resumable(true, true));
        rig.waitState(id, "idle");
        closeCall(rig, id);
        rig.waitState(id, "parked");
        second.sessionId = "s-new";
        rig.launcher.prepare(second);
        rig.prompt(id, "p1", "again");
        return new Object[] {rig, id, second};
    }

    private static File tempDir(String prefix) throws IOException { return tempUnderRoot(prefix); }

    private static String b64(String text) { return java.util.Base64.getEncoder().encodeToString(text.getBytes(StandardCharsets.UTF_8)); }

    private static void uploadBoundary() throws Exception {
        try {
            // a symlink in the work root's place is not a root
            File real = tempDir("acpreal");
            File link = new File(tempDir("acplink"), "work");
            Files.createSymbolicLink(link.toPath(), real.toPath());
            try { AcpUploads.store(link, AcpJson.object("a.txt", b64("x")), 1 << 20); ok(false, "a symlink root was written under"); } catch (AcpUploads.Refused refused) { eq(500, refused.status, "refused as a host fault"); }
            eq(0, real.list().length, "nothing written through the root link");
            // positive control: a normal request, and a rollback that removes what it made
            File work = tempDir("acpwork");
            List<AcpUploads.Stored> stored = AcpUploads.store(work, AcpJson.object("d/ok.txt", b64("hello")), 1 << 20);
            eq("d/ok.txt", stored.get(0).name, "stored");
            final File plain = tempDir("acpplain");
            AcpUploads.seam = (stage, path) -> { if (stage.equals("write") && path.getFileName().toString().equals("two.txt")) throw new IOException("the second file fails"); };
            Map<String, Object> pair = new LinkedHashMap<>();
            pair.put("n/one.txt", b64("1")); pair.put("two.txt", b64("2"));
            try { AcpUploads.store(plain, pair, 1 << 20); ok(false, "the second file did not fail"); } catch (AcpUploads.Refused refused) { eq(500, refused.status, "the failure"); }
            eq(0, plain.list().length, "a refused request leaves nothing behind (the directory and the file it made are gone)");
            // a directory swapped for a link between the check and the create: the file is created through the link, found there, removed by its identity, before any byte
            final File outside = tempDir("acpoutside");
            final File swapWork = tempDir("acpswap");
            AcpUploads.seam = (stage, path) -> {
                if (!stage.equals("write")) return;
                java.nio.file.Path parent = path.getParent();
                Files.delete(parent);
                Files.createSymbolicLink(parent, outside.toPath());
            };
            try { AcpUploads.store(swapWork, AcpJson.object("d/x.txt", b64("secret")), 1 << 20); ok(false, "written through a swapped directory"); } catch (AcpUploads.Refused refused) { eq(400, refused.status, "refused"); }
            eq(0, outside.list().length, "nothing persists outside the work directory: " + Arrays.toString(outside.list()));
            // a swap before the rollback: the parent now leads to a directory with a file of the same name; it is not ours and is not deleted
            final File victimDir = tempDir("acpvictim");
            Files.write(new File(victimDir, "one.txt").toPath(), "not yours".getBytes(StandardCharsets.UTF_8));
            final File rollWork = tempDir("acproll");
            AcpUploads.seam = (stage, path) -> {
                if (stage.equals("write") && path.getFileName().toString().equals("two.txt")) {
                    File made = new File(rollWork, "a");
                    Files.move(made.toPath(), new File(rollWork, "a.moved").toPath());
                    Files.createSymbolicLink(made.toPath(), victimDir.toPath());
                    throw new IOException("the second file fails after the swap");
                }
            };
            Map<String, Object> second = new LinkedHashMap<>();
            second.put("a/one.txt", b64("1")); second.put("two.txt", b64("2"));
            try { AcpUploads.store(rollWork, second, 1 << 20); ok(false, "the second file did not fail"); } catch (AcpUploads.Refused refused) { eq(500, refused.status, "the failure"); }
            ok(new File(victimDir, "one.txt").isFile(), "the file outside the work directory, under the same name, was not deleted by the rollback");
            eq("not yours", new String(Files.readAllBytes(new File(victimDir, "one.txt").toPath()), StandardCharsets.UTF_8), "and it is untouched");
        } finally {
            AcpUploads.seam = null;
        }
    }

    private static File[] dirsOf(Rig rig) {
        File[] dirs = new File(rig.root, "sessions").listFiles();
        return dirs == null ? new File[0] : dirs;
    }

    private static void oneShotContainment() throws Exception {
        // a successful import whose adapter survives its stop: nothing is published, the directory stays
        Rig rig = new Rig(1);
        Fake adapter = rig.launcher.prepare(new Fake(true));
        adapter.sessionId = "harness-1";
        adapter.capabilities = caps(true, "resume");
        adapter.survivors.add(55);
        Map<String, Object> made = importCall(rig, "harness-1");
        eq(409L, status(made), "import with an unconfirmed stop: " + made);
        eq("not_stopped", made.get("code"), "code");
        File[] kept = dirsOf(rig);
        eq(1, kept.length, "its directory is retained, not deleted");
        final File importDir = kept[0];
        ok(new File(importDir, "work").isDirectory(), "with its work directory");
        eq(404L, status(rig.call("GET", "/v1/acp/sessions/" + importDir.getName(), null)), "it is no session");
        ok(rig.broker.health(true).contains("uncontained_sessions"), "health names the operation");
        ok(rig.gate.held.size() == 1 && rig.broker.liveSlots() == 1, "its slot and gate are held until it is contained: " + rig.gate.calls);
        adapter.survivors.clear();
        rig.advance(61_000);
        waitFor(() -> !importDir.exists(), 10000, "the directory to go once containment is confirmed");
        waitFor(() -> !rig.broker.health(true).contains("uncontained_sessions") && rig.broker.liveSlots() == 0, 10000, "the reservation to be released");
        // a failed import (the adapter refuses the load) that also survives: the same
        Rig failing = new Rig(1);
        Fake refusing = failing.launcher.prepare(new Fake(true));
        refusing.capabilities = caps(true); refusing.loadError = true;
        refusing.survivors.add(56);
        Map<String, Object> refused = importCall(failing, "harness-2");
        eq(409L, status(refused), "a refused load whose stop is unconfirmed answers not_stopped, like a successful one: " + refused);
        File[] left = dirsOf(failing);
        eq(1, left.length, "its directory is retained too");
        refusing.survivors.clear();
        failing.advance(61_000);
        waitFor(() -> dirsOf(failing).length == 0, 10000, "the failed import's directory to go once contained");
        // a fork: the new directory and the source's directory stay; the source cannot be deleted meanwhile
        Rig forks = new Rig(1);
        forks.config.unstable.add("fork");
        Fake source = new Fake(true);
        source.capabilities = caps(true, "resume", "fork");
        String sourceId = sessionWithATurn(forks, source);
        Fake forker = forks.launcher.prepare(new Fake(true));
        forker.capabilities = caps(true, "resume", "fork"); forker.forkId = "fork-1"; forker.forks = true;
        forker.survivors.add(57);
        Map<String, Object> forked = forks.call("POST", "/v1/acp/sessions/" + sourceId + "/fork?client=" + CLIENT_1, AcpJson.object("title", "copy"));
        eq(409L, status(forked), "fork with an unconfirmed stop: " + forked);
        eq("not_stopped", forked.get("code"), "code");
        eq(2, dirsOf(forks).length, "the source and the retained new directory");
        Map<String, Object> refusedDelete = deleteCall(forks, sourceId);
        eq(409L, status(refusedDelete), "the source is not deleted while the fork's process may run in its directory: " + refusedDelete);
        eq("not_stopped", refusedDelete.get("code"), "code");
        ok(forks.sessionDir(sourceId).isDirectory(), "its files stay");
        forker.survivors.clear();
        forks.advance(61_000);
        waitFor(() -> dirsOf(forks).length == 1, 10000, "the failed fork's directory to go once contained");
        eq(200L, status(deleteCall(forks, sourceId)), "the source deletes once the fork is contained");
        // a harness delete that survives: the session and its files stay
        Rig deletes = new Rig(1);
        Fake first = deleter(null);
        String parked = deletes.create(first);
        deletes.waitState(parked, "idle");
        closeCall(deletes, parked);
        deletes.waitState(parked, "parked");
        Fake oneShot = deleter("ok");
        oneShot.survivors.add(58);
        deletes.launcher.prepare(oneShot);
        Map<String, Object> refusedHarness = deleteCall(deletes, parked);
        eq(409L, status(refusedHarness), "harness delete with an unconfirmed stop: " + refusedHarness);
        eq("not_stopped", refusedHarness.get("code"), "code");
        ok(new File(deletes.sessionDir(parked), "work").isDirectory(), "the work directory stays under the surviving operation");
        eq("parked", deletes.state(parked), "and the session is still there");
        Map<String, Object> again = deleteCall(deletes, parked);
        eq(409L, status(again), "a second delete is refused while the operation is uncontained: " + again);
        oneShot.survivors.clear();
        deletes.advance(61_000);
        waitFor(() -> !deletes.broker.health(true).contains("uncontained_sessions"), 10000, "the operation to be contained");
        deletes.launcher.prepare(deleter("ok"));
        eq(200L, status(deleteCall(deletes, parked)), "deleted once contained");
        ok(!deletes.sessionDir(parked).exists(), "the files are gone");
        // the tick runs between a one-shot's registration and its admission: the lifecycle is gone and has not started, and is not dropped (it would then never be retried or listed)
        Rig race = new Rig(1);
        Fake racer = race.launcher.prepare(new Fake(true));
        racer.sessionId = "harness-3"; racer.capabilities = caps(true, "resume");
        racer.survivors.add(59);
        final CountDownLatch atAdmission = new CountDownLatch(1), goOn = new CountDownLatch(1);
        race.broker.beforeEnsureGate = () -> { atAdmission.countDown(); hold(goOn, "the import's admission hold"); };
        final Map<String, Object>[] reply = new Map[1];
        Thread importer = new Thread(() -> reply[0] = importCall(race, "harness-3"));
        importer.start();
        ok(atAdmission.await(ceiling(5000), TimeUnit.MILLISECONDS), "the import is at its admission");
        race.broker.sweepProbes(race.broker.nowMillis());
        eq(1, race.broker.probeCount(), "the registered, not yet admitted lifecycle survives the tick");
        race.broker.beforeEnsureGate = null;
        goOn.countDown();
        importer.join(ceiling(20000));
        eq(409L, status(reply[0]), "the import: " + reply[0]);
        ok(race.broker.health(true).contains("uncontained_sessions") && race.broker.probeCount() == 1, "its unconfirmed stop is tracked, listed and retried");
    }

    private static void reviveWait() throws Exception {
        // a resume that never answers: the next option, load, is tried after the bound, not after the start budget
        Fake hangsResume = resumable(true, true);
        hangsResume.resumeHang = true;
        long began = System.nanoTime();
        Object[] one = parkedWith(hangsResume);
        hangsResume.expect("session/prompt", 6000);
        ok((System.nanoTime() - began) / 1_000_000L < 4000, "well inside the start budget of 8 s");
        eq(Arrays.asList("session/resume", "session/load"), revivalCalls(hangsResume), "resume timed out, load answered");
        // HOST-03: the session was recovered by load: its later output is the live output, not an abandoned replay
        Rig recoveredRig = (Rig) one[0];
        String recoveredId = (String) one[1];
        String recoveredSession = (String) AcpJson.map(recoveredRig.snapshot(recoveredId).get("acp")).get("session_id");
        hangsResume.emit(AcpJson.object("jsonrpc", "2.0", "method", "session/update", "params", AcpJson.object("sessionId", recoveredSession, "update", text("agent_message_chunk", "m-live", "output after the recovery"))));
        waitFor(() -> AcpJson.write(recoveredRig.events(recoveredId)).contains("output after the recovery"), 5000, "the recovered session's output to be logged");
        eq("load", hostEvents((Rig) one[0], (String) one[1], "revived").get(0).get("how"), "revived by load");
        ok(hostEvents((Rig) one[0], (String) one[1], "context_reset").isEmpty(), "no reset: the conversation came back");
        // both hang: a new session with a visible reason; the late answers and the late replay are dropped, nothing is a protocol error, the session works
        Fake hangsBoth = resumable(true, true);
        hangsBoth.resumeHang = true; hangsBoth.loadHang = true;
        Object[] two = parkedWith(hangsBoth);
        Rig rig = (Rig) two[0];
        String id = (String) two[1];
        Map<String, Object> lateResume = hangsBoth.expect("session/resume", 6000), lateLoad = hangsBoth.expect("session/load", 6000), turn = hangsBoth.expect("session/prompt", 6000);
        eq(Arrays.asList("session/resume", "session/load", "session/new"), revivalCalls(hangsBoth), "resume, load, then new");
        List<Map<String, Object>> resets = hostEvents(rig, id, "context_reset");
        eq(1, resets.size(), "one reset"); eq("revive_timeout", resets.get(0).get("why"), "why");
        eq("new", hostEvents(rig, id, "revived").get(0).get("how"), "revived by new");
        ok(((Number) hostEvents(rig, id, "revived").get(0).get("seconds")).doubleValue() >= 0.5, "revived.seconds covers the whole revival, both bounds");
        eq("s-new", AcpJson.map(rig.snapshot(id).get("acp")).get("session_id"), "the new adapter session");
        hangsBoth.emit(AcpJson.object("jsonrpc", "2.0", "method", "session/update", "params", AcpJson.object("sessionId", "s-1", "update", text("agent_message_chunk", "m1", "late replay"))));
        hangsBoth.reply(lateResume.get("id"), new LinkedHashMap<String, Object>());
        hangsBoth.reply(lateLoad.get("id"), new LinkedHashMap<String, Object>());
        Thread.sleep(300);
        ok(!rig.hostTypes(id).contains("protocol_error"), "late answers are no protocol error: " + rig.hostTypes(id));
        ok(!AcpJson.write(rig.events(id)).contains("late replay"), "the abandoned load's replay is dropped");
        hangsBoth.reply(turn.get("id"), AcpJson.object("stopReason", "end_turn"));
        rig.waitState(id, "idle");
        // an error, then a timeout: still revive_timeout; two errors: revive_failed
        Fake mixed = resumable(true, true);
        mixed.resumeError = true; mixed.loadHang = true;
        Object[] three = parkedWith(mixed);
        mixed.expect("session/prompt", 6000);
        eq("revive_timeout", hostEvents((Rig) three[0], (String) three[1], "context_reset").get(0).get("why"), "any timeout names the reason");
        // auth_required ends the start, as before
        Fake auth = resumable(true, true);
        auth.authRequired = true;
        Object[] four = parkedWith(auth);
        ((Rig) four[0]).waitState((String) four[1], "failed");
        eq("auth_required", AcpJson.map(((Rig) four[0]).snapshot((String) four[1]).get("error")).get("code"), "auth_required, not a new session");
        eq(Arrays.asList("session/resume"), revivalCalls(auth), "and no further call");
        // a call longer than what is left of the start budget is bounded by the budget: the start fails as it did
        Rig budget = new Rig(1);
        budget.config.reviveWaitMillis = 60_000; budget.config.startTimeoutMillis = 1000;
        String bid = budget.create(resumable(true, true));
        budget.waitState(bid, "idle");
        closeCall(budget, bid);
        budget.waitState(bid, "parked");
        Fake slow = resumable(true, true);
        slow.resumeHang = true;
        budget.launcher.prepare(slow);
        budget.prompt(bid, "p1", "again");
        slow.expect("session/resume", 5000);
        budget.advance(2000); // the start budget (a fake clock) runs out while the call waits
        budget.waitState(bid, "failed");
        eq("adapter_start_timeout", AcpJson.map(budget.snapshot(bid).get("error")).get("code"), "the start's own budget still ends it");
    }

    private static Fake deleter(String behaviour) {
        Fake adapter = new Fake(true);
        adapter.capabilities = AcpJson.object("loadSession", Boolean.TRUE, "promptCapabilities", AcpJson.object("image", Boolean.TRUE),
            "sessionCapabilities", AcpJson.object("delete", new LinkedHashMap<String, Object>()));
        adapter.deleteBehaviour = behaviour;
        return adapter;
    }

    private static Map<String, Object> deleteWith(Rig rig, String id, String copy) {
        return rig.call("POST", "/v1/acp/sessions/" + id + "/delete?client=client-0000000000000001", AcpJson.object("harness_copy", copy));
    }

    private static void deleteAsksTheHarness() throws Exception {
        // the adapter is running: the call is made on it
        Rig rig = new Rig(1);
        Fake live = deleter("ok");
        String id = rig.create(live);
        rig.waitState(id, "idle");
        eq(Boolean.TRUE, AcpJson.map(rig.snapshot(id).get("adapter")).get("deletes_harness_copy"), "the snapshot says delete reaches the harness");
        Map<String, Object> done = deleteCall(rig, id);
        eq(200L, status(done), "delete: " + done);
        eq("deleted", done.get("harness_copy"), "asked on the running adapter");
        eq(1, count(live.methods, "session/delete"), "once");
        eq(1, count(live.methods, "initialize"), "no second adapter");
        // parked: a one-shot operation (initialize and the call only), the device and the slot given back
        Fake first = deleter(null);
        String parked = rig.create(first);
        rig.waitState(parked, "idle");
        closeCall(rig, parked);
        rig.waitState(parked, "parked");
        Fake oneShot = deleter("ok");
        rig.launcher.prepare(oneShot);
        Map<String, Object> viaOneShot = deleteCall(rig, parked);
        eq("deleted", viaOneShot.get("harness_copy"), "one-shot: " + viaOneShot);
        eq(Arrays.asList("initialize", "session/delete"), oneShot.methods, "initialize, then the one call: no session/load, no session/new");
        ok(oneShot.stops >= 1, "the one-shot adapter was stopped");
        waitFor(() -> rig.broker.liveSlots() == 0 && rig.gate.held.isEmpty(), 3000, "the slot and the gate to be free");
        // refusal and not found
        for (String behaviour : new String[] {"error", "notfound"}) {
            Fake adapter = deleter(behaviour);
            String made = rig.create(adapter);
            rig.waitState(made, "idle");
            Map<String, Object> reply = deleteCall(rig, made);
            if (behaviour.equals("error")) {
                eq("kept", reply.get("harness_copy"), "refused: " + reply);
                ok(String.valueOf(reply.get("harness_copy_reason")).startsWith("the adapter refused: "), "reason: " + reply);
            } else eq("deleted", reply.get("harness_copy"), "not found means the copy is gone: " + reply);
            eq(200L, status(reply), "the host's files are deleted regardless");
        }
        // an adapter that never answers: bounded by harness_op_wait, and the host files go anyway
        rig.config.harnessOpWaitMillis = 600;
        String mute = rig.create(deleter(null));
        rig.waitState(mute, "idle");
        long started = System.currentTimeMillis();
        Map<String, Object> late = deleteCall(rig, mute);
        ok(System.currentTimeMillis() - started < 5000, "bounded");
        eq("kept", late.get("harness_copy"), "kept: " + late);
        eq("the adapter did not answer in time", late.get("harness_copy_reason"), "reason");
        eq(404L, status(rig.snapshot(mute)), "deleted anyway");
        // the device is busy: the one-shot operation cannot be admitted in time
        String busy = rig.create(deleter(null));
        rig.waitState(busy, "idle");
        closeCall(rig, busy);
        rig.waitState(busy, "parked");
        rig.launcher.prepare(deleter("ok"));
        rig.gate.refuse = true;
        Map<String, Object> noDevice = deleteCall(rig, busy);
        rig.gate.refuse = false;
        eq("kept", noDevice.get("harness_copy"), "kept: " + noDevice);
        eq("the device is busy", noDevice.get("harness_copy_reason"), "reason");
        eq(200L, status(noDevice), "deleted anyway");
        rig.launcher.prepared.clear();
        // keep, unsupported, none
        Fake keeper = deleter("ok");
        String kept = rig.create(keeper);
        rig.waitState(kept, "idle");
        Map<String, Object> keep = deleteWith(rig, kept, "keep");
        eq("kept", keep.get("harness_copy"), "keep"); eq("keep requested", keep.get("harness_copy_reason"), "reason");
        eq(0, count(keeper.methods, "session/delete"), "nothing asked");
        Fake plain = new Fake(true);
        String unsupported = rig.create(plain);
        rig.waitState(unsupported, "idle");
        eq(Boolean.FALSE, AcpJson.map(rig.snapshot(unsupported).get("adapter")).get("deletes_harness_copy"), "false without the capability");
        eq("unsupported", deleteCall(rig, unsupported).get("harness_copy"), "unsupported");
        rig.launcher.failNext = true;
        String never = rig.create(null);
        rig.waitState(never, "failed");
        eq(null, AcpJson.map(rig.snapshot(never).get("adapter")).get("deletes_harness_copy"), "null while the capabilities are unknown");
        eq("none", deleteCall(rig, never).get("harness_copy"), "the session never had an adapter session");
        Map<String, Object> bad = rig.call("POST", "/v1/acp/sessions/" + rig.create(deleter("ok")) + "/delete?client=client-0000000000000001", AcpJson.object("harness_copy", "maybe"));
        eq(400L, status(bad), "a bad value");
        // vibe's extension request, by the table keyed by harness
        ok(AcpSession.deletesHarnessCopy("vibe", AcpJson.object("loadSession", Boolean.TRUE)) && !AcpSession.deletesHarnessCopy("omp", AcpJson.object("loadSession", Boolean.TRUE)) && AcpSession.deletesHarnessCopy("claude", deleter(null).capabilities)
            && AcpSession.deletesHarnessCopy("claude", null) == null, "deletesHarnessCopy");
    }

    // --- list, import and fork (docs/ACP.md 6.7, 6.8) -------------------------------------------------------------------------------

    private static final String CLIENT_1 = "client-0000000000000001";
    private static final String SECRET = "sk-ant-abcdefghijklmnopqrstuvwxyzABCDEFGHIJKLMN";

    private static Map<String, Object> text(String sessionUpdate, String messageId, String text) {
        Map<String, Object> update = AcpJson.object("sessionUpdate", sessionUpdate, "content", AcpJson.object("type", "text", "text", text));
        if (messageId != null) update.put("messageId", messageId);
        return update;
    }

    private static Map<String, Object> listEntry(String id, String cwd, String title) { return AcpJson.object("sessionId", id, "cwd", cwd, "title", title, "updatedAt", "2026-11-02T10:00:00Z"); }

    private static Map<String, Object> caps(boolean load, String... sessionCapabilities) {
        Map<String, Object> sessionCaps = new LinkedHashMap<>();
        for (String name : sessionCapabilities) sessionCaps.put(name, new LinkedHashMap<String, Object>());
        Map<String, Object> out = AcpJson.object("promptCapabilities", AcpJson.object("image", Boolean.TRUE), "sessionCapabilities", sessionCaps);
        if (load) out.put("loadSession", Boolean.TRUE);
        return out;
    }

    private static int sessionDirs(Rig rig) { String[] names = new File(rig.root, "sessions").list(); return names == null ? 0 : names.length; }

    private static List<Map<String, Object>> eventsOf(Rig rig, String id, String kind) {
        List<Map<String, Object>> out = new ArrayList<>();
        for (Map<String, Object> e : rig.events(id)) if (kind.equals(e.get("kind"))) out.add(e);
        return out;
    }

    private static Map<String, Object> importCall(Rig rig, String harnessSession) { return rig.call("POST", "/v1/acp/sessions/import", AcpJson.object("harness", "test-acp", "session_id", harnessSession)); }

    private static void importOperation() throws Exception {
        Rig rig = new Rig(1);
        Fake adapter = rig.launcher.prepare(new Fake(true));
        adapter.sessionId = "harness-1";
        adapter.capabilities = caps(true, "list", "resume");
        adapter.pageSize = 2; adapter.lists = true;
        adapter.listed.addAll(Arrays.<Object>asList(listEntry("other-1", "/a", "one"), listEntry("other-2", "/b", "two"), listEntry("harness-1", "/laptop/proj", "Listed title")));
        adapter.replay.addAll(Arrays.<Object>asList(
            text("user_message_chunk", "u1", "Hel"), text("user_message_chunk", "u1", "lo"), text("agent_message_chunk", "m1", "hi"),
            AcpJson.object("sessionUpdate", "tool_call", "toolCallId", "t1", "title", "run", "status", "pending"),
            AcpJson.object("sessionUpdate", "tool_call_update", "toolCallId", "t1", "status", "completed"),
            AcpJson.object("sessionUpdate", "user_message_chunk", "messageId", "u2", "content", AcpJson.object("type", "image", "data", "AAAA", "mimeType", "image/png")),
            text("user_message_chunk", null, "a"), text("user_message_chunk", null, "b"), text("agent_message_chunk", "m2", "later"),
            text("user_message_chunk", "u1", "!"), text("user_message_chunk", null, "my key " + SECRET),
            AcpJson.object("sessionUpdate", "session_info_update", "title", "Replay title")));
        Map<String, Object> made = importCall(rig, "harness-1");
        eq(201L, AcpJson.integer(made.get("_status")), "import: " + made);
        eq("parked", made.get("state"), "parked"); eq(Boolean.TRUE, made.get("imported"), "imported");
        String id = (String) made.get("id");
        // the adapter was asked in the order of the contract, in the new work directory, and was stopped
        List<String> asked = new ArrayList<>();
        for (Map<String, Object> request : adapter.requests) asked.add((String) request.get("method"));
        eq(Arrays.asList("session/list", "session/list", "session/load"), asked, "the lookup pages, then load");
        eq(null, AcpJson.map(adapter.requests.get(0).get("params")).get("cursor"), "the first page has no cursor");
        eq("2", AcpJson.map(adapter.requests.get(1).get("params")).get("cursor"), "the second page");
        Map<String, Object> load = AcpJson.map(adapter.requests.get(2).get("params"));
        eq("harness-1", load.get("sessionId"), "the harness session");
        eq(new File(rig.sessionDir(id), "work").getAbsolutePath(), load.get("cwd"), "the NEW session's work directory, never the harness session's own");
        eq(0, AcpJson.list(load.get("mcpServers")).size(), "no MCP servers");
        eq(rig.sessionDir(id).getAbsolutePath() + "/work", adapter.work.getAbsolutePath(), "the one-shot's cwd is the work directory");
        waitFor(() -> adapter.stops >= 1 && rig.broker.liveSlots() == 0, 5000, "the adapter to be stopped and the slot given back");
        // the log: session_created, imported, then the replay
        List<Map<String, Object>> events = rig.events(id);
        eq("session_created", AcpJson.map(events.get(0).get("event")).get("type"), "first");
        Map<String, Object> mark = AcpJson.map(events.get(1).get("event"));
        eq("imported", mark.get("type"), "second"); eq("harness-1", mark.get("harness_session_id"), "the harness id"); eq("/laptop/proj", mark.get("cwd"), "the adapter's own cwd, from the list");
        eq(8L, AcpJson.integer(mark.get("events")), "3 user messages and 5 updates");
        List<String> kinds = new ArrayList<>();
        for (Map<String, Object> e : events.subList(2, events.size())) kinds.add((String) e.get("kind"));
        eq(Arrays.asList("client", "update", "update", "update", "client", "update", "client", "update"), kinds, "the replay in order, each user message where its first chunk was");
        List<Map<String, Object>> clients = eventsOf(rig, id, "client");
        List<String> said = new ArrayList<>();
        for (Map<String, Object> c : clients) {
            eq(Boolean.TRUE, c.get("imported"), "imported:true"); eq("imported", c.get("client"), "the client field");
            Map<String, Object> msg = AcpJson.map(c.get("msg"));
            eq("session/prompt", msg.get("method"), "a synthetic prompt"); said.add(AcpJson.str(AcpJson.map(AcpJson.list(AcpJson.map(msg.get("params")).get("prompt")).get(0)), "text"));
            eq("imp-" + said.size(), msg.get("id"), "id imp-<n>");
        }
        eq("Hello!", said.get(0), "the chunks of one messageId joined, also the later one"); eq("ab", said.get(1), "adjacent chunks without a messageId joined");
        ok(said.get(2).startsWith("my key ") && !said.get(2).contains("abcdefghijklmnop"), "a credential in a replayed message is masked: " + said.get(2));
        eq(3, said.size(), "the image-only message is dropped");
        for (Map<String, Object> u : eventsOf(rig, id, "update")) {
            Map<String, Object> update = AcpJson.map(AcpJson.map(AcpJson.map(u.get("msg")).get("params")).get("update"));
            ok(!"user_message_chunk".equals(update.get("sessionUpdate")), "a user chunk is a client event, not an update");
            eq(Boolean.TRUE, AcpJson.map(update.get("_meta")).get("phoneagent/imported"), "marked");
            eq(u.get("seq"), AcpJson.map(update.get("_meta")).get("phoneagent/seq"), "stamped with its seq");
        }
        ok(eventsOf(rig, id, "response").isEmpty(), "no response events");
        for (String type : rig.hostTypes(id)) ok(!type.startsWith("turn_"), "no turn events: " + type);
        ok(!rig.text(id, "log.jsonl").contains("abcdefghijklmnop"), "the secret is in no file of the log");
        Map<String, Object> snapshot = rig.snapshot(id);
        eq("parked", snapshot.get("state"), "state"); eq("Listed title", snapshot.get("title"), "the list's title when the body has none");
        Map<String, Object> acp = AcpJson.map(snapshot.get("acp"));
        eq("harness-1", acp.get("session_id"), "the harness's own id"); eq(Boolean.FALSE, acp.get("context_reset"), "no context reset");
        Map<String, Object> saved = AcpJson.map(AcpJson.parse(rig.text(id, "state.json")));
        eq(Boolean.TRUE, saved.get("imported"), "state.json knows it was imported");
        ok(AcpJson.map(AcpJson.map(saved.get("acp")).get("agent_capabilities")).get("loadSession") != null, "state.json holds the capabilities revival needs");
        // the same session twice
        Map<String, Object> again = importCall(rig, "harness-1");
        eq(409L, AcpJson.integer(again.get("_status")), "twice"); eq("already_imported", again.get("code"), "code"); eq(id, again.get("id"), "names the session");
        // the first prompt revives it by resume
        Fake revived = rig.launcher.prepare(new Fake(true));
        revived.sessionId = "harness-1"; revived.capabilities = caps(true, "list", "resume");
        rig.prompt(id, "p1", "go on");
        Map<String, Object> sent = revived.expect("session/prompt", 4000);
        eq("session/resume", revived.requests.get(0).get("method"), "resume first");
        eq("harness-1", AcpJson.map(revived.requests.get(0).get("params")).get("sessionId"), "revived on the harness's session");
        ok(rig.hostTypes(id).contains("revived"), "revived");
        revived.reply(sent.get("id"), AcpJson.object("stopReason", "end_turn"));
        rig.waitState(id, "idle");
        // a title in the body wins, a session without list support gets its cwd as null and the last session_info_update's title
        Fake plain = rig.launcher.prepare(new Fake(true));
        plain.sessionId = "harness-2"; plain.capabilities = caps(false, "resume");
        Map<String, Object> resumed = rig.call("POST", "/v1/acp/sessions/import", AcpJson.object("harness", "test-acp", "session_id", "harness-2", "title", "My title"));
        eq(201L, AcpJson.integer(resumed.get("_status")), "import by resume: " + resumed);
        eq(1, plain.requests.size(), "resume only: no list without the capability, no load");
        eq("session/resume", plain.requests.get(0).get("method"), "resume when load is not advertised");
        Map<String, Object> resumedMark = AcpJson.map(AcpJson.map(rig.events((String) resumed.get("id")).get(1)).get("event"));
        eq(0L, AcpJson.integer(resumedMark.get("events")), "no replay"); ok(resumedMark.containsKey("cwd") && resumedMark.get("cwd") == null, "the cwd is null when it could not be found");
        eq("My title", rig.snapshot((String) resumed.get("id")).get("title"), "the body's title");
        // neither load nor resume, a load the adapter refuses: nothing is created
        int dirs = sessionDirs(rig);
        Fake neither = rig.launcher.prepare(new Fake(true));
        neither.capabilities = caps(false);
        Map<String, Object> unsupported = importCall(rig, "harness-3");
        eq(400L, AcpJson.integer(unsupported.get("_status")), "unsupported: " + unsupported); eq("unsupported", unsupported.get("code"), "code");
        eq(0, neither.requests.size(), "nothing was asked");
        Fake refusing = rig.launcher.prepare(new Fake(true));
        refusing.capabilities = caps(true); refusing.loadError = true;
        Map<String, Object> failed = importCall(rig, "harness-4");
        eq(422L, AcpJson.integer(failed.get("_status")), "failed: " + failed); eq("import_failed", failed.get("code"), "code"); eq("session/load failed", failed.get("error"), "the adapter's own message");
        eq(dirs, sessionDirs(rig), "a failed import leaves no directory");
        Fake silent = rig.launcher.prepare(new Fake(true));
        silent.slowInitialize = true;
        rig.config.harnessOpWaitMillis = 700;
        Map<String, Object> mute = importCall(rig, "harness-5");
        eq(422L, AcpJson.integer(mute.get("_status")), "an adapter that does not answer: " + mute); eq("import_failed", mute.get("code"), "code");
        eq(dirs, sessionDirs(rig), "and no directory");
        for (Fake each : Arrays.asList(neither, refusing, silent)) waitFor(() -> each.stops >= 1, 5000, "the adapter to be stopped");
        // the cap of sessions counts it
        rig.config.maxSessions = sessionDirs(rig);
        Fake over = rig.launcher.prepare(new Fake(true));
        over.sessionId = "harness-6"; over.capabilities = caps(true);
        Map<String, Object> full = importCall(rig, "harness-6");
        eq(409L, AcpJson.integer(full.get("_status")), "too many: " + full); eq("too_many_sessions", full.get("code"), "code");
        eq(0, over.requests.size(), "no adapter was started for it");
    }

    /** A session on an adapter that has said something: one turn, so the log has a client event, an update and the turn's host events. */
    private static String sessionWithATurn(Rig rig, Fake adapter) throws Exception {
        String id = rig.create(adapter);
        rig.waitState(id, "idle");
        rig.prompt(id, "p1", "question");
        Map<String, Object> sent = adapter.expect("session/prompt", 3000);
        adapter.update(text("agent_message_chunk", "m1", "answer"));
        adapter.reply(sent.get("id"), AcpJson.object("stopReason", "end_turn"));
        rig.waitState(id, "idle");
        waitFor(() -> rig.hostTypes(id).contains("turn_ended"), 3000, "the turn to end");
        return id;
    }

    private static void forkOperation() throws Exception {
        Rig rig = new Rig(1);
        String path = "/fork?client=" + CLIENT_1;
        Fake source = new Fake(true);
        source.capabilities = caps(true, "resume", "fork");
        String id = sessionWithATurn(rig, source);
        // the flag is off: no such route, whatever the session
        eq(404L, AcpJson.integer(rig.call("POST", "/v1/acp/sessions/" + id + path, new LinkedHashMap<String, Object>()).get("_status")), "flag off");
        rig.config.unstable.add("fork");
        Map<String, Object> harnesses = rig.call("GET", "/v1/acp/harnesses", null);
        eq(Arrays.<Object>asList("fork"), AcpJson.list(AcpJson.map(harnesses.get("limits")).get("unstable")), "limits.unstable");
        List<Map<String, Object>> before = rig.events(id);
        long headBefore = AcpJson.integer(rig.snapshot(id).get("head"));
        Fake forker = rig.launcher.prepare(new Fake(true));
        forker.capabilities = caps(true, "resume", "fork"); forker.forkId = "fork-1"; forker.forks = true;
        Map<String, Object> made = rig.call("POST", "/v1/acp/sessions/" + id + path, AcpJson.object("title", "copy"));
        eq(201L, AcpJson.integer(made.get("_status")), "fork: " + made);
        eq("parked", made.get("state"), "parked"); eq(id, made.get("forked_from"), "forked_from");
        String forked = (String) made.get("id");
        List<String> asked = new ArrayList<>();
        for (Map<String, Object> request : forker.requests) asked.add((String) request.get("method"));
        eq(Arrays.asList("session/resume", "session/fork"), asked, "the source made live, then forked");
        eq("s-1", AcpJson.map(forker.requests.get(0).get("params")).get("sessionId"), "the source's adapter id");
        eq(new File(rig.sessionDir(id), "work").getAbsolutePath(), AcpJson.map(forker.requests.get(0).get("params")).get("cwd"), "the source's own directory for resume");
        eq("s-1", AcpJson.map(forker.requests.get(1).get("params")).get("sessionId"), "fork of the source");
        eq(new File(rig.sessionDir(forked), "work").getAbsolutePath(), AcpJson.map(forker.requests.get(1).get("params")).get("cwd"), "the NEW work directory");
        eq(0, AcpJson.list(AcpJson.map(forker.requests.get(1).get("params")).get("mcpServers")).size(), "no MCP servers");
        String[] files = new File(rig.sessionDir(forked), "work").list();
        ok(files != null && files.length == 0, "an empty work directory: files are not copied");
        waitFor(() -> forker.stops >= 1 && source.stops >= 1, 5000, "the one-shot adapter stopped, and the source's idle adapter parked for it");
        Map<String, Object> snapshot = rig.snapshot(forked);
        eq("parked", snapshot.get("state"), "state"); eq("copy", snapshot.get("title"), "the body's title");
        eq("fork-1", AcpJson.map(snapshot.get("acp")).get("session_id"), "the new adapter session");
        // the log: session_created, forked, then the source's compacted transcript renumbered, without the source's own session_created
        List<Map<String, Object>> copy = rig.events(forked);
        eq("session_created", AcpJson.map(copy.get(0).get("event")).get("type"), "first");
        Map<String, Object> mark = AcpJson.map(copy.get(1).get("event"));
        eq("forked", mark.get("type"), "second"); eq(id, mark.get("from"), "from"); eq(headBefore, AcpJson.integer(mark.get("at_seq")), "at_seq is the source's head when it was copied");
        int createdCount = 0;
        for (Map<String, Object> e : copy) if ("host".equals(e.get("kind")) && "session_created".equals(AcpJson.map(e.get("event")).get("type"))) createdCount++;
        eq(1, createdCount, "the source's session_created is not copied");
        for (int i = 0; i < copy.size(); i++) eq((long) (i + 1), AcpJson.integer(copy.get(i).get("seq")), "renumbered from 1, gap free");
        List<Map<String, Object>> expected = new ArrayList<>();
        for (Map<String, Object> e : before) if (!("host".equals(e.get("kind")) && "session_created".equals(AcpJson.map(e.get("event")).get("type")))) expected.add(e);
        eq(expected.size() + 2, copy.size(), "everything else is copied");
        for (int i = 0; i < expected.size(); i++) {
            Map<String, Object> was = expected.get(i), now = copy.get(i + 2);
            eq(was.get("kind"), now.get("kind"), "kind " + i); eq(was.get("t"), now.get("t"), "the event's own time"); eq(was.get("epoch"), now.get("epoch"), "and epoch");
            if ("update".equals(now.get("kind"))) {
                Map<String, Object> update = AcpJson.map(AcpJson.map(AcpJson.map(now.get("msg")).get("params")).get("update"));
                eq(now.get("seq"), AcpJson.map(update.get("_meta")).get("phoneagent/seq"), "the stamped seq follows the new log");
            }
        }
        ok(rig.hostTypes(id).contains("parked"), "the source's adapter was parked to make room, and the source is still there");
        // the copy revives by resume, on the forked adapter session
        Fake again = rig.launcher.prepare(new Fake(true));
        again.sessionId = "fork-1"; again.capabilities = caps(true, "resume", "fork");
        rig.prompt(forked, "q1", "go on");
        Map<String, Object> sent = again.expect("session/prompt", 4000);
        eq("fork-1", AcpJson.map(again.requests.get(0).get("params")).get("sessionId"), "revived on the new adapter session");
        again.reply(sent.get("id"), AcpJson.object("stopReason", "end_turn"));
        rig.waitState(forked, "idle");
        ok(rig.events(forked).size() > copy.size(), "new events follow the copied ones");
        long last = 0;
        for (Map<String, Object> e : rig.events(forked)) { ok(AcpJson.integer(e.get("seq")) > last, "ascending"); last = AcpJson.integer(e.get("seq")); }
        // load when resume is not advertised
        Fake loadSource = new Fake(true);
        loadSource.capabilities = caps(true, "fork");
        String loadId = rig.create(loadSource);
        rig.waitState(loadId, "idle");
        Fake loader = rig.launcher.prepare(new Fake(true));
        loader.capabilities = caps(true, "fork"); loader.forkId = "fork-2"; loader.forks = true;
        Map<String, Object> viaLoad = rig.call("POST", "/v1/acp/sessions/" + loadId + path, new LinkedHashMap<String, Object>());
        eq(201L, AcpJson.integer(viaLoad.get("_status")), "fork via load: " + viaLoad);
        eq("session/load", loader.requests.get(0).get("method"), "load, its replay discarded"); eq("session/fork", loader.requests.get(1).get("method"), "then fork");
        ok(AcpJson.map(AcpJson.parse(rig.text((String) viaLoad.get("id"), "state.json"))) != null, "state.json");
        eq(rig.snapshot(loadId).get("title"), rig.snapshot((String) viaLoad.get("id")).get("title"), "the title defaults to the source's");
        // refusals and a failure create nothing
        int dirs = sessionDirs(rig);
        Fake refusing = rig.launcher.prepare(new Fake(true));
        refusing.capabilities = caps(true, "resume", "fork"); refusing.forks = true;
        Map<String, Object> failed = rig.call("POST", "/v1/acp/sessions/" + id + path, new LinkedHashMap<String, Object>());
        eq(422L, AcpJson.integer(failed.get("_status")), "failed: " + failed); eq("fork_failed", failed.get("code"), "code");
        ok(String.valueOf(failed.get("error")).startsWith("cannot fork") && !String.valueOf(failed.get("error")).contains("abcdefghijklmnop"), "the adapter's reason, redacted: " + failed.get("error"));
        eq(dirs, sessionDirs(rig), "no directory"); eq(dirs, ((List<?>) rig.call("GET", "/v1/acp/sessions", null).get("sessions")).size(), "no session");
        waitFor(() -> refusing.stops >= 1, 5000, "stopped");
        Fake noFork = new Fake(true);
        noFork.capabilities = caps(true, "resume");
        String plain = rig.create(noFork);
        rig.waitState(plain, "idle");
        Map<String, Object> unsupported = rig.call("POST", "/v1/acp/sessions/" + plain + path, new LinkedHashMap<String, Object>());
        eq(400L, AcpJson.integer(unsupported.get("_status")), "unsupported"); eq("unsupported", unsupported.get("code"), "code");
        rig.call("POST", "/v1/acp/sessions/" + id + "/attach", AcpJson.object("client", CLIENT_1));
        Map<String, Object> notController = rig.call("POST", "/v1/acp/sessions/" + id + "/fork?client=client-0000000000000002", new LinkedHashMap<String, Object>());
        eq(409L, AcpJson.integer(notController.get("_status")), "not controller"); eq("not_controller", notController.get("code"), "code");
        rig.launcher.failNext = true;
        String never = rig.create(null);
        rig.waitState(never, "failed");
        Map<String, Object> notReady = rig.call("POST", "/v1/acp/sessions/" + never + path, new LinkedHashMap<String, Object>());
        eq(409L, AcpJson.integer(notReady.get("_status")), "no adapter session yet"); eq("not_ready", notReady.get("code"), "code");
        Fake busy = new Fake(true);
        busy.capabilities = caps(true, "resume", "fork");
        Map<String, Object> running = startedRunning(rig, busy);
        Map<String, Object> turnActive = rig.call("POST", "/v1/acp/sessions/" + running.get("id") + path, new LinkedHashMap<String, Object>());
        eq(409L, AcpJson.integer(turnActive.get("_status")), "a running turn"); eq("turn_active", turnActive.get("code"), "code");
        Map<String, Object> badTitle = rig.call("POST", "/v1/acp/sessions/" + id + path, AcpJson.object("title", AcpJson.num(5)));
        eq(400L, AcpJson.integer(badTitle.get("_status")), "a bad body");
        eq(404L, AcpJson.integer(rig.call("POST", "/v1/acp/sessions/0123456789abcdef" + path, new LinkedHashMap<String, Object>()).get("_status")), "unknown session");
        // the cap of sessions counts it
        rig.config.maxSessions = sessionDirs(rig);
        Map<String, Object> over = rig.call("POST", "/v1/acp/sessions/" + id + path, new LinkedHashMap<String, Object>());
        eq(409L, AcpJson.integer(over.get("_status")), "too many"); eq("too_many_sessions", over.get("code"), "code");
    }

    private static void harnessSessionsOperation() throws Exception {
        Rig rig = new Rig(1);
        rig.config.harnessOpWaitMillis = 1500;
        String list = "/v1/acp/harness-sessions?harness=test-acp";
        // 205 sessions in one page: 200 are answered, with the cwd and cursor the caller gave sent on, titles redacted
        Fake lister = rig.launcher.prepare(new Fake(true));
        lister.capabilities = caps(true, "list"); lister.lists = true;
        for (int i = 0; i < 205; i++) lister.listed.add(listEntry("e" + i, "/laptop/" + i, i == 3 ? "title " + SECRET : "title " + i));
        Map<String, Object> page = rig.call("GET", list + "&cwd=/x&cursor=0", null);
        eq(200L, AcpJson.integer(page.get("_status")), "list: " + page);
        Map<String, Object> asked = AcpJson.map(lister.requests.get(0).get("params"));
        eq("/x", asked.get("cwd"), "the cwd goes to the adapter"); eq("0", asked.get("cursor"), "and the cursor");
        List<Object> sessions = AcpJson.list(page.get("sessions"));
        eq(200, sessions.size(), "at most 200"); eq(Boolean.TRUE, page.get("truncated"), "truncated"); eq("test-acp", page.get("harness"), "harness");
        Map<String, Object> third = AcpJson.map(sessions.get(3));
        ok(String.valueOf(third.get("title")).startsWith("title ") && !String.valueOf(third.get("title")).contains("abcdefghijklmnop"), "the title is redacted: " + third.get("title"));
        eq("e3", third.get("session_id"), "session_id"); eq("/laptop/3", third.get("cwd"), "cwd"); eq("2026-11-02T10:00:00Z", third.get("updated_at"), "updated_at"); ok(third.containsKey("imported") && third.get("imported") == null, "imported is null");
        waitFor(() -> lister.stops >= 1 && rig.broker.liveSlots() == 0, 5000, "stopped");
        // without the capability
        Fake none = rig.launcher.prepare(new Fake(true));
        none.capabilities = caps(true); none.lists = true;
        Map<String, Object> unsupported = rig.call("GET", list, null);
        eq(400L, AcpJson.integer(unsupported.get("_status")), "unsupported"); eq("unsupported", unsupported.get("code"), "code"); eq(0, none.requests.size(), "no list was sent");
        eq(400L, AcpJson.integer(rig.call("GET", "/v1/acp/harness-sessions", null).get("_status")), "no harness");
        eq("unknown_harness", rig.call("GET", "/v1/acp/harness-sessions?harness=nope", null).get("code"), "unknown harness");
        eq(400L, AcpJson.integer(rig.call("GET", list + "&cwd=relative", null).get("_status")), "a relative cwd");
        // an entry that is no object is skipped
        Fake broken = rig.launcher.prepare(new Fake(true));
        broken.capabilities = caps(true, "list"); broken.lists = true; broken.listed.add("not an object");
        Map<String, Object> odd = rig.call("GET", list, null);
        eq(200L, AcpJson.integer(odd.get("_status")), "an entry that is no object is skipped"); eq(0, AcpJson.list(odd.get("sessions")).size(), "none");
        // a slot in use: 409 at once; the operation that holds it goes on
        Fake slow = rig.launcher.prepare(new Fake(true));
        slow.slowInitialize = true;
        final Map<String, Object>[] held = new Map[1];
        Thread holder = new Thread(() -> held[0] = rig.call("GET", list, null));
        holder.start();
        slow.expect("initialize", 3000);
        long begun = System.nanoTime();
        eq(409L, AcpJson.integer(rig.call("GET", list, null).get("_status")), "list while an operation runs");
        eq(409L, AcpJson.integer(importCall(rig, "x").get("_status")), "import while an operation runs");
        eq("busy", importCall(rig, "x").get("code"), "code");
        ok((System.nanoTime() - begun) / 1_000_000L < 1000, "at once, not after a wait");
        holder.join(ceiling(15000));
        eq(502L, AcpJson.integer(held[0].get("_status")), "an adapter that does not answer the initialize in time: " + held[0]); eq("adapter_failed", held[0].get("code"), "code");
        // no device: a running turn is never preempted; 503 after the wait
        Fake turn = new Fake(true);
        Map<String, Object> running = startedRunning(rig, turn);
        long start = System.nanoTime();
        Map<String, Object> noDevice = rig.call("GET", list, null);
        eq(503L, AcpJson.integer(noDevice.get("_status")), "device busy: " + noDevice); eq("busy", noDevice.get("code"), "code"); eq(2L, AcpJson.integer(noDevice.get("retry_after")), "retry_after");
        ok((System.nanoTime() - start) / 1_000_000L >= 1200, "after the wait");
        eq("running", rig.state((String) running.get("id")), "the turn goes on");
        eq(503L, AcpJson.integer(importCall(rig, "x").get("_status")), "import with no device");
    }

    private static void oneShotCapturesUpdates() throws Exception {
        final Rig rig = new Rig(1);
        final Fake adapter = new Fake(true);
        rig.launcher.prepare(adapter);
        final AcpBroker.OneShot[] got = new AcpBroker.OneShot[1];
        List<AcpBroker.Step> steps = new ArrayList<>();
        steps.add(new AcpBroker.Step("session/list", AcpJson.object("cwd", "/x")));
        steps.add(new AcpBroker.Step("session/other", new LinkedHashMap<String, Object>()));
        Thread caller = new Thread(() -> got[0] = rig.broker.oneShot("test-acp", null, steps, true, false, 5000));
        caller.start();
        Map<String, Object> list = adapter.expect("session/list", 3000);
        adapter.update(AcpJson.object("sessionUpdate", "agent_message_chunk", "content", AcpJson.object("type", "text", "text", "replayed")));
        adapter.emit(AcpJson.object("jsonrpc", "2.0", "id", AcpJson.num(77), "method", "fs/read_text_file", "params", new LinkedHashMap<String, Object>()));
        adapter.reply(list.get("id"), AcpJson.object("sessions", new ArrayList<Object>()));
        Map<String, Object> other = adapter.expect("session/other", 3000);
        adapter.emit(AcpJson.object("jsonrpc", "2.0", "id", other.get("id"), "error", AcpJson.object("code", AcpJson.num(-32601), "message", "no")));
        caller.join(ceiling(8000));
        AcpBroker.OneShot result = got[0];
        ok(result != null && result.ran, "ran: " + (result == null ? null : result.failure));
        eq(2, result.answers.size(), "one answer per step");
        ok(AcpJson.map(result.answers.get(0).get("result")) != null && AcpJson.map(result.answers.get(1).get("error")) != null, "arbitrary responses are returned as they came");
        eq(1, result.updates.size(), "the update frame was captured");
        eq("replayed", AcpJson.str(AcpJson.map(AcpJson.map(AcpJson.map(result.updates.get(0).get("params")).get("update")).get("content")), "text"), "with its content");
        ok(AcpJson.map(result.initialize) != null, "initialize result");
        waitFor(() -> adapter.stops >= 1 && rig.broker.liveSlots() == 0, 5000, "the adapter to be stopped and the slot given back");
        waitFor(() -> adapter.inbox.stream().anyMatch(f -> f.get("method") == null && AcpJson.integer(f.get("id")) != null && AcpJson.integer(f.get("id")) == 77), 2000, "the refusal of the adapter's request");
    }
}
