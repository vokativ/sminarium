package com.vokativ.phoneagent.authlab;

import java.io.IOException;
import java.io.OutputStream;
import java.nio.charset.StandardCharsets;
import java.util.ArrayList;
import java.util.List;
import java.util.Map;

/**
 * The phone's live view of the agent's browser page on the workstation, with no Android classes (docs/BROWSER.md "Live view and taking the page over"):
 * src/AcpBrowserPace.java (refresh cadence and back-off, the picture's height, where a touch lands on a letterboxed picture,
 * what a drag scrolls and how often it may send, the line that says who has the page, text cut for the host's limit) and the four routes of
 * src/AcpLink.java over a stub transport (paths, bodies, the refusals as the phone's own exceptions). Not covered, on purpose: the view's drawing and its
 * thread (src/AcpBrowserView.java: a device or an emulator, phone_client_test.py acp_browser_live and acp_browser_takeover). Prints PASS or FAIL per check
 * (tests/test_acp_browser.py reads them), ALL PASS at the end.
 */
public final class AcpBrowserCheck extends AcpKit {
    private static final String ME = "c-0123456789abcdef0123456789abcd";
    private static final String OTHER = "c-another-phone-0000000000";

    private static AcpBrowserPace.Fit fit() { return new AcpBrowserPace.Fit(400, 300, 780, 1688); }

    private static void near(double want, double got, String what) { expect(Math.abs(want - got) < 1e-3, what + ": expected " + want + " but got " + got); }

    /** A drag from (x0, y0) to (x1, y1) over {@code millis}, a move every 16 ms; returns the actions it sent. */
    private static List<AcpBrowserPace.Action> drag(AcpBrowserPace.Fit fit, float x0, float y0, float x1, float y1, long millis) {
        AcpBrowserPace.Gesture gesture = new AcpBrowserPace.Gesture(fit, 10, AcpBrowserPace.SCROLL_MIN_MILLIS);
        List<AcpBrowserPace.Action> sent = new ArrayList<>();
        gesture.down(x0, y0, 0);
        for (long t = 16; t < millis; t += 16) {
            float k = (float) t / millis;
            AcpBrowserPace.Action action = gesture.move(x0 + (x1 - x0) * k, y0 + (y1 - y0) * k, t);
            if (action != null) sent.add(action);
        }
        AcpBrowserPace.Action last = gesture.up(x1, y1, millis);
        if (last != null) sent.add(last);
        return sent;
    }

    private static double sumDx(List<AcpBrowserPace.Action> actions) { double sum = 0; for (AcpBrowserPace.Action action : actions) sum += action.dx; return sum; }

    private static double sumDy(List<AcpBrowserPace.Action> actions) { double sum = 0; for (AcpBrowserPace.Action action : actions) sum += action.dy; return sum; }

    /** A transport that records the request and answers with what the test set. */
    private static final class Stub implements AcpLink.Transport {
        String method, path, body;
        int status = 200;
        String answer = "{}";

        @Override public PhoneLink.Reply call(String method, String path, byte[] body, String idempotencyKey) throws IOException {
            this.method = method;
            this.path = path;
            this.body = body == null ? null : new String(body, StandardCharsets.UTF_8);
            return new PhoneLink.Reply(status, answer.getBytes(StandardCharsets.UTF_8));
        }

        @Override public int download(String path, OutputStream sink) { throw new AssertionError("a browser call is no download"); }
    }

    public static void main(String[] args) {
        // --- cadence ---------------------------------------------------------------------------------------------------------------

        check("a picture is asked for at most once a second, and not before the last request ended", () -> {
            eq(1000L, AcpBrowserPace.nextFrameDelay(0), "an instant answer");
            eq(1000L, AcpBrowserPace.nextFrameDelay(250), "a quick one");
            eq(2500L, AcpBrowserPace.nextFrameDelay(2500), "a slow one");
        });

        check("failures back off 1, 2, 4 and 8 seconds and stay at 8", () -> {
            eq(1000L, AcpBrowserPace.backoff(1), "first");
            eq(2000L, AcpBrowserPace.backoff(2), "second");
            eq(4000L, AcpBrowserPace.backoff(3), "third");
            eq(8000L, AcpBrowserPace.backoff(4), "fourth");
            eq(8000L, AcpBrowserPace.backoff(40), "a long run");
            eq(1000L, AcpBrowserPace.backoff(0), "none yet is still the first wait");
        });

        check("after the host's browser was reset a picture is asked for again after 5, 10 and then every 30 seconds", () -> {
            eq(5000L, AcpBrowserPace.resetBackoff(1), "first");
            eq(10000L, AcpBrowserPace.resetBackoff(2), "second");
            eq(30000L, AcpBrowserPace.resetBackoff(3), "third");
            eq(30000L, AcpBrowserPace.resetBackoff(40), "a long run");
            eq(5000L, AcpBrowserPace.resetBackoff(0), "none yet is still the first wait");
        });

        // --- where a touch lands -----------------------------------------------------------------------------------------------------

        check("the picture is fitted whole and centred: a tall page in a wide view leaves a band at each side", () -> {
            AcpBrowserPace.Fit fit = fit();
            near(300, fit.height, "as high as the view");
            near(300f * 780 / 1688, fit.width, "its own shape");
            near((400 - fit.width) / 2, fit.left, "centred");
            expect(!fit.contains(fit.left - 1, 150), "left of the picture");
            expect(!fit.contains(fit.left + fit.width + 1, 150), "right of it");
            expect(fit.contains(200, 150), "its middle");
            near(0.5, fit.fractionX(200), "middle x");
            near(0.5, fit.fractionY(150), "middle y");
            near(0, fit.fractionX(fit.left), "left edge");
            near(1, fit.fractionY(300), "bottom edge");
        });

        check("a wide picture in a tall view leaves bands above and below", () -> {
            AcpBrowserPace.Fit fit = new AcpBrowserPace.Fit(400, 400, 800, 400);
            near(400, fit.width, "full width");
            near(200, fit.height, "half as high");
            near(100, fit.top, "centred");
            expect(!fit.contains(200, 50), "above");
            near(0.25, fit.fractionY(150), "a quarter down");
        });

        check("a view or a picture with no size has nothing to touch", () -> {
            expect(!new AcpBrowserPace.Fit(0, 0, 780, 1688).contains(0, 0), "no view");
            expect(!new AcpBrowserPace.Fit(400, 300, 0, 0).contains(10, 10), "no picture");
        });

        check("a short touch is a tap at the place it began, as a fraction of the picture", () -> {
            AcpBrowserPace.Fit fit = fit();
            AcpBrowserPace.Gesture gesture = new AcpBrowserPace.Gesture(fit, 10, AcpBrowserPace.SCROLL_MIN_MILLIS);
            expect(gesture.down(200, 150, 0), "inside");
            eq(null, gesture.move(204, 153, 50), "a wobble within the slop sends nothing");
            AcpBrowserPace.Action tap = gesture.up(205, 154, 90);
            expect(tap != null && tap.isTap(), "a tap");
            near(0.5, tap.x, "x of the start");
            near((150 - fit.top) / fit.height, tap.y, "y of the start");
        });

        check("a touch on a band beside the picture is ignored", () -> {
            AcpBrowserPace.Gesture gesture = new AcpBrowserPace.Gesture(fit(), 10, AcpBrowserPace.SCROLL_MIN_MILLIS);
            expect(!gesture.down(5, 150, 0), "in the band");
            eq(null, gesture.move(5, 20, 50), "no scroll");
            eq(null, gesture.up(5, 20, 90), "no tap");
        });

        check("a tap in the middle of the height of a 390x844 page lands at y 0.5, in a view of another shape", () -> {
            AcpBrowserPace.Fit fit = new AcpBrowserPace.Fit(400, 800, 780, 1688);
            float y = fit.top + (float) (0.5 * fit.height);
            AcpBrowserPace.Gesture gesture = new AcpBrowserPace.Gesture(fit, 10, 200);
            gesture.down(200, y, 0);
            near(0.5, gesture.up(200, y, 40).y, "y");
        });

        // --- drags ---------------------------------------------------------------------------------------------------------------------

        check("a finger moving up shows content further down: dy is positive, as the fraction of the picture the finger moved", () -> {
            AcpBrowserPace.Fit fit = fit();
            List<AcpBrowserPace.Action> sent = drag(fit, 200, 250, 200, 100, 100);
            for (AcpBrowserPace.Action action : sent) expect(!action.isTap(), "a scroll");
            near(150 / fit.height, sumDy(sent), "the whole distance");
            near(0, sumDx(sent), "straight up");
        });

        check("a finger moving left shows content further right, and down shows content above", () -> {
            AcpBrowserPace.Fit fit = fit();
            List<AcpBrowserPace.Action> left = drag(fit, 200, 150, 150, 150, 100);
            near(50 / fit.width, sumDx(left), "dx");
            near(0, sumDy(left), "no dy");
            expect(sumDy(drag(fit, 200, 100, 200, 200, 100)) < 0, "down is negative dy");
        });

        check("a scroll starts where the finger was, the next where the last ended, all inside the picture", () -> {
            AcpBrowserPace.Fit fit = fit();
            List<AcpBrowserPace.Action> sent = drag(fit, 200, 280, 200, 20, 1000);
            near(0.5, sent.get(0).x, "x");
            near((280 - fit.top) / fit.height, sent.get(0).y, "first start");
            expect(sent.get(1).y < sent.get(0).y, "the next starts higher, where the finger had got to");
            for (AcpBrowserPace.Action action : sent) expect(action.x >= 0 && action.x <= 1 && action.y >= 0 && action.y <= 1, "a fraction");
        });

        check("a long drag sends at most five scrolls a second, and what is left when the finger lifts", () -> {
            AcpBrowserPace.Fit fit = fit();
            List<AcpBrowserPace.Action> sent = drag(fit, 200, 290, 200, 10, 2000);
            expect(sent.size() >= 5 && sent.size() <= 2000 / 200 + 2, "about ten in two seconds, not one per move: " + sent.size());
            near(280 / fit.height, sumDy(sent), "nothing is lost to the throttle");
        });

        check("a quick drag is at most two scrolls", () -> {
            List<AcpBrowserPace.Action> sent = drag(fit(), 200, 250, 200, 100, 120);
            expect(sent.size() <= 2, "the first move and the end: " + sent.size());
        });

        check("a drag that comes back to where it began is no tap and no net scroll", () -> {
            AcpBrowserPace.Gesture gesture = new AcpBrowserPace.Gesture(fit(), 10, 200);
            gesture.down(200, 150, 0);
            AcpBrowserPace.Action out = gesture.move(200, 100, 10);
            expect(out != null && !out.isTap(), "it scrolled");
            AcpBrowserPace.Action back = gesture.move(200, 150, 400);
            AcpBrowserPace.Action up = gesture.up(200, 150, 450);
            near(0, out.dy + (back == null ? 0 : back.dy) + (up == null ? 0 : up.dy), "up and back is no net scroll");
            expect(up == null || !up.isTap(), "not a tap");
        });

        // --- the line that says who has the page -----------------------------------------------------------------------------------

        check("the state line says, in the owner's words, who has the page", () -> {
            eq("The page is open", AcpBrowserPace.stateLine(o("state", "idle"), ME), "idle");
            eq("The agent is using the page", AcpBrowserPace.stateLine(o("state", "agent"), ME), "agent");
            eq("You have the page. The agent waits.", AcpBrowserPace.stateLine(o("state", "held", "holder", o("client", ME, "name", "Pixel 9")), ME), "mine");
            eq("Pixel 9 has the page", AcpBrowserPace.stateLine(o("state", "held", "holder", o("client", OTHER, "name", "Pixel 9")), ME), "another's");
            eq("Someone has the page", AcpBrowserPace.stateLine(o("state", "held", "holder", o("client", OTHER)), ME), "an unnamed holder");
            eq("The page is open", AcpBrowserPace.stateLine(o(), ME), "nothing known");
        });

        check("held by me, held by another and held by nobody are told apart by the client id", () -> {
            Map<String, Object> mine = o("state", "held", "holder", o("client", ME, "name", "x"));
            Map<String, Object> theirs = o("state", "held", "holder", o("client", OTHER, "name", "y"));
            expect(AcpBrowserPace.heldBy(mine, ME) && !AcpBrowserPace.heldByOther(mine, ME), "mine");
            expect(!AcpBrowserPace.heldBy(theirs, ME) && AcpBrowserPace.heldByOther(theirs, ME), "theirs");
            expect(!AcpBrowserPace.heldBy(o("state", "idle"), ME) && !AcpBrowserPace.heldByOther(o("state", "idle"), ME), "nobody's");
            expect(!AcpBrowserPace.heldBy(o("state", "agent"), ME) && !AcpBrowserPace.heldByOther(o("state", "agent"), ME), "the agent's");
        });

        // --- text ---------------------------------------------------------------------------------------------------------------------

        check("text goes in pieces of at most the host's limit, whole and in order, and empty text is nothing", () -> {
            eq(0, AcpBrowserPace.chunks("").size(), "empty");
            eq(1, AcpBrowserPace.chunks("pba-canary-pw").size(), "short");
            StringBuilder text = new StringBuilder();
            for (int i = 0; i < 1500; i++) text.append((char) ('a' + i % 26));
            List<String> pieces = AcpBrowserPace.chunks(text.toString());
            eq(3, pieces.size(), "1500 characters");
            StringBuilder joined = new StringBuilder();
            for (String piece : pieces) { expect(piece.length() <= AcpBrowserPace.TEXT_CHUNK, "piece length"); joined.append(piece); }
            eq(text.toString(), joined.toString(), "nothing lost");
            expect(AcpBrowserPace.TEXT_CHUNK <= AcpBrowserLive.MAX_TEXT, "inside the host's limit");
        });

        check("a character outside the basic plane is never cut in two", () -> {
            StringBuilder text = new StringBuilder();
            for (int i = 0; i < AcpBrowserPace.TEXT_CHUNK - 1; i++) text.append('a');
            text.append("\uD83D\uDE00").append("b");
            List<String> pieces = AcpBrowserPace.chunks(text.toString());
            eq(2, pieces.size(), "two pieces");
            for (String piece : pieces) expect(!Character.isHighSurrogate(piece.charAt(piece.length() - 1)), "a piece ends in half a character");
            eq(text.toString(), pieces.get(0) + pieces.get(1), "nothing lost");
        });

        // --- the four routes -----------------------------------------------------------------------------------------------------------

        check("frame asks for the version the phone shows, with the client only while it holds the page", () -> {
            Stub stub = new Stub();
            stub.answer = "{\"version\":7,\"unchanged\":true,\"state\":{\"state\":\"idle\",\"version\":7}}";
            AcpLink link = new AcpLink(stub, AcpLink.APP, ME);
            Map<String, Object> answer = link.browserFrame("abc123", 7, null);
            eq("GET", stub.method, "method");
            eq("/v1/acp/sessions/abc123/browser/frame?since=7", stub.path, "no client: a plain read");
            eq(true, AcpValues.bool(answer, "unchanged", false), "unchanged");
            link.browserFrame("abc123", 0, ME);
            eq("/v1/acp/sessions/abc123/browser/frame?since=0&client=" + ME, stub.path, "the holder's frame");
            link.browserFrame("abc123", -3, "");
            eq("/v1/acp/sessions/abc123/browser/frame?since=0", stub.path, "never a negative version, never an empty client");
        });

        check("hold, release and input are posts with the client in the query and the contract's bodies", () -> {
            Stub stub = new Stub();
            stub.answer = "{\"state\":{\"state\":\"held\"}}";
            AcpLink link = new AcpLink(stub, AcpLink.APP, ME);
            link.browserHold("abc123", ME, "Pixel 9");
            eq("POST", stub.method, "method");
            eq("/v1/acp/sessions/abc123/browser/hold?client=" + ME, stub.path, "hold path");
            eq(o("name", "Pixel 9"), AcpValues.map(Json.parse(stub.body)), "hold body");
            link.browserRelease("abc123", ME);
            eq("/v1/acp/sessions/abc123/browser/release?client=" + ME, stub.path, "release path");
            link.browserInput("abc123", ME, o("type", "tap", "x", 0.5, "y", 0.25, "version", 9L));
            eq("/v1/acp/sessions/abc123/browser/input?client=" + ME, stub.path, "input path");
            Map<String, Object> sent = AcpValues.map(Json.parse(stub.body));
            eq("tap", sent.get("type"), "type");
            eq(0.5, AcpValues.dbl(sent, "x", -1), "x");
            eq(9L, AcpValues.lng(sent, "version", -1), "version");
        });

        check("Linux mode's prefix reaches a device with no browser routes, whose 404 is a Failure and never a picture", () -> {
            Stub stub = new Stub();
            stub.status = 404;
            stub.answer = "{\"error\":\"not found\",\"code\":\"not_found\"}";
            AcpLink link = new AcpLink(stub, AcpLink.VM, ME);
            try {
                link.browserFrame("abc123", 0, null);
                throw new AssertionError("a 404 was taken as a picture");
            } catch (AcpLink.Failure refused) {
                eq(404, refused.status, "status");
            }
            eq("/vm/v1/acp/sessions/abc123/browser/frame?since=0", stub.path, "the Linux prefix");
        });

        check("the refusals arrive as the phone's own exceptions: not_controller, held (with the holder), no_page, busy_agent, not_held", () -> {
            Stub stub = new Stub();
            AcpLink link = new AcpLink(stub, AcpLink.APP, ME);
            stub.status = 409;
            stub.answer = "{\"error\":\"another phone controls this session\",\"code\":\"not_controller\",\"controller\":{\"client\":\"c-x\",\"name\":\"Tab\"}}";
            try { link.browserHold("abc123", ME, "P"); throw new AssertionError("not refused"); } catch (AcpLink.NotController refused) { eq("Tab", AcpValues.str(refused.controller, "name"), "who controls"); }
            stub.answer = "{\"error\":\"held\",\"code\":\"held\",\"holder\":{\"client\":\"c-x\",\"name\":\"Tab\",\"since\":1.5}}";
            try { link.browserHold("abc123", ME, "P"); throw new AssertionError("not refused"); } catch (AcpLink.Failure refused) {
                eq("held", refused.code, "code");
                eq("Tab", AcpValues.str(AcpValues.map(refused.body, "holder"), "name"), "the holder is in the body");
            }
            stub.status = 404;
            stub.answer = "{\"error\":\"no page\",\"code\":\"no_page\"}";
            try { link.browserFrame("abc123", 0, null); throw new AssertionError("not refused"); } catch (AcpLink.Failure refused) { eq("no_page", refused.code, "code"); }
            stub.status = 504;
            stub.answer = "{\"error\":\"busy\",\"code\":\"busy_agent\"}";
            try { link.browserHold("abc123", ME, "P"); throw new AssertionError("not refused"); } catch (AcpLink.Failure refused) { eq("busy_agent", refused.code, "code"); expect(refused.transientFailure(), "worth another try"); }
            stub.status = 409;
            stub.answer = "{\"error\":\"not held\",\"code\":\"not_held\"}";
            try { link.browserInput("abc123", ME, o("type", "key", "key", "Enter")); throw new AssertionError("not refused"); } catch (AcpLink.Failure refused) { eq("not_held", refused.code, "code"); }
        });

        check("displayHost cleans real hosts, drops www., and hides virtual or invalid origins", () -> {
            eq("flights.example.com", AcpBrowserPace.displayHost("https://flights.example.com/book"), "real host");
            eq("example.com", AcpBrowserPace.displayHost("https://www.Example.COM/path"), "strip www");
            eq("www.com", AcpBrowserPace.displayHost("https://www.com/"), "keep bare www.com");
            eq("", AcpBrowserPace.displayHost("https://s1234abcd.pba.invalid/report.html"), "hide virtual origin");
            eq("", AcpBrowserPace.displayHost(null), "null url");
            eq("", AcpBrowserPace.displayHost("not a uri :::"), "bad uri");
        });

        check("cardTitle prefers clean domain, falls back to page title, then Live Browser", () -> {
            eq("flights.example.com", AcpBrowserPace.cardTitle("https://flights.example.com/book", "SkyWing"), "real url");
            eq("Quarterly Report", AcpBrowserPace.cardTitle("https://s1234.pba.invalid/report.html", "Quarterly Report"), "virtual uses title");
            eq(AcpWording.TILE_BROWSER, AcpBrowserPace.cardTitle("", ""), "fallback");
        });

        check("cardDetail shows page title only beneath a distinct real domain", () -> {
            eq("SkyWing Airlines", AcpBrowserPace.cardDetail("https://flights.example.com/book", "SkyWing Airlines"), "real url + distinct title");
            eq(AcpWording.BROWSER_CARD_SUBTITLE, AcpBrowserPace.cardDetail("https://flights.example.com/book", "flights.example.com"), "same title falls back");
            eq(AcpWording.BROWSER_CARD_SUBTITLE, AcpBrowserPace.cardDetail("https://s1234.pba.invalid/report.html", "Quarterly Report"), "virtual avoids duplicating title");
        });

        check("cleanTitle strips internal pba.invalid origins while keeping ordinary titles", () -> {
            eq("Quarterly Report", AcpBrowserPace.cleanTitle("s1234.pba.invalid \u2014 Quarterly Report"), "virtual origin prefix stripped");
            eq("Quarterly Report", AcpBrowserPace.cleanTitle("Quarterly Report - https://s1234.pba.invalid/report.html"), "virtual origin URL stripped");
            eq(AcpWording.TILE_BROWSER, AcpBrowserPace.cardTitle("https://s1234.pba.invalid/report.html", "s1234.pba.invalid"), "pure virtual title falls back");
            eq("Quarterly Report", AcpBrowserPace.cardTitle("https://s1234.pba.invalid/report.html", "s1234.pba.invalid - Quarterly Report"), "cleaned title kept");
        });

        check("the page's address and title are told to its owner only: not to another session, not once cleared, and a release for a non-owner gets none", () -> {
            BrowserRules.PageMeta page = new BrowserRules.PageMeta("s-a", "https://fake.example/page.html", "Fake page");
            eq("https://fake.example/page.html", page.forSession("s-a").url, "the owner is told the address");
            eq("Fake page", page.forSession("s-a").title, "the owner is told the title");
            eq("", page.forSession("s-b").url, "another session: no address");
            eq("", page.forSession("s-b").title, "another session: no title");
            expect(page.forSession("s-b") == BrowserRules.PageMeta.NONE, "what a release for a non-owner is answered with is nothing of the page");
            eq("", page.forSession(null).url, "no session: no address");
            eq("", BrowserRules.PageMeta.NONE.forSession("s-a").url, "a cleared page tells the former owner nothing");
            eq("", BrowserRules.PageMeta.NONE.forSession("s-a").title, "a cleared page has no title");
            BrowserRules.PageMeta renamed = page.withTitle("Later");
            eq("Later", renamed.forSession("s-a").title, "a new title reaches the owner");
            eq("https://fake.example/page.html", renamed.forSession("s-a").url, "with the same address");
            eq("", renamed.forSession("s-b").title, "and still nobody else");
        });

        finish();
    }
}
