package com.vokativ.phoneagent.authlab;

import java.io.File;
import java.nio.charset.StandardCharsets;
import java.nio.file.Files;

/**
 * LoginLinkChannel (src/LoginLinkChannel.java) on a JVM: the one right shape comes through whole and the file is gone after the
 * read; every wrong shape is ignored and its file is gone too; clear() removes the file and its temporary sibling. Prints
 * "PASS name" or "FAIL name<TAB>detail" and "ALL PASS" last. Not shipped.
 */
public final class LoginLinkChannelCheck {
    private static int failed;
    private static final String TOKEN = "complete_token=0123456789abcdef0123456789abcdef";
    private static final String LINK = "https://login.mistral.test/vibe/sign-in?process=abc123&" + TOKEN + "&x=%6Ben";

    public static void main(String[] args) throws Exception {
        File dir = Files.createTempDirectory("login-link-check").toFile();
        File file = LoginLinkChannel.file(dir, "20261102T000000Z-test");
        check("no file: null", LoginLinkChannel.take(file) == null);
        check("a null file is null", LoginLinkChannel.take(null) == null);

        write(file, "{\"sign_in_url\": \"" + LINK + "\"}\n");
        String got = LoginLinkChannel.take(file);
        check("the link comes through whole, token and escapes unmodified", LINK.equals(got));
        check("the file is gone after the read", !file.exists());

        write(file, "{\"sign_in_url\": \"" + LINK + "\"}"); // no final newline is fine
        check("one line without a final newline", LINK.equals(LoginLinkChannel.take(file)) && !file.exists());

        StringBuilder big = new StringBuilder("https://x.test/?a=");
        while (big.length() < 5000) big.append('A');
        String[][] wrong = {
            {"not https", "{\"sign_in_url\": \"http://login.mistral.test/x\"}\n"},
            {"javascript scheme", "{\"sign_in_url\": \"javascript:alert(1)\"}\n"},
            {"https without a host", "{\"sign_in_url\": \"https:///x\"}\n"},
            {"a space inside the link", "{\"sign_in_url\": \"https://a.test/x y\"}\n"},
            {"too large (over 4 KiB)", "{\"sign_in_url\": \"" + big + "\"}\n"},
            {"two lines", "{\"sign_in_url\": \"https://a.test/1\"}\n{\"sign_in_url\": \"https://a.test/2\"}\n"},
            {"a blank line after", "{\"sign_in_url\": \"https://a.test/1\"}\n\n"},
            {"carriage return", "{\"sign_in_url\": \"https://a.test/1\"}\r\n"},
            {"bad JSON", "{\"sign_in_url\": \"https://a.test/1\"\n"},
            {"not JSON at all", "https://a.test/1\n"},
            {"a JSON string, not an object", "\"https://a.test/1\"\n"},
            {"an array", "[\"https://a.test/1\"]\n"},
            {"another key only", "{\"url\": \"https://a.test/1\"}\n"},
            {"an extra key", "{\"sign_in_url\": \"https://a.test/1\", \"x\": 1}\n"},
            {"a number as the link", "{\"sign_in_url\": 5}\n"},
            {"empty file", ""},
        };
        for (String[] shape : wrong) {
            write(file, shape[1]);
            check("ignored: " + shape[0], LoginLinkChannel.take(file) == null && !file.exists());
        }
        Files.write(file.toPath(), new byte[] {'{', (byte) 0xff, '}', '\n'});
        check("ignored: not UTF-8", LoginLinkChannel.take(file) == null && !file.exists());

        // exactly at the limit is accepted, one over is not
        String pad = "https://a.test/?p=";
        StringBuilder atLimit = new StringBuilder(pad);
        String wrapper = "{\"sign_in_url\": \"\"}\n";
        while (atLimit.length() + wrapper.length() < LoginLinkChannel.LIMIT) atLimit.append('b');
        write(file, "{\"sign_in_url\": \"" + atLimit + "\"}\n");
        check("a file of exactly the limit is taken", atLimit.toString().equals(LoginLinkChannel.take(file)));
        write(file, "{\"sign_in_url\": \"" + atLimit + "b\"}\n");
        check("a file one byte over the limit is ignored", LoginLinkChannel.take(file) == null && !file.exists());

        File temporary = new File(file.getPath() + ".tmp");
        write(file, "x");
        write(temporary, "{\"sign_in_url\": \"https://a.test/1\"}\n");
        LoginLinkChannel.clear(file);
        check("clear removes the file and its temporary sibling", !file.exists() && !temporary.exists());
        LoginLinkChannel.clear(file);
        LoginLinkChannel.clear(null);
        check("clear of nothing is fine", true);

        System.out.println(failed == 0 ? "ALL PASS" : failed + " FAILED");
        System.exit(failed == 0 ? 0 : 1);
    }

    private static void write(File file, String text) throws Exception { Files.write(file.toPath(), text.getBytes(StandardCharsets.UTF_8)); }

    private static void check(String name, boolean ok) {
        if (ok) System.out.println("PASS " + name);
        else { failed++; System.out.println("FAIL " + name); }
    }
}
