package com.vokativ.phoneagent.authlab;

import java.io.IOException;
import java.util.function.LongSupplier;

/**
 * Whether this device can run Linux mode at all (docs/LINUX_VM_MODE.md): the rule the Linux surfaces on both sides hang on. The host
 * shows its own Linux switch and notices, and advertises the "vm" backend to phones, only when this says SUPPORTED.
 *
 * SUPPORTED needs every one of: Android 15 or later (SDK 35), the platform's virtualization feature, the non-protected-VM property
 * ro.boot.hypervisor.vm.supported equal to "1", the system Terminal app installed (a disabled one counts), at least 4 GB of RAM and
 * 16 GB of data storage in total (capacity, not free space). It is the check of ToolsLabActivity.vmProbe, from public APIs only: no
 * VirtualMachineManager (a system API), no privileged permission, no brand or model list. A Pixel with firmware that lacks the
 * support fails it; an Exynos or MediaTek device that has it passes.
 *
 * A fact that cannot be read leaves the answer UNKNOWN, never SUPPORTED. A fact that reads as a plain "no" is UNSUPPORTED even if
 * another could not be read. Only SUPPORTED counts as positive; the other two are treated the same by every caller.
 *
 * No Android in here (a plain JVM tests it, tests/LinuxCapabilityCheck.java): the facts come from a {@link Probe}, LinuxMode's
 * supplies the real ones. Reading them can take a moment (a child process), so {@link #state()} is for a background thread; it
 * keeps the answer for a short time so a burst of callers costs one read, and a new process reads afresh.
 */
final class LinuxCapability {
    enum State { SUPPORTED, UNSUPPORTED, UNKNOWN }

    /** The facts. Each throws IOException when it cannot be read; a plain "no" is a returned false, an empty string or a zero. */
    interface Probe {
        int sdk() throws IOException;

        boolean virtualizationFeature() throws IOException;

        /** The value of ro.boot.hypervisor.vm.supported: "" when the property is not set. */
        String nonProtectedVmProperty() throws IOException;

        /** The system Terminal app is installed, including when it is disabled. */
        boolean terminalInstalled() throws IOException;

        long totalRamBytes() throws IOException;

        long totalDataBytes() throws IOException;
    }

    static final int MIN_SDK = 35;
    static final long MIN_RAM_BYTES = 4_000_000_000L, MIN_DATA_BYTES = 16_000_000_000L;
    /** How long a SUPPORTED or UNSUPPORTED answer is kept, and how long UNKNOWN is (a failed read is tried again sooner). */
    static final long TTL_MS = 60_000, UNKNOWN_TTL_MS = 10_000;

    private final Probe probe;
    private final LongSupplier clock;
    private State cached;
    private long cachedAt;

    LinuxCapability(Probe probe, LongSupplier clock) { this.probe = probe; this.clock = clock; }

    /** The answer, read afresh when the kept one is older than its time to live. May run the probe: never on the main thread. */
    synchronized State state() {
        long now = clock.getAsLong();
        if (cached != null && now - cachedAt >= 0 && now - cachedAt < (cached == State.UNKNOWN ? UNKNOWN_TTL_MS : TTL_MS)) return cached;
        cached = evaluate(probe);
        cachedAt = now;
        return cached;
    }

    static State evaluate(Probe probe) {
        boolean unreadable = false;
        try {
            if (probe.sdk() < MIN_SDK) return State.UNSUPPORTED;
        } catch (IOException | RuntimeException e) { unreadable = true; }
        try {
            if (!probe.virtualizationFeature()) return State.UNSUPPORTED;
        } catch (IOException | RuntimeException e) { unreadable = true; }
        try {
            if (!"1".equals(probe.nonProtectedVmProperty())) return State.UNSUPPORTED;
        } catch (IOException | RuntimeException e) { unreadable = true; }
        try {
            if (!probe.terminalInstalled()) return State.UNSUPPORTED;
        } catch (IOException | RuntimeException e) { unreadable = true; }
        try {
            long ram = probe.totalRamBytes();
            if (ram <= 0) unreadable = true; // the platform reports no size: not a reading
            else if (ram < MIN_RAM_BYTES) return State.UNSUPPORTED;
        } catch (IOException | RuntimeException e) { unreadable = true; }
        try {
            long data = probe.totalDataBytes();
            if (data <= 0) unreadable = true;
            else if (data < MIN_DATA_BYTES) return State.UNSUPPORTED;
        } catch (IOException | RuntimeException e) { unreadable = true; }
        return unreadable ? State.UNKNOWN : State.SUPPORTED;
    }
}
