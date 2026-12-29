package com.vokativ.phoneagent.authlab;

import static com.vokativ.phoneagent.authlab.AcpCoreCheck.ceiling;
import static com.vokativ.phoneagent.authlab.AcpCoreCheck.closeCall;
import static com.vokativ.phoneagent.authlab.AcpCoreCheck.deleteCall;
import static com.vokativ.phoneagent.authlab.AcpCoreCheck.eq;
import static com.vokativ.phoneagent.authlab.AcpCoreCheck.hostEvents;
import static com.vokativ.phoneagent.authlab.AcpCoreCheck.ok;
import static com.vokativ.phoneagent.authlab.AcpCoreCheck.promptFrame;
import static com.vokativ.phoneagent.authlab.AcpCoreCheck.responsesTo;
import static com.vokativ.phoneagent.authlab.AcpCoreCheck.setMode;
import static com.vokativ.phoneagent.authlab.AcpCoreCheck.status;
import static com.vokativ.phoneagent.authlab.AcpCoreCheck.waitFor;

import com.vokativ.phoneagent.authlab.AcpCoreCheck.Fake;
import com.vokativ.phoneagent.authlab.AcpCoreCheck.Rig;
import java.io.File;
import java.nio.charset.StandardCharsets;
import java.nio.file.Files;
import java.util.ArrayList;
import java.util.Arrays;
import java.util.HashMap;
import java.util.HashSet;
import java.util.LinkedHashMap;
import java.util.List;
import java.util.Map;
import java.util.Random;
import java.util.Set;
import java.util.concurrent.CountDownLatch;
import java.util.concurrent.TimeUnit;
import java.util.concurrent.atomic.AtomicBoolean;
import java.util.concurrent.atomic.AtomicInteger;
import java.util.concurrent.atomic.AtomicLong;
import java.util.concurrent.atomic.AtomicReference;

/**
 * The lifecycle object of docs/ACP.md 9.7 (AcpLifecycle) against the interleavings of the review (A-F01 to A-F04, A-F08, A-F09, B-04, B-05, B-10),
 * one deterministic test per interleaving, held with the lifecycle's hooks and the launcher's latches; and one seeded random run that drives the
 * public broker API (start, prompt, settings, cancel, close, delete, adapter exit, stop failure then success, restart, shutdown) and checks the
 * invariants of the table after every step and at the end.
 *
 *     java -cp CLASSES com.vokativ.phoneagent.authlab.AcpLifecycleCheck
 *
 * Prints "PASS name" or "FAIL name<TAB>why" per check and "ALL PASS" last. Not shipped.
 */
public final class AcpLifecycleCheck {
    private static int failed;

    interface Check { void run() throws Exception; }

    public static void main(String[] args) throws Exception {
        AcpRulesFile.load();
        check("lifecycle: a delete past the wait during a launch is refused, releases nothing and the late result is stopped under the reservation (A-F01)", AcpLifecycleCheck::deleteDuringLaunchPastTheWait);
        check("lifecycle: shutdown during a launch waits for it, reaps its adapter and closes the log after (A-F01)", AcpLifecycleCheck::shutdownDuringLaunch);
        check("lifecycle: an old starter's late report cannot touch the replacement epoch (A-F02)", AcpLifecycleCheck::abortedStarterVersusReplacement);
        check("lifecycle: a persisted quarantine stays until the startup containment confirms; survivors and an error keep it and the retry timer runs (A-F03)", AcpLifecycleCheck::persistedQuarantine);
        check("lifecycle: a refused delete has answered the prompt, the settings and the pending request once, before its stop (A-F04, B-05)", AcpLifecycleCheck::refusedDeleteAnswersOnce);
        check("lifecycle: a starting adapter that exits with an unconfirmed stop never shows its slot or gate free (B-04)", AcpLifecycleCheck::startingAdapterExitsUnconfirmed);
        check("lifecycle: a retry that completes after shutdown began starts nothing (B-10)", AcpLifecycleCheck::retryAfterShutdown);
        check("lifecycle: the stderr pump of an epoch is joined before the next epoch starts (A-F08)", AcpLifecycleCheck::stderrPumpJoined);
        check("lifecycle: a response-only crash window keeps the host's stop reason (A-F09)", AcpLifecycleCheck::responseOnlyRecovery);
        check("lifecycle: shutdown during a turn answers it once, as a restart would, and a restart adds nothing", AcpLifecycleCheck::shutdownEndsTheTurnLikeARestart);
        check("lifecycle: a dispatcher that lost the race keeps the other's gate during running and requires_action (R2-APP-01)", AcpLifecycleCheck::supersededDispatcherKeepsTheGate);
        check("lifecycle: a delayed handshake success of a retired epoch publishes nothing over its replacement (R2-APP-02)", AcpLifecycleCheck::delayedHandshakeSuccess);
        check("lifecycle: a prompt accepted while a launch failure is published is answered at once and the session stays usable (R2-APP-03)", AcpLifecycleCheck::launchFailureWindow);
        check("lifecycle: a stop that fails during shutdown, or ends after its bounded wait, is quarantined on disk (R2-APP-04)", AcpLifecycleCheck::shutdownPersistsQuarantine);
        check("lifecycle: awaitRetired waits past shutdownWaitMillis for delayed launches/stops and fences late exits before same-process restart (PR #233)", AcpLifecycleCheck::shutdownAwaitRetiredForSameProcessRestart);
        check("lifecycle: a failed start sweep quarantines every session that could have owned a process (R2-APP-04)", AcpLifecycleCheck::failedSweepQuarantinesLiveSessions);
        check("lifecycle: shutdown closes create, registration and launch for good (R2-APP-05)", AcpLifecycleCheck::shutdownClosesAdmission);
        check("lifecycle: a probe whose stop is unconfirmed keeps its slot and gate until a retry confirms (R2-APP-06)", AcpLifecycleCheck::probeFailedStop);
        check("lifecycle: shutdown during a probe stops it and releases its reservation (R2-APP-06)", AcpLifecycleCheck::shutdownDuringProbe);
        check("lifecycle: an old stderr pump held inside its write cannot touch the next epoch's adapter.log (R2-APP-08)", AcpLifecycleCheck::delayedStderrPump);
        check("lifecycle: reads and capability probes never park a user's idle session", AcpLifecycleCheck::readsAndProbesLeaveIdleSessionsAlone);
        check("lifecycle: a launch failure of epoch 1 published late cannot drain or fail the replacement (APP-FIX-01)", AcpLifecycleCheck::staleLaunchFailureCannotTouchReplacement);
        check("lifecycle: stale completions of every kind change nothing in the current epoch (cycle 3 fence)", AcpLifecycleCheck::staleCompletionsOfEveryKindChangeNothing);
        check("lifecycle: a retired starter's setup write cannot clear the replacement's reporting flag (APP-FIX-02)", AcpLifecycleCheck::setupWriteOfARetiredStarter);
        check("lifecycle: a crash between the write-ahead record and a launch, or after it, keeps the host quarantined until containment (APP-FIX-03)", AcpLifecycleCheck::crashBetweenWriteAheadAndEffects);
        check("lifecycle: a crash with a stop in flight and the session saved parked keeps the barrier (APP-FIX-03)", AcpLifecycleCheck::crashWithStopInFlight);
        check("lifecycle: a probe's unconfirmed stop survives a restart as a barrier, with no session at all (APP-FIX-04)", AcpLifecycleCheck::probeQuarantineSurvivesARestart);
        check("lifecycle: the report of a failed stop cannot fail a replacement, though both operations are of one epoch (APP-C3-01)", AcpLifecycleCheck::failedStopPublicationCannotFailReplacement);
        check("lifecycle: an old launch that created nothing clears its record before the lifecycle is gone and cannot clear a replacement's (APP-C3-02)", AcpLifecycleCheck::staleEmptyLaunchCannotClearReplacementRecord);
        check("lifecycle: a failed sweep that nothing explains (no sessions, no probe records) still holds the device (APP-C3-03)", AcpLifecycleCheck::zeroSessionRestartKeepsTheBarrier);
        check("lifecycle: damaged or missing session metadata and any record that is not exactly version 1 fail closed (APP-C3-04)", AcpLifecycleCheck::damagedMetadataAndRecordsFailClosed);
        check("lifecycle: the reservation is held until the clear is durable; a failed clear stays quarantined and answers what is open (APP-C3-05)", AcpLifecycleCheck::reservationHeldUntilTheClearIsDurable);
        check("lifecycle: random interleavings keep the invariants (24 seeds)", AcpLifecycleCheck::randomInterleavings);
        AcpCoreCheck.cleanUp(); // the brokers of every rig stop and the run's temporary root goes (also on any other exit: AcpCoreCheck's shutdown hook)
        System.out.println(failed == 0 ? "ALL PASS" : failed + " FAILED");
        System.exit(failed == 0 ? 0 : 1);
    }

    private static void check(String name, Check body) {
        AcpCoreCheck.beginHolds();
        Throwable error = null;
        try {
            body.run();
        } catch (Throwable thrown) {
            error = thrown;
        }
        String lapsed = AcpCoreCheck.endHolds();
        if (error == null && lapsed == null) {
            System.out.println("PASS " + name);
            return;
        }
        failed++;
        StringBuilder text = new StringBuilder(error == null ? "" : String.valueOf(error));
        if (error != null) for (StackTraceElement at : error.getStackTrace()) if (at.getClassName().contains("AcpLifecycleCheck")) { text.append(" at ").append(at.getMethodName()).append(':').append(at.getLineNumber()); break; }
        if (lapsed != null) text.append(error == null ? "" : "; ").append(lapsed);
        System.out.println("FAIL " + name + "\t" + text);
    }

    // --- helpers -------------------------------------------------------------------------------------------------------------

    private static Map<String, Object> permissionRequest(int id) {
        return AcpJson.object("jsonrpc", "2.0", "id", AcpJson.num(id), "method", "session/request_permission", "params",
            AcpJson.object("sessionId", "s-1", "toolCall", AcpJson.object("toolCallId", "t"), "options", Arrays.<Object>asList(AcpJson.object("optionId", "ok", "name", "ok", "kind", "allow_once"))));
    }

    private static Map<String, Object> setOption(String rpcId, String configId, String value) {
        return AcpJson.object("jsonrpc", "2.0", "id", rpcId, "method", "session/set_config_option", "params", AcpJson.object("configId", configId, "value", value));
    }

    /** A holding gate of the code under test: held until the test releases it; a hold that lapses (timeout, interrupt) fails the check (AcpCoreCheck.hold). */
    private static void await(CountDownLatch latch) {
        AcpCoreCheck.hold(latch, "a hook's holding gate");
    }

    private static Map<String, Object> turnEnded(Rig rig, String id) {
        List<Map<String, Object>> ended = hostEvents(rig, id, "turn_ended");
        eq(1, ended.size(), "one turn_ended: " + ended);
        return ended.get(0);
    }

    // --- A-F01 ---------------------------------------------------------------------------------------------------------------

    private static void deleteDuringLaunchPastTheWait() throws Exception {
        final Rig rig = new Rig(1);
        rig.config.deleteWaitMillis = 600; // the bound of the delete's wait (60 s in the app), in real time
        Fake adapter = new Fake(true);
        rig.launcher.prepare(adapter);
        rig.launcher.startEntered = new CountDownLatch(1);
        rig.launcher.startLatch = new CountDownLatch(1);
        final AtomicReference<String> sessionId = new AtomicReference<>();
        final AtomicBoolean reservedAtStop = new AtomicBoolean();
        rig.broker.hooks = new AcpLifecycle.Hooks() {
            @Override void stopStarted(int epoch) { reservedAtStop.set(rig.gate.holds(sessionId.get()) && rig.broker.liveSlots() == 1); }
        };
        Map<String, Object> made = rig.call("POST", "/v1/acp/sessions", AcpJson.object("harness", "test-acp"));
        eq(201L, status(made), "create");
        final String id = (String) made.get("id");
        sessionId.set(id);
        ok(rig.launcher.startEntered.await(ceiling(5000), TimeUnit.MILLISECONDS), "the launcher has the process and has not returned it");
        ok(!rig.gate.tryAcquire("job-0000000000000000", "codex"), "a job cannot take the device while the launch is in flight");

        Map<String, Object> refused = deleteCall(rig, id);
        ok(status(refused) == 409 && "not_stopped".equals(refused.get("code")), "a delete that cannot reach gone in time is refused: " + refused);
        ok(rig.sessionDir(id).exists(), "no file was removed");
        ok(rig.gate.holds(id) && rig.broker.liveSlots() == 1, "the reservation was not released: " + rig.gate.calls);
        String other = rig.create(null);
        Thread.sleep(300);
        eq("queued", rig.state(other), "another session is not admitted behind the launch in flight");
        eq(1, rig.launcher.started.size(), "no second adapter");

        rig.launcher.startLatch.countDown(); // the launcher returns: the result is stopped, never published
        waitFor(() -> adapter.stops == 1, 5000, "the late result to be stopped");
        waitFor(() -> !rig.gate.holds(id), 5000, "the reservation to go with the stop");
        ok(reservedAtStop.get(), "the old adapter was stopped while its slot and gate were still reserved (its sweep cannot hit the next owner)");
        ok(!rig.hostTypes(id).contains("adapter_started"), "the late result was never published: " + rig.hostTypes(id));
        rig.waitState(other, "idle"); // the device is free once it is gone, and the other session starts
        eq(200L, status(deleteCall(rig, id)), "a delete of a session that is gone succeeds");
        eq(1, adapter.stops, "one stop in all");
        ok(!rig.sessionDir(id).exists(), "files gone after gone");
    }

    private static void shutdownDuringLaunch() throws Exception {
        final Rig rig = new Rig(1);
        Fake adapter = new Fake(true);
        rig.launcher.prepare(adapter);
        rig.launcher.startEntered = new CountDownLatch(1);
        rig.launcher.startLatch = new CountDownLatch(1);
        Map<String, Object> made = rig.call("POST", "/v1/acp/sessions", AcpJson.object("harness", "test-acp"));
        final String id = (String) made.get("id");
        ok(rig.launcher.startEntered.await(ceiling(5000), TimeUnit.MILLISECONDS), "the launcher has the process");
        Thread stopper = new Thread(new Runnable() { @Override public void run() { rig.broker.stop(); } });
        stopper.start();
        Thread.sleep(400);
        ok(stopper.isAlive(), "shutdown waits for the launch in flight");
        eq(0, adapter.stops, "nothing to stop yet");
        rig.launcher.startLatch.countDown();
        stopper.join(ceiling(10_000));
        ok(!stopper.isAlive(), "shutdown finished");
        eq(1, adapter.stops, "the adapter the launch returned was stopped");
        ok(!adapter.alive, "it is not alive");
        eq(1, rig.launcher.started.size(), "no second launch");
        ok(!rig.gate.holds(id) && rig.broker.liveSlots() == 0, "the reservation is released: " + rig.gate.calls);
        Rig after = new Rig(rig);
        eq("parked", after.state(id), "a restart finds a clean session");
        ok(!after.hostTypes(id).contains("adapter_started") && !after.hostTypes(id).contains("session_ready"), "nothing was published for the late result: " + after.hostTypes(id));
    }

    // --- A-F02 ---------------------------------------------------------------------------------------------------------------

    private static void abortedStarterVersusReplacement() throws Exception {
        final Rig rig = new Rig(1);
        final Fake first = new Fake(true);
        first.slowInitialize = true; // initialize is never answered: the handshake of epoch 1 waits
        final CountDownLatch entered = new CountDownLatch(1), release = new CountDownLatch(1);
        rig.broker.hooks = new AcpLifecycle.Hooks() {
            @Override void starterReport(int epoch) { if (epoch == 1) { entered.countDown(); await(release); } }
        };
        String id = rig.create(first);
        first.expect("initialize", 3000);
        eq(200L, status(closeCall(rig, id)), "close while the adapter starts");
        ok(entered.await(ceiling(5000), TimeUnit.MILLISECONDS), "the old starter has its failure to report and is held");
        waitFor(() -> first.stops == 1, 5000, "epoch 1 to be stopped");
        rig.waitState(id, "parked");
        Fake second = new Fake(true);
        rig.launcher.prepare(second);
        rig.prompt(id, "p1", "again"); // epoch 2 starts and publishes while the old starter is still held
        Map<String, Object> frame = second.expect("session/prompt", 8000);
        rig.waitState(id, "running");
        release.countDown();
        Thread.sleep(500); // the old starter reports now
        eq(0, second.stops, "the replacement adapter was not retired by the old starter");
        ok(second.alive, "it is alive");
        eq("running", rig.state(id), "and the session still runs its prompt");
        second.reply(frame.get("id"), AcpJson.object("stopReason", "end_turn"));
        rig.waitState(id, "idle");
        eq(1, responsesTo(rig, id, "p1").size(), "the prompt was answered once, by the replacement");
        eq(2L, AcpJson.integer(rig.snapshot(id).get("epoch")), "epoch 2");
    }

    // --- A-F03 ---------------------------------------------------------------------------------------------------------------

    private static void persistedQuarantine() throws Exception {
        Rig first = new Rig(1);
        Fake adapter = new Fake(true);
        adapter.survivors.add(4242);
        String id = first.create(adapter);
        first.waitState(id, "idle");
        closeCall(first, id);
        first.waitState(id, "failed");
        first.broker.stop();
        File stateFile = new File(first.sessionDir(id), "state.json");
        byte[] saved = Files.readAllBytes(stateFile.toPath());
        ok(new String(saved, StandardCharsets.UTF_8).contains("\"not_stopped\""), "failed/not_stopped is on disk");

        // The start sweep found survivors; then it errors; then it confirms.
        final AtomicInteger sweeps = new AtomicInteger();
        final AtomicBoolean confirm = new AtomicBoolean(), throwing = new AtomicBoolean();
        AcpBroker.Containment containment = new AcpBroker.Containment() {
            @Override public boolean retry() {
                sweeps.incrementAndGet();
                if (throwing.get()) throw new IllegalStateException("the sweep failed");
                return confirm.get();
            }
        };
        Rig a = new Rig(first, false, containment);
        eq("failed", a.state(id), "still quarantined after a restart with survivors");
        eq("not_stopped", AcpJson.map(a.snapshot(id).get("error")).get("code"), "error code");
        ok(a.gate.holds(id) && a.broker.liveSlots() == 1, "it holds the slot and the gate: " + a.gate.calls);
        ok(a.broker.health(true).contains("uncontained_sessions"), "health lists it");
        Map<String, Object> refused = a.rpc(id, promptFrame("p1", "hi"));
        ok(status(refused) == 409 && "not_stopped".equals(refused.get("code")), "no prompt is admitted: " + refused);
        ok(!a.broker.yieldDevice(0), "no job or sign-in is admitted");
        String other = a.create(null);
        Thread.sleep(300);
        eq("queued", a.state(other), "no new adapter is admitted");
        eq(0, a.launcher.started.size(), "the launcher was not called");
        a.clock.addAndGet(30_000);
        Thread.sleep(150);
        eq(0, sweeps.get(), "the retry timer has not fired at 30 s");
        throwing.set(true); // the sweep errors
        a.clock.addAndGet(31_000);
        waitFor(() -> sweeps.get() == 1, 5000, "the retry timer (60 s)");
        Thread.sleep(150);
        eq("failed", a.state(id), "an error keeps the quarantine");
        ok(a.gate.holds(id), "and its reservation");
        throwing.set(false); // survivors again
        a.clock.addAndGet(60_100);
        waitFor(() -> sweeps.get() == 2, 5000, "the second retry");
        Thread.sleep(150);
        eq("failed", a.state(id), "survivors keep it");
        confirm.set(true);
        a.clock.addAndGet(60_100);
        a.waitState(id, "parked");
        ok(a.hostTypes(id).contains("contained"), "host event contained: " + a.hostTypes(id));
        ok(a.snapshot(id).get("error") == null, "the error is gone");
        waitFor(() -> !a.broker.health(true).contains("uncontained_sessions"), 3000, "health without it");
        waitFor(() -> !a.gate.holds(id), 3000, "the reservation is released");
        a.broker.deviceFreed();
        a.waitState(other, "idle"); // the device is free: the other session starts

        // The sweep confirmed at startup: the session is parked at once and takes prompts.
        a.broker.stop();
        Files.write(stateFile.toPath(), saved);
        Rig b = new Rig(a, true, AcpBroker.CONTAINED);
        eq("parked", b.state(id), "a confirmed start sweep clears it");
        eq(2, hostEvents(b, id, "contained").size(), "a second host event contained (the first was the retry's)");
        ok(!b.gate.holds(id) && b.broker.liveSlots() == 0, "nothing reserved");
    }

    // --- A-F04, B-05 ---------------------------------------------------------------------------------------------------------

    private static void refusedDeleteAnswersOnce() throws Exception {
        final Rig rig = new Rig(1);
        final Fake adapter = new Fake(true);
        adapter.withModel = true;
        adapter.survivors.add(31);
        final String id = rig.create(adapter);
        rig.waitState(id, "idle");
        rig.prompt(id, "p1", "go");
        adapter.expect("session/prompt", 3000);
        adapter.emit(permissionRequest(8));
        rig.waitState(id, "requires_action");
        eq(202L, status(rig.rpc(id, setMode("m1", "plan"))), "set_mode accepted");
        eq(202L, status(rig.rpc(id, setOption("c1", "model", "smart"))), "set_config_option accepted");
        adapter.expect("session/set_mode", 3000);
        adapter.expect("session/set_config_option", 3000);
        final AtomicInteger answeredAtStop = new AtomicInteger(-1);
        rig.broker.hooks = new AcpLifecycle.Hooks() {
            @Override void stopStarted(int epoch) {
                if (answeredAtStop.get() < 0) answeredAtStop.set(responsesTo(rig, id, "p1").size() + responsesTo(rig, id, "m1").size() + responsesTo(rig, id, "c1").size());
            }
        };
        Map<String, Object> refused = deleteCall(rig, id);
        ok(status(refused) == 409 && "not_stopped".equals(refused.get("code")), "the delete is refused: " + refused);
        ok(rig.sessionDir(id).exists(), "nothing was removed");
        eq(3, answeredAtStop.get(), "all three accepted requests were answered before the stop began");
        rig.waitState(id, "failed");
        checkAnsweredOnce(rig, id, "refused delete");
        eq(1, hostEvents(rig, id, "request_lost").size(), "the pending request is lost once");
        String state = new String(Files.readAllBytes(new File(rig.sessionDir(id), "state.json").toPath()), StandardCharsets.UTF_8);
        ok(state.contains("\"settings_pending\":[]") && state.contains("\"pending\":[]") && state.contains("\"turn\":null"), "nothing open is persisted: " + state.substring(0, Math.min(state.length(), 600)));
        ok(Boolean.TRUE.equals(rig.rpc(id, setMode("m1", "plan")).get("replayed")), "set_mode: the same id is a replay");
        ok(Boolean.TRUE.equals(rig.rpc(id, setOption("c1", "model", "smart")).get("replayed")), "set_config_option: the same id is a replay");

        adapter.survivors.clear(); // a later stop confirms
        closeCall(rig, id);
        rig.waitState(id, "parked");
        checkAnsweredOnce(rig, id, "after the retry");
        rig.broker.stop();
        Rig after = new Rig(rig);
        checkAnsweredOnce(after, id, "after a restart");
    }

    private static void checkAnsweredOnce(Rig rig, String id, String when) {
        eq(1, responsesTo(rig, id, "p1").size(), when + ": one response to the prompt");
        eq(1, responsesTo(rig, id, "m1").size(), when + ": one response to set_mode");
        eq(1, responsesTo(rig, id, "c1").size(), when + ": one response to set_config_option");
        Map<String, Object> settings = AcpJson.map(AcpJson.map(responsesTo(rig, id, "m1").get(0).get("msg")).get("error"));
        eq("the adapter ended before it answered", settings.get("message"), when + ": the settings answer");
        eq("cancelled", AcpJson.map(AcpJson.map(responsesTo(rig, id, "p1").get(0).get("msg")).get("result")).get("stopReason"), when + ": the prompt ended cancelled");
    }

    // --- B-04 ----------------------------------------------------------------------------------------------------------------

    private static void startingAdapterExitsUnconfirmed() throws Exception {
        final Rig rig = new Rig(1);
        final Fake adapter = new Fake(true);
        adapter.slowInitialize = true;
        adapter.survivors.add(9);
        final AtomicReference<String> sessionId = new AtomicReference<>();
        final CountDownLatch stopRan = new CountDownLatch(1), go = new CountDownLatch(1);
        final AtomicBoolean heldAtEnd = new AtomicBoolean();
        rig.broker.hooks = new AcpLifecycle.Hooks() {
            @Override void stopEnded(int epoch, boolean confirmed) {
                heldAtEnd.set(!confirmed && rig.gate.holds(sessionId.get()) && rig.broker.liveSlots() == 1);
                stopRan.countDown();
                await(go);
            }
        };
        final String id = rig.create(adapter);
        sessionId.set(id);
        adapter.expect("initialize", 3000);
        rig.waitState(id, "starting");
        final AtomicInteger lowest = new AtomicInteger(1);
        final AtomicBoolean sampling = new AtomicBoolean(true);
        Thread sampler = new Thread(new Runnable() { @Override public void run() {
            while (sampling.get()) { lowest.accumulateAndGet(rig.broker.liveSlots(), Math::min); if (!rig.gate.holds(id)) lowest.set(-1); }
        } });
        sampler.start();
        adapter.die(9); // exits during the start
        ok(stopRan.await(ceiling(5000), TimeUnit.MILLISECONDS), "the stop ran");
        ok(heldAtEnd.get(), "slot and gate are held while the stop is unconfirmed");
        go.countDown();
        waitFor(() -> "not_stopped".equals(AcpJson.map(rig.snapshot(id).get("error")) == null ? null : AcpJson.map(rig.snapshot(id).get("error")).get("code")), 5000, "the quarantine");
        Thread.sleep(100);
        sampling.set(false);
        sampler.join();
        eq(1, lowest.get(), "the slot and the gate were never visible free from the start to the quarantine");
        eq("not_stopped", AcpJson.map(rig.snapshot(id).get("error")).get("code"), "quarantined");
        ok(rig.gate.holds(id) && rig.broker.liveSlots() == 1, "still reserved");
        String other = rig.create(null);
        Thread.sleep(300);
        eq("queued", rig.state(other), "no other adapter");
        eq(1, rig.launcher.started.size(), "the launcher was not called again");
    }

    // --- B-10 ----------------------------------------------------------------------------------------------------------------

    private static void retryAfterShutdown() throws Exception {
        final Rig rig = new Rig(1);
        final Fake adapter = new Fake(true);
        adapter.survivors.add(5);
        String id = rig.create(adapter);
        rig.waitState(id, "idle");
        closeCall(rig, id);
        rig.waitState(id, "failed");
        String other = rig.create(null);
        Thread.sleep(300);
        eq("queued", rig.state(other), "the other session waits for the device");
        final CountDownLatch inStop = new CountDownLatch(1), release = new CountDownLatch(1);
        final AtomicInteger retries = new AtomicInteger();
        rig.broker.hooks = new AcpLifecycle.Hooks() {
            @Override void retryFired(int epoch) { retries.incrementAndGet(); }
            @Override void stopStarted(int epoch) { inStop.countDown(); await(release); }
        };
        rig.clock.addAndGet(60_100); // the retry timer elects a stop
        ok(inStop.await(ceiling(5000), TimeUnit.MILLISECONDS), "the retry's stop is running");
        eq(1, retries.get(), "one retry");
        Thread stopper = new Thread(new Runnable() { @Override public void run() { rig.broker.stop(); } });
        stopper.start();
        Thread.sleep(300);
        adapter.survivors.clear(); // the retry will confirm
        release.countDown();
        stopper.join(ceiling(10_000));
        ok(!stopper.isAlive(), "shutdown finished");
        eq(1, rig.launcher.started.size(), "the retry completed after shutdown began and the queued session started nothing");
        eq("queued", rig.broker.session(other).state(), "it is still queued");
    }

    // --- A-F08 ---------------------------------------------------------------------------------------------------------------

    private static void stderrPumpJoined() throws Exception {
        final Rig rig = new Rig(1);
        Fake first = new Fake(true);
        String id = rig.create(first);
        rig.waitState(id, "idle");
        final long cap = AcpBroker.ADAPTER_LOG_BYTES;
        StringBuilder line = new StringBuilder();
        for (int i = 0; i < 1023; i++) line.append('x');
        line.append('\n');
        StringBuilder chunk = new StringBuilder();
        for (int i = 0; i < 16; i++) chunk.append(line);
        for (int sent = 0; sent < (3 << 20); sent += chunk.length()) first.stderr.write(chunk.toString()); // more than the pump has read when the stop comes
        closeCall(rig, id);
        rig.waitState(id, "parked");
        Fake second = new Fake(true);
        rig.launcher.prepare(second);
        rig.prompt(id, "p1", "again");
        second.expect("session/prompt", 8000);
        final File old = new File(rig.sessionDir(id), "adapter.log.1"), current = new File(rig.sessionDir(id), "adapter.log");
        long oldLength = old.length();
        ok(oldLength > 0 && oldLength <= cap + 200, "epoch 1's file was rotated whole once its pump was done: " + oldLength);
        Thread.sleep(500);
        eq(oldLength, old.length(), "the old pump writes nothing after the next epoch started");
        ok(current.length() <= 200, "epoch 2's file holds only epoch 2's own bytes: " + current.length());
    }

    // --- A-F09 ---------------------------------------------------------------------------------------------------------------

    private static void responseOnlyRecovery() throws Exception {
        for (String how : new String[] {"adapter exited", "stalled", "cancelled"}) {
            Rig first = new Rig(1);
            Fake agent = new Fake(true);
            String id = first.create(agent);
            first.waitState(id, "idle");
            first.prompt(id, "p1", "hello");
            agent.expect("session/prompt", 3000);
            first.waitState(id, "running");
            File state = new File(first.sessionDir(id), "state.json");
            byte[] midTurn = Files.readAllBytes(state.toPath());
            String wantStop, wantCode;
            if (how.equals("adapter exited")) { agent.die(3); wantStop = "adapter_exited"; wantCode = null; }
            else if (how.equals("stalled")) {
                first.clock.addAndGet(20_100);
                waitFor(() -> first.hostTypes(id).contains("stalled"), 5000, "the stall");
                first.clock.addAndGet(5_100);
                wantStop = "adapter_stalled"; wantCode = "adapter_stalled";
            } else {
                eq(202L, status(first.rpc(id, AcpCoreCheck.cancelFrame())), "cancel");
                agent.expect("session/cancel", 3000);
                first.clock.addAndGet(5_100);
                wantStop = "cancelled"; wantCode = null;
            }
            first.waitState(id, "parked");
            Thread.sleep(200);
            first.broker.stop();
            File log = new File(first.sessionDir(id), "log.jsonl");
            String text = new String(Files.readAllBytes(log.toPath()), StandardCharsets.UTF_8);
            int last = text.lastIndexOf('\n', text.length() - 2);
            ok(text.substring(last + 1).contains("turn_ended"), how + ": the last event is turn_ended: " + text.substring(last + 1));
            Files.write(log.toPath(), text.substring(0, last + 1).getBytes(StandardCharsets.UTF_8)); // the crash window: the response is logged, turn_ended is not
            Files.write(state.toPath(), midTurn);
            Rig restarted = new Rig(first);
            eq("parked", restarted.state(id), how + ": parked");
            eq(1, responsesTo(restarted, id, "p1").size(), how + ": one response");
            Map<String, Object> ended = turnEnded(restarted, id);
            eq(wantStop, ended.get("stop_reason"), how + ": turn_ended stop_reason");
            Map<String, Object> error = AcpJson.map(ended.get("error"));
            eq(wantCode, error == null ? null : error.get("code"), how + ": turn_ended error code");
            Map<String, Object> lastTurn = AcpJson.map(restarted.snapshot(id).get("last_turn"));
            eq(wantStop, lastTurn.get("stop_reason"), how + ": last_turn stop_reason");
            eq(wantCode, lastTurn.get("error") == null ? null : AcpJson.map(lastTurn.get("error")).get("code"), how + ": last_turn error");
        }
    }

    private static void shutdownEndsTheTurnLikeARestart() throws Exception {
        Rig rig = new Rig(1);
        Fake agent = new Fake(true);
        String id = rig.create(agent);
        rig.waitState(id, "idle");
        rig.prompt(id, "p1", "hello");
        agent.expect("session/prompt", 3000);
        rig.waitState(id, "running");
        rig.broker.stop();
        eq(1, agent.stops, "the adapter was stopped");
        Rig after = new Rig(rig);
        eq("parked", after.state(id), "parked after the restart");
        eq(1, responsesTo(after, id, "p1").size(), "one response to the prompt");
        eq("host_restarted", turnEnded(after, id).get("stop_reason"), "the turn ended as a restart ends it");
        eq("host_restarted", AcpJson.map(after.snapshot(id).get("last_turn")).get("stop_reason"), "last_turn");
        after.broker.stop();
        eq(1, responsesTo(new Rig(after), id, "p1").size(), "a second restart answers nothing again");
    }

    // --- round 2 (R2-APP-01 to 06, 08) -------------------------------------------------------------------------------------------

    private static void supersededDispatcherKeepsTheGate() throws Exception {
        final Rig rig = new Rig(1);
        Fake adapter = new Fake(true);
        final String id = rig.create(adapter);
        rig.waitState(id, "idle");
        Thread.sleep(100);
        final CountDownLatch entered = new CountDownLatch(1), release = new CountDownLatch(1);
        final AtomicBoolean first = new AtomicBoolean(true);
        rig.broker.beforeEnsureGate = new Runnable() { @Override public void run() { // only the first dispatcher is held on its way to the gate
            if (first.compareAndSet(true, false)) { entered.countDown(); await(release); }
        } };
        Thread prompter = new Thread(new Runnable() { @Override public void run() { rig.rpc(id, promptFrame("p1", "go")); } });
        prompter.start();
        ok(entered.await(ceiling(5000), TimeUnit.MILLISECONDS), "one dispatcher is held before the gate");
        adapter.expect("session/prompt", 5000); // the other dispatcher sent the prompt
        rig.waitState(id, "running");
        ok(rig.gate.holds(id), "the running turn holds the gate");
        release.countDown(); // the superseded dispatcher goes on
        prompter.join(ceiling(5000));
        Thread.sleep(300);
        ok(rig.gate.holds(id) && rig.broker.lifecycle(id).view().gate, "the superseded dispatcher released nothing: " + rig.gate.calls);
        eq("running", rig.state(id), "still running");
        adapter.emit(permissionRequest(8));
        rig.waitState(id, "requires_action");
        Thread.sleep(200);
        ok(rig.gate.holds(id), "the gate is held while a request is pending");
        int prompts = 0;
        for (String method : adapter.methods) if (method.equals("session/prompt")) prompts++;
        eq(1, prompts, "one prompt reached the adapter");
    }

    private static void delayedHandshakeSuccess() throws Exception {
        final Rig rig = new Rig(1);
        final Fake first = new Fake(true);
        first.withModel = true;
        final CountDownLatch entered = new CountDownLatch(1), release = new CountDownLatch(1);
        rig.broker.hooks = new AcpLifecycle.Hooks() {
            @Override void handshakeResult(int epoch, String method) { if (epoch == 1 && method.equals("session/new")) { entered.countDown(); await(release); } }
        };
        String id = rig.create(first);
        ok(entered.await(ceiling(5000), TimeUnit.MILLISECONDS), "epoch 1 has its session/new answer and has not published it");
        eq(200L, status(closeCall(rig, id)), "close");
        waitFor(() -> first.stops == 1, 5000, "epoch 1 to be stopped");
        rig.waitState(id, "parked");
        Fake second = new Fake(true);
        second.sessionId = "s-2"; second.withModel = true; second.modelOnNew = "smart";
        rig.launcher.prepare(second);
        rig.prompt(id, "p1", "hi");
        Map<String, Object> frame = second.expect("session/prompt", 8000);
        rig.waitState(id, "running");
        eq("s-2", AcpJson.map(rig.snapshot(id).get("acp")).get("session_id"), "epoch 2's identity");
        release.countDown(); // the old starter publishes now
        Thread.sleep(500);
        eq("s-2", AcpJson.map(rig.snapshot(id).get("acp")).get("session_id"), "the replacement's session id was not overwritten");
        eq("smart", AcpJson.map(AcpJson.list(rig.snapshot(id).get("config_options")).get(0)).get("currentValue"), "nor its options");
        eq("s-2", AcpJson.map(frame.get("params")).get("sessionId"), "the prompt went to the replacement's session");
        second.reply(frame.get("id"), AcpJson.object("stopReason", "end_turn"));
        rig.waitState(id, "idle");
        rig.prompt(id, "p2", "again");
        eq("s-2", AcpJson.map(second.expect("session/prompt", 5000).get("params")).get("sessionId"), "later prompts use the replacement's session too");
    }

    private static void launchFailureWindow() throws Exception {
        final Rig rig = new Rig(1);
        rig.launcher.failNext = true;
        final AtomicReference<String> sessionId = new AtomicReference<>();
        final CountDownLatch known = new CountDownLatch(1);
        final AtomicInteger acceptedInWindow = new AtomicInteger();
        rig.broker.hooks = new AcpLifecycle.Hooks() {
            @Override void launchFailing(int epoch) {
                await(known);
                acceptedInWindow.set((int) status(rig.rpc(sessionId.get(), promptFrame("p1", "in the window")))); // the lifecycle is gone, the session has not heard yet
            }
        };
        Map<String, Object> made = rig.call("POST", "/v1/acp/sessions", AcpJson.object("harness", "test-acp"));
        final String id = (String) made.get("id");
        sessionId.set(id);
        known.countDown();
        rig.waitState(id, "failed");
        waitFor(() -> acceptedInWindow.get() != 0, 5000, "the prompt in the window");
        eq(202, acceptedInWindow.get(), "accepted");
        waitFor(() -> responsesTo(rig, id, "p1").size() == 1, 5000, "its answer");
        eq("adapter_start_failed", AcpJson.map(AcpJson.map(responsesTo(rig, id, "p1").get(0).get("msg")).get("error")).get("data") == null ? null : AcpJson.map(AcpJson.map(AcpJson.map(responsesTo(rig, id, "p1").get(0).get("msg")).get("error")).get("data")).get("code"), "the start error answers it");
        ok(rig.snapshot(id).get("turn") == null, "no turn is left stranded");
        rig.broker.hooks = new AcpLifecycle.Hooks();
        Fake second = new Fake(true);
        rig.launcher.prepare(second);
        rig.prompt(id, "p2", "again"); // the session is usable
        Map<String, Object> frame = second.expect("session/prompt", 8000);
        second.reply(frame.get("id"), AcpJson.object("stopReason", "end_turn"));
        rig.waitState(id, "idle");
        eq(1, responsesTo(rig, id, "p2").size(), "p2 answered once");
        eq(1, responsesTo(rig, id, "p1").size(), "p1 answered once");
    }

    private static String stateText(Rig rig, String id) throws Exception {
        return new String(Files.readAllBytes(new File(rig.sessionDir(id), "state.json").toPath()), StandardCharsets.UTF_8);
    }

    private static void shutdownPersistsQuarantine() throws Exception {
        // 1. the stop of shutdown reports survivors
        Rig first = new Rig(1);
        Fake adapter = new Fake(true);
        adapter.survivors.add(77);
        String id = first.create(adapter);
        first.waitState(id, "idle");
        ok(!stateText(first, id).contains("not_stopped"), "an ordinary idle session before shutdown");
        first.broker.stop();
        ok(stateText(first, id).contains("\"not_stopped\""), "the unconfirmed stop of shutdown is on disk");
        final AtomicInteger sweeps = new AtomicInteger();
        AcpBroker.Containment unconfirmed = new AcpBroker.Containment() { @Override public boolean retry() { sweeps.incrementAndGet(); return false; } };
        Rig a = new Rig(first, false, unconfirmed);
        eq("failed", a.state(id), "quarantined after the restart");
        ok(a.gate.holds(id) && a.broker.liveSlots() == 1, "it holds the slot and the gate");
        a.broker.stop();

        // 2. the stop ends after the bounded wait of shutdown
        Rig second = new Rig(1);
        second.config.shutdownWaitMillis = 200;
        Fake slow = new Fake(true);
        slow.survivors.add(78);
        slow.stopLatch = new CountDownLatch(1);
        String id2 = second.create(slow);
        second.waitState(id2, "idle");
        second.broker.stop(); // returns after 200 ms; the stop is still running
        ok(!stateText(second, id2).contains("not_stopped"), "nothing is on disk yet");
        slow.stopLatch.countDown();
        final Rig late = second;
        waitFor(() -> { try { return stateText(late, id2).contains("\"not_stopped\""); } catch (Exception unreadable) { return false; } }, 5000, "the late unconfirmed stop to be persisted");
        Rig b = new Rig(second, false, unconfirmed);
        eq("failed", b.state(id2), "quarantined after the restart too");
        ok(b.gate.holds(id2), "with its reservation");
    }

    private static void shutdownAwaitRetiredForSameProcessRestart() throws Exception {
        // 1. delayed launch: awaitRetired stays false past shutdownWaitMillis until the launch returns and is stopped, then same-process restart succeeds
        Rig first = new Rig(1);
        first.config.shutdownWaitMillis = 150;
        Fake adapter = new Fake(true);
        first.launcher.prepare(adapter);
        first.launcher.startEntered = new CountDownLatch(1);
        first.launcher.startLatch = new CountDownLatch(1);
        Map<String, Object> made = first.call("POST", "/v1/acp/sessions", AcpJson.object("harness", "test-acp"));
        eq(201L, status(made), "create");
        String id = (String) made.get("id");
        ok(first.launcher.startEntered.await(ceiling(5000), TimeUnit.MILLISECONDS), "delayed launch entered");
        first.broker.stop();
        ok(!first.broker.awaitRetired(80), "awaitRetired stays false while delayed launch is still running");
        first.launcher.startLatch.countDown();
        ok(first.broker.awaitRetired(5000), "awaitRetired turns true once delayed launch and stop finish");
        ok(first.broker.allGone(), "allGone true when delayed launch is stopped cleanly");
        eq(1, adapter.stops, "delayed launch adapter stopped");
        ok(!first.gate.holds(id) && first.gate.held.isEmpty(), "shared gate released after late clean stop: " + first.gate.held);
        eq(0, first.broker.liveSlots(), "slots released after late clean stop");
        ok(first.gate.tryAcquire("job-0000000000000000", "codex"), "shared gate free for new job after late clean stop");
        first.gate.release("job-0000000000000000");
        Rig after = new Rig(first, first.gate, true, AcpBroker.CONTAINED);
        Fake fresh = new Fake(true);
        after.launcher.prepare(fresh);
        eq(202L, status(after.rpc(id, promptFrame("p-restart", "hi"))), "prompt after same-process restart");
        Map<String, Object> promptReq = fresh.expect("session/prompt", 5000);
        fresh.reply(promptReq.get("id"), AcpJson.object("stopReason", "end_turn"));
        after.waitState(id, "idle");
        after.broker.stop();

        // 2. delayed unconfirmed stop: late exit after shutdown cannot rewrite quarantined state
        Rig second = new Rig(1);
        second.config.shutdownWaitMillis = 150;
        Fake slow = new Fake(true);
        slow.survivors.add(99);
        slow.stopLatch = new CountDownLatch(1);
        String id2 = second.create(slow);
        second.waitState(id2, "idle");
        second.broker.stop();
        ok(!second.broker.awaitRetired(80), "awaitRetired stays false while delayed stop is still running");
        slow.stopLatch.countDown();
        ok(second.broker.awaitRetired(5000), "awaitRetired turns true after delayed stop settles");
        ok(!second.broker.allGone(), "allGone false when delayed stop left survivors");
        second.broker.lifecycle(id2).stop(AcpLifecycle.Reason.exit(null));
        eq(AcpLifecycle.State.QUARANTINED, second.broker.lifecycle(id2).state(), "late exit after shutdown fenced");
        ok(second.broker.isRetired(), "retired broker stays retired after fenced late exit");
        AcpBroker.Containment unconfirmed = new AcpBroker.Containment() { @Override public boolean retry() { return false; } };
        Rig b = new Rig(second, false, unconfirmed);
        eq("failed", b.state(id2), "quarantined after same-process restart");
        ok(b.gate.holds(id2), "holds gate after same-process restart");
        b.broker.stop();

        // 3. in-flight POST .../attach paused before route()/attach() drains before retirement and cannot overwrite state.json after restart
        final Rig third = new Rig(1);
        String id3 = third.create(new Fake(true));
        third.waitState(id3, "idle");
        eq(200L, status(third.call("POST", "/v1/acp/sessions/" + id3 + "/attach", AcpJson.object("client", "client-0000000000000001", "name", "A"))), "initial attach");
        final CountDownLatch entered = new CountDownLatch(1), release = new CountDownLatch(1);
        third.broker.beforeRoute = new Runnable() {
            @Override public void run() {
                third.broker.beforeRoute = null;
                entered.countDown();
                await(release);
            }
        };
        final AtomicReference<Map<String, Object>> lateAttach = new AtomicReference<>();
        Thread attacher = new Thread(new Runnable() {
            @Override public void run() {
                lateAttach.set(third.call("POST", "/v1/acp/sessions/" + id3 + "/attach", AcpJson.object("client", "client-0000000000000002", "name", "B")));
            }
        });
        attacher.start();
        ok(entered.await(ceiling(5000), TimeUnit.MILLISECONDS), "attach handler paused before route()");
        third.broker.stop();
        ok(!third.broker.awaitRetired(80), "awaitRetired stays false while admitted attach handler is in flight");
        release.countDown();
        attacher.join(ceiling(5000));
        ok(lateAttach.get() != null && status(lateAttach.get()) == 503, "in-flight attach refused with 503 after stop: " + lateAttach.get());
        ok(third.broker.awaitRetired(5000), "awaitRetired turns true once admitted attach handler drains");
        ok(third.gate.held.isEmpty(), "gate empty after attach drain");
        Map<String, Object> postStop = third.call("POST", "/v1/acp/sessions/" + id3 + "/attach", AcpJson.object("client", "client-0000000000000003", "name", "C"));
        eq(503L, status(postStop), "post-stop attach refused with 503");
        Rig after3 = new Rig(third, third.gate, true, AcpBroker.CONTAINED);
        eq("client-0000000000000001", AcpJson.str(AcpJson.map(after3.snapshot(id3).get("controller")), "client"), "controller stayed client-1 after drained attach and restart");
        after3.broker.stop();

        // 4. snapshot overlap and irreversible retirement: GET snapshots are closed after stop() and never call BrowserHold.holder()
        final Rig fourth = new Rig(1);
        final FakeBrowserLive browser4 = new FakeBrowserLive("client-0000000000000001");
        fourth.config.browser = browser4;
        String id4 = fourth.create(new Fake(true));
        fourth.waitState(id4, "idle");
        final CountDownLatch getEntered = new CountDownLatch(1), getRelease = new CountDownLatch(1);
        fourth.broker.beforeRoute = new Runnable() {
            @Override public void run() {
                fourth.broker.beforeRoute = null;
                getEntered.countDown();
                await(getRelease);
            }
        };
        final AtomicReference<Map<String, Object>> overlappingGet = new AtomicReference<>();
        Thread getter = new Thread(new Runnable() {
            @Override public void run() {
                overlappingGet.set(fourth.call("GET", "/v1/acp/sessions/" + id4, null));
            }
        });
        getter.start();
        ok(getEntered.await(ceiling(5000), TimeUnit.MILLISECONDS), "snapshot GET paused before route()");
        fourth.broker.stop();
        ok(!fourth.broker.awaitRetired(80), "awaitRetired stays false while overlapping snapshot GET is in flight");
        getRelease.countDown();
        getter.join(ceiling(5000));
        ok(overlappingGet.get() != null && status(overlappingGet.get()) == 200, "admitted overlapping snapshot GET completed: " + overlappingGet.get());
        ok(fourth.broker.awaitRetired(5000), "awaitRetired turns true once overlapping snapshot GET finishes");
        ok(fourth.broker.isRetired(), "broker retired irreversibly");
        int statesAfterRetire = browser4.stateCalls.get();
        Map<String, Object> postGetOne = fourth.call("GET", "/v1/acp/sessions/" + id4, null);
        Map<String, Object> postGetAll = fourth.call("GET", "/v1/acp/sessions", null);
        eq(503L, status(postGetOne), "post-retirement GET session refused with 503");
        eq("shutting_down", postGetOne.get("code"), "post-retirement GET session code");
        eq(503L, status(postGetAll), "post-retirement GET sessions refused with 503");
        eq("shutting_down", postGetAll.get("code"), "post-retirement GET sessions code");
        eq(statesAfterRetire, browser4.stateCalls.get(), "post-retirement GETs never touch BrowserHold.holder()");
        ok(fourth.broker.isRetired(), "broker stays retired after refused GETs");

        // 5. refused attach after stop leaves client-1's browser hold untouched
        final Rig fifth = new Rig(1);
        final FakeBrowserLive browser5 = new FakeBrowserLive("client-0000000000000001");
        fifth.config.browser = browser5;
        String id5 = fifth.create(new Fake(true));
        fifth.waitState(id5, "idle");
        eq(200L, status(fifth.call("POST", "/v1/acp/sessions/" + id5 + "/attach", AcpJson.object("client", "client-0000000000000001", "name", "A"))), "attach client-1");
        final CountDownLatch att5Entered = new CountDownLatch(1), att5Release = new CountDownLatch(1);
        fifth.broker.beforeRoute = new Runnable() {
            @Override public void run() {
                fifth.broker.beforeRoute = null;
                att5Entered.countDown();
                await(att5Release);
            }
        };
        final AtomicReference<Map<String, Object>> refusedAttach = new AtomicReference<>();
        Thread attacher5 = new Thread(new Runnable() {
            @Override public void run() {
                refusedAttach.set(fifth.call("POST", "/v1/acp/sessions/" + id5 + "/attach", AcpJson.object("client", "client-0000000000000002", "name", "B")));
            }
        });
        attacher5.start();
        ok(att5Entered.await(ceiling(5000), TimeUnit.MILLISECONDS), "attach paused before route()");
        fifth.broker.stop();
        att5Release.countDown();
        attacher5.join(ceiling(5000));
        eq(503L, status(refusedAttach.get()), "refused attach returns 503");
        eq("shutting_down", refusedAttach.get().get("code"), "refused attach code");
        eq(0, browser5.releaseCalls.get(), "refused attach never releases client-1's browser hold");
        eq("client-0000000000000001", browser5.holderClient, "client-1 still holds the browser");
        ok(fifth.broker.awaitRetired(5000), "fifth broker retires cleanly");
        Rig after5 = new Rig(fifth, fifth.gate, true, AcpBroker.CONTAINED);
        eq("client-0000000000000001", AcpJson.str(AcpJson.map(after5.snapshot(id5).get("controller")), "client"), "controller stayed client-1 after refused attach");
        after5.broker.stop();

        // 6. committed attach racing shutdown completes atomically with browser_release + controller_changed while retirement waits
        final File root6 = Files.createTempDirectory("acprig6").toFile();
        final AtomicLong clock6 = new AtomicLong(1_000_000_000_000L);
        final AcpCoreCheck.Launcher launcher6 = new AcpCoreCheck.Launcher();
        final AcpCoreCheck.CountingGate gate6 = new AcpCoreCheck.CountingGate();
        final FakeBrowserLive browser6 = new FakeBrowserLive("client-0000000000000001");
        browser6.releaseEntered = new CountDownLatch(1);
        browser6.releaseProceed = new CountDownLatch(1);
        final AcpBroker.Config cfg6 = new AcpBroker.Config();
        cfg6.maxLive = 1;
        cfg6.idleParkMillis = 10_000; cfg6.pendingTtlMillis = 30_000; cfg6.cancelGraceMillis = 5_000; cfg6.stallMillis = 20_000;
        cfg6.startTimeoutMillis = 8_000; cfg6.termGraceMillis = 1234; cfg6.maxPending = 3; cfg6.maxFrameBytes = 100_000; cfg6.tickMillis = 20;
        cfg6.shutdownWaitMillis = 150;
        cfg6.browser = browser6;
        final AcpBroker broker6 = new AcpBroker(root6, launcher6, gate6, null, cfg6, new AcpBroker.Clock() { @Override public long millis() { return clock6.get(); } });
        broker6.start(true, AcpBroker.CONTAINED);
        try {
            launcher6.prepare(new Fake(true));
            Map<String, Object> made6 = callBroker(broker6, "POST", "/v1/acp/sessions", AcpJson.object("harness", "test-acp"));
            eq(201L, status(made6), "create 6: " + made6);
            String id6 = (String) made6.get("id");
            waitFor(() -> "idle".equals(broker6.session(id6).state()), 5000, "session 6 idle");
            eq(200L, status(callBroker(broker6, "POST", "/v1/acp/sessions/" + id6 + "/attach", AcpJson.object("client", "client-0000000000000001", "name", "A"))), "attach client-1");
            final AtomicReference<Map<String, Object>> committedAttach = new AtomicReference<>();
            Thread attacher6 = new Thread(new Runnable() {
                @Override public void run() {
                    committedAttach.set(callBroker(broker6, "POST", "/v1/acp/sessions/" + id6 + "/attach", AcpJson.object("client", "client-0000000000000002", "name", "B")));
                }
            });
            attacher6.start();
            ok(browser6.releaseEntered.await(ceiling(5000), TimeUnit.MILLISECONDS), "committed attach entered browser.release()");
            broker6.stop();
            ok(!broker6.awaitRetired(80), "awaitRetired stays false while committed attach holds browser takeover");
            browser6.releaseProceed.countDown();
            attacher6.join(ceiling(5000));
            eq(200L, status(committedAttach.get()), "committed attach finished with 200: " + committedAttach.get());
            ok(broker6.awaitRetired(5000), "sixth broker retires after committed attach finishes");
            ok(broker6.isRetired(), "sixth broker retired irreversibly");
            Rig after6 = new Rig(root6, clock6, 1, gate6, true, AcpBroker.CONTAINED);
            eq("client-0000000000000002", AcpJson.str(AcpJson.map(after6.snapshot(id6).get("controller")), "client"), "controller became client-2 after committed takeover");
            List<Map<String, Object>> releases6 = hostEvents(after6, id6, "browser_release");
            eq(1, releases6.size(), "one browser_release logged: " + releases6);
            eq("user", releases6.get(0).get("why"), "browser_release why=user");
            List<Map<String, Object>> changes6 = hostEvents(after6, id6, "controller_changed");
            ok(!changes6.isEmpty() && "client-0000000000000002".equals(changes6.get(changes6.size() - 1).get("client")), "controller_changed ends with client-2: " + changes6);
            after6.broker.stop();
        } finally {
            broker6.stop();
            deleteDir(root6);
        }

        // 7. async lease-expiry browserReleased() admitted while committed attach holds activeTakeovers keeps log open after attach exits
        final File root7 = Files.createTempDirectory("acprig7").toFile();
        final AtomicLong clock7 = new AtomicLong(1_000_000_000_000L);
        final AcpCoreCheck.Launcher launcher7 = new AcpCoreCheck.Launcher();
        final AcpCoreCheck.CountingGate gate7 = new AcpCoreCheck.CountingGate();
        final FakeBrowserLive browser7 = new FakeBrowserLive("client-0000000000000001");
        browser7.releaseEntered = new CountDownLatch(1);
        browser7.releaseProceed = new CountDownLatch(1);
        final AcpBroker.Config cfg7 = new AcpBroker.Config();
        cfg7.maxLive = 1;
        cfg7.idleParkMillis = 10_000; cfg7.pendingTtlMillis = 30_000; cfg7.cancelGraceMillis = 5_000; cfg7.stallMillis = 20_000;
        cfg7.startTimeoutMillis = 8_000; cfg7.termGraceMillis = 1234; cfg7.maxPending = 3; cfg7.maxFrameBytes = 100_000; cfg7.tickMillis = 20;
        cfg7.shutdownWaitMillis = 150;
        cfg7.browser = browser7;
        final AcpBroker broker7 = new AcpBroker(root7, launcher7, gate7, null, cfg7, new AcpBroker.Clock() { @Override public long millis() { return clock7.get(); } });
        broker7.start(true, AcpBroker.CONTAINED);
        try {
            launcher7.prepare(new Fake(true));
            Map<String, Object> made7 = callBroker(broker7, "POST", "/v1/acp/sessions", AcpJson.object("harness", "test-acp"));
            eq(201L, status(made7), "create 7: " + made7);
            final String id7 = (String) made7.get("id");
            waitFor(() -> "idle".equals(broker7.session(id7).state()), 5000, "session 7 idle");
            eq(200L, status(callBroker(broker7, "POST", "/v1/acp/sessions/" + id7 + "/attach", AcpJson.object("client", "client-0000000000000001", "name", "A"))), "attach 7 client-1");
            final AtomicReference<Map<String, Object>> committedAttach7 = new AtomicReference<>();
            Thread attacher7 = new Thread(new Runnable() {
                @Override public void run() {
                    committedAttach7.set(callBroker(broker7, "POST", "/v1/acp/sessions/" + id7 + "/attach", AcpJson.object("client", "client-0000000000000002", "name", "B")));
                }
            });
            attacher7.start();
            ok(browser7.releaseEntered.await(ceiling(5000), TimeUnit.MILLISECONDS), "committed attach 7 entered browser.release()");
            broker7.stop();
            final CountDownLatch relEntered = new CountDownLatch(1), relProceed = new CountDownLatch(1);
            broker7.beforeBrowserRelease = new Runnable() {
                @Override public void run() {
                    broker7.beforeBrowserRelease = null;
                    relEntered.countDown();
                    await(relProceed);
                }
            };
            Thread asyncLease = new Thread(new Runnable() {
                @Override public void run() {
                    browser7.holderClient = null;
                    browser7.listener.released(id7, "client-0000000000000001", "lease");
                }
            });
            asyncLease.start();
            ok(relEntered.await(ceiling(5000), TimeUnit.MILLISECONDS), "async lease browserReleased admitted and paused before session lock");
            browser7.releaseProceed.countDown();
            attacher7.join(ceiling(5000));
            eq(200L, status(committedAttach7.get()), "committed attach 7 finished with 200: " + committedAttach7.get());
            ok(!broker7.awaitRetired(80), "awaitRetired stays false while admitted browserReleased holds activeLogWriters");
            relProceed.countDown();
            asyncLease.join(ceiling(5000));
            ok(broker7.awaitRetired(5000), "seventh broker retires once browserReleased finishes");
            ok(broker7.isRetired(), "seventh broker retired irreversibly");
            Rig after7 = new Rig(root7, clock7, 1, gate7, true, AcpBroker.CONTAINED);
            eq("client-0000000000000002", AcpJson.str(AcpJson.map(after7.snapshot(id7).get("controller")), "client"), "controller became client-2 after async lease overlap");
            List<Map<String, Object>> releases7 = hostEvents(after7, id7, "browser_release");
            eq(1, releases7.size(), "one async lease browser_release persisted: " + releases7);
            eq("lease", releases7.get(0).get("why"), "browser_release why=lease");
            List<Map<String, Object>> changes7 = hostEvents(after7, id7, "controller_changed");
            ok(!changes7.isEmpty() && "client-0000000000000002".equals(changes7.get(changes7.size() - 1).get("client")), "controller_changed 7 ends with client-2: " + changes7);
            after7.broker.stop();
        } finally {
            broker7.stop();
            deleteDir(root7);
        }

        shutdownWithUndeliveredBrowserRelease();
    }

    // 8. The gate clears the holder during a committed attach, and the callback runs after attach and stop.
    private static void shutdownWithUndeliveredBrowserRelease() throws Exception {
        final String first = "client-0000000000000001", second = "client-0000000000000002";
        File root = Files.createTempDirectory("acp-undelivered-release").toFile();
        AtomicLong now = new AtomicLong(1_000_000_000_000L);
        AcpCoreCheck.Launcher launcher = new AcpCoreCheck.Launcher();
        AcpCoreCheck.CountingGate gate = new AcpCoreCheck.CountingGate();
        CountDownLatch attachEntered = new CountDownLatch(1), readHolder = new CountDownLatch(1);
        CountDownLatch releaseCleared = new CountDownLatch(1), deliverRelease = new CountDownLatch(1);
        AtomicReference<AcpBrowserLive.Released> releaseListener = new AtomicReference<>();
        AtomicBoolean pauseState = new AtomicBoolean();
        BrowserHold hold = new BrowserHold(new BrowserHold.Clock() {
            @Override public long now() { return now.get(); }
            @Override public long wall() { return now.get(); }
            @Override public void pause(Object monitor, long millis) { throw new AssertionError("unexpected wait at the gate"); }
        }, 30L, 300L, new BrowserHold.Listener() {
            @Override public Runnable prepareRelease(String id, String client, String why) {
                Runnable delivery = releaseListener.get().prepareRelease(id, client, why);
                return () -> {
                    releaseCleared.countDown();
                    await(deliverRelease);
                    if (delivery != null) delivery.run();
                };
            }
        });
        FakeBrowserLive browser = new FakeBrowserLive(null) {
            @Override public State state(String id) {
                if (pauseState.getAndSet(false)) {
                    attachEntered.countDown();
                    await(readHolder);
                }
                BrowserHold.Holder holder = hold.holder();
                State state = new State();
                state.holderClient = holder == null ? null : holder.client;
                return state;
            }
            @Override public void listen(Released released) { releaseListener.set(released); }
        };
        AcpBroker.Config cfg = new AcpBroker.Config();
        cfg.shutdownWaitMillis = 150;
        cfg.browser = browser;
        AcpBroker broker = new AcpBroker(root, launcher, gate, null, cfg, now::get);
        broker.start(true, AcpBroker.CONTAINED);
        Thread attacher = null, expiry = new Thread(hold::tick, "test-lease-expiry");
        try {
            launcher.prepare(new Fake(true));
            Map<String, Object> made = callBroker(broker, "POST", "/v1/acp/sessions", AcpJson.object("harness", "test-acp"));
            eq(201L, status(made), "create session with real hold gate");
            String id = (String) made.get("id"), path = "/v1/acp/sessions/" + id + "/attach";
            waitFor(() -> "idle".equals(broker.session(id).state()), 5000, "session idle before browser takeover");
            eq(200L, status(callBroker(broker, "POST", path, AcpJson.object("client", first))), "first phone takes control");
            eq(BrowserHold.Took.TOOK, hold.take(id, first, "A", 0, () -> true), "first phone holds browser");

            AtomicReference<Map<String, Object>> attached = new AtomicReference<>();
            pauseState.set(true);
            attacher = new Thread(() -> attached.set(callBroker(broker, "POST", path, AcpJson.object("client", second))), "test-browser-takeover");
            attacher.start();
            ok(attachEntered.await(ceiling(5000), TimeUnit.MILLISECONDS), "takeover committed before the holder is read");
            now.addAndGet(30L);
            expiry.start();
            ok(releaseCleared.await(ceiling(5000), TimeUnit.MILLISECONDS), "lease cleared, callback paused before entering the broker");
            readHolder.countDown();
            attacher.join(ceiling(5000));
            ok(!attacher.isAlive(), "attach saw the empty gate and returned while release delivery was paused");
            eq(200L, status(attached.get()), "second phone takes control");
            eq(0, browser.releaseCalls.get(), "attach found no holder to revoke");

            broker.stop();
            ok(!broker.awaitRetired(80), "broker must wait for the release still paused outside the broker");
            deliverRelease.countDown();
            expiry.join(ceiling(5000));
            ok(!expiry.isAlive(), "lease callback finished");
            ok(broker.awaitRetired(5000), "broker retires after the release reaches the log");

            Rig restarted = new Rig(root, now, 1, gate, true, AcpBroker.CONTAINED);
            try {
                eq(second, AcpJson.str(AcpJson.map(restarted.snapshot(id).get("controller")), "client"), "takeover persisted");
                List<Map<String, Object>> releases = hostEvents(restarted, id, "browser_release");
                eq(1, releases.size(), "exactly one lease release persisted: " + releases);
                eq("lease", releases.get(0).get("why"), "release reason persisted");
            } finally {
                restarted.broker.stop();
            }
        } finally {
            readHolder.countDown();
            deliverRelease.countDown();
            if (attacher != null) attacher.join(ceiling(5000));
            expiry.join(ceiling(5000));
            broker.stop();
            deleteDir(root);
        }
    }

    private static void deleteDir(File file) {
        if (file == null || !file.exists()) return;
        File[] children = file.isDirectory() && !Files.isSymbolicLink(file.toPath()) ? file.listFiles() : null;
        if (children != null) for (File child : children) deleteDir(child);
        file.delete();
    }

    private static Map<String, Object> callBroker(AcpBroker broker, String method, String path, Object body) {
        byte[] bytes = body == null ? new byte[0] : AcpJson.write(body).getBytes(StandardCharsets.UTF_8);
        JobServer.AcpReply reply = broker.handle(new JobServer.AcpRequest(method, path, new LinkedHashMap<String, String>(), new LinkedHashMap<String, String>(), bytes, true));
        Map<String, Object> out = reply.json == null ? new LinkedHashMap<String, Object>() : AcpJson.map(AcpJson.parse(reply.json));
        out.put("_status", AcpJson.num(reply.status));
        return out;
    }

    private static class FakeBrowserLive implements AcpBrowserLive {
        final AtomicInteger stateCalls = new AtomicInteger(), releaseCalls = new AtomicInteger();
        volatile String holderClient;
        volatile Released listener;
        volatile CountDownLatch releaseEntered, releaseProceed;

        FakeBrowserLive(String holderClient) { this.holderClient = holderClient; }

        @Override public State state(String sessionId) {
            stateCalls.incrementAndGet();
            State st = new State();
            st.state = holderClient == null ? "idle" : "held";
            st.holderClient = holderClient;
            st.holderName = holderClient == null ? null : "A";
            st.version = 1;
            return st;
        }

        @Override public Frame frame(String sessionId, long since, String client) { return null; }

        @Override public State hold(String sessionId, String client, String name, long deadlineNanos) { return state(sessionId); }

        @Override public State release(String sessionId, String client) {
            releaseCalls.incrementAndGet();
            CountDownLatch entered = releaseEntered, proceed = releaseProceed;
            if (entered != null) entered.countDown();
            if (proceed != null) await(proceed);
            String prior = holderClient;
            if (prior != null && prior.equals(client)) {
                holderClient = null;
                Released ear = listener;
                if (ear != null) ear.released(sessionId, prior, "user");
            }
            return state(sessionId);
        }

        @Override public long input(String sessionId, String client, Input input, long deadlineNanos) { return 1; }

        @Override public void ended(String sessionId) { holderClient = null; }

        @Override public void listen(Released released) { listener = released; }
    }

    private static void failedSweepQuarantinesLiveSessions() throws Exception {
        Rig first = new Rig(1);
        String id = first.create(new Fake(true));
        first.waitState(id, "idle");
        first.broker.stop(); // an ordinary session saved idle (what a crash leaves)
        ok(!stateText(first, id).contains("not_stopped"), "saved as an ordinary live session");
        final AtomicBoolean confirm = new AtomicBoolean();
        final AtomicInteger sweeps = new AtomicInteger();
        AcpBroker.Containment containment = new AcpBroker.Containment() { @Override public boolean retry() { sweeps.incrementAndGet(); return confirm.get(); } };
        Rig a = new Rig(first, false, containment); // the start sweep found survivors, or failed
        eq("failed", a.state(id), "it may have owned a process: quarantined");
        eq("not_stopped", AcpJson.map(a.snapshot(id).get("error")).get("code"), "error");
        ok(a.gate.holds(id) && a.broker.liveSlots() == 1, "slot and gate held");
        Map<String, Object> refused = a.rpc(id, promptFrame("p1", "hi"));
        ok(status(refused) == 409 && "not_stopped".equals(refused.get("code")), "no prompt: " + refused);
        ok(!a.broker.yieldDevice(0), "no job or sign-in");
        String other = a.create(null);
        Thread.sleep(300);
        eq("queued", a.state(other), "no new adapter");
        eq(0, a.launcher.started.size(), "no launcher call");
        confirm.set(true);
        a.clock.addAndGet(60_100);
        a.waitState(id, "parked");
        a.broker.deviceFreed();
        a.waitState(other, "idle");
    }

    private static void shutdownClosesAdmission() throws Exception {
        // a create after shutdown
        Rig rig = new Rig(1);
        rig.broker.stop();
        Map<String, Object> refused = rig.call("POST", "/v1/acp/sessions", AcpJson.object("harness", "test-acp"));
        eq(503L, status(refused), "create after shutdown: " + refused);
        eq(0, rig.launcher.started.size(), "no launcher call");
        eq(0, rig.broker.liveSlots(), "no slot");

        // a create on its way when shutdown begins
        final Rig racing = new Rig(1);
        final CountDownLatch entered = new CountDownLatch(1), release = new CountDownLatch(1);
        racing.broker.beforeRegister = new Runnable() { @Override public void run() { entered.countDown(); await(release); } };
        final AtomicReference<Map<String, Object>> reply = new AtomicReference<>();
        Thread creator = new Thread(new Runnable() { @Override public void run() { reply.set(racing.call("POST", "/v1/acp/sessions", AcpJson.object("harness", "test-acp"))); } });
        creator.start();
        ok(entered.await(ceiling(5000), TimeUnit.MILLISECONDS), "the create is before its registration");
        racing.broker.stop(); // its session is not in the shutdown's snapshot
        release.countDown();
        creator.join(ceiling(5000));
        ok(reply.get() != null && status(reply.get()) == 503, "the create is refused: " + reply.get());
        eq(0, racing.launcher.started.size(), "no launcher call after the barrier");
        eq(0, racing.broker.liveSlots(), "no slot");
        ok(racing.gate.held.isEmpty(), "no gate: " + racing.gate.calls);
        ok(racing.broker.health(true).contains("\"sessions\":0"), "no session was registered");
    }

    private static void probeFailedStop() throws Exception {
        final Rig rig = new Rig(1);
        Fake probe = new Fake(true);
        probe.survivors.add(55);
        rig.launcher.prepare(probe);
        eq(200L, status(rig.call("GET", "/v1/acp/harnesses?refresh=1", null)), "harness list");
        eq(1, probe.stops, "the probe's adapter was stopped");
        eq(1, rig.broker.liveSlots(), "its slot is not released: the stop is unconfirmed");
        eq(1, rig.gate.held.size(), "nor its gate: " + rig.gate.calls);
        ok(rig.broker.health(true).contains("uncontained_sessions"), "health lists the probe");
        ok(!rig.broker.yieldDevice(0), "no job or sign-in is admitted");
        String other = rig.create(null);
        Thread.sleep(300);
        eq("queued", rig.state(other), "no session is admitted");
        eq(1, rig.launcher.started.size(), "no second adapter");
        probe.survivors.clear();
        rig.clock.addAndGet(60_100); // the retry timer
        waitFor(() -> probe.stops >= 2 && !probe.residual && !rig.broker.health(true).contains("uncontained_sessions"), 5000, "the retry to confirm and release the probe's capacity");
        ok(probe.stops >= 2 && !probe.residual, "the retry stopped it again");
        rig.broker.deviceFreed();
        rig.waitState(other, "idle");
    }

    private static void shutdownDuringProbe() throws Exception {
        final Rig rig = new Rig(1);
        Fake probe = new Fake(true);
        probe.slowInitialize = true; // the probe waits for initialize
        rig.launcher.prepare(probe);
        Thread lister = new Thread(new Runnable() { @Override public void run() { rig.call("GET", "/v1/acp/harnesses?refresh=1", null); } });
        lister.start();
        probe.expect("initialize", 5000);
        long begin = System.nanoTime();
        rig.broker.stop();
        ok(TimeUnit.NANOSECONDS.toSeconds(System.nanoTime() - begin) < 6, "shutdown did not wait for the probe's own timeout");
        lister.join(ceiling(10_000));
        ok(!lister.isAlive(), "the listing finished");
        eq(1, probe.stops, "the probe's adapter was stopped once");
        ok(!probe.alive && !probe.residual, "no process is left");
        eq(0, rig.broker.liveSlots(), "its slot is released");
        ok(rig.gate.held.isEmpty(), "and its gate: " + rig.gate.calls);
        eq(1, rig.launcher.started.size(), "no probe started after the barrier");
    }

    private static void delayedStderrPump() throws Exception {
        final Rig rig = new Rig(1);
        rig.config.pumpJoinMillis = 150;
        final CountDownLatch entered = new CountDownLatch(1), release = new CountDownLatch(1);
        final AtomicBoolean firstWrite = new AtomicBoolean(true);
        rig.broker.hooks = new AcpLifecycle.Hooks() {
            @Override void pumpWrite(int epoch) { if (epoch == 1 && firstWrite.compareAndSet(true, false)) { entered.countDown(); await(release); } }
        };
        Fake first = new Fake(true);
        String id = rig.create(first);
        rig.waitState(id, "idle");
        first.stderr.write("OLD-EPOCH-LINE\n");
        ok(entered.await(ceiling(5000), TimeUnit.MILLISECONDS), "the old pump is inside its write");
        closeCall(rig, id);
        waitFor(() -> first.stops == 1, 5000, "the stop to run");
        Thread.sleep(400); // longer than the pump join
        eq(AcpLifecycle.State.STOPPING, rig.broker.lifecycle(id).state(), "the lifecycle is not gone while the old pump is inside its write");
        release.countDown();
        rig.waitState(id, "parked");
        waitFor(() -> rig.broker.lifecycle(id).state() == AcpLifecycle.State.GONE, 5000, "gone once the pump left");
        Fake second = new Fake(true);
        rig.launcher.prepare(second);
        rig.prompt(id, "p1", "again");
        second.expect("session/prompt", 8000);
        second.stderr.write("NEW-EPOCH-LINE\n");
        final File current = new File(rig.sessionDir(id), "adapter.log"), old = new File(rig.sessionDir(id), "adapter.log.1");
        waitFor(() -> current.isFile() && fileHas(current, "NEW-EPOCH-LINE"), 5000, "epoch 2's own line");
        ok(!fileHas(current, "OLD-EPOCH-LINE"), "epoch 1's output is not in epoch 2's file");
        ok(fileHas(old, "OLD-EPOCH-LINE"), "it is in the rotated file");
    }

    private static boolean fileHas(File file, String text) {
        try { return new String(Files.readAllBytes(file.toPath()), StandardCharsets.UTF_8).contains(text); } catch (java.io.IOException unreadable) { return false; }
    }

    private static void readsAndProbesLeaveIdleSessionsAlone() throws Exception {
        Rig rig = new Rig(1);
        Fake adapter = new Fake(true);
        String id = rig.create(adapter);
        rig.waitState(id, "idle");
        Fake probe = new Fake(true);
        rig.launcher.prepare(probe);
        eq(200L, status(rig.call("GET", "/v1/acp/harnesses?refresh=1", null)), "harness list with probes");
        for (int i = 0; i < 3; i++) {
            eq(200L, status(rig.call("GET", "/v1/acp/sessions/" + id, null)), "snapshot");
            eq(200L, status(rig.call("GET", "/v1/acp/sessions", null)), "list");
            rig.broker.health(true);
        }
        Thread.sleep(300);
        eq("idle", rig.state(id), "the idle session was not parked");
        ok(!rig.hostTypes(id).contains("parked"), "no parked event: " + rig.hostTypes(id));
        eq(0, adapter.stops, "its adapter was not stopped");
        eq(1, rig.launcher.started.size(), "no probe adapter was started while the device had an idle live adapter");
    }

    // --- cycle 3: fencing in one place, write-ahead ownership (CYCLE3.md) ---------------------------------------------------------------

    private static File copyOf(File root) {
        try {
            File copy = AcpCoreCheck.tempUnderRoot("acpcrash");
            java.nio.file.Path from = root.toPath();
            try (java.util.stream.Stream<java.nio.file.Path> walk = Files.walk(from)) {
                for (java.nio.file.Path path : (Iterable<java.nio.file.Path>) walk::iterator) {
                    java.nio.file.Path target = copy.toPath().resolve(from.relativize(path).toString());
                    if (Files.isDirectory(path)) Files.createDirectories(target);
                    else try { Files.copy(path, target); } catch (java.io.IOException vanished) { } // a file that was just replaced or removed: the crash image has whichever whole file it had
                }
            }
            return copy;
        } catch (java.io.IOException failed) {
            throw new IllegalStateException(failed);
        }
    }

    private static void forceSavedState(File root, String id, String state) throws Exception {
        File file = new File(new File(new File(root, "sessions"), id), "state.json");
        String text = new String(Files.readAllBytes(file.toPath()), StandardCharsets.UTF_8);
        Files.write(file.toPath(), text.replaceFirst("\"state\":\"[a-z_]+\"", "\"state\":\"" + state + "\"").getBytes(StandardCharsets.UTF_8));
    }

    private static String ownershipOf(File root, String id) throws Exception {
        return new String(Files.readAllBytes(new File(new File(new File(root, "sessions"), id), "ownership.json").toPath()), StandardCharsets.UTF_8);
    }

    /** What a quarantined host looks like from outside: the state, the gate, and what a prompt, a job and a launcher would meet. */
    private static void assertBarrier(Rig rig, String id, String what) throws Exception {
        eq("failed", rig.state(id), what + ": quarantined");
        eq("not_stopped", AcpJson.map(rig.snapshot(id).get("error")).get("code"), what + ": error code");
        ok(rig.gate.holds(id) && rig.broker.liveSlots() >= 1, what + ": slot and gate held: " + rig.gate.calls);
        Map<String, Object> refused = rig.rpc(id, promptFrame("p-barrier", "hi"));
        ok(status(refused) == 409 && "not_stopped".equals(refused.get("code")), what + ": no prompt: " + refused);
        ok(!rig.broker.yieldDevice(0), what + ": no job or sign-in");
        eq(0, rig.launcher.started.size(), what + ": no launcher call");
    }

    private static void staleLaunchFailureCannotTouchReplacement() throws Exception {
        final Rig rig = new Rig(1);
        rig.launcher.failNext = true;
        final CountDownLatch entered = new CountDownLatch(1), release = new CountDownLatch(1);
        final AtomicInteger failures = new AtomicInteger();
        rig.broker.hooks = new AcpLifecycle.Hooks() {
            @Override void launchFailing(int epoch) { failures.incrementAndGet(); entered.countDown(); await(release); }
        };
        Map<String, Object> made = rig.call("POST", "/v1/acp/sessions", AcpJson.object("harness", "test-acp"));
        final String id = (String) made.get("id");
        ok(entered.await(ceiling(5000), TimeUnit.MILLISECONDS), "epoch 1's failure is being published");
        eq(200L, status(closeCall(rig, id)), "the session is closed in that window");
        rig.prompt(id, "p1", "accepted while the failure is published");
        Thread.sleep(300);
        eq(0, rig.launcher.started.size(), "no replacement starts while the failure is published");
        eq(0, responsesTo(rig, id, "p1").size(), "p1 waits for the publication");
        release.countDown();
        waitFor(() -> responsesTo(rig, id, "p1").size() == 1, 5000, "p1 settled by the publication it was accepted under");
        eq(1, failures.get(), "one publication");
        Fake second = new Fake(true);
        rig.launcher.prepare(second);
        rig.prompt(id, "p2", "the replacement's own request");
        Map<String, Object> frame = second.expect("session/prompt", 8000);
        rig.waitState(id, "running");
        ok(rig.gate.holds(id), "the replacement's turn holds the gate");
        eq(0, responsesTo(rig, id, "p2").size(), "p2 is still its adapter's to answer");
        second.reply(frame.get("id"), AcpJson.object("stopReason", "end_turn"));
        rig.waitState(id, "idle");
        eq(1, responsesTo(rig, id, "p2").size(), "p2 got the adapter's answer once");
        eq(1, responsesTo(rig, id, "p1").size(), "p1 was answered once");
    }

    private static void staleCompletionsOfEveryKindChangeNothing() throws Exception {
        Rig rig = new Rig(1);
        Fake first = new Fake(true);
        first.withModel = true;
        String id = rig.create(first);
        rig.waitState(id, "idle");
        AcpLifecycle life = rig.broker.lifecycle(id);
        AcpLifecycle.Conn old = life.live();
        AcpLifecycle.Op launchOp = life.latest();
        ok(old != null && launchOp != null, "epoch 1 is live");
        closeCall(rig, id);
        rig.waitState(id, "parked");
        waitFor(() -> life.state() == AcpLifecycle.State.GONE, 5000, "epoch 1 gone");
        AcpLifecycle.Op stopOp = life.latest(); // an operation of the same epoch as the launch above, already settled
        ok(stopOp != launchOp, "the stop is its own operation");
        Fake second = new Fake(true);
        second.sessionId = "s-2"; second.withModel = true; second.modelOnNew = "smart";
        rig.launcher.prepare(second);
        rig.prompt(id, "p1", "go");
        second.expect("session/prompt", 8000);
        rig.waitState(id, "running");
        ok(!life.accepts(old) && !life.accepts(launchOp) && !life.accepts(stopOp), "none of the old tokens is current");
        String before = digest(rig, id, life);
        Fake carried = new Fake(true);
        for (AcpLifecycle.Op op : new AcpLifecycle.Op[] {launchOp, stopOp}) {
            life.deliverStale(op, op == launchOp ? carried : null); // launch results (no adapter, an adapter), stop and retry results, record writes by a stale holder
            life.session.deliverStale(old, op); // setup, adoption, session, configuration results, and the session's launch-failure, quarantine and contained reports
        }
        eq(before, digest(rig, id, life), "stale completions of every kind changed the current epoch");
        eq(1, carried.stops, "the adapter a stale launch result carried was stopped, never published");
        ok(ownershipOf(rig.root, id).contains("\"may_own\":true") && ownershipOf(rig.root, id).contains("\"epoch\":2"), "the current holder's record stands: " + ownershipOf(rig.root, id));
        eq("s-1", AcpJson.map(rig.snapshot(id).get("acp")).get("session_id"), "identity (epoch 2 revived the session; the stale 'stale' id was not written)");
    }

    /** Everything a stale completion could touch, not only what a snapshot shows: the hidden flags, the lifecycle, the reservation and the ownership record on disk. */
    private static String digest(Rig rig, String id, AcpLifecycle life) {
        Map<String, Object> snapshot = new LinkedHashMap<>(rig.snapshot(id));
        snapshot.remove("updated"); snapshot.remove("now"); snapshot.remove("_status");
        return AcpJson.write(snapshot) + "|" + life.session.hiddenState() + "|" + life.view().state + "|" + life.epoch() + "|" + rig.broker.liveSlots() + "|" + rig.gate.holds(id) + "|" + ownershipOf0(rig.root, id) + "|" + life.live();
    }

    private static void setupWriteOfARetiredStarter() throws Exception {
        final Rig rig = new Rig(1);
        Fake first = new Fake(true);
        first.withModel = true; first.modelBehaviour = "take";
        rig.launcher.prepare(first);
        Map<String, Object> made = rig.call("POST", "/v1/acp/sessions", AcpJson.object("harness", "test-acp", "config", AcpJson.object("model", "smart")));
        final String id = (String) made.get("id");
        rig.waitState(id, "idle");
        closeCall(rig, id);
        rig.waitState(id, "parked");
        final CountDownLatch inSetup = new CountDownLatch(1), releaseSetup = new CountDownLatch(1), inConfig = new CountDownLatch(1), releaseConfig = new CountDownLatch(1), reported2 = new CountDownLatch(1);
        rig.broker.hooks = new AcpLifecycle.Hooks() {
            @Override void setupStarting(int epoch) { if (epoch == 2) { inSetup.countDown(); await(releaseSetup); } }
            @Override void starterReport(int epoch) { if (epoch == 2) reported2.countDown(); }
            @Override void handshakeResult(int epoch, String method) { if (epoch == 3 && method.equals("session/set_config_option")) { inConfig.countDown(); await(releaseConfig); } }
        };
        Fake second = new Fake(true); // epoch 2: its starter stops before its setup
        second.withModel = true; second.modelOnLoad = "fast"; second.modelBehaviour = "take";
        rig.launcher.prepare(second);
        rig.prompt(id, "p1", "first");
        ok(inSetup.await(ceiling(5000), TimeUnit.MILLISECONDS), "epoch 2's starter is before its setup");
        closeCall(rig, id);
        waitFor(() -> second.stops == 1, 5000, "epoch 2 to be stopped");
        rig.waitState(id, "parked");
        Fake third = new Fake(true); // epoch 3 restores the model
        third.withModel = true; third.modelOnLoad = "fast"; third.modelBehaviour = "take";
        rig.launcher.prepare(third);
        rig.prompt(id, "p2", "second");
        ok(inConfig.await(ceiling(8000), TimeUnit.MILLISECONDS), "epoch 3 has its set_config_option answer and has not published it");
        AcpLifecycle life = rig.broker.lifecycle(id);
        String hiddenBefore = life.session.hiddenState();
        releaseSetup.countDown(); // the retired starter's setup runs now
        ok(reported2.await(ceiling(5000), TimeUnit.MILLISECONDS), "the retired starter has reported (its fenced setup was refused)");
        eq(hiddenBefore, life.session.hiddenState(), "the retired starter's setup did not touch the replacement's reporting flag (read before epoch 3 can repair it)");
        releaseConfig.countDown();
        third.expect("session/prompt", 8000); // the model was confirmed: the prompt is sent
        List<Map<String, Object>> restored = hostEvents(rig, id, "config_restored");
        ok(!restored.isEmpty(), "config_restored: " + rig.hostTypes(id));
        for (Map<String, Object> event : hostEvents(rig, id, "config_failed")) ok(!"model".equals(event.get("id")), "the model was not refused: " + event);
    }

    // --- cycle 4: operation tokens, persist before publish, fail-closed records (CYCLE4.md) ----------------------------------------------

    private static void failedStopPublicationCannotFailReplacement() throws Exception {
        final Rig rig = new Rig(1);
        Fake first = new Fake(true);
        first.survivors.add(55);
        String id = rig.create(first);
        rig.waitState(id, "idle");
        final CountDownLatch entered = new CountDownLatch(1), release = new CountDownLatch(1), settledOld = new CountDownLatch(1);
        final AtomicBoolean held = new AtomicBoolean();
        rig.broker.hooks = new AcpLifecycle.Hooks() {
            @Override void settling(int epoch, boolean gone) { if (!gone && epoch == 1 && held.compareAndSet(false, true)) { entered.countDown(); await(release); } }
            @Override void settled(int epoch, boolean gone) { if (!gone && epoch == 1) settledOld.countDown(); }
        };
        closeCall(rig, id);
        ok(entered.await(ceiling(5000), TimeUnit.MILLISECONDS), "the failed stop's result is published and not yet reported to the session");
        AcpLifecycle life = rig.broker.lifecycle(id);
        eq(AcpLifecycle.State.QUARANTINED, life.state(), "quarantined (published)");
        first.survivors.clear();
        closeCall(rig, id); // the retry: a second operation of the SAME epoch
        waitFor(() -> life.state() == AcpLifecycle.State.GONE, 5000, "the retry to confirm the stop");
        Fake second = new Fake(true);
        rig.launcher.prepare(second);
        rig.prompt(id, "p1", "the replacement");
        second.expect("session/prompt", 8000);
        rig.waitState(id, "running");
        String before = digest(rig, id, life);
        release.countDown(); // the old operation's report reaches the session now
        ok(settledOld.await(ceiling(5000), TimeUnit.MILLISECONDS), "the old operation's report was delivered");
        eq(before, digest(rig, id, life), "the old operation's quarantine report changed the replacement's state, record, gate or timers");
        eq("running", rig.state(id), "the replacement is not failed");
        ok(hostEvents(rig, id, "uncontained").isEmpty(), "no uncontained event: " + rig.hostTypes(id));
        ok(rig.gate.holds(id) && rig.broker.liveSlots() == 1, "the replacement keeps slot and gate");
        ok(ownershipOf(rig.root, id).contains("\"may_own\":true") && ownershipOf(rig.root, id).contains("\"epoch\":2"), "its record stands: " + ownershipOf(rig.root, id));
    }

    private static void staleEmptyLaunchCannotClearReplacementRecord() throws Exception {
        final Rig rig = new Rig(1);
        rig.launcher.failNext = true;
        final List<String> writes = java.util.Collections.synchronizedList(new ArrayList<String>());
        final CountDownLatch inClear = new CountDownLatch(1), release = new CountDownLatch(1);
        final AtomicBoolean once = new AtomicBoolean();
        rig.broker.hooks = new AcpLifecycle.Hooks() {
            @Override void ownershipWrite(int epoch, boolean mayOwn, boolean stopping) {
                writes.add(epoch + ":" + mayOwn + ":" + stopping);
                if (epoch == 1 && !mayOwn && once.compareAndSet(false, true)) { inClear.countDown(); await(release); } // the launch that created nothing clears its record
            }
        };
        Map<String, Object> made = rig.call("POST", "/v1/acp/sessions", AcpJson.object("harness", "test-acp"));
        final String id = (String) made.get("id");
        ok(inClear.await(ceiling(5000), TimeUnit.MILLISECONDS), "the failed launch is at its clearing write");
        eq(200L, status(closeCall(rig, id)), "closed");
        Fake second = new Fake(true);
        rig.launcher.prepare(second);
        rig.prompt(id, "p1", "the replacement's request");
        Thread.sleep(300);
        eq(0, rig.launcher.started.size(), "no replacement starts before the old launch's record is cleared");
        ok(ownershipOf(rig.root, id).contains("\"may_own\":true"), "the record still says may_own: " + ownershipOf(rig.root, id));
        release.countDown();
        second.expect("session/prompt", 8000);
        rig.waitState(id, "running");
        eq("[0:false:false, 1:true:false, 1:false:false, 2:true:false]", writes.toString(), "the writes, in order: nothing of the old launch follows the replacement's write-ahead");
        ok(ownershipOf(rig.root, id).contains("\"may_own\":true") && ownershipOf(rig.root, id).contains("\"epoch\":2"), "the replacement's record stands: " + ownershipOf(rig.root, id));
    }

    private static void zeroSessionRestartKeepsTheBarrier() throws Exception {
        // a baseline-shaped host: no probe-owners directory, no session that explains the failed sweep
        final AtomicInteger sweeps = new AtomicInteger();
        final AtomicBoolean confirm = new AtomicBoolean();
        AcpBroker.Containment sweep = new AcpBroker.Containment() { @Override public boolean retry() { sweeps.incrementAndGet(); return confirm.get(); } };
        File empty = AcpCoreCheck.tempUnderRoot("acpempty");
        Rig restarted = new Rig(empty, new AtomicLong(1_000_000), 1, false, sweep);
        eq(1, restarted.broker.liveSlots(), "a failed sweep with nothing to explain it holds a slot");
        eq(1, restarted.gate.held.size(), "and the gate: " + restarted.gate.calls);
        ok(restarted.broker.health(true).contains("uncontained_sessions"), "health lists it");
        ok(!restarted.broker.yieldDevice(0), "no job or sign-in");
        String other = restarted.create(null);
        Thread.sleep(300);
        eq("queued", restarted.state(other), "no session is admitted");
        eq(0, restarted.launcher.started.size(), "no launcher call");
        restarted.clock.addAndGet(60_100);
        waitFor(() -> sweeps.get() == 1, 5000, "the retry");
        Thread.sleep(150);
        eq(1, restarted.broker.liveSlots(), "an unconfirmed retry keeps the barrier");
        confirm.set(true);
        restarted.clock.addAndGet(60_100);
        restarted.broker.deviceFreed();
        restarted.waitState(other, "idle");
        ok(!restarted.broker.health(true).contains("uncontained_sessions"), "released by the confirmed sweep");
        restarted.broker.stop();
        // the same with a saved parked session whose record is clean: nothing explains the failed sweep either
        Rig rig = new Rig(1);
        String id = rig.create(new Fake(true));
        rig.waitState(id, "idle");
        closeCall(rig, id);
        rig.waitState(id, "parked");
        waitFor(() -> ownershipOf0(rig.root, id).contains("\"may_own\":false") && !rig.gate.holds(id), 5000, "the stop to be confirmed and cleared");
        File image = copyOf(rig.root);
        Rig baseline = new Rig(image, new AtomicLong(rig.clock.get()), 1, false, new AcpBroker.Containment() { @Override public boolean retry() { return false; } });
        eq("parked", baseline.state(id), "the clean session stays parked");
        eq(1, baseline.broker.liveSlots(), "but the failed sweep holds the device: " + baseline.broker.health(true));
        ok(!baseline.broker.yieldDevice(0), "no job or sign-in");
        Rig clean = new Rig(copyOf(rig.root), new AtomicLong(rig.clock.get()), 1, true, AcpBroker.CONTAINED);
        eq(0, clean.broker.liveSlots(), "a confirmed sweep holds nothing");
    }

    private static void put(File dir, String name, String text) {
        try { Files.write(new File(dir, name).toPath(), text.getBytes(StandardCharsets.UTF_8)); } catch (java.io.IOException failed) { throw new IllegalStateException(failed); }
    }

    /** One damage to a saved session directory, restarted with a failed and with a confirmed sweep. */
    private static void damagedShape(String label, File base, String id, boolean metadataDamaged, java.util.function.Consumer<File> damage) throws Exception {
        for (final boolean verdict : new boolean[] {false, true}) {
            File image = copyOf(base);
            File dir = new File(new File(image, "sessions"), id);
            damage.accept(dir);
            byte[] state = new File(dir, "state.json").isFile() ? Files.readAllBytes(new File(dir, "state.json").toPath()) : null;
            final AtomicBoolean confirm = new AtomicBoolean();
            String what = label + (verdict ? " (confirmed sweep)" : " (failed sweep)");
            Rig restarted = new Rig(image, new AtomicLong(1_000_000), 1, verdict, new AcpBroker.Containment() { @Override public boolean retry() { return confirm.get(); } });
            if (!verdict) {
                ok(restarted.broker.health(true).contains(id), what + ": listed as uncontained: " + restarted.broker.health(true));
                ok(restarted.gate.holds(id) && restarted.broker.liveSlots() >= 1, what + ": slot and gate held: " + restarted.gate.calls);
                ok(!restarted.broker.yieldDevice(0), what + ": no job or sign-in");
                String other = restarted.create(null);
                Thread.sleep(200);
                eq("queued", restarted.state(other), what + ": nothing is admitted beside it");
                eq(0, restarted.launcher.started.size(), what + ": no launcher call");
                confirm.set(true);
                restarted.clock.addAndGet(60_100);
                waitFor(() -> !restarted.broker.health(true).contains("uncontained_sessions"), 8000, what + ": the confirmed retry to release it");
                restarted.broker.deviceFreed();
                restarted.waitState(other, "idle");
            } else {
                ok(!restarted.broker.health(true).contains("uncontained_sessions"), what + ": nothing uncontained: " + restarted.broker.health(true));
                ok(!restarted.gate.holds(id) && restarted.broker.liveSlots() == 0, what + ": nothing held");
            }
            String record = ownershipOf0(image, id);
            ok(record.contains("\"v\":1") && record.contains("\"may_own\":false"), what + ": the record is cleared and valid: " + record);
            if (metadataDamaged) {
                if (state == null) ok(!new File(dir, "state.json").exists(), what + ": no metadata was invented");
                else ok(java.util.Arrays.equals(state, Files.readAllBytes(new File(dir, "state.json").toPath())), what + ": the damaged metadata is untouched");
            } else {
                eq("parked", restarted.state(id), what + ": the session is usable again");
            }
            restarted.broker.stop();
        }
    }

    private static void damagedMetadataAndRecordsFailClosed() throws Exception {
        Rig rig = new Rig(1);
        String id = rig.create(new Fake(true));
        rig.waitState(id, "idle");
        closeCall(rig, id);
        rig.waitState(id, "parked");
        waitFor(() -> ownershipOf0(rig.root, id).contains("\"may_own\":false") && !rig.gate.holds(id), 5000, "the stop to be confirmed and cleared");
        File base = copyOf(rig.root);
        String owns = "{\"v\":1,\"may_own\":true,\"epoch\":1,\"stopping\":false,\"marker\":\"" + id + "\"}";
        // damaged or missing session metadata: the directory's record decides, a clean record included (nobody can say what ran)
        damagedShape("state.json missing, record owning", base, id, true, dir -> { new File(dir, "state.json").delete(); put(dir, "ownership.json", owns); });
        damagedShape("state.json missing, record clean", base, id, true, dir -> new File(dir, "state.json").delete());
        damagedShape("state.json unparsable", base, id, true, dir -> put(dir, "state.json", "{ not json"));
        damagedShape("state.json without a harness", base, id, true, dir -> put(dir, "state.json", "{\"id\":\"" + id + "\"}"));
        damagedShape("state.json empty, record missing", base, id, true, dir -> { put(dir, "state.json", ""); new File(dir, "ownership.json").delete(); });
        // valid metadata, a record that is missing, unreadable or not exactly the current version
        damagedShape("record missing", base, id, false, dir -> new File(dir, "ownership.json").delete());
        damagedShape("record unparsable", base, id, false, dir -> put(dir, "ownership.json", "{ not json"));
        damagedShape("record empty", base, id, false, dir -> put(dir, "ownership.json", ""));
        damagedShape("record of another version", base, id, false, dir -> put(dir, "ownership.json", owns.replace("\"v\":1", "\"v\":2")));
        damagedShape("record without a version (an older shape)", base, id, false, dir -> put(dir, "ownership.json", "{\"may_own\":false,\"epoch\":1}"));
        damagedShape("record with a string flag", base, id, false, dir -> put(dir, "ownership.json", owns.replace("\"may_own\":true", "\"may_own\":\"false\"")));
        damagedShape("record that stops without owning", base, id, false, dir -> put(dir, "ownership.json", owns.replace("\"may_own\":true", "\"may_own\":false").replace("\"stopping\":false", "\"stopping\":true")));
        damagedShape("record of another session", base, id, false, dir -> put(dir, "ownership.json", owns.replace(id, "0000000000000000").replace("\"may_own\":true", "\"may_own\":false")));
        damagedShape("record with a negative epoch", base, id, false, dir -> put(dir, "ownership.json", owns.replace("\"epoch\":1", "\"epoch\":-1").replace("\"may_own\":true", "\"may_own\":false")));
    }

    private static void reservationHeldUntilTheClearIsDurable() throws Exception {
        // (a) the clearing write is slow: the reservation is held and nothing is admitted until it is done
        final Rig rig = new Rig(1);
        String id = rig.create(new Fake(true));
        rig.waitState(id, "idle");
        final CountDownLatch inClear = new CountDownLatch(1), release = new CountDownLatch(1);
        rig.broker.hooks = new AcpLifecycle.Hooks() {
            @Override void ownershipWrite(int epoch, boolean mayOwn, boolean stopping) { if (epoch == 1 && !mayOwn && !stopping) { inClear.countDown(); await(release); } }
        };
        closeCall(rig, id);
        ok(inClear.await(ceiling(5000), TimeUnit.MILLISECONDS), "the stop is at its clearing write");
        Thread.sleep(300); // the broker's tick runs meanwhile
        AcpLifecycle life = rig.broker.lifecycle(id);
        AcpLifecycle.View view = life.view();
        ok(view.slot && rig.broker.liveSlots() == 1, "the slot is held while the record is not cleared: " + view.state);
        ok(ownershipOf(rig.root, id).contains("\"stopping\":true"), "the record still says a stop is in flight: " + ownershipOf(rig.root, id));
        String other = rig.create(null);
        Thread.sleep(200);
        eq("queued", rig.state(other), "no other session is admitted while the clear is pending");
        eq(0, rig.launcher.started.size() - 1, "no adapter was started beside it");
        release.countDown();
        rig.waitState(id, "parked");
        rig.broker.deviceFreed();
        rig.waitState(other, "idle"); // admitted only once the reservation was released after the clear
        ok(!rig.gate.holds(id), "the stopped session holds no gate");
        ok(ownershipOf(rig.root, id).contains("\"may_own\":false"), "cleared: " + ownershipOf(rig.root, id));
        // (b) the clearing write fails: still quarantined and reserved, a prompt accepted meanwhile is answered, the retry clears
        final Rig second = new Rig(1);
        Fake adapter = new Fake(true);
        String sid = second.create(adapter);
        second.waitState(sid, "idle");
        final CountDownLatch inWrite = new CountDownLatch(1), releaseWrite = new CountDownLatch(1);
        final AtomicBoolean failOnce = new AtomicBoolean(true);
        second.broker.hooks = new AcpLifecycle.Hooks() {
            @Override void ownershipWrite(int epoch, boolean mayOwn, boolean stopping) throws java.io.IOException {
                if (epoch == 1 && !mayOwn && !stopping && failOnce.compareAndSet(true, false)) { inWrite.countDown(); await(releaseWrite); throw new java.io.IOException("disk full"); }
            }
        };
        closeCall(second, sid);
        ok(inWrite.await(ceiling(5000), TimeUnit.MILLISECONDS), "the stop is at its clearing write");
        second.prompt(sid, "p1", "accepted while the stop runs");
        releaseWrite.countDown();
        second.waitState(sid, "failed");
        waitFor(() -> responsesTo(second, sid, "p1").size() == 1, 5000, "p1 answered when the lifecycle was quarantined");
        AcpLifecycle life2 = second.broker.lifecycle(sid);
        eq(AcpLifecycle.State.QUARANTINED, life2.state(), "a confirmed stop whose clear failed is quarantined");
        eq(1, second.broker.liveSlots(), "and keeps its slot");
        waitFor(() -> second.gate.holds(sid), 5000, "and takes the device gate (an idle adapter held none; the reservation catches up with the quarantine on the broker's next pass)");
        ok(ownershipOf(second.root, sid).contains("\"may_own\":true") || ownershipOf(second.root, sid).contains("\"stopping\":true"), "the record on disk still says it may own: " + ownershipOf(second.root, sid));
        File image = copyOf(second.root);
        Rig restarted = new Rig(image, new AtomicLong(second.clock.get()), 1, false, new AcpBroker.Containment() { @Override public boolean retry() { return false; } });
        assertBarrier(restarted, sid, "restart after a failed clear");
        // a retry that is running (stopping) has not cleared the record: health still lists it, and says so until the clear is durable
        final CountDownLatch inRetryClear = new CountDownLatch(1), releaseRetryClear = new CountDownLatch(1);
        second.broker.hooks = new AcpLifecycle.Hooks() {
            @Override void ownershipWrite(int epoch, boolean mayOwn, boolean stopping) { if (epoch == 1 && !mayOwn && !stopping) { inRetryClear.countDown(); await(releaseRetryClear); } }
        };
        second.clock.addAndGet(61_000);
        ok(inRetryClear.await(ceiling(5000), TimeUnit.MILLISECONDS), "the retry is at its clearing write");
        eq(AcpLifecycle.State.STOPPING, life2.state(), "the retry is running");
        ok(second.broker.health(true).contains(sid) && second.broker.health(true).contains("uncontained_sessions"), "health lists the session while its retry has not cleared the record: " + second.broker.health(true));
        ok(!ownershipOf(second.root, sid).contains("\"may_own\":false"), "the record is not cleared yet: " + ownershipOf(second.root, sid));
        releaseRetryClear.countDown();
        second.waitState(sid, "parked");
        ok(ownershipOf(second.root, sid).contains("\"may_own\":false"), "the retry cleared it: " + ownershipOf(second.root, sid));
        waitFor(() -> !second.gate.holds(sid) && second.broker.liveSlots() == 0, 5000, "the reservation released by the retry");
    }

    private static void crashBetweenWriteAheadAndEffects() throws Exception {
        // a launch: the record is on disk before the launcher is called; and it still says may_own after the launcher returned
        final Rig rig = new Rig(1);
        final AtomicReference<File> beforeEffect = new AtomicReference<>(), afterEffect = new AtomicReference<>();
        final AtomicReference<String> sessionId = new AtomicReference<>();
        rig.broker.hooks = new AcpLifecycle.Hooks() {
            @Override void launchStarting(int epoch) { beforeEffect.set(copyOf(rig.root)); }
            @Override void launchReturned(int epoch) { afterEffect.set(copyOf(rig.root)); }
        };
        String id = rig.create(new Fake(true));
        rig.waitState(id, "idle");
        ok(beforeEffect.get() != null && afterEffect.get() != null, "both crash images were taken");
        for (File image : new File[] {beforeEffect.get(), afterEffect.get()}) {
            ok(ownershipOf(image, id).contains("\"may_own\":true") && ownershipOf(image, id).contains("\"epoch\":1"), "the record names the launch: " + ownershipOf(image, id));
            forceSavedState(image, id, "parked"); // the saved session says nothing about a process: only the write-ahead record does
            final AtomicBoolean confirm = new AtomicBoolean();
            Rig restarted = new Rig(image, new AtomicLong(rig.clock.get()), 1, false, new AcpBroker.Containment() { @Override public boolean retry() { return confirm.get(); } });
            assertBarrier(restarted, id, "launch record");
            confirm.set(true);
            restarted.clock.addAndGet(60_100);
            restarted.waitState(id, "parked");
            waitFor(() -> ownershipOf0(image, id).contains("\"may_own\":false") && !restarted.gate.holds(id), 5000, "the record to be cleared by the confirmed containment and the reservation released after it");
            ok(!restarted.gate.holds(id), "reservation released after the record was cleared");
            restarted.broker.stop();
        }
        // a confirmed sweep clears the record and parks
        Rig confirmed = new Rig(beforeEffect.get(), new AtomicLong(rig.clock.get()), 1, true, AcpBroker.CONTAINED);
        eq("parked", confirmed.state(id), "a confirmed start sweep: parked");
        ok(ownershipOf(beforeEffect.get(), id).contains("\"may_own\":false"), "and its record is cleared");
    }

    private static String ownershipOf0(File root, String id) {
        try { return ownershipOf(root, id); } catch (Exception unreadable) { return ""; }
    }

    private static void crashWithStopInFlight() throws Exception {
        final Rig rig = new Rig(1);
        final AtomicReference<File> image = new AtomicReference<>();
        final AtomicReference<String> sessionId = new AtomicReference<>();
        rig.broker.hooks = new AcpLifecycle.Hooks() {
            @Override void stopStarted(int epoch) {
                try { waitFor(new java.util.function.BooleanSupplier() { @Override public boolean getAsBoolean() { return "parked".equals(rig.state(sessionId.get())); } }, 5000, "the parked state to be saved"); } catch (Exception late) { }
                image.set(copyOf(rig.root)); // parked is on disk; the stop has not been confirmed
            }
        };
        String id = rig.create(new Fake(true));
        sessionId.set(id);
        rig.waitState(id, "idle");
        closeCall(rig, id);
        waitFor(() -> image.get() != null, 5000, "the crash image");
        ok(ownershipOf(image.get(), id).contains("\"stopping\":true"), "the record says a stop is in flight: " + ownershipOf(image.get(), id));
        ok(new String(Files.readAllBytes(new File(new File(new File(image.get(), "sessions"), id), "state.json").toPath()), StandardCharsets.UTF_8).contains("\"state\":\"parked\""), "the session was saved parked");
        final AtomicBoolean confirm = new AtomicBoolean();
        Rig restarted = new Rig(image.get(), new AtomicLong(rig.clock.get()), 1, false, new AcpBroker.Containment() { @Override public boolean retry() { return confirm.get(); } });
        assertBarrier(restarted, id, "stop in flight");
        String other = restarted.create(null);
        Thread.sleep(300);
        eq("queued", restarted.state(other), "no new adapter beside it");
        confirm.set(true);
        restarted.clock.addAndGet(60_100);
        restarted.waitState(id, "parked");
        restarted.broker.deviceFreed();
        restarted.waitState(other, "idle");
    }

    private static void probeQuarantineSurvivesARestart() throws Exception {
        final Rig rig = new Rig(1);
        Fake probe = new Fake(true);
        probe.survivors.add(55);
        rig.launcher.prepare(probe);
        eq(200L, status(rig.call("GET", "/v1/acp/harnesses?refresh=1", null)), "harness list");
        eq(1, rig.broker.liveSlots(), "the failed probe stop keeps its slot");
        File image = copyOf(rig.root); // the host dies now: no session exists at all
        File[] records = new File(image, "probe-owners").listFiles();
        ok(records != null && records.length == 1, "one probe record on disk");
        ok(new String(Files.readAllBytes(records[0].toPath()), StandardCharsets.UTF_8).contains("\"may_own\":true"), "it says may_own");
        final AtomicInteger sweeps = new AtomicInteger();
        final AtomicBoolean confirm = new AtomicBoolean();
        Rig restarted = new Rig(image, new AtomicLong(rig.clock.get()), 1, false, new AcpBroker.Containment() { @Override public boolean retry() { sweeps.incrementAndGet(); return confirm.get(); } });
        eq(1, restarted.broker.liveSlots(), "the surviving probe holds a slot with no session");
        eq(1, restarted.gate.held.size(), "and the gate: " + restarted.gate.calls);
        ok(restarted.broker.health(true).contains("uncontained_sessions"), "health lists it");
        ok(!restarted.broker.yieldDevice(0), "no job or sign-in");
        String other = restarted.create(null);
        Thread.sleep(300);
        eq("queued", restarted.state(other), "no session is admitted");
        eq(0, restarted.launcher.started.size(), "no launcher call");
        restarted.clock.addAndGet(60_100);
        waitFor(() -> sweeps.get() == 1, 5000, "the retry");
        Thread.sleep(150);
        eq(1, restarted.broker.liveSlots(), "an unconfirmed retry keeps the barrier");
        confirm.set(true);
        restarted.clock.addAndGet(60_100);
        restarted.broker.deviceFreed();
        restarted.waitState(other, "idle");
        ok(new File(image, "probe-owners").listFiles().length == 0, "the probe record is gone after a confirmed retry");
        restarted.broker.stop();
        // a confirmed start sweep removes the record without a barrier
        File second = copyOf(rig.root);
        Rig clean = new Rig(second, new AtomicLong(rig.clock.get()), 1, true, AcpBroker.CONTAINED);
        eq(0, clean.broker.liveSlots(), "a confirmed sweep: no barrier");
        ok(new File(second, "probe-owners").listFiles().length == 0, "and no record");
    }

    /** Random run, end: the host that died at a write-ahead point comes back from its copied files with an unknown sweep verdict. */
    private static void crashRestart(Run run, long seed) throws Exception {
        File image = run.crashCopy;
        if (image == null) return;
        STATS.merge("crash images", 1, Integer::sum);
        // Damaged records and metadata, chosen by the seed: the crashed host's files are also unreadable in one place.
        Random damage = new Random(seed * 31 + 7);
        File[] dirs = new File(image, "sessions").listFiles();
        String damaged = null;
        if (dirs != null && dirs.length > 0) {
            File dir = dirs[damage.nextInt(dirs.length)];
            switch (damage.nextInt(5)) {
                case 1: Files.write(new File(dir, "ownership.json").toPath(), "{ not json".getBytes(StandardCharsets.UTF_8)); damaged = dir.getName(); break;
                case 2: new File(dir, "state.json").delete(); damaged = dir.getName(); break;
                case 3: Files.write(new File(dir, "ownership.json").toPath(), ("{\"v\":2,\"may_own\":false,\"epoch\":0,\"stopping\":false,\"marker\":\"" + dir.getName() + "\"}").getBytes(StandardCharsets.UTF_8)); damaged = dir.getName(); break;
                case 4: new File(dir, "ownership.json").delete(); damaged = dir.getName(); break;
                default:
            }
        }
        List<String> owning = new ArrayList<>();
        if (dirs != null) for (File dir : dirs) {
            File record = new File(dir, "ownership.json");
            if ((record.isFile() && fileHas(record, "\"may_own\":true")) || dir.getName().equals(damaged)) owning.add(dir.getName());
        }
        final AtomicBoolean confirm = new AtomicBoolean();
        Rig crashed = new Rig(image, new AtomicLong(run.rig.clock.get()), 1, false, new AcpBroker.Containment() { @Override public boolean retry() { return confirm.get(); } });
        String health = crashed.broker.health(true);
        for (String id : owning) {
            AcpLifecycle life = crashed.broker.lifecycle(id); // null for a placeholder of damaged metadata
            ok(life == null || life.state() == AcpLifecycle.State.QUARANTINED, "seed " + seed + ": " + id.substring(0, 4) + " had a record that may own (or a damaged one) and is not quarantined after the crash restart");
            ok(health.contains(id), "seed " + seed + ": " + id.substring(0, 4) + " is not listed as uncontained");
            STATS.merge("crash quarantined", 1, Integer::sum);
        }
        if (damaged != null) STATS.merge("damaged records", 1, Integer::sum);
        Thread.sleep(100);
        if (!owning.isEmpty()) eq(0, crashed.launcher.started.size(), "seed " + seed + ": no adapter was started beside a possibly owned process");
        confirm.set(true);
        crashed.clock.addAndGet(61_000);
        waitFor(() -> !crashed.broker.health(true).contains("uncontained_sessions"), 8000, "seed " + seed + ": the confirmed retry to clear every quarantine");
        for (String id : owning) ok(fileHas(new File(new File(new File(image, "sessions"), id), "ownership.json"), "\"may_own\":false"), "seed " + seed + ": " + id.substring(0, 4) + " record cleared");
        crashed.broker.stop();
    }

    /** Random run, at a settled point: completions issued under old tokens are delivered; the current epoch must not change. */
    private static void injectStale(Run run, String where) {
        Rig rig = run.rig;
        for (String id : run.sessions) {
            if (run.deleted.contains(id)) continue;
            AcpLifecycle life = rig.broker.lifecycle(id);
            List<AcpLifecycle.Conn> seen = run.conns.get(id);
            List<AcpLifecycle.Op> ops = run.ops.get(id);
            if (life == null) continue;
            AcpLifecycle.Conn oldConn = null;
            if (seen != null) for (AcpLifecycle.Conn each : seen) if (!life.accepts(each)) { oldConn = each; break; }
            AcpLifecycle.Op oldOp = null;
            if (ops != null) for (AcpLifecycle.Op each : ops) if (!life.accepts(each)) { oldOp = each; break; }
            if (oldConn == null && oldOp == null) continue;
            String before = digest(rig, id, life);
            Fake carried = new Fake(true);
            if (oldOp != null) life.deliverStale(oldOp, carried); // launch results, stop and retry results, record writes by a stale holder
            if (oldConn != null) life.session.deliverStale(oldConn, oldOp);
            eq(before, digest(rig, id, life), where + ": a completion issued under an old token changed the current epoch of " + id.substring(0, 4));
            if (oldOp != null) eq(1, carried.stops, where + ": the process a stale launch result carried was not stopped");
            STATS.merge("stale injected", 1, Integer::sum);
        }
    }

    // --- the seeded random run ---------------------------------------------------------------------------------------------------

    private static final long[] SEEDS = new long[24];
    static { for (int i = 0; i < SEEDS.length; i++) SEEDS[i] = 7919L * (i + 1) + 13; }

    /** Everything one seed drives: the rigs (one per host lifetime), the sessions and the requests the phone had accepted. */
    private static final class Run {
        final Random random;
        final List<Rig> rigs = new ArrayList<>();
        Rig rig;
        final List<String> sessions = new ArrayList<>();
        final Map<String, List<String>> accepted = new HashMap<>(); // session -> prompt and settings ids accepted (202, not replayed)
        final Set<String> deleted = new HashSet<>();
        int counter;
        volatile String deleting;
        /** Every adapter record (token) observed live, per session: the old ones are what the stale completions are issued under. */
        final Map<String, List<AcpLifecycle.Conn>> conns = new HashMap<>();
        final Map<String, List<AcpLifecycle.Op>> ops = new HashMap<>();
        /** The crash injection: the host "dies" at the crashAfter-th write-ahead point (before a launch or a stop); its files are copied then. */
        final java.util.concurrent.atomic.AtomicInteger hookCalls = new java.util.concurrent.atomic.AtomicInteger();
        int crashAfter;
        volatile File crashCopy;

        Run(long seed) { random = new Random(seed); crashAfter = 1 + random.nextInt(6); }

        List<Fake> allAdapters() {
            List<Fake> all = new ArrayList<>();
            for (Rig each : rigs) all.addAll(each.launcher.started);
            return all;
        }
    }

    /** What the seeds did in all (printed as a NOTE line: a run that never deleted, quarantined or restarted would prove little). */
    private static final Map<String, Integer> STATS = new java.util.TreeMap<>();

    private static void randomInterleavings() throws Exception {
        long begin = System.nanoTime();
        for (long seed : SEEDS) {
            try {
                randomRun(seed);
            } catch (Throwable error) {
                throw new AssertionError("seed " + seed + ": " + error, error);
            }
        }
        long seconds = TimeUnit.NANOSECONDS.toSeconds(System.nanoTime() - begin);
        System.out.println("NOTE random: " + SEEDS.length + " seeds in " + seconds + " s, " + STATS);
        ok(seconds <= 30, "the random run is bounded to about 30 s (" + seconds + " s)");
        ok(STATS.getOrDefault("delete refused", 0) > 0 && STATS.getOrDefault("delete done", 0) > 0 && STATS.getOrDefault("quarantined", 0) > 0 && STATS.getOrDefault("restart", 0) > 0 && STATS.getOrDefault("accepted", 0) > 50,
            "the seeds exercised deletes (done and refused), quarantines, restarts and accepted requests: " + STATS);
    }

    private static void randomRun(long seed) throws Exception {
        final Run run = new Run(seed);
        run.rig = newRig(run, null);
        for (int step = 0; step < 36; step++) {
            String did = randomStep(run);
            STATS.merge(did, 1, Integer::sum);
            checkNow(run, "seed " + seed + " step " + step + " (" + did + ")");
            if (step % 12 == 11) {
                settle(run, "seed " + seed + " step " + step + " (" + did + ")");
                injectStale(run, "seed " + seed + " step " + step);
            }
        }
        // The end: every stop will confirm, the host shuts down, and a restart reconciles with the log.
        for (Fake each : run.allAdapters()) each.survivors.clear();
        run.rig.clock.addAndGet(70_000);
        Thread.sleep(60);
        run.rig.broker.stop();
        Rig last = new Rig(run.rig);
        run.rigs.add(last);
        run.rig = last;
        for (String id : run.sessions) {
            if (run.deleted.contains(id)) continue;
            for (String request : run.accepted.get(id)) {
                eq(1, responsesTo(last, id, request).size(), "seed " + seed + ": " + id.substring(0, 4) + " " + request + " answered exactly once after shutdown and restart");
                STATS.merge("accepted", 1, Integer::sum);
            }
        }
        for (Fake each : run.allAdapters()) ok(!each.residual && !(each.alive && each.stops == 0), "seed " + seed + ": a process tree is left after the final containment (alive " + each.alive + ", stops " + each.stops + ", survivors " + each.residual + ")");
        last.broker.stop();
        crashRestart(run, seed);
    }

    private static Rig newRig(Run run, Rig before) throws Exception {
        Rig made;
        if (before == null) made = new Rig(1);
        else {
            final boolean contained = sweepClean(run); // the start sweep's verdict: false while a process tree survives
            made = new Rig(before, contained, new AcpBroker.Containment() { @Override public boolean retry() { return sweepClean(run); } });
        }
        made.config.deleteWaitMillis = 400;
        final Rig crashSource = made;
        made.broker.hooks = new AcpLifecycle.Hooks() {
            @Override void deleteWaiting() {
                String id = run.deleting; // the delete runs on this thread: the answers of its stop are in the log now, whatever the wait ends with
                if (id == null) return;
                for (String request : run.accepted.get(id)) eq(1, responsesTo(run.rig, id, request).size(), id.substring(0, 4) + " " + request + " answered once by the delete's stop");
            }
            @Override void launchStarting(int epoch) { crashPoint(); }
            @Override void stopStarted(int epoch) { crashPoint(); }
            private void crashPoint() { // the write-ahead record is on disk and the effect has not happened: the host dies here
                if (run.hookCalls.incrementAndGet() == run.crashAfter && run.crashCopy == null) run.crashCopy = copyOf(crashSource.root);
            }
        };
        run.rigs.add(made);
        run.rig = made;
        return made;
    }

    private static String randomStep(Run run) throws Exception {
        Random random = run.random;
        Rig rig = run.rig;
        List<String> live = new ArrayList<>(run.sessions);
        live.removeAll(run.deleted);
        int pick = random.nextInt(100);
        if (live.isEmpty() || (pick < 8 && run.sessions.size() < 3)) {
            Fake adapter = flavoured(random);
            rig.launcher.prepare(adapter);
            Map<String, Object> made = rig.call("POST", "/v1/acp/sessions", AcpJson.object("harness", "test-acp"));
            if (status(made) == 201) { String id = (String) made.get("id"); run.sessions.add(id); run.accepted.put(id, new ArrayList<String>()); }
            Thread.sleep(15);
            return "create";
        }
        String id = live.get(random.nextInt(live.size()));
        if (pick < 30) {
            rig.launcher.prepare(flavoured(random));
            String request = "p" + (++run.counter);
            Map<String, Object> reply = rig.rpc(id, promptFrame(request, "go " + request));
            if (status(reply) == 202 && !Boolean.TRUE.equals(reply.get("replayed"))) run.accepted.get(id).add(request);
            Thread.sleep(15);
            return "prompt";
        }
        if (pick < 38) {
            String request = "m" + (++run.counter);
            Map<String, Object> reply = rig.rpc(id, setMode(request, "plan"));
            if (status(reply) == 202 && !Boolean.TRUE.equals(reply.get("replayed"))) run.accepted.get(id).add(request);
            return "settings";
        }
        if (pick < 44) { rig.rpc(id, AcpCoreCheck.cancelFrame()); return "cancel"; }
        if (pick < 52) { closeCall(rig, id); Thread.sleep(10); return "close"; }
        if (pick < 58) {
            run.deleting = id;
            Map<String, Object> reply = deleteCall(rig, id);
            run.deleting = null;
            if (status(reply) == 200) run.deleted.add(id);
            STATS.merge(status(reply) == 200 ? "delete done" : "delete refused", 1, Integer::sum);
            return "delete";
        }
        if (pick < 68) {
            List<Fake> processes = running(run);
            if (!processes.isEmpty()) processes.get(random.nextInt(processes.size())).die(1 + random.nextInt(3));
            Thread.sleep(15);
            return "adapter exit";
        }
        if (pick < 82) { answerAdapters(run); Thread.sleep(10); return "adapter answers"; }
        if (pick < 90) {
            List<Fake> all = run.allAdapters();
            if (!all.isEmpty()) {
                Fake each = all.get(all.size() - 1 - random.nextInt(Math.min(2, all.size())));
                if (each.survivors.isEmpty()) each.survivors.add(100 + random.nextInt(900)); else each.survivors.clear(); // a stop that fails, then one that succeeds
            }
            return "stop failure toggled";
        }
        if (pick < 95) { run.rig.clock.addAndGet(new long[] {500, 5_000, 21_000, 61_000}[random.nextInt(4)]); Thread.sleep(40); return "time passes"; }
        run.rig.broker.stop(); // shutdown and restart
        for (Fake each : run.allAdapters()) if (random.nextBoolean()) each.survivors.clear();
        run.rig = newRig(run, run.rig);
        return "restart";
    }

    /** A fake adapter with the faults the run mixes in: none, an unconfirmed stop, or a start that never completes. */
    private static Fake flavoured(Random random) {
        Fake adapter = new Fake(true);
        int kind = random.nextInt(10);
        if (kind == 0) adapter.survivors.add(1000 + random.nextInt(9000));
        else if (kind == 1) adapter.slowInitialize = true;
        return adapter;
    }

    private static List<Fake> running(Run run) {
        List<Fake> out = new ArrayList<>();
        for (Fake each : run.allAdapters()) if (each.alive) out.add(each);
        return out;
    }

    /** The adapters answer what they were sent: a prompt ends, a settings call is accepted (the rest of the time they stay silent, which is the point). */
    private static void answerAdapters(Run run) {
        for (Fake each : running(run)) {
            Map<String, Object> frame;
            while ((frame = each.inbox.poll()) != null) {
                Object method = frame.get("method"), id = frame.get("id");
                if ("session/prompt".equals(method) && id != null) each.reply(id, AcpJson.object("stopReason", "end_turn"));
                else if ("session/set_mode".equals(method) && id != null && run.random.nextBoolean()) each.reply(id, new LinkedHashMap<String, Object>());
            }
        }
    }

    /** What a sweep of the device finds: clean when no process tree survives (a tree whose stop reported survivors, and whose survivors are still there). A clean sweep has killed what was left. */
    private static boolean sweepClean(Run run) {
        boolean clean = true;
        for (Fake each : run.allAdapters()) if (each.residual && !each.survivors.isEmpty()) clean = false;
        if (clean) for (Fake each : run.allAdapters()) each.residual = false;
        return clean;
    }

    /**
     * The invariants that hold at every instant. They are read one session and one adapter after the other, so a reading that a transition cut across (one stop ends as
     * the next start begins) shows two adapters that were never there together: such a reading is no instant. A violation counts only when nothing moved while it was read.
     */
    private static void checkNow(Run run, String where) {
        for (int attempt = 0; ; attempt++) {
            String before = motion(run);
            try {
                checkInvariants(run, where);
                return;
            } catch (AssertionError broken) {
                if (before.equals(motion(run)) || attempt >= 200) throw broken;
                Thread.yield();
            }
        }
    }

    /** What a transition changes and the invariants read: the lifecycles' states, epochs and reservations, the adapters' lives and the slots in use. */
    private static String motion(Run run) {
        Rig rig = run.rig;
        StringBuilder out = new StringBuilder();
        for (String id : run.sessions) {
            if (run.deleted.contains(id)) continue;
            AcpLifecycle life = rig.broker.lifecycle(id);
            if (life == null) { out.append("none;"); continue; }
            AcpLifecycle.View view = life.view();
            out.append(view.state).append(life.epoch()).append(view.slot).append(view.gate).append(rig.gate.holds(id)).append(';');
        }
        for (Fake each : run.allAdapters()) out.append(each.alive).append(each.stops).append(each.residual).append(';');
        return out.append(rig.broker.liveSlots()).toString();
    }

    private static void checkInvariants(Run run, String where) {
        Rig rig = run.rig;
        int outside = 0;
        for (Fake each : run.allAdapters()) if ((each.alive && each.stops == 0) || each.residual) outside++; // a stop attempt that left survivors is not containment
        ok(outside <= 1, where + ": two live or surviving process trees for one slot (" + outside + ")");
        int active = 0, quarantined = 0;
        for (String id : run.sessions) {
            if (run.deleted.contains(id)) continue;
            AcpLifecycle life = rig.broker.lifecycle(id);
            ok(life != null, where + ": the session " + id + " is gone from the table");
            AcpLifecycle.View view = life.view();
            AcpLifecycle.Conn liveConn = life.live();
            if (liveConn != null) { // remember the tokens seen live: the old ones are what stale completions are issued under
                List<AcpLifecycle.Conn> seen = run.conns.get(id);
                if (seen == null) { seen = new ArrayList<>(); run.conns.put(id, seen); }
                if (!seen.contains(liveConn)) seen.add(liveConn);
            }
            AcpLifecycle.Op lastOp = life.latest(); // operations too: a retry or a stop of the same epoch is a different token
            if (lastOp != null) {
                List<AcpLifecycle.Op> seenOps = run.ops.get(id);
                if (seenOps == null) { seenOps = new ArrayList<>(); run.ops.put(id, seenOps); }
                if (!seenOps.contains(lastOp)) seenOps.add(lastOp);
            }
            if (view.state == AcpLifecycle.State.QUARANTINED) { quarantined++; STATS.merge("quarantined", 1, Integer::sum); }
            else if (view.state != AcpLifecycle.State.GONE) active++;
            if (view.state != AcpLifecycle.State.GONE) ok(view.slot, where + ": " + id.substring(0, 4) + " is " + view.state + " and its slot is not held");
            for (String request : run.accepted.get(id)) ok(responsesTo(rig, id, request).size() <= 1, where + ": " + id.substring(0, 4) + " " + request + " answered twice");
        }
        // the device has one slot for adapters; sessions quarantined at a restart each keep a place, but nothing else is admitted beside them
        ok(active <= 1 && (quarantined == 0 || active == 0), where + ": " + active + " adapters beside " + quarantined + " quarantined sessions (slots " + rig.broker.liveSlots() + ")");
        // a process tree is owned: while it is alive or has survived a stop, its session's lifecycle is starting, live, stopping or quarantined (never gone), and a deleted session left none
        for (Rig each : run.rigs) {
            for (Fake process : each.launcher.started) {
                if (!((process.alive && process.stops == 0) || process.residual)) continue;
                String owner = each.launcher.owners.get(process);
                ok(!run.deleted.contains(owner), where + ": the deleted session " + owner.substring(0, 4) + " left a process tree");
                AcpLifecycle.State state = rig.broker.lifecycle(owner).state();
                ok(state != AcpLifecycle.State.GONE, where + ": a process tree of " + owner.substring(0, 4) + " runs outside a lifecycle (it is gone)");
            }
        }
    }

    /**
     * Waits for the asynchronous work the last steps set going: releases of the reservation, starts that will be answered, stops, the adapters' last words, a timer that came due.
     * Then the invariants about the reservation: it is released exactly when the lifecycle is gone. What follows (stale completions, compared before and after) needs the
     * sessions at rest: a session that is still starting, or still hearing its adapter, would change by itself between the two readings.
     */
    private static void settle(Run run, String where) throws Exception {
        long until = System.currentTimeMillis() + ceiling(5000);
        String last = "";
        while (System.currentTimeMillis() < until) {
            tickNow(run); // what is due on the fake clock is acted on here and now, not whenever the broker's ticker thread gets its turn
            last = reservationProblem(run);
            if (last == null) return;
            Thread.sleep(20);
        }
        throw new AssertionError(where + ": " + last);
    }

    private static void tickNow(Run run) {
        long now = run.rig.clock.get();
        for (String id : run.sessions) {
            if (run.deleted.contains(id)) continue;
            AcpLifecycle life = run.rig.broker.lifecycle(id);
            if (life != null) life.session.tick(now);
        }
    }

    /** A start that stays starting for good: its adapter has initialize and will never answer it (the "slow" flavour). */
    private static boolean stuckStart(Run run, String id) {
        for (Rig each : run.rigs)
            for (Fake fake : each.launcher.started)
                if (id.equals(each.launcher.owners.get(fake)) && fake.alive && fake.stops == 0 && fake.slowInitialize && fake.methods.contains("initialize")) return true;
        return false;
    }

    /** Why the session is not at rest (work under way that changes it with nothing more from outside), or null. */
    private static String inMotion(Run run, AcpLifecycle life, AcpLifecycle.View view, String sessionState) {
        if (view.state == AcpLifecycle.State.STOPPING) return "its stop is running";
        if ((view.state == AcpLifecycle.State.STARTING || sessionState.equals("starting")) && !stuckStart(run, life.id)) return "it is still starting";
        if (view.state == AcpLifecycle.State.LIVE) {
            AcpLifecycle.Conn conn = life.live();
            if (conn != null && conn.adapter instanceof Fake) {
                Fake fake = (Fake) conn.adapter;
                if (!fake.alive) return "its adapter has exited and the exit is not handled yet";
                if (!fake.stdout.drained()) return "what its adapter said is not handled yet";
            }
        }
        if (sessionState.equals("queued") && run.rig.broker.liveSlots() == 0) return "it is queued and the slot is free";
        return null;
    }

    private static String reservationProblem(Run run) {
        Rig rig = run.rig;
        int held = 0, quarantined = 0, gates = 0;
        for (String id : run.sessions) {
            if (run.deleted.contains(id)) {
                if (rig.gate.holds(id)) return "the gate of the deleted session " + id.substring(0, 4) + " is still held";
                continue;
            }
            AcpLifecycle life = rig.broker.lifecycle(id);
            AcpLifecycle.View view = life.view();
            if (view.settling || view.admitting) return "not settled: " + id.substring(0, 4);
            boolean gate = rig.gate.holds(id);
            Map<String, Object> snapshot = rig.snapshot(id);
            String sessionState = (String) snapshot.get("state");
            String moving = inMotion(run, life, view, sessionState);
            if (moving != null) return "not at rest: " + id.substring(0, 4) + ": " + moving;
            if (view.state == AcpLifecycle.State.GONE) {
                if (view.slot || gate) return id.substring(0, 4) + " is gone and still holds " + (view.slot ? "its slot " : "") + (gate ? "its gate" : "");
            } else {
                held++;
                if (!view.slot) return id.substring(0, 4) + " is " + view.state + " and holds no slot";
                if (view.state == AcpLifecycle.State.QUARANTINED) quarantined++;
                if (view.state == AcpLifecycle.State.STARTING && !gate) return id.substring(0, 4) + " is starting and holds no gate";
                if (gate) gates++;
                if (view.state == AcpLifecycle.State.LIVE && (sessionState.equals("running") || sessionState.equals("requires_action")) && !gate) return id.substring(0, 4) + " runs a turn without the device gate";
            }
            if (gate != view.gate) return id.substring(0, 4) + " the gate and the lifecycle disagree";
            // every accepted request is answered once its turn is over, and every settings call once its adapter is not live any more
            // Terminal answers are required wherever no turn can legitimately be open: a prompt may be open only while the session is queued, starting, running or waiting on a request
            // (a turn the implementation still retains elsewhere does not excuse a missing answer); a settings call only while its adapter is live.
            boolean turnMayBeOpen = sessionState.equals("queued") || sessionState.equals("starting") || sessionState.equals("running") || sessionState.equals("requires_action");
            if (!turnMayBeOpen && snapshot.get("turn") != null) return id.substring(0, 4) + " is " + sessionState + " and still holds a turn";
            for (String request : run.accepted.get(id)) {
                boolean prompt = request.startsWith("p");
                boolean due = prompt ? !turnMayBeOpen : view.state != AcpLifecycle.State.LIVE;
                int answers = responsesTo(rig, id, request).size();
                if (due && answers != 1) return id.substring(0, 4) + " " + request + " has " + answers + " answers at a boundary where it must have one (" + view.state + ", " + sessionState + ")";
            }
        }
        if (quarantined > 0 && gates == 0) return quarantined + " sessions are quarantined and nobody holds the device gate";
        if (rig.broker.liveSlots() != held + rig.broker.recoveryHeld()) return "slots in use " + rig.broker.liveSlots() + " but " + held + " session lifecycles and " + rig.broker.recoveryHeld() + " recovery lifecycles are not gone";
        return null;
    }
}
