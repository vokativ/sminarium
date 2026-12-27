package com.vokativ.phoneagent.authlab;

import java.nio.charset.StandardCharsets;

/**
 * src/DotenvResidue.java on the workstation, no Android classes: what the vault does with a python-dotenv temporary file (.vibe/.tmp_*)
 * left by an interrupted key write (FC4-1-02). The files and the vault are applied on the device (VaultTest, "dotenv_*" checks).
 * Prints PASS or FAIL per check (tests/test_dotenv_residue.py reads them).
 */
public final class DotenvResidueCheck {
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

    static void expect(boolean condition, String what) {
        if (!condition) throw new AssertionError(what);
    }

    static byte[] bytes(String text) { return text.getBytes(StandardCharsets.UTF_8); }

    public static void main(String[] args) {
        byte[] oldEnv = bytes("MISTRAL_API_KEY=old-key-1111\n"), newEnv = bytes("MISTRAL_API_KEY=new-key-2222\n");
        long early = 1_000_000L, late = 2_000_000L;

        check("a complete leftover newer than .env is promoted, so the seal holds the newer key", () ->
            expect(DotenvResidue.decide(newEnv, late, oldEnv, early) == DotenvResidue.Verdict.PROMOTE, "not promoted"));
        check("a complete leftover with no .env at all (the first sign-in was interrupted) is promoted", () ->
            expect(DotenvResidue.decide(newEnv, late, null, 0) == DotenvResidue.Verdict.PROMOTE, "not promoted"));
        check("a complete leftover older than .env is deleted after the seal, never promoted over the newer key", () ->
            expect(DotenvResidue.decide(oldEnv, early, newEnv, late) == DotenvResidue.Verdict.DISCARD_AFTER_SEAL, "not discarded"));
        check("the same time with other content cannot be decided: unresolved", () ->
            expect(DotenvResidue.decide(newEnv, late, oldEnv, late) == DotenvResidue.Verdict.UNRESOLVED, "decided"));
        check("a leftover that repeats .env is deleted after the seal", () ->
            expect(DotenvResidue.decide(oldEnv, late, oldEnv, early) == DotenvResidue.Verdict.DISCARD_AFTER_SEAL, "kept"));
        check("an empty or blank leftover holds no key and is deleted without a sealed copy", () -> {
            expect(DotenvResidue.decide(bytes(""), late, null, 0) == DotenvResidue.Verdict.EMPTY, "empty, no .env");
            expect(DotenvResidue.decide(bytes(" \n\r\n"), late, oldEnv, early) == DotenvResidue.Verdict.EMPTY, "blank");
        });
        check("a fragment (no line feed at the end) is deleted only when there is a .env to be sealed", () -> {
            byte[] fragment = bytes("MISTRAL_API_KEY=new-ke");
            expect(DotenvResidue.decide(fragment, late, oldEnv, early) == DotenvResidue.Verdict.DISCARD_AFTER_SEAL, "with .env");
            expect(DotenvResidue.decide(fragment, late, null, 0) == DotenvResidue.Verdict.UNRESOLVED, "without .env");
        });
        check("a file that is not text, or has no KEY=value line, is not a complete write", () -> {
            expect(!DotenvResidue.complete(new byte[] {(byte) 0xff, (byte) 0xfe, '\n'}), "binary");
            expect(!DotenvResidue.complete(bytes("# only a comment\n\n")), "comment only");
            expect(DotenvResidue.complete(bytes("# note\nexport MISTRAL_API_KEY=\"x y\"\nOTHER=1\n")), "export form");
            expect(DotenvResidue.decide(new byte[] {(byte) 0xff, '\n'}, late, null, 0) == DotenvResidue.Verdict.UNRESOLVED, "binary without .env");
        });
        check("with the sealed copy at hand, a leftover is deleted only if the copy holds its lines", () -> {
            expect(DotenvResidue.decideSealed(oldEnv, oldEnv) == DotenvResidue.Verdict.DISCARD_AFTER_SEAL, "same key");
            expect(DotenvResidue.decideSealed(newEnv, oldEnv) == DotenvResidue.Verdict.UNRESOLVED, "other key");
            expect(DotenvResidue.decideSealed(newEnv, null) == DotenvResidue.Verdict.UNRESOLVED, "no sealed .env");
            expect(DotenvResidue.decideSealed(bytes("\n"), null) == DotenvResidue.Verdict.EMPTY, "blank");
            expect(DotenvResidue.decideSealed(bytes("MISTRAL_API_KEY=old-k"), oldEnv) == DotenvResidue.Verdict.DISCARD_AFTER_SEAL, "fragment of the held key");
            expect(DotenvResidue.decideSealed(bytes("MISTRAL_API_KEY=old-key-1111\r\n"), oldEnv) == DotenvResidue.Verdict.DISCARD_AFTER_SEAL, "CRLF");
            expect(DotenvResidue.decideSealed(bytes("MISTRAL_API_KEY=old-key-1111\nEXTRA=1\n"), oldEnv) == DotenvResidue.Verdict.UNRESOLVED, "extra line");
        });
        System.out.println(failures == 0 ? "ALL PASS" : "FAILURES " + failures);
        System.exit(failures == 0 ? 0 : 1);
    }
}
