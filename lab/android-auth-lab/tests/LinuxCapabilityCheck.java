package com.vokativ.phoneagent.authlab;

import java.io.IOException;
import java.util.function.LongSupplier;

/**
 * Plain-JVM checks of LinuxCapability (no Android needed): the rule on fact sets fed through a fake probe. All facts true is SUPPORTED; each
 * one false alone is UNSUPPORTED; each one unreadable alone is UNKNOWN; Android 14 is UNSUPPORTED; a Pixel-like set on firmware without the
 * non-protected VM property stays UNSUPPORTED; an Exynos-like set that has every fact passes (no brand decides); the answer is kept for its
 * time to live and read afresh after it, UNKNOWN sooner than the others. Prints one line per failed check and
 * "linux-capability-check: N/M passed"; the exit code is 1 if any failed. Run by tests/test_linux_capability.py.
 */
public final class LinuxCapabilityCheck {
    private static int passed, total;

    /** Facts of a device; the Boolean and String fields set to {@code null}, and the flags, make that fact unreadable. */
    private static class Facts implements LinuxCapability.Probe {
        int sdk = 35;
        Boolean feature = true, terminal = true;
        String property = "1";
        long ram = 8_000_000_000L, data = 128_000_000_000L;
        int reads;
        boolean sdkUnreadable, ramUnreadable, dataUnreadable;

        @Override public int sdk() throws IOException { reads++; if (sdkUnreadable) throw new IOException("sdk"); return sdk; }
        @Override public boolean virtualizationFeature() throws IOException { if (feature == null) throw new IOException("feature"); return feature; }
        @Override public String nonProtectedVmProperty() throws IOException { if (property == null) throw new IOException("getprop timed out"); return property; }
        @Override public boolean terminalInstalled() throws IOException { if (terminal == null) throw new IOException("package manager"); return terminal; }
        @Override public long totalRamBytes() throws IOException { if (ramUnreadable) throw new IOException("ram"); return ram; }
        @Override public long totalDataBytes() throws IOException { if (dataUnreadable) throw new IOException("storage"); return data; }
    }

    public static void main(String[] args) {
        rule();
        keptAnswer();
        System.out.println("linux-capability-check: " + passed + "/" + total + " passed");
        System.exit(passed == total ? 0 : 1);
    }

    private static void check(String name, boolean ok) {
        total++;
        if (ok) passed++;
        else System.out.println("FAIL " + name);
    }

    private static LinuxCapability.State of(Facts facts) { return LinuxCapability.evaluate(facts); }

    private static void rule() {
        check("every fact true is SUPPORTED", of(new Facts()) == LinuxCapability.State.SUPPORTED);
        check("exactly the thresholds are SUPPORTED", supportedAtLimits());

        Facts f = new Facts(); f.sdk = 34;
        check("Android 14 (SDK 34) is UNSUPPORTED", of(f) == LinuxCapability.State.UNSUPPORTED);
        f = new Facts(); f.sdk = 36;
        check("a later SDK is SUPPORTED", of(f) == LinuxCapability.State.SUPPORTED);
        f = new Facts(); f.feature = false;
        check("no virtualization feature is UNSUPPORTED", of(f) == LinuxCapability.State.UNSUPPORTED);
        for (String value : new String[] {"0", "", "true", "1 ", "2"}) {
            f = new Facts(); f.property = value;
            check("property '" + value + "' is UNSUPPORTED", of(f) == LinuxCapability.State.UNSUPPORTED);
        }
        f = new Facts(); f.terminal = false;
        check("no system Terminal is UNSUPPORTED", of(f) == LinuxCapability.State.UNSUPPORTED);
        f = new Facts(); f.ram = 3_999_999_999L;
        check("RAM under 4 GB is UNSUPPORTED", of(f) == LinuxCapability.State.UNSUPPORTED);
        f = new Facts(); f.data = 15_999_999_999L;
        check("data storage under 16 GB is UNSUPPORTED", of(f) == LinuxCapability.State.UNSUPPORTED);

        f = new Facts(); f.sdkUnreadable = true;
        check("unreadable SDK is UNKNOWN", of(f) == LinuxCapability.State.UNKNOWN);
        f = new Facts(); f.feature = null;
        check("unreadable feature is UNKNOWN", of(f) == LinuxCapability.State.UNKNOWN);
        f = new Facts(); f.property = null;
        check("unreadable property (getprop failed or timed out) is UNKNOWN", of(f) == LinuxCapability.State.UNKNOWN);
        f = new Facts(); f.terminal = null;
        check("unreadable Terminal lookup is UNKNOWN", of(f) == LinuxCapability.State.UNKNOWN);
        f = new Facts(); f.ramUnreadable = true;
        check("unreadable RAM is UNKNOWN", of(f) == LinuxCapability.State.UNKNOWN);
        f = new Facts(); f.dataUnreadable = true;
        check("unreadable storage is UNKNOWN", of(f) == LinuxCapability.State.UNKNOWN);
        f = new Facts(); f.ram = 0;
        check("a RAM size of zero is no reading: UNKNOWN", of(f) == LinuxCapability.State.UNKNOWN);
        f = new Facts(); f.data = -1;
        check("a negative storage size is no reading: UNKNOWN", of(f) == LinuxCapability.State.UNKNOWN);
        f = new Facts(); f.sdkUnreadable = true; f.property = null; f.feature = null;
        check("several unreadable facts are UNKNOWN", of(f) == LinuxCapability.State.UNKNOWN);
        f = new Facts(); f.property = null; f.terminal = false;
        check("a plain no beats an unreadable fact: UNSUPPORTED", of(f) == LinuxCapability.State.UNSUPPORTED);
        f = new Facts(); f.sdkUnreadable = true; f.ram = 1_000_000_000L;
        check("an unreadable SDK does not hide a plain no (RAM): UNSUPPORTED", of(f) == LinuxCapability.State.UNSUPPORTED);

        // A Pixel (Google brand, Terminal installed, plenty of RAM) whose firmware lacks the non-protected VM property: not eligible, brand or not.
        f = new Facts(); f.property = "";
        check("Pixel-like set on firmware without the VM property is UNSUPPORTED", of(f) == LinuxCapability.State.UNSUPPORTED);
        f = new Facts(); f.sdk = 34; f.terminal = false; f.property = "";
        check("a Pixel-like set on old firmware (no Terminal, no property, SDK 34) is UNSUPPORTED", of(f) == LinuxCapability.State.UNSUPPORTED);
        // An Exynos-like set: a Galaxy that has the feature, the property, the Terminal, 12 GB and 256 GB. The rule never looks at brand or model.
        f = new Facts(); f.ram = 12_000_000_000L; f.data = 256_000_000_000L;
        check("an Exynos-like set with every fact passes", of(f) == LinuxCapability.State.SUPPORTED);
        // A disabled Terminal still counts: terminalInstalled() is the installed question, the probe includes disabled components.
        f = new Facts(); f.terminal = true;
        check("an installed Terminal (enabled or not) is enough", of(f) == LinuxCapability.State.SUPPORTED);

        // A probe that throws something other than IOException is also an unreadable fact, never SUPPORTED.
        LinuxCapability.Probe broken = new Facts() { @Override public long totalRamBytes() { throw new IllegalStateException("service gone"); } };
        check("a runtime failure while reading is UNKNOWN", LinuxCapability.evaluate(broken) == LinuxCapability.State.UNKNOWN);
    }

    private static boolean supportedAtLimits() {
        Facts f = new Facts();
        f.sdk = LinuxCapability.MIN_SDK;
        f.ram = LinuxCapability.MIN_RAM_BYTES;
        f.data = LinuxCapability.MIN_DATA_BYTES;
        return of(f) == LinuxCapability.State.SUPPORTED && LinuxCapability.MIN_SDK == 35 && LinuxCapability.MIN_RAM_BYTES == 4_000_000_000L && LinuxCapability.MIN_DATA_BYTES == 16_000_000_000L;
    }

    // --- The kept answer ---

    private static void keptAnswer() {
        final long[] now = {5_000L};
        LongSupplier clock = new LongSupplier() { @Override public long getAsLong() { return now[0]; } };
        Facts facts = new Facts();
        LinuxCapability capability = new LinuxCapability(facts, clock);
        check("first state reads the facts", capability.state() == LinuxCapability.State.SUPPORTED && facts.reads == 1);
        now[0] += LinuxCapability.TTL_MS - 1;
        facts.feature = false; // the device changed, but the kept answer has not expired
        check("a SUPPORTED answer is kept within its time to live", capability.state() == LinuxCapability.State.SUPPORTED && facts.reads == 1);
        now[0] += 1;
        check("after the time to live the facts are read afresh", capability.state() == LinuxCapability.State.UNSUPPORTED && facts.reads == 2);
        now[0] += LinuxCapability.UNKNOWN_TTL_MS;
        check("an UNSUPPORTED answer is kept for the longer time, not the UNKNOWN one", facts.reads == 2 && capability.state() == LinuxCapability.State.UNSUPPORTED && facts.reads == 2);

        Facts shaky = new Facts(); shaky.property = null;
        LinuxCapability other = new LinuxCapability(shaky, clock);
        check("UNKNOWN on a failed read", other.state() == LinuxCapability.State.UNKNOWN && shaky.reads == 1);
        now[0] += LinuxCapability.UNKNOWN_TTL_MS - 1;
        check("UNKNOWN is kept just below its short time to live", other.state() == LinuxCapability.State.UNKNOWN && shaky.reads == 1);
        shaky.property = "1";
        now[0] += 1;
        check("UNKNOWN is read again after its short time to live and can become SUPPORTED", other.state() == LinuxCapability.State.SUPPORTED && shaky.reads == 2);
        check("UNKNOWN time to live is shorter than the others", LinuxCapability.UNKNOWN_TTL_MS < LinuxCapability.TTL_MS);

        now[0] -= 1_000_000L; // the clock went backwards: the kept answer cannot be trusted, read afresh
        shaky.feature = false;
        check("a clock that went back reads afresh", other.state() == LinuxCapability.State.UNSUPPORTED && shaky.reads == 3);

        LinuxCapability restarted = new LinuxCapability(new Facts(), clock); // a new process has no kept answer
        check("a new instance (a new process) reads the facts itself", restarted.state() == LinuxCapability.State.SUPPORTED);
    }
}
