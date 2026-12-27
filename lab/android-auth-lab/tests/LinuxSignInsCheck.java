package com.vokativ.phoneagent.authlab;

/**
 * The Linux-mode sign-in check's phone side and the words of the Linux label and its modal (owner, 13 November 2026), run on the workstation:
 * which device answers are states and which are "unknown", the words under an agent's name, and the licences sentence of the phone's Settings. Prints PASS or FAIL per check (tests/test_linux_signins.py reads them) and ALL PASS at the end.
 */
public final class LinuxSignInsCheck {
    interface Body { void run() throws Exception; }

    static int failures;

    static void check(String name, Body body) {
        try {
            body.run();
            System.out.println("PASS " + name);
        } catch (Throwable error) {
            failures++;
            System.out.println("FAIL " + name + "\t" + error);
        }
    }

    static void expect(boolean condition, String message) { if (!condition) throw new AssertionError(message); }

    static int words(String text) { return text.trim().split("\\s+").length; }

    public static void main(String[] args) {
        check("only the three device words are states, anything else is unknown", new Body() { @Override public void run() {
            expect(LinuxSignIns.known("signed_in") && LinuxSignIns.known("signed_out") && LinuxSignIns.known("unknown"), "three words");
            expect(!LinuxSignIns.known("") && !LinuxSignIns.known("SIGNED_OUT") && !LinuxSignIns.known("maybe") && !LinuxSignIns.known(null), "others");
            expect(LinuxSignIns.signedIn("signed_in") == Boolean.TRUE, "in");
            expect(LinuxSignIns.signedIn("signed_out") == Boolean.FALSE, "out");
            expect(LinuxSignIns.signedIn("unknown") == null && LinuxSignIns.signedIn("x") == null && LinuxSignIns.signedIn(null) == null, "unknown is never signed out");
        } });
        check("the words under an agent's name", new Body() { @Override public void run() {
            expect(LinuxSignIns.note(null, null, false, null) == null, "never checked keeps Not confirmed yet");
            expect(Wording.CHECK_FAILED.equals(LinuxSignIns.note(null, 5L, true, null)), "a check that could not tell says so");
            expect("Signed in. Checked just now".equals(LinuxSignIns.note(Boolean.TRUE, 0L, false, null)), LinuxSignIns.note(Boolean.TRUE, 0L, false, null));
            expect("Signed in. Checked 3 hours ago".equals(LinuxSignIns.note(Boolean.TRUE, 3 * 3600L, false, null)), "age");
            expect(LinuxSignIns.note(Boolean.TRUE, null, false, null) == null, "no time, the plain word");
            String out = LinuxSignIns.note(Boolean.FALSE, 10L, false, "Pixel Tablet");
            expect(out.contains("Not signed in") && out.contains("Pixel Tablet") && out.contains("check again"), out);
            expect(LinuxSignIns.note(Boolean.FALSE, null, false, null).contains("your spare phone or tablet"), "D61: the device by its name, else the fixed words");
        } });
        check("the licences sentence is the owner's own on the phone's Settings", new Body() { @Override public void run() {
            expect("Based on a lot of good work from the open source community. Here are the licences.".equals(Wording.LICENCES_NOTE), "phone Settings");
            expect("Licences".equals(Wording.LICENCES_TITLE) && "Licences".equals(Wording.LICENCES_BUTTON), "the item keeps its name");
        } });
        System.out.println(failures == 0 ? "ALL PASS" : failures + " FAILED");
        System.exit(failures == 0 ? 0 : 1);
    }
}
