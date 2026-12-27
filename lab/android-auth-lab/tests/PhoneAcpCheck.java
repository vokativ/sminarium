package com.vokativ.phoneagent.authlab;

import static com.vokativ.phoneagent.authlab.PhoneLinkCheck.check;
import static com.vokativ.phoneagent.authlab.PhoneLinkCheck.expect;
import static com.vokativ.phoneagent.authlab.PhoneLinkCheck.get;
import static com.vokativ.phoneagent.authlab.PhoneLinkCheck.post;
import static com.vokativ.phoneagent.authlab.PhoneLinkCheck.status;

import com.vokativ.phoneagent.authlab.PhoneLinkCheck.AgentdStub;
import com.vokativ.phoneagent.authlab.PhoneLinkCheck.Body;
import com.vokativ.phoneagent.authlab.PhoneLinkCheck.Fixture;
import java.io.ByteArrayOutputStream;
import java.io.IOException;
import java.net.InetSocketAddress;
import java.net.ServerSocket;
import java.nio.charset.StandardCharsets;
import java.security.SecureRandom;
import java.util.ArrayList;
import java.util.Arrays;
import java.util.List;
import java.util.Map;
import javax.net.ssl.SSLContext;
import javax.net.ssl.SSLSocket;

/**
 * Workstation checks of the ACP additions to the phone listener (docs/ACP.md sections 2, 4, 5.2 and 12; docs/PHONE_CLIENT.md section
 * 2.1): the allow-list of the app backend ("/v1/acp/...") and of the Linux-mode backend ("/vm/v1/..."), the second upstream and its
 * token, and long-polls through real TLS 1.3. Uses the fixture and the stubs of {@link PhoneLinkCheck}. Run by tests/test_phone_link.py;
 * one line per check, "PASS name" or "FAIL name" and a tab and the reason.
 */
public final class PhoneAcpCheck {
    static final String ID = "0123456789abcdef", CLIENT = "client-0123456789ab", EVENTS = "/v1/acp/sessions/" + ID + "/events";
    static final String[] PREFIXES = {"", "/vm"};

    /** A request with no body: the head only. */
    static String bare(String method, String target) { return method + " " + target + " HTTP/1.0\r\nConnection: close\r\n\r\n"; }

    /** A request as a phone sends it: GET with no body, POST with a small JSON one. */
    static String request(String method, String target) { return method.equals("POST") ? post(target, "{}") : bare(method, target); }

    /** One head line of a recorded request (index 0 is the request line), or null. */
    static String line(String head, int index) { String[] lines = head.split("\r\n"); return index < lines.length ? lines[index] : null; }

    /** The names of the header lines of a recorded request head, lower case. */
    static List<String> headerNames(String head) {
        List<String> names = new ArrayList<>();
        String[] lines = head.split("\r\n");
        for (int i = 1; i < lines.length; i++) if (lines[i].indexOf(':') > 0) names.add(lines[i].substring(0, lines[i].indexOf(':')).toLowerCase());
        return names;
    }

    // --- the tables -------------------------------------------------------------------------------------------

    /** Accepted: {method, target on the app backend, "both" or "app" (the sign-in routes are not on the Linux backend)}. */
    static String[][] accepted() {
        String s = "/v1/acp/sessions/" + ID;
        return new String[][] {
            {"GET", "/v1/health", "both"}, {"GET", "/v1/health?refresh=1", "both"}, {"GET", "/v1/settings", "both"}, {"POST", "/v1/settings", "both"},
            {"GET", "/v1/jobs/" + ID, "both"}, {"GET", "/v1/jobs/" + ID + "/files", "both"}, {"POST", "/v1/jobs", "both"}, {"POST", "/v1/jobs/" + ID + "/cancel", "both"},
            {"GET", "/v1/health?x=%0d%0aX-Evil:1", "both"},
            {"GET", "/v1/accounts", "app"}, {"GET", "/v1/logins/" + ID, "app"}, {"POST", "/v1/logins", "app"}, {"POST", "/v1/logins/" + ID + "/input", "app"},
            {"POST", "/v1/logins/" + ID + "/cancel", "app"},
            {"GET", "/v1/acp/harnesses", "both"}, {"GET", "/v1/acp/harnesses?refresh=1", "both"}, {"GET", "/v1/acp/harnesses?refresh=0", "both"},
            {"POST", "/v1/acp/sessions", "both"},
            {"GET", "/v1/acp/sessions", "both"}, {"GET", "/v1/acp/sessions?limit=200", "both"}, {"GET", "/v1/acp/sessions?harness=test-acp-resume", "both"},
            {"GET", "/v1/acp/sessions?harness=omp&state=idle&limit=50&before=1790000100.5", "both"}, {"GET", "/v1/acp/sessions?state=requires_action&before=1790000100", "both"},
            {"GET", s, "both"},
            {"GET", s + "/events", "both"}, {"GET", s + "/events?after=0&wait=25&limit=200", "both"}, {"GET", s + "/events?after=412&wait=0", "both"},
            {"GET", s + "/events?wait=12.5", "both"}, {"GET", s + "/events?limit=1000&after=7", "both"},
            {"GET", s + "/transcript", "both"}, {"GET", s + "/transcript?before=99&limit=200", "both"}, {"GET", s + "/transcript?limit=5", "both"},
            {"GET", s + "/files", "both"},
            {"POST", s + "/attach", "both"},
            {"POST", s + "/files?client=" + CLIENT, "both"}, {"POST", s + "/files", "both"},
            {"POST", s + "/rpc?client=" + CLIENT, "both"}, {"POST", s + "/rpc", "both"},
            {"POST", s + "/close?client=" + CLIENT, "both"}, {"POST", s + "/close", "both"},
            {"POST", s + "/delete?client=" + CLIENT, "both"}, {"POST", s + "/delete", "both"},
            {"POST", s + "/fork?client=" + CLIENT, "both"}, {"POST", s + "/fork", "both"},
            // the live view of the agent's browser page (docs/BROWSER.md): app backend only; since is required by the host, so the door lets a frame without it through (the host answers 400)
            {"GET", s + "/browser/frame?since=0", "app"}, {"GET", s + "/browser/frame?since=412&client=" + CLIENT, "app"}, {"GET", s + "/browser/frame?client=" + CLIENT + "&since=3", "app"}, {"GET", s + "/browser/frame", "app"},
            {"POST", s + "/browser/hold?client=" + CLIENT, "app"}, {"POST", s + "/browser/hold", "app"}, {"POST", s + "/browser/release?client=" + CLIENT, "app"}, {"POST", s + "/browser/release", "app"},
            {"POST", s + "/browser/input?client=" + CLIENT, "app"}, {"POST", s + "/browser/input", "app"},
            {"POST", "/v1/acp/sessions/import", "both"},
            {"POST", "/v1/acp/signins/check", "both"}, // Linux mode's sign-in check (D64)
            {"GET", "/v1/acp/harness-sessions", "both"}, {"GET", "/v1/acp/harness-sessions?harness=omp", "both"},
            {"GET", "/v1/acp/harness-sessions?harness=test-acp-full&cwd=/home/user/work", "both"}, {"GET", "/v1/acp/harness-sessions?harness=codex&cwd=/", "both"},
            {"GET", "/v1/acp/harness-sessions?harness=pi&cwd=/srv/my%20project/a%26b&cursor=eyJwIjoyfQ==", "both"},
            {"GET", "/v1/acp/harness-sessions?harness=omp&cursor=100", "both"}, {"GET", "/v1/acp/harness-sessions?cursor=abc.DEF-ghi_jkl~mno+pqr/stu=:@,", "both"},
            {"GET", "/v1/acp/harness-sessions?cwd=/a/.b/c.d/e.", "both"},
        };
    }

    private static String rep(char c, int n) { return new String(new char[n]).replace('\0', c); }

    /** Refused with 404: {method, target, prefix-able}. "@" in a target stands for the backend prefix ("" or "/vm"). */
    static List<String[]> refusedByRoute() {
        String s = "/v1/acp/sessions/" + ID, long65 = new String(new char[65]).replace('\0', 'c'), name41 = new String(new char[41]).replace('\0', 'a');
        List<String[]> out = new ArrayList<>();
        // paths: shape, slashes, dots, case, length of the id, encodings, path parameters, suffixes
        for (String path : new String[] {"/v1/acp", "/v1/acp/", "/v1/acp/harnesses/", "/v1/acp/Harnesses", "/V1/acp/harnesses", "/v1/ACP/harnesses", "//v1/acp/harnesses",
            "/v1//acp/harnesses", "/v1/acp//harnesses", "/v1/acp/./harnesses", "/v1/acp/sessions/../harnesses", "/v1/acp/harnesses/..", "/v1/acp/sessions/",
            "/v1/acp/sessions//", s + "/", s + "//events", s + "/events/", s + "/events/x", s + "/files/x", s + "/other", s + "/Events", s + "/transcript/", s + "/rpc/",
            "/v1/acp/sessions/0123456789ABCDEF", "/v1/acp/sessions/0123456789abcde", "/v1/acp/sessions/0123456789abcdef0", "/v1/acp/sessions/0123456789abcdeg",
            "/v1/acp/sessions/%30123456789abcdef", "/v1/acp/%73essions", "/v1/acp/sessions%2f" + ID, s + "%2fevents", s + ";x=1/events", s + "/events;x=1", s + ".json",
            "/v1/acp/harnesses.", "/v1/acp/harnesses.json", "/v1/acp/harnesses%00", "/v1/acp/harnesses%2e%2e", "/v1/acp/%2e%2e/health", "/v1/acp/..%2fhealth",
            "/v1/acp/sessions/..%2f..%2fhealth", s + "/..%2f" + ID, s + "\\events", "/v1/acp/sessions/" + ID.toUpperCase() + "/events", "/v1/acp/sessions/x",
            "/v1/acp/session/" + ID, "/v1/acpx/harnesses", "/v1/acp/sessions/" + ID + "/events%3fafter=1", "/v1/acp/sessions/" + ID + "/attach/", "/v1/acp/sessions/" + ID + "/close/",
            "/v1/acp/sessions/" + ID + "/delete/", "/v1/acp/sessions/" + ID + "/delete/x", "/v1/acp/sessions/" + ID + "/files/", "/v1/acp/sessions/" + ID + "/rpc/x",
            "/v1/health/", "/v1/health/x", "/v1//health", "/v1/jobs//", "/v1/jobs/" + ID + "/files/", "/v1/jobs/" + ID + "/Cancel", "/v1/test", "/v1/acp/test"}) {
            out.add(new String[] {"GET", "@" + path});
        }
        // methods: the wrong one for the route, and ones that are no method of ours
        for (String[] pair : new String[][] {{"POST", "/v1/acp/harnesses"}, {"GET", s + "/attach"}, {"GET", s + "/rpc?client=" + CLIENT}, {"GET", s + "/close?client=" + CLIENT},
            {"GET", s + "/delete?client=" + CLIENT}, {"POST", s + "/events?after=0"}, {"POST", s + "/transcript"}, {"POST", s}, {"PUT", "/v1/acp/sessions"},
            {"PUT", s}, {"DELETE", s}, {"DELETE", "/v1/acp/harnesses"}, {"PATCH", s + "/rpc"}, {"HEAD", s + "/events"}, {"OPTIONS", "/v1/acp/sessions"},
            {"get", "/v1/acp/harnesses"}, {"Get", "/v1/acp/harnesses"}, {"post", "/v1/acp/sessions"}, {"TRACE", "/v1/acp/harnesses"}, {"DELETE", "/v1/health"},
            {"PUT", "/v1/jobs"}, {"GET", "/v1/jobs"}, {"POST", "/v1/jobs/" + ID}, {"GET", "/v1/jobs/" + ID + "/cancel"}, {"GET", "/v1/acp/sessions/" + ID + "/rpc"}}) {
            out.add(new String[] {pair[0], "@" + pair[1]});
        }
        // queries: unknown, repeated, empty, signed, wrong shape, too long, encoded, separators
        for (String[] pair : new String[][] {
            {"GET", "/v1/acp/harnesses?refresh=2"}, {"GET", "/v1/acp/harnesses?refresh="}, {"GET", "/v1/acp/harnesses?refresh"}, {"GET", "/v1/acp/harnesses?refresh=1&refresh=1"},
            {"GET", "/v1/acp/harnesses?refresh=1&x=1"}, {"GET", "/v1/acp/harnesses?x=1"}, {"GET", "/v1/acp/harnesses?refresh=true"}, {"GET", "/v1/acp/harnesses?&"}, {"GET", "/v1/acp/harnesses?"},
            {"POST", "/v1/acp/sessions?x=1"}, {"POST", "/v1/acp/sessions?"}, {"GET", s + "?x=1"}, {"GET", s + "?"},
            {"GET", EVENTS + "?after=-1"}, {"GET", EVENTS + "?after=abc"}, {"GET", EVENTS + "?after=1.5"}, {"GET", EVENTS + "?after=99999999999999999999"}, {"GET", EVENTS + "?wait=100"},
            {"GET", EVENTS + "?wait=-1"}, {"GET", EVENTS + "?wait=1e3"}, {"GET", EVENTS + "?wait="}, {"GET", EVENTS + "?limit="}, {"GET", EVENTS + "?after=1&after=2"},
            {"GET", EVENTS + "?AFTER=1"}, {"GET", EVENTS + "?after=1%26wait=2"}, {"GET", EVENTS + "?after=1;wait=2"}, {"GET", EVENTS + "?after=1#frag"}, {"GET", EVENTS + "?after=1&&wait=1"},
            {"GET", EVENTS + "?"}, {"GET", EVENTS + "?x=1"}, {"GET", EVENTS + "?after=1&x=1"}, {"GET", EVENTS + "?after=%31"}, {"GET", EVENTS + "?after=1+1"},
            {"GET", s + "/transcript?after=1"}, {"GET", s + "/transcript?before=-1"}, {"GET", s + "/files?x=1"},
            {"POST", s + "/rpc?client=short"}, {"POST", s + "/rpc?client=" + long65}, {"POST", s + "/rpc?client=a%20bcdefghijklmnop"}, {"POST", s + "/rpc?client=..%2f..%2fxxxxxxxxxxxx"},
            {"POST", s + "/rpc?client=" + CLIENT + "&client=" + CLIENT}, {"POST", s + "/rpc?cliend=" + CLIENT}, {"POST", s + "/rpc?client=" + CLIENT + "&x=1"}, {"POST", s + "/rpc?"},
            {"POST", s + "/rpc?client=" + CLIENT + "."}, {"POST", s + "/rpc?client=" + CLIENT + "/"}, {"POST", s + "/rpc?Client=" + CLIENT},
            {"POST", s + "/files?client=short"}, {"POST", s + "/files?client=" + long65}, {"POST", s + "/files?client=a%20bcdefghijklmnop"}, {"POST", s + "/files?x=1"},
            {"POST", s + "/files?client=" + CLIENT + "&x=1"}, {"POST", s + "/files?client=" + CLIENT + "&client=" + CLIENT}, {"POST", s + "/files?cliend=" + CLIENT}, {"POST", s + "/files?Client=" + CLIENT},
            {"POST", s + "/files?client=" + CLIENT + "/"}, {"POST", s + "/files/?client=" + CLIENT}, {"POST", s + "/files/x?client=" + CLIENT}, {"GET", s + "/files?client=" + CLIENT},
            {"POST", s + "/close?client="}, {"POST", s + "/close?x=1"}, {"POST", s + "/delete?client=" + CLIENT + "&client=" + CLIENT}, {"POST", s + "/attach?client=" + CLIENT},
            {"GET", "/v1/acp/sessions?state=IDLE"}, {"GET", "/v1/acp/sessions?limit=1e2"}, {"GET", "/v1/acp/sessions?before=1.2.3"}, {"GET", "/v1/acp/sessions?harness=a/b"},
            {"GET", "/v1/acp/sessions?harness=" + name41}, {"GET", "/v1/acp/sessions?limit=1&limit=2"}, {"GET", "/v1/acp/sessions?harness=omp&state=idle&x=1"}, {"GET", "/v1/acp/sessions?before=-5"},
            {"GET", "/v1/acp/sessions?harness=%6fmp"}, {"GET", "/v1/acp/sessions?harness=omp%0d%0aX-Evil:1"},
            // list, import and fork (docs/ACP.md 6.7 and 6.8): the cwd is an absolute path of printable ASCII without "..", the cursor an opaque token, the fork takes the client like the other mutations
            {"GET", "/v1/acp/harness-sessions/"}, {"POST", "/v1/acp/harness-sessions"}, {"POST", "/v1/acp/harness-sessions?harness=omp"}, {"GET", "/v1/acp/harness-sessions?"},
            {"GET", "/v1/acp/harness-sessions?x=1"}, {"GET", "/v1/acp/harness-sessions?harness=omp&x=1"}, {"GET", "/v1/acp/harness-sessions?harness=omp&harness=pi"},
            {"GET", "/v1/acp/harness-sessions?harness="}, {"GET", "/v1/acp/harness-sessions?harness=OMP"}, {"GET", "/v1/acp/harness-sessions?harness=" + name41},
            {"GET", "/v1/acp/harness-sessions?harness=omp&cwd="}, {"GET", "/v1/acp/harness-sessions?harness=omp&cwd=relative/path"}, {"GET", "/v1/acp/harness-sessions?harness=omp&cwd=~/work"},
            {"GET", "/v1/acp/harness-sessions?harness=omp&cwd=/a/../b"}, {"GET", "/v1/acp/harness-sessions?harness=omp&cwd=/.."}, {"GET", "/v1/acp/harness-sessions?harness=omp&cwd=/a/%2e%2e/b"},
            {"GET", "/v1/acp/harness-sessions?harness=omp&cwd=/a/%2E./b"}, {"GET", "/v1/acp/harness-sessions?harness=omp&cwd=/a%2fb"}, {"GET", "/v1/acp/harness-sessions?harness=omp&cwd=/a%25b"},
            {"GET", "/v1/acp/harness-sessions?harness=omp&cwd=/a%0d%0aX-Evil:1"}, {"GET", "/v1/acp/harness-sessions?harness=omp&cwd=/a%00b"}, {"GET", "/v1/acp/harness-sessions?harness=omp&cwd=/a%7fb"},
            {"GET", "/v1/acp/harness-sessions?harness=omp&cwd=/a%zzb"}, {"GET", "/v1/acp/harness-sessions?harness=omp&cwd=/a%2"},
            {"GET", "/v1/acp/harness-sessions?harness=omp&cwd=/a\\b"}, {"GET", "/v1/acp/harness-sessions?harness=omp&cwd=/a;b"}, {"GET", "/v1/acp/harness-sessions?harness=omp&cwd=/a#b"},
            {"GET", "/v1/acp/harness-sessions?harness=omp&cwd=/" + rep('a', 1024)}, {"GET", "/v1/acp/harness-sessions?harness=omp&cwd=/a&cwd=/b"},
            {"GET", "/v1/acp/harness-sessions?harness=omp&cursor="}, {"GET", "/v1/acp/harness-sessions?harness=omp&cursor=" + rep('c', 257)}, {"GET", "/v1/acp/harness-sessions?harness=omp&cursor=a%0d%0ab"},
            {"GET", "/v1/acp/harness-sessions?harness=omp&cursor=a%2e%2e"}, {"GET", "/v1/acp/harness-sessions?harness=omp&cursor=a&cursor=b"},
            {"GET", "/v1/acp/harness-sessions?harness=omp&Cursor=1"}, {"GET", "/v1/acp/harness-sessions?harness=omp&cwd=/a&cursor=1&x=1"},
            {"GET", "/v1/acp/signins/check"}, {"POST", "/v1/acp/signins/check?x=1"}, {"POST", "/v1/acp/signins/check?"}, {"POST", "/v1/acp/signins/check/"}, {"POST", "/v1/acp/signins/Check"}, {"PUT", "/v1/acp/signins/check"},
            {"GET", "/v1/acp/sessions/import"}, {"POST", "/v1/acp/sessions/import?x=1"}, {"POST", "/v1/acp/sessions/import?"}, {"POST", "/v1/acp/sessions/import?client=" + CLIENT},
            {"POST", "/v1/acp/sessions/import/"}, {"POST", "/v1/acp/sessions/Import"}, {"POST", "/v1/acp/sessions/import/x"}, {"PUT", "/v1/acp/sessions/import"},
            {"GET", s + "/fork?client=" + CLIENT}, {"POST", s + "/fork?client=short"}, {"POST", s + "/fork?client=" + long65}, {"POST", s + "/fork?client=" + CLIENT + "&client=" + CLIENT},
            {"POST", s + "/fork?x=1"}, {"POST", s + "/fork?client=" + CLIENT + "&x=1"}, {"POST", s + "/fork?"}, {"POST", s + "/fork/"}, {"POST", s + "/Fork"}, {"POST", s + "/fork/x?client=" + CLIENT},
            {"POST", "/v1/acp/sessions/0123456789abcde/fork?client=" + CLIENT}}) {
            out.add(new String[] {pair[0], "@" + pair[1]});
        }
        // the live view's routes: the wrong method, a path that is not exactly one of four, and a query that is not exactly their keys
        for (String[] pair : new String[][] {
            {"POST", s + "/browser/frame?since=0"}, {"POST", s + "/browser/frame?client=" + CLIENT}, {"GET", s + "/browser/hold?client=" + CLIENT}, {"GET", s + "/browser/release?client=" + CLIENT},
            {"GET", s + "/browser/input?client=" + CLIENT}, {"PUT", s + "/browser/hold?client=" + CLIENT}, {"DELETE", s + "/browser/frame?since=0"}, {"HEAD", s + "/browser/frame?since=0"},
            {"GET", s + "/browser"}, {"GET", s + "/browser/"}, {"POST", s + "/browser"}, {"POST", s + "/browser/"}, {"GET", s + "/browser/frame/?since=0"}, {"GET", s + "/browser/Frame?since=0"},
            {"GET", s + "/browser/frames?since=0"}, {"GET", s + "/browser/frame/x?since=0"}, {"POST", s + "/browser/hold/?client=" + CLIENT}, {"POST", s + "/browser/Hold?client=" + CLIENT},
            {"POST", s + "/browser/input/?client=" + CLIENT}, {"POST", s + "/browser/input/x?client=" + CLIENT}, {"POST", s + "/browser/tap?client=" + CLIENT}, {"POST", s + "/browser/scroll?client=" + CLIENT},
            {"POST", s + "/browser/../rpc?client=" + CLIENT}, {"GET", s + "/browser/%66rame?since=0"}, {"GET", s + "%2fbrowser/frame?since=0"}, {"GET", s + "/browser//frame?since=0"},
            {"GET", "/v1/acp/browser/frame?since=0"}, {"GET", "/v1/acp/sessions/0123456789abcde/browser/frame?since=0"}, {"GET", "/v1/acp/sessions/0123456789ABCDEF/browser/frame?since=0"},
            {"GET", s + "/browser/frame?since="}, {"GET", s + "/browser/frame?since=-1"}, {"GET", s + "/browser/frame?since=1.5"}, {"GET", s + "/browser/frame?since=abc"}, {"GET", s + "/browser/frame?since=%31"},
            {"GET", s + "/browser/frame?since=1&since=2"}, {"GET", s + "/browser/frame?since=1&x=1"}, {"GET", s + "/browser/frame?x=1"}, {"GET", s + "/browser/frame?"}, {"GET", s + "/browser/frame?since"},
            {"GET", s + "/browser/frame?Since=1"}, {"GET", s + "/browser/frame?since=1234567890123456789"}, {"GET", s + "/browser/frame?since=1&client=short"}, {"GET", s + "/browser/frame?since=1&client=" + long65},
            {"GET", s + "/browser/frame?since=1&client=" + CLIENT + "&client=" + CLIENT}, {"GET", s + "/browser/frame?since=1&client=" + CLIENT + "/"}, {"GET", s + "/browser/frame?since=1&client=a%20bcdefghijklmnop"},
            {"POST", s + "/browser/hold?client=short"}, {"POST", s + "/browser/hold?client=" + long65}, {"POST", s + "/browser/hold?client=" + CLIENT + "&client=" + CLIENT}, {"POST", s + "/browser/hold?x=1"},
            {"POST", s + "/browser/hold?client=" + CLIENT + "&x=1"}, {"POST", s + "/browser/hold?"}, {"POST", s + "/browser/hold?cliend=" + CLIENT}, {"POST", s + "/browser/hold?since=0"},
            {"POST", s + "/browser/release?client=short"}, {"POST", s + "/browser/release?client=" + CLIENT + "&x=1"}, {"POST", s + "/browser/release?since=0"}, {"POST", s + "/browser/release?"},
            {"POST", s + "/browser/input?client=short"}, {"POST", s + "/browser/input?client=" + CLIENT + "&client=" + CLIENT}, {"POST", s + "/browser/input?client=" + CLIENT + "&text=x"},
            {"POST", s + "/browser/input?x=1"}, {"POST", s + "/browser/input?"}, {"POST", s + "/browser/input?client=" + CLIENT + "."}}) {
            out.add(new String[] {pair[0], "@" + pair[1]});
        }
        // the Linux backend's own edges (no "@": the target is used as written)
        for (String path : new String[] {"/vm", "/vm/", "/vm/v1", "/vm/v1/", "/vm/vm/v1/health", "/VM/v1/health", "/vm//v1/health", "/vm/../v1/health", "/vm/v1/../v1/health", "/vmx/v1/health",
            "/vm1/v1/health", "/v1/vm/v1/health", "/vm/gw/v1/info", "/vm/gw/v1/pair", "/vm/gw/v1/unpair", "/vm/v1/test", "/vm/health", "/vm%2fv1/health", "/%76m/v1/health", "/vm/v1/jobs/",
            "/vm/v1/acp", "/vm/v1/acp/sessions/", "/vm/v1/acp/sessions/" + ID + "/events/", "/vm/vm/v1/acp/harnesses", "/vm/v1/vm/v1/acp/harnesses", "/vm/./v1/acp/harnesses"}) {
            out.add(new String[] {"GET", path});
        }
        // the sign-in routes belong to the app backend only
        for (String[] pair : new String[][] {{"GET", "/vm/v1/accounts"}, {"POST", "/vm/v1/logins"}, {"GET", "/vm/v1/logins/" + ID}, {"POST", "/vm/v1/logins/" + ID + "/input"},
            {"POST", "/vm/v1/logins/" + ID + "/cancel"}}) {
            out.add(pair);
        }
        // the live view belongs to the app backend only: on "/vm" every one of its routes is a 404 at the door, and agentd never sees them
        for (String[] pair : new String[][] {{"GET", "/vm" + s + "/browser/frame?since=0"}, {"GET", "/vm" + s + "/browser/frame?since=0&client=" + CLIENT}, {"GET", "/vm" + s + "/browser/frame"},
            {"POST", "/vm" + s + "/browser/hold?client=" + CLIENT}, {"POST", "/vm" + s + "/browser/release?client=" + CLIENT}, {"POST", "/vm" + s + "/browser/input?client=" + CLIENT},
            {"POST", "/vm" + s + "/browser/input"}}) {
            out.add(pair);
        }
        return out;
    }

    /** Raw requests whose target carries a byte a backend must never see in a request line; all are refused with 400. {prefix} is replaced. */
    static List<String> badBytes() {
        List<String> out = new ArrayList<>();
        for (String target : new String[] {
            EVENTS + "?after=1\nX-Evil:1", EVENTS + "?after=1\rX-Evil:1", EVENTS + "?after=1\u0000", EVENTS + "?after=1\t", EVENTS + "?after=1\u007f", EVENTS + "?after=1\u00e9",
            "/v1/acp/harn\nesses", "/v1/acp/harnesses\r", "/v1/acp/harnesses?refresh=1\nX-Evil:1", "/v1/acp/sessions?harness=omp\nHost:x", "/v1/health?x=1\nX-Evil:1",
            "/v1/health?x=1\rX-Evil:1", "/v1/health?x\u0000", "/v1/jobs/" + ID + "?x=\u00ff", "/v1/settings?\u0001", "/v1/jobs/" + ID + "/files?x=1\n"}) {
            out.add("GET @" + target + " HTTP/1.0\r\nConnection: close\r\n\r\n");
        }
        // a line break that ends the request line: the request line then has two parts
        out.add("GET @" + EVENTS + "?after=1\r\nX-Evil: 1 HTTP/1.0\r\n\r\n");
        out.add("GET @/v1/health?x=1\r\nX-Evil: 1 HTTP/1.0\r\n\r\n");
        // request lines that are not "METHOD /target HTTP/1.x"
        out.add("GET  @/v1/health HTTP/1.0\r\n\r\n");
        out.add("GET @/v1/health HTTP/1.0 extra\r\n\r\n");
        out.add("GET @/v1/health\r\n\r\n");
        out.add("GET v1/health HTTP/1.0\r\n\r\n");
        out.add("GET http://example.test/v1/health HTTP/1.0\r\n\r\n");
        out.add("GET * HTTP/1.0\r\n\r\n");
        out.add("GET @/v1/health HTTP/2.0\r\n\r\n");
        return out;
    }

    /** Sends {@code raw} (with "@" replaced by {@code prefix}) and returns the reply. */
    static String send(Fixture f, TestIdentity who, String raw, String prefix) { return f.call(who, raw.replace("@", prefix)); }

    // --- helpers ----------------------------------------------------------------------------------------------

    /**
     * Makes agentd unreachable: the listener's /vm upstream now points at a port that is bound and never listens, so a connect is refused. Closing
     * the AgentdStub instead frees a port that another process may take at once, and a closing ServerSocket still accepts for a moment
     * (PhoneLinkCheck.awaitPorts): then the "unreachable" reply could be a 200. The caller closes the hold.
     */
    static PhoneLinkCheck.PortHold agentdDown(final Fixture f) throws IOException {
        final PhoneLinkCheck.PortHold hold = PhoneLinkCheck.PortHold.refusing();
        f.listener.setVmUpstream(new PhoneListener.VmUpstream() {
            @Override public int port() { return hold.port; }
            @Override public String token() { return f.vmToken; }
        });
        return hold;
    }

    /** Opens a TLS connection as the paired phone, the handshake done. */
    static SSLSocket open(Fixture f) throws Exception {
        SSLContext context = Tls.client(f.phone, f.device.pin());
        SSLSocket socket = (SSLSocket) context.getSocketFactory().createSocket();
        socket.connect(new InetSocketAddress("127.0.0.1", f.port), 5000);
        socket.setSoTimeout(15_000);
        socket.startHandshake();
        return socket;
    }

    /** A thread that sends {@code raw} as the paired phone, reads the reply to its end (up to {@code timeoutMillis}) and puts it in {@code slot}. */
    static Thread asyncCall(final Fixture f, final String raw, final String[] results, final int slot, final int timeoutMillis) {
        Thread thread = new Thread(new Runnable() { @Override public void run() {
            results[slot] = f.call(f.phone, raw.getBytes(StandardCharsets.UTF_8), f.port, f.device.pin(), timeoutMillis);
        } }, "poller-" + slot);
        thread.setDaemon(true);
        thread.start();
        return thread;
    }

    static void waitFor(String what, long millis, java.util.concurrent.Callable<Boolean> condition) throws Exception {
        long end = System.nanoTime() + millis * 1_000_000L;
        while (System.nanoTime() < end) {
            if (condition.call()) return;
            Thread.sleep(25);
        }
        throw new AssertionError("not reached in " + millis + " ms: " + what);
    }

    static Fixture pairedFixture() throws Exception {
        Fixture f = new Fixture(new int[] {0});
        f.pair(f.phone, "Pixel");
        f.vmToken = AgentdStub.ROOT;
        return f;
    }

    static String bodyOf(String reply) { int at = reply.indexOf("\r\n\r\n"); return at < 0 ? "" : reply.substring(at + 4); }

    /**
     * A backend that answers any request with a stream that never ends (zeros, 64 KiB at a time) until its peer closes: a file route's host when the phone is slow or gone.
     * {@code streaming} is the number of streams being written now: it drops when the door closes its side.
     */
    static final class StreamStub implements Runnable {
        final ServerSocket socket;
        final java.util.concurrent.atomic.AtomicInteger streaming = new java.util.concurrent.atomic.AtomicInteger();
        final List<String> heads = java.util.Collections.synchronizedList(new ArrayList<String>());

        StreamStub() throws IOException {
            socket = new ServerSocket(0, 8, java.net.InetAddress.getByAddress(new byte[] {127, 0, 0, 1}));
            Thread thread = new Thread(this, "stream-stub");
            thread.setDaemon(true);
            thread.start();
        }

        int port() { return socket.getLocalPort(); }

        void close() { try { socket.close(); } catch (IOException ignored) { } }

        @Override public void run() {
            while (true) {
                final java.net.Socket client;
                try { client = socket.accept(); } catch (IOException closed) { return; }
                Thread handler = new Thread(new Runnable() { @Override public void run() { serve(client); } }, "stream-stub-conn");
                handler.setDaemon(true);
                handler.start();
            }
        }

        private void serve(java.net.Socket client) {
            try (java.net.Socket c = client) {
                java.io.InputStream in = c.getInputStream();
                ByteArrayOutputStream head = new ByteArrayOutputStream();
                int matched = 0, b;
                while (matched < 4 && (b = in.read()) >= 0) { head.write(b); matched = b == "\r\n\r\n".charAt(matched) ? matched + 1 : b == '\r' ? 1 : 0; }
                String text = head.toString("ISO-8859-1");
                heads.add(text);
                boolean file = text.split("\r\n")[0].contains("/file?");
                streaming.incrementAndGet();
                try {
                    java.io.OutputStream out = c.getOutputStream();
                    out.write(("HTTP/1.0 200 OK\r\nContent-Type: " + (file ? "application/octet-stream\r\nContent-Length: 1073741824" : "application/x-tar") + "\r\nConnection: close\r\n\r\n").getBytes(StandardCharsets.US_ASCII));
                    byte[] zeros = new byte[65536];
                    while (true) out.write(zeros);
                } finally { streaming.decrementAndGet(); }
            } catch (IOException ended) { // the door closed its side
            }
        }
    }

    /** A second listener on the fixture's identity and pairing, in front of {@code backend} for both the app and the Linux-mode prefix. */
    static PhoneListener doorTo(final Fixture f, final StreamStub backend) throws IOException {
        PhoneListener door = new PhoneListener(f.device, f.store, new PhoneListener.Upstream() {
            @Override public int port() { return backend.port(); }
            @Override public String token() { return PhoneLinkCheck.TOKEN; }
            @Override public String deviceName() { return "Test Tablet"; }
            @Override public List<String> addresses() { return Arrays.asList("192.168.1.20"); }
        }, new int[] {0});
        door.setVmUpstream(new PhoneListener.VmUpstream() {
            @Override public int port() { return backend.port(); }
            @Override public String token() { return AgentdStub.ROOT; }
        });
        door.start();
        return door;
    }

    /** The paired phone's TLS connection to {@code port}, the handshake done. */
    static SSLSocket openTo(Fixture f, int port) throws Exception {
        SSLSocket socket = (SSLSocket) Tls.client(f.phone, f.device.pin()).getSocketFactory().createSocket();
        socket.connect(new InetSocketAddress("127.0.0.1", port), 5000);
        socket.setSoTimeout(15_000);
        socket.startHandshake();
        return socket;
    }

    /** Sends {@code target} as a GET and reads the reply's head; the body is left unread. */
    static String startStream(SSLSocket socket, String target) throws IOException {
        socket.getOutputStream().write(get(target).getBytes(StandardCharsets.ISO_8859_1));
        socket.getOutputStream().flush();
        ByteArrayOutputStream head = new ByteArrayOutputStream();
        int matched = 0, b;
        while (matched < 4 && (b = socket.getInputStream().read()) >= 0) { head.write(b); matched = b == "\r\n\r\n".charAt(matched) ? matched + 1 : b == '\r' ? 1 : 0; }
        return head.toString("ISO-8859-1");
    }

    /** The three file routes of the allow-list (a file, the task's tar, a job's tar), the first two also on the Linux-mode backend: what the door's file timer covers. */
    static String[] fileTargets() {
        String file = "/v1/acp/sessions/" + ID + "/file?path=out.bin", tar = "/v1/acp/sessions/" + ID + "/files", job = "/v1/jobs/" + ID + "/files";
        return new String[] {file, tar, job, "/vm" + file, "/vm" + tar};
    }

    public static void main(String[] args) throws Exception {
        // --- the allow-list ---
        check("every accepted route reaches its backend: the app's job server as sent, agentd without /vm; the query and method intact, the right token", new Body() { @Override public void run() throws Exception {
            Fixture f = pairedFixture();
            f.stub.hold.overrideMillis = 0; // the table has wait=25 and wait=12.5 in it: no real waiting here
            f.agentd.hold.overrideMillis = 0;
            try {
                int accepted = 0;
                for (String[] entry : accepted()) {
                    for (String prefix : PREFIXES) {
                        boolean vm = prefix.equals("/vm");
                        if (vm && entry[2].equals("app")) continue;
                        int appBefore = f.stub.heads.size(), vmBefore = f.agentd.heads.size();
                        String reply = f.call(f.phone, request(entry[0], prefix + entry[1]));
                        expect(status(reply).equals("200"), entry[0] + " " + prefix + entry[1] + " gave " + reply.split("\r\n")[0]);
                        expect(f.stub.heads.size() == appBefore + (vm ? 0 : 1) && f.agentd.heads.size() == vmBefore + (vm ? 1 : 0), entry[0] + " " + prefix + entry[1] + ": it must reach exactly the " + (vm ? "agentd" : "job") + " stub");
                        String head = vm ? f.agentd.heads.get(vmBefore) : f.stub.heads.get(appBefore);
                        expect(line(head, 0).equals(entry[0] + " " + entry[1] + " HTTP/1.0"), "request line upstream: " + line(head, 0) + " for " + prefix + entry[1]);
                        expect(head.contains("Authorization: Bearer " + (vm ? AgentdStub.ROOT : PhoneLinkCheck.TOKEN) + "\r\n"), "the backend's own token: " + head);
                        expect(!head.contains(vm ? PhoneLinkCheck.TOKEN : AgentdStub.ROOT), "a token went to the wrong backend");
                        for (String name : headerNames(head)) expect(name.startsWith("x-evil") == false, "an injected header line reached the backend: " + head);
                        accepted++;
                    }
                }
                expect(accepted >= 70, "the table should hold at least 70 accepted pairs, has " + accepted);
                System.out.println("INFO accepted pairs relayed: " + accepted);
            } finally { f.close(); }
        } });

        check("at least 80 near-misses are refused with 404 and reach neither backend: traversal, encodings, slashes, case, wrong methods, queries, the sign-in routes on /vm", new Body() { @Override public void run() throws Exception {
            Fixture f = pairedFixture();
            try {
                int appBefore = f.stub.heads.size(), vmBefore = f.agentd.heads.size(), tried = 0;
                for (String[] entry : refusedByRoute()) {
                    boolean prefixed = entry[1].startsWith("@");
                    for (String prefix : prefixed ? PREFIXES : new String[] {""}) {
                        String target = entry[1].replace("@", prefix);
                        String reply = f.call(f.phone, request(entry[0], target));
                        expect(status(reply).equals("404"), entry[0] + " " + target + " gave " + reply.split("\r\n")[0]);
                        tried++;
                    }
                }
                expect(tried >= 80, "the table should hold at least 80 refused pairs, has " + tried);
                expect(f.stub.heads.size() == appBefore, "a refused request reached the job server: " + f.stub.heads.subList(appBefore, f.stub.heads.size()));
                expect(f.agentd.heads.size() == vmBefore, "a refused request reached agentd: " + f.agentd.heads.subList(vmBefore, f.agentd.heads.size()));
                System.out.println("INFO refused pairs tried: " + tried + ", accepted pairs: " + accepted().length);
            } finally { f.close(); }
        } });

        check("the static allow-list (allowed with a method, a path and a query) agrees with the tables", new Body() { @Override public void run() throws Exception {
            for (String[] entry : accepted()) {
                for (String prefix : PREFIXES) {
                    if (prefix.equals("/vm") && entry[2].equals("app")) continue;
                    String target = prefix + entry[1];
                    int question = target.indexOf('?');
                    String path = question < 0 ? target : target.substring(0, question), query = question < 0 ? null : target.substring(question + 1);
                    expect(PhoneListener.allowed(entry[0], path, query), "must be allowed: " + entry[0] + " " + target);
                    if (query == null) expect(PhoneListener.allowed(entry[0], path), "must be allowed without a query: " + entry[0] + " " + target);
                }
            }
            int refused = 0;
            for (String[] entry : refusedByRoute()) {
                for (String prefix : entry[1].startsWith("@") ? PREFIXES : new String[] {""}) {
                    String target = entry[1].replace("@", prefix);
                    int question = target.indexOf('?');
                    String path = question < 0 ? target : target.substring(0, question), query = question < 0 ? null : target.substring(question + 1);
                    expect(!PhoneListener.allowed(entry[0], path, query), "must be refused: " + entry[0] + " " + target);
                    refused++;
                }
            }
            expect(refused >= 80, "refused " + refused);
            expect(!PhoneListener.allowed(null, "/v1/health") && !PhoneListener.allowed("GET", null), "null is refused, not an exception");
        } });

        check("a line break, NUL, tab, DEL or non-ASCII byte in the target is refused with 400 before any backend sees it, on every route, old ones included", new Body() { @Override public void run() throws Exception {
            Fixture f = pairedFixture();
            try {
                int appBefore = f.stub.heads.size(), vmBefore = f.agentd.heads.size(), tried = 0;
                for (String raw : badBytes()) {
                    for (String prefix : raw.contains("@") ? PREFIXES : new String[] {""}) {
                        String reply = send(f, f.phone, raw, prefix);
                        expect(status(reply).equals("400"), "gave " + reply.split("\r\n")[0] + " for " + raw.replace("\r", "\\r").replace("\n", "\\n").replace("@", prefix).replace("\u0000", "\\0"));
                        tried++;
                    }
                }
                expect(tried >= 40, "tried " + tried);
                expect(f.stub.heads.size() == appBefore && f.agentd.heads.size() == vmBefore, "a malformed request reached a backend");
            } finally { f.close(); }
        } });

        check("an unpaired phone, a stranger's key and a client with no certificate get 403 on every ACP and Linux-mode route, and no backend is touched", new Body() { @Override public void run() throws Exception {
            Fixture f = pairedFixture();
            try {
                int appBefore = f.stub.heads.size(), vmBefore = f.agentd.heads.size(), tried = 0;
                for (String[] entry : accepted()) {
                    for (String prefix : PREFIXES) {
                        String raw = request(entry[0], prefix + entry[1]);
                        expect(status(f.call(f.stranger, raw)).equals("403"), "stranger on " + prefix + entry[1]);
                        expect(status(f.call(null, raw)).equals("403"), "no certificate on " + prefix + entry[1]);
                        tried++;
                    }
                }
                // a phone that was paired and is then unpaired is refused on the same routes
                f.listener.unpair(f.store.phones().get(0).id);
                for (String path : new String[] {"/v1/acp/harnesses", "/vm/v1/acp/harnesses", EVENTS + "?wait=25", "/vm" + EVENTS + "?wait=25"}) {
                    expect(status(f.call(f.phone, get(path))).equals("403"), "unpaired phone on " + path);
                }
                expect(tried >= 60 && f.stub.heads.size() == appBefore && f.agentd.heads.size() == vmBefore, "a refused phone reached a backend");
            } finally { f.close(); }
        } });

        // --- the second upstream ---
        check("the phone's Authorization never reaches either backend, each sees only its own token, and no request header but the five of the relay is forwarded", new Body() { @Override public void run() throws Exception {
            Fixture f = pairedFixture();
            try {
                String headers = "Authorization: Bearer PHONE-SECRET-123\r\nCookie: a=b\r\nX-Forwarded-For: 1.2.3.4\r\nUser-Agent: x\r\nAccept: text/event-stream\r\nOrigin: http://evil\r\nHost: evil\r\n"
                    + "Expect: 100-continue\r\nX-Other: 1\r\nAccept-Encoding: gzip\r\nCache-Control: no-cache\r\nLast-Event-ID: 5\r\nContent-Type: application/json\r\n";
                for (String prefix : PREFIXES) {
                    String body = "{}";
                    String req = "POST " + prefix + "/v1/acp/sessions/" + ID + "/attach HTTP/1.0\r\n" + headers + "Content-Length: " + body.length() + "\r\nConnection: close\r\n\r\n" + body;
                    expect(status(f.call(f.phone, req)).equals("200"), "relayed");
                    String head = prefix.isEmpty() ? f.stub.heads.get(f.stub.heads.size() - 1) : f.agentd.heads.get(f.agentd.heads.size() - 1);
                    expect(!head.contains("PHONE-SECRET-123") && !head.contains("evil") && !head.contains("Cookie"), "a phone header leaked: " + head);
                    List<String> names = headerNames(head);
                    for (String name : names) expect(Arrays.asList("authorization", "content-type", "idempotency-key", "content-length", "connection").contains(name), "forwarded header " + name + " in " + head);
                    expect(names.contains("authorization") && names.contains("content-length") && names.contains("content-type"), "the relay's own headers: " + names);
                }
                // The other backend never sees a request meant for this one, and the job token never reaches agentd.
                for (String head : f.agentd.heads) expect(!head.contains(PhoneLinkCheck.TOKEN), "the job token reached agentd");
                for (String head : f.stub.heads) expect(!head.contains(AgentdStub.ROOT), "agentd's token reached the job server");
            } finally { f.close(); }
        } });

        check("agentd's token is read on each request: a new token is used at once, forgetting it gives not_enrolled, and agentd's own 401 passes through", new Body() { @Override public void run() throws Exception {
            Fixture f = pairedFixture();
            try {
                f.agentd.issued.put("abc", "issued-token-0123456789abcdef");
                f.vmToken = "issued-token-0123456789abcdef";
                expect(status(f.call(f.phone, get("/vm/v1/health"))).equals("200"), "an issued token works");
                expect(f.agentd.heads.get(f.agentd.heads.size() - 1).contains("Bearer issued-token-0123456789abcdef"), "the new token is sent");
                f.vmToken = "revoked-token-0123456789abcdef";
                String refused = f.call(f.phone, get("/vm/v1/health"));
                expect(status(refused).equals("401") && refused.contains("unauthorized"), "agentd's 401 reaches the phone unchanged: " + refused.split("\r\n")[0]);
                f.vmToken = null;
                int before = f.agentd.heads.size();
                expect(status(f.call(f.phone, get("/vm/v1/health"))).equals("503"), "forgotten");
                expect(f.agentd.heads.size() == before, "nothing is sent to agentd without a token");
                f.vmToken = AgentdStub.ROOT;
                expect(status(f.call(f.phone, get("/vm/v1/health"))).equals("200"), "enrolled again");
            } finally { f.close(); }
        } });

        check("not enrolled: /vm answers 503 with code not_enrolled, a route that does not exist is still 404, the app backend is unaffected, and a token that is not a header value counts as none", new Body() { @Override public void run() throws Exception {
            Fixture f = pairedFixture();
            try {
                f.vmToken = null;
                String reply = f.call(f.phone, get("/vm/v1/acp/harnesses"));
                expect(status(reply).equals("503"), "status: " + reply.split("\r\n")[0]);
                Object parsed = Json.parse(bodyOf(reply));
                expect(parsed instanceof Map && "linux mode is not enrolled".equals(((Map<?, ?>) parsed).get("error")) && "not_enrolled".equals(((Map<?, ?>) parsed).get("code")), "body: " + bodyOf(reply));
                expect(status(f.call(f.phone, request("POST", "/vm/v1/acp/sessions"))).equals("503"), "POST too");
                expect(status(f.call(f.phone, get("/vm/v1/logins/" + ID))).equals("404"), "a route off the allow-list is 404 whether or not enrolled");
                expect(status(f.call(f.phone, get("/v1/health"))).equals("200"), "the app backend is unaffected");
                for (String bad : new String[] {"", "tok en-0123456789abcdef", "tok\r\nX-Evil: 1", "tok\u00e9-0123456789abcdef"}) {
                    f.vmToken = bad;
                    expect(status(f.call(f.phone, get("/vm/v1/health"))).equals("503"), "token " + bad.replace("\r", "\\r").replace("\n", "\\n") + " is not usable");
                }
                expect(f.agentd.heads.isEmpty(), "agentd was never contacted");
                f.listener.setVmUpstream(null); // a listener built without a Linux backend says the same
                f.vmToken = AgentdStub.ROOT;
                expect(status(f.call(f.phone, get("/vm/v1/health"))).equals("503"), "no backend at all");
            } finally { f.close(); }
        } });

        check("agentd unreachable: 502 on /vm (code upstream_unreachable) while the app backend still answers; a reply that never starts is a 502 after the read timeout", new Body() { @Override public void run() throws Exception {
            Fixture f = pairedFixture();
            try {
                f.listener.upstreamTimeoutMillis = 700;
                f.agentd.hold.overrideMillis = 20_000; // agentd takes the poll and says nothing: only a ceiling, the claim below is that the reply came before it ended
                long start = System.nanoTime();
                String quiet = f.call(f.phone, get("/vm" + EVENTS + "?wait=3"));
                long took = (System.nanoTime() - start) / 1_000_000;
                expect(status(quiet).equals("502") && quiet.contains("upstream_unreachable"), "a quiet agentd: " + quiet.split("\r\n")[0]);
                // Not "within 2.5 s of wall time", which a loaded machine can exceed: the 502 is the listener's own read timeout when agentd's
                // poll has not finished (it would hold for 20 s) and the listener waited at least its 700 ms (a floor load cannot lower).
                expect(took >= 600, "the 502 must wait out the read timeout, took " + took + " ms");
                expect(f.agentd.hold.finished.get() == 0, "the 502 must come from the listener's timeout, not from agentd ending its poll");
                PhoneLinkCheck.PortHold down = agentdDown(f);
                try {
                    String reply = f.call(f.phone, get("/vm/v1/health"));
                    expect(status(reply).equals("502") && reply.contains("upstream_unreachable"), "refused connection: " + reply.split("\r\n")[0]);
                    expect(!reply.contains(AgentdStub.ROOT), "the token is not in the reply");
                    expect(status(f.call(f.phone, get("/v1/health"))).equals("200"), "the app backend answers");
                } finally { down.close(); }
            } finally { f.close(); }
        } });

        check("/gw/v1/info keeps its fields, lists the vm backend only when the device supports Linux mode (supported: true, enrolled kept apart), and carries no token", new Body() { @Override public void run() throws Exception {
            Fixture f = pairedFixture();
            try {
                for (boolean enrolled : new boolean[] {true, false}) {
                    f.vmToken = enrolled ? AgentdStub.ROOT : null;
                    String reply = f.call(f.phone, get("/gw/v1/info"));
                    expect(status(reply).equals("200"), "status");
                    Object parsed = Json.parse(bodyOf(reply));
                    Map<?, ?> info = (Map<?, ?>) parsed;
                    expect("Test Tablet".equals(info.get("device_name")) && Arrays.asList("192.168.1.20").equals(info.get("addresses")) && ((Double) info.get("port")).intValue() == f.port, "the old fields: " + bodyOf(reply));
                    List<?> backends = (List<?>) info.get("backends");
                    expect(backends != null && backends.size() == 2, "two backends: " + bodyOf(reply));
                    Map<?, ?> app = (Map<?, ?>) backends.get(0), vm = (Map<?, ?>) backends.get(1);
                    expect("app".equals(app.get("id")) && "/v1".equals(app.get("prefix")) && app.size() == 2, "app: " + app);
                    expect("vm".equals(vm.get("id")) && "/vm/v1".equals(vm.get("prefix")) && Boolean.TRUE.equals(vm.get("supported")) && Boolean.valueOf(enrolled).equals(vm.get("enrolled")) && vm.size() == 4, "vm: " + vm);
                    expect(!reply.contains(AgentdStub.ROOT) && !reply.contains(PhoneLinkCheck.TOKEN), "a token in info");
                    expect(Arrays.asList("device_name", "addresses", "port", "backends").equals(new ArrayList<Object>(info.keySet())), "the old fields come first, backends last: " + info.keySet());
                }
            } finally { f.close(); }
        } });

        check("/gw/v1/info lists the app backend alone when the device does not support Linux mode, enrolled or not, and when nothing says it does", new Body() { @Override public void run() throws Exception {
            Fixture f = pairedFixture();
            try {
                for (boolean enrolled : new boolean[] {true, false}) {
                    f.vmToken = enrolled ? AgentdStub.ROOT : null;
                    f.linuxSupported = false; // LinuxCapability UNSUPPORTED or UNKNOWN: both read as false here
                    String reply = f.call(f.phone, get("/gw/v1/info"));
                    expect(status(reply).equals("200"), "status");
                    List<?> backends = (List<?>) ((Map<?, ?>) Json.parse(bodyOf(reply))).get("backends");
                    expect(backends != null && backends.size() == 1 && "app".equals(((Map<?, ?>) backends.get(0)).get("id")), "the app alone: " + bodyOf(reply));
                    expect(!reply.contains("\"vm\"") && !reply.contains("supported") && !reply.contains("enrolled"), "no word of Linux mode: " + bodyOf(reply));
                    f.listener.setLinuxSupported(null); // a listener nobody told: no
                    reply = f.call(f.phone, get("/gw/v1/info"));
                    expect(!reply.contains("\"vm\""), "nothing says it does: " + bodyOf(reply));
                    final Fixture fixture = f;
                    f.listener.setLinuxSupported(new java.util.function.BooleanSupplier() { @Override public boolean getAsBoolean() { return fixture.linuxSupported; } });
                    f.linuxSupported = true;
                    expect(f.call(f.phone, get("/gw/v1/info")).contains("\"supported\":true"), "and it is listed again once the device says yes");
                }
            } finally { f.close(); }
        } });

        check("no token of either backend appears in any reply to the phone or in any connection line the listener writes", new Body() { @Override public void run() throws Exception {
            Fixture f = pairedFixture();
            try {
                StringBuilder all = new StringBuilder();
                for (String path : new String[] {"/gw/v1/info", "/v1/health", "/vm/v1/health", "/v1/acp/harnesses", "/vm/v1/acp/harnesses", "/vm/v1/nope", "/v1/nope", "/vm/v1/logins/" + ID})
                    all.append(f.call(f.phone, get(path)));
                f.vmToken = null;
                all.append(f.call(f.phone, get("/vm/v1/health")));
                f.vmToken = AgentdStub.ROOT;
                PhoneLinkCheck.PortHold down = agentdDown(f);
                try { all.append(f.call(f.phone, get("/vm/v1/health"))); } finally { down.close(); }
                all.append(f.call(f.stranger, get("/vm/v1/health"))).append(f.call(null, get("/vm/v1/health")));
                StringBuilder logged = new StringBuilder();
                for (String line : f.lines) logged.append(line).append('\n');
                String text = all.toString() + logged;
                expect(!text.contains(AgentdStub.ROOT) && !text.contains(PhoneLinkCheck.TOKEN), "a token appeared");
                expect(logged.length() > 0 && !logged.toString().contains("/vm") && !logged.toString().contains("/v1") && !logged.toString().contains("Bearer"), "a path or header appeared in a connection line: " + logged);
            } finally { f.close(); }
        } });

        // --- headers and bodies ---
        check("the Idempotency-Key of POST /v1/acp/sessions reaches the backend on both prefixes; a malformed or repeated key is refused 400", new Body() { @Override public void run() throws Exception {
            Fixture f = pairedFixture();
            try {
                for (String prefix : PREFIXES) {
                    String body = "{\"harness\":\"test-acp\"}";
                    String req = "POST " + prefix + "/v1/acp/sessions HTTP/1.0\r\nContent-Type: application/json\r\nIdempotency-Key: create-key-0123456789\r\nContent-Length: " + body.length() + "\r\nConnection: close\r\n\r\n" + body;
                    expect(status(f.call(f.phone, req)).equals("200"), "relayed");
                    String head = prefix.isEmpty() ? f.stub.heads.get(f.stub.heads.size() - 1) : f.agentd.heads.get(f.agentd.heads.size() - 1);
                    expect(head.contains("Idempotency-Key: create-key-0123456789\r\n"), "the key reaches the backend: " + head);
                    String quoted = req.replace("create-key-0123456789", "\"create-key-0123456789\"");
                    expect(status(f.call(f.phone, quoted)).equals("200"), "a quoted key is accepted");
                    int before = f.stub.heads.size() + f.agentd.heads.size();
                    expect(status(f.call(f.phone, req.replace("create-key-0123456789", "short"))).equals("400"), "a short key");
                    expect(status(f.call(f.phone, req.replace("create-key-0123456789", "bad key with spaces 12"))).equals("400"), "spaces in a key");
                    expect(status(f.call(f.phone, req.replace("Idempotency-Key: create-key-0123456789\r\n", "Idempotency-Key: create-key-0123456789\r\nIdempotency-Key: create-key-0123456789\r\n"))).equals("400"), "a repeated header");
                    expect(f.stub.heads.size() + f.agentd.heads.size() == before, "a refused key must not reach a backend");
                }
            } finally { f.close(); }
        } });

        check("a Content-Type with a bare LF or CR in it (one, two, mixed with CRLF), a NUL, a DEL or a non-ASCII byte is refused with 400 on both prefixes before any backend is contacted", new Body() { @Override public void run() throws Exception {
            Fixture f = pairedFixture();
            try {
                String body = "{}";
                String[] bad = {"application/json\nX-Injected: one", "application/json\nX-Injected: one\nX-Other: two", "application/json\rX-Injected: one\rX-Other: two",
                    "application/json\n\nX-Other: two", "application/json\r\nX-Injected: one\nX-Other: two\r", "application/json;\rx=1\nX-Other: two", "application/\u0000json", "application/json\u007f", "applicat\u00e9ion/json"};
                int before = f.stub.heads.size() + f.agentd.heads.size(), tried = 0;
                for (String prefix : PREFIXES) {
                    for (String value : bad) {
                        String req = "POST " + prefix + "/v1/acp/sessions/" + ID + "/rpc?client=" + CLIENT + " HTTP/1.0\r\nContent-Type: " + value + "\r\nContent-Length: " + body.length() + "\r\nConnection: close\r\n\r\n" + body;
                        String shown = value.replace("\r", "\\r").replace("\n", "\\n").replace("\u0000", "\\0");
                        String answer = status(f.call(f.phone, req));
                        // a CRLF is a line end of the request itself: what follows it is another header line, which the relay does not forward
                        boolean lineSplit = value.startsWith("application/json\r\nX-Injected");
                        expect(answer.equals(lineSplit ? "200" : "400"), "gave " + answer + " for Content-Type: " + shown + " on " + prefix);
                        tried++;
                    }
                }
                expect(tried == 2 * bad.length, "tried " + tried);
                int after = f.stub.heads.size() + f.agentd.heads.size();
                expect(after - before == 2, "only the two requests whose Content-Type is plain reached a backend: " + (after - before)); // the CRLF-split one, on each prefix
                for (String head : f.stub.heads) expect(!head.contains("X-Injected") && !head.contains("X-Other"), "an injected line reached the job server: " + head);
                for (String head : f.agentd.heads) expect(!head.contains("X-Injected") && !head.contains("X-Other"), "an injected line reached agentd: " + head);
            } finally { f.close(); }
        } });

        check("a body of exactly 8 MiB reaches each backend intact and a body one byte over is refused with 400 before it is read", new Body() { @Override public void run() throws Exception {
            Fixture f = pairedFixture();
            try {
                byte[] big = new byte[PhoneListener.MAX_BODY];
                new SecureRandom().nextBytes(big);
                for (String prefix : PREFIXES) {
                    String headText = "POST " + prefix + "/v1/acp/sessions/" + ID + "/rpc?client=" + CLIENT + " HTTP/1.0\r\nContent-Type: application/json\r\nContent-Length: " + big.length + "\r\nConnection: close\r\n\r\n";
                    ByteArrayOutputStream raw = new ByteArrayOutputStream();
                    raw.write(headText.getBytes(StandardCharsets.ISO_8859_1));
                    raw.write(big);
                    String reply = f.call(f.phone, raw.toByteArray(), f.port, f.device.pin(), 30_000);
                    expect(status(reply).equals("200"), prefix + " at the limit: " + reply.split("\r\n")[0]);
                    byte[] seen = prefix.isEmpty() ? f.stub.bodies.get(f.stub.bodies.size() - 1) : f.agentd.bodies.get(f.agentd.bodies.size() - 1);
                    expect(Arrays.equals(seen, big), prefix + ": the body must arrive byte for byte (" + seen.length + " bytes)");
                    int before = f.stub.heads.size() + f.agentd.heads.size();
                    String over = "POST " + prefix + "/v1/acp/sessions/" + ID + "/rpc?client=" + CLIENT + " HTTP/1.0\r\nContent-Length: " + (big.length + 1) + "\r\nConnection: close\r\n\r\n" + "x";
                    expect(status(f.call(f.phone, over)).equals("400"), prefix + " over the limit");
                    expect(f.stub.heads.size() + f.agentd.heads.size() == before, "an oversized request reached a backend");
                }
            } finally { f.close(); }
        } });

        check("a request that declares a large body and sends none holds one handler until its connection times out, and grows no buffer at the declared size", new Body() { @Override public void run() throws Exception {
            Fixture f = pairedFixture();
            try {
                // 20 connections each declaring 8 MiB and sending 10 bytes: with a buffer sized by the declaration this would hold 160 MiB.
                Runtime runtime = Runtime.getRuntime();
                System.gc();
                long before = runtime.totalMemory() - runtime.freeMemory();
                List<SSLSocket> sockets = new ArrayList<>();
                try {
                    for (int i = 0; i < 20; i++) {
                        SSLSocket socket = open(f);
                        socket.getOutputStream().write(("POST /v1/acp/sessions/" + ID + "/rpc?client=" + CLIENT + " HTTP/1.0\r\nContent-Length: " + PhoneListener.MAX_BODY + "\r\n\r\n0123456789").getBytes(StandardCharsets.ISO_8859_1));
                        socket.getOutputStream().flush();
                        sockets.add(socket);
                    }
                    waitFor("20 handlers busy", 5000, new java.util.concurrent.Callable<Boolean>() { @Override public Boolean call() { return f_active(f) >= 20; } });
                    System.gc();
                    long during = runtime.totalMemory() - runtime.freeMemory();
                    expect(during - before < 64L << 20, "held " + ((during - before) >> 20) + " MiB for 20 half-sent requests");
                    expect(status(f.call(f.phone, get("/v1/health"))).equals("200"), "others are still served");
                } finally { for (SSLSocket socket : sockets) try { socket.close(); } catch (IOException ignored) { } }
                waitFor("handlers freed after the connections closed", 5000, new java.util.concurrent.Callable<Boolean>() { @Override public Boolean call() { return f_active(f) == 0; } });
            } finally { f.close(); }
        } });

        // --- long-polls ---
        check("a 25 s long-poll runs through TLS 1.3 with the pinned identity on both backends and is answered after its hold, not cut by a watchdog or timeout", new Body() { @Override public void run() throws Exception {
            Fixture f = pairedFixture();
            try {
                final String[] results = new String[2];
                long start = System.nanoTime();
                Thread app = asyncCall(f, get(EVENTS + "?after=0&wait=25&limit=200"), results, 0, 40_000), vm = asyncCall(f, get("/vm" + EVENTS + "?after=0&wait=25&limit=200"), results, 1, 40_000);
                Thread.sleep(2000);
                expect(f.listener.activeHandlers() == 2 && f.stub.hold.holding.get() == 1 && f.agentd.hold.holding.get() == 1, "both polls are held: handlers " + f.listener.activeHandlers());
                app.join(45_000);
                vm.join(45_000);
                long seconds = (System.nanoTime() - start) / 1_000_000_000L;
                expect(seconds >= 24 && seconds <= 32, "the polls ended after " + seconds + " s");
                for (int i = 0; i < 2; i++) {
                    expect(status(results[i]).equals("200") && bodyOf(results[i]).contains("\"events\":[]"), "poll " + i + ": " + results[i].split("\r\n")[0]);
                    String length = null;
                    for (String h : results[i].split("\r\n\r\n")[0].split("\r\n")) if (h.toLowerCase().startsWith("content-length:")) length = h.substring(15).trim();
                    expect(length != null && Integer.parseInt(length) == bodyOf(results[i]).getBytes(StandardCharsets.ISO_8859_1).length, "the reply is whole");
                }
                expect(f.stub.hold.finished.get() == 1 && f.agentd.hold.finished.get() == 1 && f.stub.hold.abandoned.get() == 0 && f.agentd.hold.abandoned.get() == 0, "each backend answered its poll");
            } finally { f.close(); }
        } });

        check("8 long-polls per backend (16 at once, as the broker caps allow) leave handlers for health checks, prompts and sign-in, and all 16 are answered", new Body() { @Override public void run() throws Exception {
            final Fixture f = pairedFixture();
            try {
                f.stub.hold.overrideMillis = 5000;
                f.agentd.hold.overrideMillis = 5000;
                final String[] results = new String[16];
                List<Thread> pollers = new ArrayList<>();
                for (int i = 0; i < 16; i++) pollers.add(asyncCall(f, get((i < 8 ? "" : "/vm") + EVENTS + "?after=" + i + "&wait=25"), results, i, 20_000));
                waitFor("16 polls held", 5000, new java.util.concurrent.Callable<Boolean>() { @Override public Boolean call() { return f.stub.hold.holding.get() == 8 && f.agentd.hold.holding.get() == 8; } });
                expect(f.listener.activeHandlers() == 16, "16 handlers held: " + f.listener.activeHandlers());
                long slowest = 0;
                for (int i = 0; i < 24; i++) {
                    String raw = i % 4 == 0 ? get("/v1/health") : i % 4 == 1 ? get("/vm/v1/health") : i % 4 == 2 ? post("/v1/jobs", "{\"harness\":\"codex\",\"prompt\":\"x\"}") : get("/v1/acp/harnesses");
                    long start = System.nanoTime();
                    String reply = f.call(f.phone, raw);
                    long took = (System.nanoTime() - start) / 1_000_000;
                    slowest = Math.max(slowest, took);
                    expect(status(reply).equals("200"), "normal request " + i + " during 16 polls: " + reply.split("\r\n")[0]);
                    expect(took < 2000, "normal request " + i + " took " + took + " ms while 16 polls were held");
                }
                for (Thread thread : pollers) thread.join(20_000);
                for (int i = 0; i < 16; i++) expect(status(results[i]).equals("200") && bodyOf(results[i]).contains("\"events\":[]"), "poll " + i + ": " + results[i].split("\r\n")[0]);
                expect(f.stub.hold.peak.get() == 8 && f.agentd.hold.peak.get() == 8, "peaks " + f.stub.hold.peak.get() + " and " + f.agentd.hold.peak.get());
                System.out.println("INFO 16 held polls, 24 normal requests, slowest " + slowest + " ms, handlers " + PhoneListener.HANDLERS + " + queue " + PhoneListener.QUEUE);
            } finally { f.close(); }
        } });

        check("more connections than handlers plus queue: the excess is closed at once, the rest are all served, and the listener serves normally afterwards", new Body() { @Override public void run() throws Exception {
            final Fixture f = pairedFixture();
            try {
                f.stub.hold.overrideMillis = 2000;
                f.agentd.hold.overrideMillis = 2000;
                int total = PhoneListener.HANDLERS + PhoneListener.QUEUE + 8;
                final String[] results = new String[total];
                List<Thread> pollers = new ArrayList<>();
                for (int i = 0; i < total; i++) pollers.add(asyncCall(f, get((i % 2 == 0 ? "" : "/vm") + EVENTS + "?after=" + i + "&wait=25"), results, i, 20_000));
                for (Thread thread : pollers) thread.join(25_000);
                int served = 0, closed = 0;
                for (String reply : results) {
                    if (reply != null && status(reply).equals("200")) served++;
                    else if (reply == null || reply.startsWith("ERR") || reply.isEmpty()) closed++;
                }
                expect(served == PhoneListener.HANDLERS + PhoneListener.QUEUE && closed == total - served, "served " + served + ", closed " + closed + " of " + total);
                waitFor("handlers free", 5000, new java.util.concurrent.Callable<Boolean>() { @Override public Boolean call() { return f_active(f) == 0; } });
                expect(status(f.call(f.phone, get("/v1/health"))).equals("200"), "the listener serves again");
            } finally { f.close(); }
        } });

        check("a phone that drops mid-poll frees its handler and the backend connection within a second, by a clean close and by a reset", new Body() { @Override public void run() throws Exception {
            final Fixture f = pairedFixture();
            try {
                for (int round = 0; round < 4; round++) {
                    boolean vm = round % 2 == 1, reset = round >= 2;
                    final PhoneLinkCheck.Hold hold = vm ? f.agentd.hold : f.stub.hold;
                    int seenBefore = hold.abandoned.get();
                    SSLSocket socket = open(f);
                    socket.getOutputStream().write(get((vm ? "/vm" : "") + EVENTS + "?after=0&wait=25").getBytes(StandardCharsets.ISO_8859_1));
                    socket.getOutputStream().flush();
                    waitFor("the poll to be held", 3000, new java.util.concurrent.Callable<Boolean>() { @Override public Boolean call() { return hold.holding.get() == 1; } });
                    Thread.sleep(400); // the relay is now in its wait loop
                    if (reset) socket.setSoLinger(true, 0);
                    long start = System.nanoTime();
                    socket.close();
                    waitFor("the backend connection to be closed", 2500, new java.util.concurrent.Callable<Boolean>() { @Override public Boolean call() { return hold.holding.get() == 0; } });
                    waitFor("the handler to be free", 2500, new java.util.concurrent.Callable<Boolean>() { @Override public Boolean call() { return f_active(f) == 0; } });
                    long took = (System.nanoTime() - start) / 1_000_000;
                    expect(took < 1000, (vm ? "vm" : "app") + (reset ? " reset" : " close") + ": freed after " + took + " ms");
                    expect(hold.abandoned.get() == seenBefore + 1, "the backend saw the close: " + hold.abandoned.get() + " after " + seenBefore);
                    expect(hold.finished.get() == 0, "no poll ran to its end");
                }
            } finally { f.close(); }
        } });

        check("96 aborted polls leave no handler held and no backend connection open, and the pool still serves: no leak", new Body() { @Override public void run() throws Exception {
            final Fixture f = pairedFixture();
            try {
                final int threads = 12, each = 8;
                List<Thread> workers = new ArrayList<>();
                final java.util.concurrent.atomic.AtomicInteger failed = new java.util.concurrent.atomic.AtomicInteger();
                for (int t = 0; t < threads; t++) {
                    final int id = t;
                    Thread worker = new Thread(new Runnable() { @Override public void run() {
                        try {
                            for (int i = 0; i < each; i++) {
                                SSLSocket socket = open(f);
                                socket.getOutputStream().write(get(((id + i) % 2 == 0 ? "" : "/vm") + EVENTS + "?after=0&wait=25").getBytes(StandardCharsets.ISO_8859_1));
                                socket.getOutputStream().flush();
                                Thread.sleep(20 + (i * 7) % 60);
                                if ((id + i) % 3 == 0) socket.setSoLinger(true, 0);
                                socket.close();
                            }
                        } catch (Exception error) { failed.incrementAndGet(); }
                    } }, "aborter-" + t);
                    worker.setDaemon(true);
                    worker.start();
                    workers.add(worker);
                }
                for (Thread worker : workers) worker.join(30_000);
                expect(failed.get() == 0, "the aborting clients failed " + failed.get() + " times");
                waitFor("every handler free", 6000, new java.util.concurrent.Callable<Boolean>() { @Override public Boolean call() { return f_active(f) == 0; } });
                waitFor("every backend connection closed", 6000, new java.util.concurrent.Callable<Boolean>() { @Override public Boolean call() { return f.stub.hold.holding.get() == 0 && f.agentd.hold.holding.get() == 0; } });
                int seen = f.stub.hold.abandoned.get() + f.agentd.hold.abandoned.get();
                expect(f.stub.hold.finished.get() == 0 && f.agentd.hold.finished.get() == 0, "no poll was allowed to run to its end");
                // A drop before the relay reached its wait loop is simply not a held poll at the backend; most must have been seen.
                expect(seen >= 48, "the backends saw " + seen + " of 96 polls abandoned");
                for (int i = 0; i < 40; i++) expect(status(f.call(f.phone, get(i % 2 == 0 ? "/v1/health" : "/vm/v1/health"))).equals("200"), "request " + i + " after the aborts");
                System.out.println("INFO 96 aborted polls, abandoned seen by the backends: " + seen);
            } finally { f.close(); }
        } });

        // --- the file routes' timer ---
        check("the door's file routes use the host's stall limit and keep one hour as their cap", new Body() { @Override public void run() throws Exception {
            expect(PhoneListener.FILE_STALL_SECONDS == JobServer.FILE_STALL_SECONDS, "the door's stall limit " + PhoneListener.FILE_STALL_SECONDS + " s, the host's " + JobServer.FILE_STALL_SECONDS + " s");
            expect(PhoneListener.FILES_SECONDS == 3600, "the overall cap " + PhoneListener.FILES_SECONDS + " s");
            Fixture f = pairedFixture();
            try {
                expect(f.listener.fileStallMillis == PhoneListener.FILE_STALL_SECONDS * 1000 && f.listener.fileCapMillis == PhoneListener.FILES_SECONDS * 1000, "the defaults of a listener");
            } finally { f.close(); }
        } });

        check("a reader that stops is cut after the stall limit on every file route and both backends: its handler and the backend's stream are released", new Body() { @Override public void run() throws Exception {
            Fixture f = pairedFixture();
            StreamStub backend = new StreamStub();
            PhoneListener door = doorTo(f, backend);
            try {
                door.fileStallMillis = 1500;
                for (String target : fileTargets()) {
                    SSLSocket socket = openTo(f, door.port());
                    try {
                        String head = startStream(socket, target);
                        expect(head.startsWith("HTTP/1.0 200"), target + ": " + head);
                        waitFor("the backend to be streaming " + target, 3000, new java.util.concurrent.Callable<Boolean>() { @Override public Boolean call() { return backend_streaming(backend) == 1; } });
                        expect(door.activeHandlers() == 1, target + ": one handler is held while the stream runs: " + door.activeHandlers());
                        long start = System.nanoTime(); // the reader reads nothing more: the kernel keeps ACKing with a zero window, as a frozen phone does
                        waitFor("the handler to be released after the stall limit on " + target, 10_000, new java.util.concurrent.Callable<Boolean>() { @Override public Boolean call() { return door.activeHandlers() == 0; } });
                        long took = (System.nanoTime() - start) / 1_000_000L;
                        expect(took >= 800, target + ": released after " + took + " ms, before the stall limit of 1,500 ms could have passed");
                        waitFor("the backend's stream to end on " + target, 3000, new java.util.concurrent.Callable<Boolean>() { @Override public Boolean call() { return backend_streaming(backend) == 0; } });
                        System.out.println("INFO " + target + " released after " + took + " ms");
                    } finally { try { socket.close(); } catch (IOException ignored) { } }
                }
            } finally { door.stop(); backend.close(); f.close(); }
        } });

        check("a reader that keeps reading, slowly, is not cut by the stall limit, and is cut by it once it stops", new Body() { @Override public void run() throws Exception {
            Fixture f = pairedFixture();
            StreamStub backend = new StreamStub();
            PhoneListener door = doorTo(f, backend);
            try {
                door.fileStallMillis = 3000; // the timer is re-armed at most once a second: a 1.5 s limit left only 0.5 s of slack, too little under a loaded workstation (wscheck, 25 November 2026)
                SSLSocket socket = openTo(f, door.port());
                try {
                    expect(startStream(socket, fileTargets()[0]).startsWith("HTTP/1.0 200"), "the stream starts");
                    byte[] buffer = new byte[16384];
                    long end = System.nanoTime() + 8_000_000_000L; // more than two stall limits
                    long total = 0;
                    while (System.nanoTime() < end) {
                        int n = socket.getInputStream().read(buffer);
                        expect(n > 0, "the stream ended early after " + total + " bytes");
                        total += n;
                        Thread.sleep(5);
                    }
                    expect(door.activeHandlers() == 1 && backend_streaming(backend) == 1, "still streaming after 8 s of steady reading: " + door.activeHandlers());
                    waitFor("the handler to be released once the reader stopped", 10_000, new java.util.concurrent.Callable<Boolean>() { @Override public Boolean call() { return door.activeHandlers() == 0; } });
                    waitFor("the backend's stream to end", 3000, new java.util.concurrent.Callable<Boolean>() { @Override public Boolean call() { return backend_streaming(backend) == 0; } });
                } finally { try { socket.close(); } catch (IOException ignored) { } }
            } finally { door.stop(); backend.close(); f.close(); }
        } });

        check("the overall cap still ends a stream that keeps moving, whatever the stall limit", new Body() { @Override public void run() throws Exception {
            Fixture f = pairedFixture();
            StreamStub backend = new StreamStub();
            PhoneListener door = doorTo(f, backend);
            try {
                door.fileCapMillis = 3000; // the stall limit stays at its 60 s: only the cap can end this
                SSLSocket socket = openTo(f, door.port());
                try {
                    expect(startStream(socket, fileTargets()[0]).startsWith("HTTP/1.0 200"), "the stream starts");
                    byte[] buffer = new byte[16384];
                    long start = System.nanoTime();
                    try {
                        while (socket.getInputStream().read(buffer) >= 0) Thread.sleep(2);
                    } catch (IOException cut) { // a reset or a closed socket: also the end
                    }
                    long took = (System.nanoTime() - start) / 1_000_000L;
                    expect(took >= 2000 && took < 12_000, "ended after " + took + " ms, the cap is 3,000 ms");
                    waitFor("the handler to be released", 5000, new java.util.concurrent.Callable<Boolean>() { @Override public Boolean call() { return door.activeHandlers() == 0; } });
                    waitFor("the backend's stream to end", 3000, new java.util.concurrent.Callable<Boolean>() { @Override public Boolean call() { return backend_streaming(backend) == 0; } });
                } finally { try { socket.close(); } catch (IOException ignored) { } }
            } finally { door.stop(); backend.close(); f.close(); }
        } });

        check("a file route whose backend has not started to answer is ended by the relay's own silence limit with a 502, not by the stall timer", new Body() { @Override public void run() throws Exception {
            Fixture f = pairedFixture();
            try {
                f.stub.stall = 1; // the job server reads the request and goes quiet
                f.listener.upstreamTimeoutMillis = 2500;
                f.listener.fileStallMillis = 600;
                long start = System.nanoTime();
                String reply = f.call(f.phone, get(fileTargets()[0]));
                long took = (System.nanoTime() - start) / 1_000_000L;
                expect(status(reply).equals("502"), "gave " + reply.split("\r\n")[0] + " after " + took + " ms");
                expect(took >= 2000, "the 502 came after " + took + " ms: the stall timer must not run before the first byte moves");
            } finally { f.close(); }
        } });

        check("the door's 404 for a refused file route is the host's own body with its code, for both prefixes and any method; every other refused route keeps the plain body", new Body() { @Override public void run() throws Exception {
            Fixture f = pairedFixture();
            try {
                String host = "{\"error\":\"not found\",\"code\":\"not_found\"}", plain = "{\"error\":\"not found\"}", file = "/v1/acp/sessions/" + ID + "/file";
                int appBefore = f.stub.heads.size(), vmBefore = f.agentd.heads.size(), tried = 0;
                for (String prefix : PREFIXES) {
                    for (String target : new String[] {file + "?path=a/b", file + "?path=", file + "?path=%zz", file + "?path=%2", file + "?x=1", file + "?media=ABC", file + "?path=a&path=b"}) {
                        String reply = f.call(f.phone, get(prefix + target));
                        expect(status(reply).equals("404") && bodyOf(reply).equals(host), prefix + target + " gave " + reply.split("\r\n")[0] + " " + bodyOf(reply));
                        tried++;
                    }
                    String post = f.call(f.phone, request("POST", prefix + file + "?path=a"));
                    expect(status(post).equals("404") && bodyOf(post).equals(host), "POST: " + post.split("\r\n")[0] + " " + bodyOf(post));
                    for (String target : new String[] {"/v1/acp/sessions/" + ID + "/ls?x=1", "/v1/acp/sessions/" + ID + "/filez?path=a", "/v1/acp/sessions/" + ID + "/file/?path=a", "/v1/nothing", "/v1/acp/sessions/short/file?path=a"}) {
                        String reply = f.call(f.phone, get(prefix + target));
                        expect(status(reply).equals("404") && bodyOf(reply).equals(plain), prefix + target + " gave " + reply.split("\r\n")[0] + " " + bodyOf(reply));
                    }
                }
                expect(tried == 14 && f.stub.heads.size() == appBefore && f.agentd.heads.size() == vmBefore, "a refused request reached a backend: tried " + tried);
                String accepted = f.call(f.phone, get(file + "?path=a%2Fb.txt"));
                expect(status(accepted).equals("200"), "a path in the grammar still goes through: " + accepted.split("\r\n")[0]);
            } finally { f.close(); }
        } });

        System.out.println(PhoneLinkCheck.failures == 0 ? "ALL PASS" : PhoneLinkCheck.failures + " FAILED");
        System.exit(PhoneLinkCheck.failures == 0 ? 0 : 1);
    }

    static int f_active(Fixture f) { return f.listener.activeHandlers(); }

    static int backend_streaming(StreamStub backend) { return backend.streaming.get(); }
}
