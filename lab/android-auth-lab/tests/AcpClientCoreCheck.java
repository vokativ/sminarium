package com.vokativ.phoneagent.authlab;

import java.nio.charset.StandardCharsets;
import java.util.ArrayList;
import java.util.Arrays;
import java.util.HashMap;
import java.util.LinkedHashMap;
import java.util.List;
import java.util.Map;

/**
 * The small pure parts of the phone's ACP client on the workstation: reading frames (src/AcpValues.java), the permission card's options
 * (AcpPermission), elicitation forms and their answers (AcpElicit), the risk of a mode (AcpModes), what the phone keeps (AcpRecords) and the
 * backends a device offers (AcpBackends). Prints PASS or FAIL per check (tests/test_acp_client_core.py reads them), ALL PASS at the end.
 * Only behaviour: no wording is looked at.
 */
public final class AcpClientCoreCheck extends AcpKit {
    /** A store in memory that can be made to fail its writes. */
    static final class PrefStore implements Preferences.Store {
        String text;
        boolean fail;

        @Override public String get() { return text; }

        @Override public boolean put(String json) { if (fail) return false; text = json; return true; }
    }

    static final class Memory implements AcpRecords.Store {
        String text;
        boolean failPuts;
        int puts;

        @Override public String get() { return text; }

        @Override public boolean put(String json) {
            if (failPuts) return false;
            text = json;
            puts++;
            return true;
        }
    }

    static List<String> optionIds(AcpPermission permission) {
        List<String> out = new ArrayList<>();
        for (AcpPermission.Option option : permission.options) out.add(option.id);
        return out;
    }

    static Map<String, Object> option(String id, String kind) { return o("optionId", id, "name", "Name of " + id, "kind", kind); }

    static AcpElicit form(String properties, String required) {
        return AcpElicit.parse(j("{'message':'Please answer','mode':'form','requestedSchema':{'type':'object','properties':" + properties + ",'required':" + required + "}}"));
    }

    static AcpElicit url(String address, String elicitationId) {
        Map<String, Object> params = o("message", "Sign in", "mode", "url", "url", address, "elicitationId", elicitationId);
        return AcpElicit.parse(params);
    }

    static Map<String, String> in(String... pairs) {
        Map<String, String> out = new LinkedHashMap<>();
        for (int i = 0; i + 1 < pairs.length; i += 2) out.put(pairs[i], pairs[i + 1]);
        return out;
    }

    static void invalid(AcpElicit elicit, Map<String, String> input, String field, String rule) {
        try {
            elicit.content(input);
            throw new AssertionError("accepted " + input + " (wanted " + field + ": " + rule + ")");
        } catch (AcpElicit.Invalid bad) {
            eq(field, bad.field, "field of " + input);
            eq(rule, bad.rule, "rule of " + input);
        }
    }

    static Map<String, Object> content(AcpElicit elicit, Map<String, String> input) throws Exception { return elicit.content(input); }

    static AcpModes.Risk risk(String id) { return AcpModes.risk(id, id, ""); }

    /** Config options as the timeline keeps them: a list of maps. */
    static List<Map<String, Object>> opts(Object... options) {
        List<Map<String, Object>> out = new ArrayList<>();
        for (Object option : options) out.add(AcpValues.map(option));
        return out;
    }

    public static void main(String[] args) {
        // --- AcpValues -----------------------------------------------------------------------------------------------------

        check("values: a missing or wrongly typed field gives the default and never throws", () -> {
            Map<String, Object> m = j("{'s':'x','n':3,'d':2.5,'b':true,'o':{'k':1},'l':[1,{'a':1},'t',{'b':2}],'nul':null}");
            eq("x", AcpValues.str(m, "s"), "str");
            eq("", AcpValues.str(m, "n"), "str of a number");
            eq("", AcpValues.str(m, "missing"), "str of nothing");
            eq("dflt", AcpValues.str(m.get("n"), "dflt"), "str default");
            eq(null, AcpValues.strOrNull(m, "n"), "strOrNull of a number");
            eq("x", AcpValues.strOrNull(m, "s"), "strOrNull");
            eq(3L, AcpValues.lng(m, "n", -1), "lng of a Double");
            eq(-1L, AcpValues.lng(m, "s", -1), "lng of a string");
            eq(2.5, AcpValues.dbl(m, "d", 0), "dbl");
            eq(7.0, AcpValues.dbl(m, "s", 7), "dbl default");
            eq(true, AcpValues.bool(m, "b", false), "bool");
            eq(false, AcpValues.bool(m, "n", false), "bool of a number");
            eq(true, AcpValues.bool(m, "missing", true), "bool default");
            expect(AcpValues.has(m, "s") && !AcpValues.has(m, "nul") && !AcpValues.has(m, "missing"), "has: present and not null");
            eq(1L, AcpValues.lng(AcpValues.map(m, "o"), "k", 0), "map");
            expect(AcpValues.map(m, "s").isEmpty() && AcpValues.map("text").isEmpty() && AcpValues.map((Object) null).isEmpty(), "map of what is not a map");
            expect(AcpValues.isMap(m.get("o")) && !AcpValues.isMap(m.get("l")), "isMap");
            eq(4, AcpValues.list(m, "l").size(), "list");
            expect(AcpValues.list(m, "s").isEmpty() && AcpValues.list((Object) null).isEmpty(), "list of what is not a list");
            eq(2, AcpValues.maps(m.get("l")).size(), "maps keeps only the objects, in order");
            eq(2L, AcpValues.lng(AcpValues.maps(m.get("l")).get(1), "b", 0), "in order");
            expect(AcpValues.map((Map<String, Object>) null, "k").isEmpty() && AcpValues.str((Map<String, Object>) null, "k").isEmpty()
                && AcpValues.lng((Map<String, Object>) null, "k", 5) == 5 && !AcpValues.has(null, "k"), "a null map is an empty one");
            Map<String, Object> made = AcpValues.object("a", 1, "b", "two", "dangling");
            eq(Arrays.asList("a", "b"), new ArrayList<>(made.keySet()), "object() keeps the order and ignores a dangling key");
        });

        check("values: blockText gives a text block's text, a short placeholder for the other kinds, and nothing for the unknown", () -> {
            eq("hi", AcpValues.blockText(j("{'type':'text','text':'hi'}")), "text");
            eq("", AcpValues.blockText(j("{'type':'text'}")), "text without text");
            eq("[image]", AcpValues.blockText(j("{'type':'image','data':'AAAA','mimeType':'image/png'}")), "image");
            eq("[audio]", AcpValues.blockText(j("{'type':'audio'}")), "audio");
            eq("[a.txt]", AcpValues.blockText(j("{'type':'resource_link','name':'a.txt','uri':'file:///a.txt'}")), "a link by name");
            eq("[file:///a.txt]", AcpValues.blockText(j("{'type':'resource_link','uri':'file:///a.txt'}")), "a link by uri");
            eq("body", AcpValues.blockText(j("{'type':'resource','resource':{'uri':'file:///a','text':'body'}}")), "an embedded text resource");
            eq("[file:///b]", AcpValues.blockText(j("{'type':'resource','resource':{'uri':'file:///b','blob':'AA'}}")), "an embedded blob");
            eq("", AcpValues.blockText(j("{'type':'future'}")), "unknown");
            eq("", AcpValues.blockText("not a block"), "not a map");
            eq("", AcpValues.blockText(null), "null");
        });

        // --- AcpPermission --------------------------------------------------------------------------------------------------

        check("permission: options come as allow_once, reject_once, allow_always, reject_always, then the unknown, each group in the agent's order", () -> {
            Map<String, Object> params = o("toolCall", o("toolCallId", "t1", "title", "Run it"), "options", list(
                option("ra", "reject_always"), option("x1", "something_new"), option("aa", "allow_always"), option("ro", "reject_once"), option("ao", "allow_once"),
                option("ao2", "allow_once"), option("x2", "other")));
            AcpPermission p = AcpPermission.of(params, null);
            eq(Arrays.asList("ao", "ao2", "ro", "aa", "ra", "x1", "x2"), optionIds(p), "order");
            expect(p.answerable(), "answerable");
            eq("Run it", p.title, "title");
            eq("t1", p.toolCallId, "tool call id");
        });

        check("permission: weight and meaning of each kind", () -> {
            AcpPermission p = AcpPermission.of(o("options", list(option("ao", "allow_once"), option("ro", "reject_once"), option("aa", "allow_always"), option("ra", "reject_always"), option("x", "zzz"))), null);
            AcpPermission.Option ao = p.options.get(0), ro = p.options.get(1), aa = p.options.get(2), ra = p.options.get(3), x = p.options.get(4);
            eq(AcpPermission.Weight.PRIMARY, ao.weight(), "allow once is primary");
            eq(AcpPermission.Weight.SECONDARY, ro.weight(), "reject once is secondary");
            eq(AcpPermission.Weight.QUIET, aa.weight(), "allow always is quiet");
            eq(AcpPermission.Weight.QUIET, ra.weight(), "reject always is quiet");
            eq(AcpPermission.Weight.QUIET, x.weight(), "unknown is quiet");
            expect(ao.allows() && aa.allows() && !ro.allows() && !ra.allows() && !x.allows(), "allows");
            expect(aa.lasting() && ra.lasting() && !ao.lasting() && !ro.lasting() && !x.lasting(), "lasting");
            eq(AcpPermission.Kind.OTHER, x.kind, "an unknown kind");
            eq(AcpPermission.Kind.ALLOW_ONCE, AcpPermission.kindOf("allow_once"), "kindOf");
        });

        check("permission: an empty or repeated optionId is dropped, a missing name falls back to the id", () -> {
            Map<String, Object> noName = o("optionId", "plain", "kind", "allow_once");
            AcpPermission p = AcpPermission.of(o("options", list(option("a", "allow_once"), option("", "allow_once"), o("kind", "allow_once"), option("a", "reject_once"), noName, "junk", option("b", "reject_once"))), null);
            eq(Arrays.asList("a", "plain", "b"), optionIds(p), "kept");
            eq("a", p.options.get(0).id, "the first of two with one id wins");
            eq(AcpPermission.Kind.ALLOW_ONCE, p.options.get(0).kind, "with its own kind");
            eq("plain", p.options.get(1).name, "name falls back to the id");
        });

        check("permission: no options means it cannot be answered with a tap", () -> {
            expect(!AcpPermission.of(o("toolCall", o("toolCallId", "t1")), null).answerable(), "none");
            expect(!AcpPermission.of(o("options", list()), null).answerable(), "empty");
            expect(!AcpPermission.of(o("options", list(option("", "allow_once"))), null).answerable(), "only an empty id");
            expect(!AcpPermission.of(o(), null).answerable(), "nothing at all");
        });

        check("permission: a toolCall with only an id is completed from the timeline's tool of that id; what the request has wins", () -> {
            AcpTimeline.Tool known = new AcpTimeline.Tool(1, "t1", 1);
            known.title = "Run ls"; known.kind = "execute"; known.command = "ls -la";
            known.content = new ArrayList<>(Arrays.asList(new AcpTimeline.Content("diff", "", "/w/a", "old", "new")));
            known.locations = new ArrayList<>(Arrays.asList(new AcpTimeline.Location("/w/a", 4)));
            AcpPermission bare = AcpPermission.of(o("toolCall", o("toolCallId", "t1"), "options", list(option("ok", "allow_once"))), known);
            eq("Run ls", bare.title, "title from the tool");
            eq("execute", bare.toolKind, "kind from the tool");
            eq("ls -la", bare.command, "command from the tool");
            eq(1, bare.content.size(), "content from the tool");
            eq("diff", bare.content.get(0).type, "its type");
            eq("/w/a", bare.locations.get(0).path, "location from the tool");
            AcpPermission own = AcpPermission.of(o("toolCall", o("toolCallId", "t1", "title", "Own title", "kind", "edit", "rawInput", o("command", "echo hi"),
                "locations", list(o("path", "/w/z", "line", 1L)), "content", list(o("type", "content", "content", o("type", "text", "text", "words")))),
                "options", list(option("ok", "allow_once"))), known);
            eq("Own title", own.title, "its own title");
            eq("edit", own.toolKind, "its own kind");
            eq("echo hi", own.command, "its own command");
            eq("/w/z", own.locations.get(0).path, "its own location");
            eq("words", own.content.get(0).text, "its own content");
            AcpPermission alone = AcpPermission.of(o("toolCall", o("toolCallId", "t9"), "options", list(option("ok", "allow_once"))), null);
            eq("other", alone.toolKind, "an unknown tool is of kind other");
            eq("", alone.title, "and has no title");
        });

        // --- AcpElicit ------------------------------------------------------------------------------------------------------

        check("elicit: supported forms are string, number, integer, boolean and choices by enum, enumNames and oneOf", () -> {
            AcpElicit e = form("{'name':{'type':'string','title':'Your name','description':'Who'},'age':{'type':'integer','minimum':0,'maximum':150},'ratio':{'type':'number'},"
                + "'ok':{'type':'boolean','default':true},'color':{'type':'string','enum':['r','g'],'enumNames':['Red','Green']},"
                + "'size':{'type':'string','oneOf':[{'const':'s','title':'Small'},{'const':'l','title':'Large'}]},'plain':{'type':'string','enum':['a','b']}}", "['name','age']");
            expect(e.supported, "supported");
            eq("", e.why, "no reason");
            eq("Please answer", e.message, "message");
            eq(7, e.fields.size(), "fields");
            AcpElicit.Field name = e.fields.get(0), age = e.fields.get(1), ratio = e.fields.get(2), ok = e.fields.get(3), color = e.fields.get(4), size = e.fields.get(5), plain = e.fields.get(6);
            eq(AcpElicit.Type.TEXT, name.type, "string is text");
            eq("Your name", name.title, "title");
            eq("Who", name.description, "description");
            expect(name.required && age.required && !ratio.required, "required");
            eq(AcpElicit.Type.INTEGER, age.type, "integer");
            eq(0.0, age.minimum, "minimum");
            eq(150.0, age.maximum, "maximum");
            eq(AcpElicit.Type.NUMBER, ratio.type, "number");
            eq(AcpElicit.Type.YES_NO, ok.type, "boolean");
            eq(Boolean.TRUE, ok.defaultValue, "default");
            eq(AcpElicit.Type.CHOICE, color.type, "enum is a choice");
            eq(Arrays.asList("r", "g"), color.values, "values");
            eq(Arrays.asList("Red", "Green"), color.labels, "labels from enumNames");
            eq(AcpElicit.Type.CHOICE, size.type, "oneOf is a choice");
            eq(Arrays.asList("s", "l"), size.values, "oneOf const values");
            eq(Arrays.asList("Small", "Large"), size.labels, "oneOf titles");
            eq("ratio", ratio.title, "a field without a title shows its name");
            eq(Arrays.asList("a", "b"), plain.labels, "no enumNames: the values are the labels");
            expect(AcpElicit.parse(j("{'message':'Sure?','requestedSchema':{'type':'object','properties':{}}}")).supported, "no properties: only a message to confirm");
            expect(AcpElicit.parse(j("{'message':'m','mode':'form','requestedSchema':{'type':'object','properties':{'a':{'type':'string','anyOf':[{'const':'x'}]}}}}")).fields.get(0).type == AcpElicit.Type.CHOICE, "anyOf too");
        });

        check("elicit: a nested object, an array, an unknown mode and a missing schema are not supported", () -> {
            AcpElicit nested = form("{'a':{'type':'string'},'b':{'type':'object','properties':{'c':{'type':'string'}}}}", "[]");
            expect(!nested.supported && nested.fields.isEmpty(), "nested object");
            eq("type:object", nested.why, "reason names the type");
            AcpElicit array = form("{'tags':{'type':'array','items':{'type':'string'}}}", "[]");
            expect(!array.supported, "array");
            eq("type:array", array.why, "reason");
            expect(!form("{'x':{'$ref':'#/defs/x'}}", "[]").supported, "a $ref");
            AcpElicit other = AcpElicit.parse(j("{'message':'Open it','mode':'web','url':'https://example.com/login','elicitationId':'e1'}"));
            expect(!other.supported && !other.link, "an unknown mode");
            eq("mode", other.why, "reason");
            eq("Open it", other.message, "the message is kept");
            AcpElicit noSchema = AcpElicit.parse(j("{'message':'Hello?','mode':'form'}"));
            expect(!noSchema.supported && !noSchema.link, "no schema");
            eq("schema", noSchema.why, "reason");
            expect(!AcpElicit.parse(j("{'message':'m','requestedSchema':{'type':'array'}}")).supported, "a schema that is not an object");
            expect(!AcpElicit.parse(o()).supported, "nothing");
        });

        check("elicit: url mode is supported only for an https address with a host, no user info, no redacted part and at most 2048 characters", () -> {
            AcpElicit ok = url("https://example.com/login?code=1#top", "e-1");
            expect(ok.supported && ok.link, "an https address");
            eq("", ok.why, "no reason");
            eq("Sign in", ok.message, "the message is kept");
            eq("https://example.com/login?code=1#top", ok.url, "the full address");
            eq("example.com", ok.host, "the host");
            eq("e-1", ok.elicitationId, "the id");
            expect(ok.fields.isEmpty() && !ok.punycode, "no fields, no punycode");
            expect(url("https://example.com:8443/a", "e").supported, "a port");
            expect(url("https://example.com", "e").supported, "no path");
            eq("example.com", url("https://example.com:8443/a?next=https://user@other.test/", "e").host, "an @ after the host is part of the query, not user info");
            AcpElicit http = url("http://example.com/login", "e");
            expect(!http.supported && http.link, "http");
            eq("url:scheme", http.why, "reason: scheme");
            eq("url:scheme", url("intent://example.com/#Intent;scheme=https;end", "e").why, "an intent");
            eq("url:scheme", url("file:///etc/passwd", "e").why, "a file");
            eq("url:scheme", url("javascript:alert(1)", "e").why, "javascript");
            eq("url:scheme", url("HTTPS://example.com/", "e").why, "the scheme is matched exactly");
            eq("url:host", url("https:///login", "e").why, "no host");
            eq("url:userinfo", url("https://user@example.com/", "e").why, "user name");
            eq("url:userinfo", url("https://user:secret@example.com/", "e").why, "user name and password");
            eq("url:userinfo", url("https://@example.com/", "e").why, "an empty user name");
            eq("url:redacted", url("https://example.com/cb?token=<redacted>", "e").why, "a redacted part");
            eq("url:redacted", url("https://<redacted>/login", "e").why, "a redacted host");
            StringBuilder longest = new StringBuilder("https://example.com/");
            while (longest.length() < 2048) longest.append('a');
            expect(url(longest.toString(), "e").supported, "2048 characters");
            AcpElicit tooLong = url(longest + "a", "e");
            expect(!tooLong.supported, "2049 characters");
            eq("url:length", tooLong.why, "reason: length");
            eq("url:invalid", url("https://exa mple.com/", "e").why, "a space");
            eq("url:missing", url("", "e").why, "no address");
            eq("url:missing", url("https://example.com/", "").why, "no id");
            eq("url:missing", AcpElicit.parse(j("{'message':'m','mode':'url','url':5,'elicitationId':'e'}")).why, "an address that is not a string");
            eq("url:missing", AcpElicit.parse(j("{'message':'m','mode':'url','url':'https://example.com/','elicitationId':7}")).why, "an id that is not a string");
            expect(url("https://xn--80ak6aa92e.com/", "e").punycode, "an xn-- host");
            expect(url("https://login.xn--pple-43d.com/", "e").punycode, "an xn-- label");
            expect(url("https://XN--80ak6aa92e.com/", "e").punycode, "upper case");
            expect(!url("https://example.com/xn--path", "e").punycode, "xn-- outside the host does not count");
            eq("accept", AcpElicit.answer("accept", null).get("action"), "an accepted link carries no content");
        });

        check("elicit: content() makes Long for integer, Double for number, Boolean for yes/no and String for text and choices", () -> {
            AcpElicit e = form("{'n':{'type':'integer'},'r':{'type':'number'},'b':{'type':'boolean'},'t':{'type':'string'},'c':{'type':'string','enum':['x','y']}}", "[]");
            Map<String, Object> out = content(e, in("n", " 42 ", "r", "2.5", "b", "true", "t", "hello world", "c", "y"));
            eq(Long.valueOf(42), out.get("n"), "integer");
            eq(Double.valueOf(2.5), out.get("r"), "number");
            eq(Boolean.TRUE, out.get("b"), "boolean");
            eq("hello world", out.get("t"), "text");
            eq("y", out.get("c"), "choice");
            eq(Double.valueOf(3.0), content(e, in("r", "3")).get("r"), "a whole value for a number is still a Double");
            eq(Boolean.FALSE, content(e, in("b", "false")).get("b"), "no");
            eq(Arrays.asList("n", "r", "b", "t", "c"), new ArrayList<>(out.keySet()), "in the schema's order");
        });

        check("elicit: required fields, blank optional fields left out, number and integer parsing", () -> {
            AcpElicit e = form("{'must':{'type':'string'},'opt':{'type':'string'},'n':{'type':'integer'},'r':{'type':'number'},'b':{'type':'boolean'}}", "['must','b']");
            invalid(e, in(), "must", AcpElicit.REQUIRED);
            invalid(e, in("must", ""), "must", AcpElicit.REQUIRED);
            invalid(e, in("must", "x"), "b", AcpElicit.REQUIRED);
            Map<String, Object> ok = content(e, in("must", "x", "opt", "", "n", "  ", "b", "false"));
            eq(Arrays.asList("must", "b"), new ArrayList<>(ok.keySet()), "blank optionals are omitted");
            invalid(e, in("must", "x", "b", "true", "n", "1.5"), "n", AcpElicit.NOT_A_WHOLE_NUMBER);
            invalid(e, in("must", "x", "b", "true", "n", "abc"), "n", AcpElicit.NOT_A_WHOLE_NUMBER);
            invalid(e, in("must", "x", "b", "true", "r", "abc"), "r", AcpElicit.NOT_A_NUMBER);
            invalid(e, in("must", "x", "b", "true", "r", "NaN"), "r", AcpElicit.NOT_A_NUMBER);
            invalid(e, in("must", "x", "b", "true", "r", "Infinity"), "r", AcpElicit.NOT_A_NUMBER);
            eq(Double.valueOf(-1.5), content(e, in("must", "x", "b", "true", "r", "-1.5")).get("r"), "a negative number");
            eq(Long.valueOf(-7), content(e, in("must", "x", "b", "true", "n", "-7")).get("n"), "a negative integer");
        });

        check("elicit: minimum, maximum, minLength, maxLength and choice membership are checked", () -> {
            AcpElicit e = form("{'age':{'type':'integer','minimum':18,'maximum':65},'r':{'type':'number','minimum':0.5,'maximum':1.5},'s':{'type':'string','minLength':2,'maxLength':4},"
                + "'c':{'type':'string','enum':['a','b']}}", "[]");
            invalid(e, in("age", "17"), "age", AcpElicit.TOO_SMALL);
            invalid(e, in("age", "66"), "age", AcpElicit.TOO_BIG);
            eq(Long.valueOf(18), content(e, in("age", "18")).get("age"), "the minimum itself");
            eq(Long.valueOf(65), content(e, in("age", "65")).get("age"), "the maximum itself");
            invalid(e, in("r", "0.4"), "r", AcpElicit.TOO_SMALL);
            invalid(e, in("r", "1.6"), "r", AcpElicit.TOO_BIG);
            invalid(e, in("s", "a"), "s", AcpElicit.TOO_SHORT);
            invalid(e, in("s", "abcde"), "s", AcpElicit.TOO_LONG);
            eq("ab", content(e, in("s", "ab")).get("s"), "the shortest");
            eq("abcd", content(e, in("s", "abcd")).get("s"), "the longest");
            eq("\uD83D\uDE00\uD83D\uDE00", content(e, in("s", "\uD83D\uDE00\uD83D\uDE00")).get("s"), "length counts characters, not UTF-16 units");
            invalid(e, in("c", "z"), "c", AcpElicit.NOT_A_CHOICE);
            invalid(e, in("c", "A"), "c", AcpElicit.NOT_A_CHOICE);
            eq("b", content(e, in("c", " b ")).get("c"), "a choice is trimmed");
        });

        check("elicit: yes/no takes only the exact true; answer() shapes", () -> {
            AcpElicit e = form("{'b':{'type':'boolean'}}", "[]");
            eq(Boolean.TRUE, content(e, in("b", "true")).get("b"), "true");
            eq(Boolean.FALSE, content(e, in("b", "false")).get("b"), "false");
            eq(Boolean.FALSE, content(e, in("b", "anything else")).get("b"), "anything else is no");
            expect(content(e, in()).isEmpty(), "unanswered optional");
            Map<String, Object> accept = AcpElicit.answer("accept", o("b", true));
            eq("accept", accept.get("action"), "action");
            eq(Boolean.TRUE, AcpValues.map(accept, "content").get("b"), "content");
            Map<String, Object> decline = AcpElicit.answer("decline", o("b", true));
            eq(Arrays.asList("action"), new ArrayList<>(decline.keySet()), "decline carries no content");
            eq(Arrays.asList("action"), new ArrayList<>(AcpElicit.answer("cancel", null).keySet()), "cancel");
            eq(Arrays.asList("action"), new ArrayList<>(AcpElicit.answer("accept", null).keySet()), "accept with nothing to say");
            eq(Arrays.asList("action", "content"), new ArrayList<>(AcpElicit.answer("accept", new LinkedHashMap<String, Object>()).keySet()), "accept with an empty form");
        });

        // --- AcpModes -------------------------------------------------------------------------------------------------------

        check("modes: only bypassPermissions, agent-full-access and yolo are full auto, on the real mode ids", () -> {
            String[] all = {"default", "acceptEdits", "plan", "auto", "bypassPermissions", "read-only", "workspace-write", "agent", "agent-full-access", "auto_edit", "yolo"};
            List<String> full = new ArrayList<>();
            for (String id : all) if (risk(id) == AcpModes.Risk.FULL_AUTO) full.add(id);
            eq(Arrays.asList("bypassPermissions", "agent-full-access", "yolo"), full, "the full auto modes");
            for (String id : new String[] {"default", "plan", "read-only", "agent"}) eq(AcpModes.Risk.NORMAL, risk(id), id);
            for (String id : new String[] {"acceptEdits", "auto", "workspace-write", "auto_edit"}) eq(AcpModes.Risk.LESS_ASKING, risk(id), id);
            eq(AcpModes.Risk.FULL_AUTO, AcpModes.risk("mode-7", "Bypass permissions", ""), "a neutral id with the words in the name");
            eq(AcpModes.Risk.FULL_AUTO, AcpModes.risk("mode-7", "Mode", "Runs everything without asking."), "or in the description");
            eq(AcpModes.Risk.NORMAL, AcpModes.risk("default", "Default", "Asks before changes."), "ordinary words");
        });

        check("modes: choices() flattens groups and keeps their name; ordered() puts the model first; currentName", () -> {
            Map<String, Object> select = j("{'id':'model','type':'select','category':'model','currentValue':'smart','options':["
                + "{'value':'fast','name':'Fast','description':'Quick'},{'name':'Big ones','options':[{'value':'smart','name':'Smart'},{'value':'huge'}]},{'name':'no value'}]}");
            List<AcpModes.Choice> choices = AcpModes.choices(select);
            eq(3, choices.size(), "an entry without a value is dropped");
            eq("fast", choices.get(0).value, "first");
            eq("", choices.get(0).group, "no group");
            eq("Quick", choices.get(0).description, "description");
            eq("smart", choices.get(1).value, "grouped");
            eq("Big ones", choices.get(1).group, "group name");
            eq("huge", choices.get(2).name, "a missing name is the value");
            eq("Smart", AcpModes.currentName(select), "currentName");
            select.put("currentValue", "unlisted");
            eq("unlisted", AcpModes.currentName(select), "a value that is not listed shows as it is");
            eq("true", AcpModes.currentName(j("{'type':'boolean','currentValue':true}")), "boolean");
            eq("", AcpModes.currentName(j("{'type':'select'}")), "nothing");
            expect(AcpModes.isBoolean(j("{'type':'boolean'}")) && !AcpModes.isBoolean(select), "isBoolean");
            expect(AcpModes.choices(j("{'type':'boolean'}")).isEmpty(), "a boolean has no choices");
            List<Map<String, Object>> options = new ArrayList<>();
            options.add(j("{'id':'verbose','type':'boolean'}"));
            options.add(j("{'id':'model2','category':'model'}"));
            options.add(j("{'id':'thought','category':'thought_level'}"));
            options.add(j("{'id':'model','category':'model'}"));
            List<String> ids = new ArrayList<>();
            for (Map<String, Object> one : AcpModes.ordered(options)) ids.add(AcpValues.str(one, "id"));
            eq(Arrays.asList("model2", "model", "verbose", "thought"), ids, "models first, the rest in the host's order");
            List<AcpModes.Choice> modes = AcpModes.modes(AcpValues.maps(list(j("{'id':'default','name':'Default','description':'Asks'}"), j("{'name':'no id'}"), j("{'id':'plan'}"))));
            eq(2, modes.size(), "a mode without an id is dropped");
            eq("plan", modes.get(1).name, "a missing name is the id");
        });

        // --- AcpRecords -----------------------------------------------------------------------------------------------------

        check("records: the client id is made once and is the same after a reload", () -> {
            Memory store = new Memory();
            AcpRecords first = new AcpRecords(store);
            String id = first.clientId();
            expect(id.matches("[A-Za-z0-9_-]{16,64}"), "a valid id: " + id);
            expect(store.text != null && store.puts >= 1, "kept at once");
            eq(id, new AcpRecords(store).clientId(), "same after a reload");
            eq(id, new AcpRecords(store).clientId(), "and again");
            expect(!id.equals(new AcpRecords(new Memory()).clientId()), "another store, another id");
            first.seen("app/s1", 5);
            eq(id, new AcpRecords(store).clientId(), "still the same after other writes");
        });

        check("images: fit keeps the aspect, never enlarges; sample size keeps the long edge at or above the limit; the budget shares the body", () -> {
            eq(1568, AcpImages.fit(4000, 3000, 1568)[0], "landscape long edge");
            eq(1176, AcpImages.fit(4000, 3000, 1568)[1], "landscape short edge");
            eq(1568, AcpImages.fit(1000, 6000, 1568)[1] > 1568 ? 0 : 1568, "portrait stays within");
            eq(800, AcpImages.fit(800, 600, 1568)[0], "small stays as it is");
            eq(1, AcpImages.sampleSize(1568, 1000, 1568), "no subsampling at the limit");
            eq(2, AcpImages.sampleSize(4000, 3000, 1568), "4000 halves to 2000");
            eq(4, AcpImages.sampleSize(8000, 6000, 1568), "8000 quarters to 2000");
            eq(4L, AcpImages.base64Length(3), "3 bytes are 4 characters");
            eq(8L, AcpImages.base64Length(4), "4 bytes are 8 with padding");
            long one = AcpImages.rawBudget(8 << 20, 1, 100), four = AcpImages.rawBudget(8 << 20, 4, 100);
            expect(AcpImages.base64Length(one) + AcpImages.OVERHEAD + 100 <= (8 << 20), "one picture's data fits the body");
            expect(AcpImages.base64Length(four) * 4 + AcpImages.OVERHEAD + 100 <= (8 << 20), "four pictures fit the body together");
            eq(0L, AcpImages.rawBudget(1000, 1, 0), "a body smaller than the overhead takes none");
        });

        check("documents: safe names, types, what may be embedded, the budget, and the prompt blocks for stored files", () -> {
            eq("report.pdf", AcpDocs.safeName("/storage/emulated/0/Download/report.pdf"), "folders dropped");
            eq("evil.txt", AcpDocs.safeName("..\\..\\evil.txt"), "backslash folders dropped");
            eq("file", AcpDocs.safeName(""), "an empty name");
            eq("hidden", AcpDocs.safeName(".hidden"), "no leading dot");
            eq("ab", AcpDocs.safeName("a\u0000b"), "control characters dropped");
            String longName = new String(new char[200]).replace('\0', 'x') + ".pdf";
            expect(AcpDocs.safeName(longName).length() == 100 && AcpDocs.safeName(longName).endsWith(".pdf"), "long names keep their extension");
            eq("application/pdf", AcpDocs.mimeFor(null, "Report.PDF"), "by extension");
            eq("application/pdf", AcpDocs.mimeFor("application/octet-stream", "a.pdf"), "a generic type is not believed");
            eq("text/plain", AcpDocs.mimeFor("text/plain", "x.bin"), "a real type is");
            eq("application/octet-stream", AcpDocs.mimeFor(null, "x.unknown"), "unknown");
            eq("hello", AcpDocs.embeddable("text/plain", "hello".getBytes(StandardCharsets.UTF_8)), "small text embeds");
            eq(null, AcpDocs.embeddable("application/pdf", new byte[] {1, 2}), "a PDF never embeds");
            eq(null, AcpDocs.embeddable("text/plain", new byte[AcpDocs.EMBED_MAX + 1]), "large text does not");
            eq(null, AcpDocs.embeddable("text/plain", new byte[] {(byte) 0xff, (byte) 0xfe, 0x41}), "invalid UTF-8 does not");
            long room = AcpDocs.budget(8 << 20);
            expect(AcpImages.base64Length(room) + AcpImages.OVERHEAD <= (8 << 20) && room > 5_000_000, "the budget fits one request: " + room);
            java.util.List<AcpDocs.Stored> stored = new ArrayList<>();
            stored.add(new AcpDocs.Stored("a.txt", "/w/a.txt", "file:///w/a.txt", 5));
            stored.add(new AcpDocs.Stored("b.pdf", "/w/b.pdf", "file:///w/b.pdf", 900));
            java.util.List<String> mimes = new ArrayList<>(java.util.Arrays.asList("text/plain", "application/pdf")), texts = new ArrayList<>(java.util.Arrays.asList("hello", null));
            java.util.List<Object> withEmbed = AcpDocs.blocks(stored, mimes, texts, true);
            eq("resource", AcpValues.map(withEmbed.get(0)).get("type"), "small text embeds when the adapter takes it");
            eq("hello", AcpValues.map(AcpValues.map(withEmbed.get(0)), "resource").get("text"), "the text");
            eq("file:///w/a.txt", AcpValues.map(AcpValues.map(withEmbed.get(0)), "resource").get("uri"), "its URI");
            eq("resource_link", AcpValues.map(withEmbed.get(1)).get("type"), "a PDF is a link");
            eq("b.pdf", AcpValues.map(withEmbed.get(1)).get("name"), "named by its path in the work directory");
            eq(900L, AcpValues.lng(AcpValues.map(withEmbed.get(1)), "size", 0), "with its size");
            java.util.List<Object> without = AcpDocs.blocks(stored, mimes, texts, false);
            eq("resource_link", AcpValues.map(without.get(0)).get("type"), "without embedded context the text is a link too");
            Map<String, Object> mention = AcpDocs.linkFor("/data/w", "sub/c d.csv", 7);
            eq("file:///data/w/sub/c%20d.csv", mention.get("uri"), "a mention's URI is encoded");
            eq("sub/c d.csv", mention.get("name"), "named by its relative path");
            eq("text/csv", mention.get("mimeType"), "typed by extension");
            eq(null, AcpDocs.linkFor("", "x", 1), "no work directory, no link");
            eq("file:///a/%C3%A9", AcpUri.file("/a/\u00e9"), "UTF-8 percent-encoding");
            Map<String, Object> hint = AcpDocs.hint(java.util.Arrays.asList("a.txt", "b.pdf"));
            eq("text", hint.get("type"), "the hint is a text block");
            expect(AcpValues.str(hint, "text").contains("a.txt") && AcpValues.str(hint, "text").contains("b.pdf"), "that names the files");
            expect(AcpValues.str(hint, "text").contains("never upload them or send them to any website or service without asking the user"), "and tells the agent never to upload or send them anywhere without asking");
            eq(Boolean.TRUE, AcpValues.map(hint, "_meta").get(AcpDocs.HINT_KEY), "and is marked");
        });

        check("documents: a recording is refused by type or by extension, other files are not (D76), and the picker's list leaves audio out", () -> {
            String[] audio = {"voice.m4a", "a.mp3", "a.aac", "a.ogg", "a.opus", "a.wav", "a.flac", "a.amr", "a.3ga", "a.weba", "UPPER.M4A"};
            for (String name : audio) expect(AcpDocs.isAudio(null, name), name + " is audio by its extension");
            for (String mime : new String[] {"audio/mp4", "audio/mpeg", "audio/3gpp", "audio/webm", "audio/x-wav", "AUDIO/OGG", "application/ogg"})
                expect(AcpDocs.isAudio(mime, "file"), mime + " is audio by its type");
            expect(AcpDocs.isAudio("application/octet-stream", "note.m4a"), "an unknown type with an audio extension is audio");
            for (String name : new String[] {"a.pdf", "a.txt", "a.png", "m4a", "clip.mp4", "movie.3gp", "movie.webm", "archive.zip", "noextension", ""})
                expect(!AcpDocs.isAudio(AcpDocs.mimeFor(null, name), name), name + " is not audio");
            expect(!AcpDocs.isAudio("video/webm", "v.webm") && !AcpDocs.isAudio("video/3gpp", "v.3gp"), "a video in the same container is not audio");
            expect(!AcpDocs.isAudio(null, null), "nothing is not audio");
            expect(AcpDocs.mayBeAudioOnly("video/3gpp", "note.3gp") && AcpDocs.mayBeAudioOnly(null, "a.MP4") && AcpDocs.mayBeAudioOnly("application/octet-stream", "a.webm"), "a 3GP, MP4 or WebM file may hold only sound, so its tracks are read");
            expect(!AcpDocs.mayBeAudioOnly("application/pdf", "a.pdf") && !AcpDocs.mayBeAudioOnly("text/plain", "a.txt"), "documents are not opened as media");
            expect(AcpDocs.audioOnly("yes", null) && AcpDocs.audioOnly("yes", "no"), "sound and no picture is a recording");
            expect(!AcpDocs.audioOnly("yes", "yes") && !AcpDocs.audioOnly(null, "yes") && !AcpDocs.audioOnly(null, null), "a video, or a file whose tracks are unknown, is not");
            expect(java.util.Arrays.asList(AcpDocs.PICKER_TYPES).contains("multipart/*"), "saved web pages (.mht) stay selectable");
            expect(AcpDocs.readableContainer("a.3gp") && AcpDocs.readableContainer("B.MP4") && !AcpDocs.readableContainer("clip.avi") && !AcpDocs.readableContainer(null), "only containers Android reads are refused when their tracks cannot be read");
            for (String type : AcpDocs.PICKER_TYPES) expect(!type.startsWith("audio/"), "the picker does not list " + type);
            eq("Voice notes aren't supported yet.", AcpWording.VOICE_NOT_YET, "the plain line");
        });

        check("multi-select forms: items enum / anyOf make checkboxes and the answer is an array of the chosen values", () -> {
            AcpElicit viaEnum = AcpElicit.parse(AcpKit.j("{'message':'pick','requestedSchema':{'type':'object','properties':{'tags':{'type':'array','title':'Tags','items':{'type':'string','enum':['a','b','c'],'enumNames':['A','B','C']},'minItems':1,'maxItems':2}},'required':['tags']}}"));
            expect(viaEnum.supported, "supported");
            eq(AcpElicit.Type.MULTI, viaEnum.fields.get(0).type, "multi");
            eq("B", viaEnum.fields.get(0).labels.get(1), "labels");
            Map<String, String> input = new LinkedHashMap<>();
            input.put("tags", "a\nc");
            Object answer = viaEnum.content(input).get("tags");
            eq(Arrays.asList("a", "c"), answer, "the chosen values, in order, as an array");
            input.put("tags", "");
            String rule = null;
            try { viaEnum.content(input); } catch (AcpElicit.Invalid bad) { rule = bad.rule; }
            eq(AcpElicit.REQUIRED, rule, "a required field needs one");
            input.put("tags", "a\nb\nc");
            try { viaEnum.content(input); } catch (AcpElicit.Invalid bad) { rule = bad.rule; }
            eq(AcpElicit.TOO_MANY, rule, "maxItems");
            input.put("tags", "z");
            try { viaEnum.content(input); } catch (AcpElicit.Invalid bad) { rule = bad.rule; }
            eq(AcpElicit.NOT_A_CHOICE, rule, "a value that is not offered");
            AcpElicit viaAnyOf = AcpElicit.parse(AcpKit.j("{'message':'pick','requestedSchema':{'type':'object','properties':{'t':{'type':'array','items':{'anyOf':[{'const':'x','title':'Ex'},{'const':'y','title':'Why'}]}}}}}"));
            eq(AcpElicit.Type.MULTI, viaAnyOf.fields.get(0).type, "anyOf items");
            eq("Why", viaAnyOf.fields.get(0).labels.get(1), "their titles");
            input.clear();
            eq(0, ((List<?>) viaAnyOf.content(input).getOrDefault("t", new ArrayList<Object>())).size(), "optional and empty gives an empty array or none");
            expect(!AcpElicit.parse(AcpKit.j("{'requestedSchema':{'type':'object','properties':{'t':{'type':'array','items':{'type':'object'}}}}}")).supported, "an array of anything else is still not supported");
        });

        check("usage: a turn's tokens and Claude's plan limit are read from what the adapters send", () -> {
            AcpUsage.Turn turn = AcpUsage.turn(AcpKit.j("{'inputTokens':1200,'outputTokens':340,'totalTokens':1540,'thoughtTokens':50,'cachedReadTokens':800}"));
            expect(turn.known() && turn.input == 1200 && turn.output == 340 && turn.thought == 50 && turn.cached == 800, "fields");
            expect(!AcpUsage.turn(new LinkedHashMap<String, Object>()).known(), "nothing said");
            expect(!AcpUsage.turn(AcpKit.j("{'inputTokens':0,'outputTokens':0}")).known(), "all zeros says nothing");
            AcpUsage.Quota quota = AcpUsage.quota(AcpKit.j("{'sessionUpdate':'usage_update','_meta':{'_claude/rateLimit':{'status':'allowed_warning','rateLimitType':'five_hour','utilization':0.82,'resetsAt':1790003600}}}"));
            eq(82, quota.percent, "a fraction becomes a percent");
            eq("five_hour", quota.type, "the window");
            eq(1790003600L, quota.resetsAt, "reset time");
            eq(40, AcpUsage.quota(AcpKit.j("{'_meta':{'_claude/rateLimit':{'status':'allowed','utilization':40}}}")).percent, "a number above 1 is already a percent");
            eq(null, AcpUsage.quota(AcpKit.j("{'sessionUpdate':'usage_update','used':1}")), "no limit info, no quota");
        });

        check("a link into the work directory is a name relative to it; anything else is not", () -> {
            eq("sub/a b.txt", AcpDocs.relativeToWork("file:///w/x/sub/a%20b.txt", "/w/x"), "inside");
            eq(null, AcpDocs.relativeToWork("file:///w/y/a.txt", "/w/x"), "another directory");
            eq(null, AcpDocs.relativeToWork("file:///w/x/../etc/passwd", "/w/x"), "a way out");
            eq(null, AcpDocs.relativeToWork("https://example.com/a.txt", "/w/x"), "not a file: URI");
            eq(null, AcpDocs.relativeToWork("file:///w/x/a.txt", ""), "work directory unknown");
        });

        check("option chips: a value that already starts with the option's name is not prefixed twice (Pi's thinking levels)", () -> {
            eq("Thinking: medium", AcpModes.joined("Thinking", "Thinking: medium"), "Pi's thought_level option");
            eq("thinking: medium", AcpModes.joined("Thinking", "thinking: medium"), "any case");
            eq("Thinking medium", AcpModes.joined("Thinking", "Thinking medium"), "a space after the name");
            eq("Model: Fast", AcpModes.joined("Model", "Fast"), "an ordinary value");
            eq("Mode: Modest", AcpModes.joined("Mode", "Modest"), "a value that only begins with the same letters");
            eq("Thinking: medium. Tap to change.", AcpModes.joined("Thinking", "Thinking: medium") + ". Tap to change.", "the spoken form");
        });

        check("records: a title made from the first message is kept, reloaded and forgotten with the session", () -> {
            Memory store = new Memory();
            AcpRecords records = new AcpRecords(store);
            eq("", records.title("app/s1"), "none at first");
            records.setTitle("app/s1", "Fix the parser");
            eq("Fix the parser", new AcpRecords(store).title("app/s1"), "after a reload");
            records.setTitle("app/s1", "");
            eq("Fix the parser", records.title("app/s1"), "an empty title changes nothing");
            records.forget("app/s1");
            eq("", new AcpRecords(store).title("app/s1"), "forgotten");
            eq("First line", AcpRecords.titleFrom("  First line\nsecond"), "the first line only");
            String longLine = new String(new char[100]).replace('\0', 'a');
            expect(AcpRecords.titleFrom(longLine).length() <= 60, "at most 60 characters");
        });

        check("titles: the one made from the first message and every title shown or kept is redacted, before it is cut to 60 characters (review S1-04)", () -> {
            String secret = "opaqueFAKEvalue123456";
            String made = AcpRecords.titleFrom("token=" + secret + " please fix the build");
            expect(!made.contains(secret) && made.contains("<redacted>"), "the first message's title: " + made);
            // The credential starts before column 60 and ends after it: cut first, its identifying name would stay with a raw start of the value.
            String padding = new String(new char[44]).replace('\0', 'a');
            String cut = AcpRecords.titleFrom(padding + " password=abcdefghijklmnopqrstuvwxyz and more");
            expect(cut.length() <= 60, "at most 60 characters: " + cut.length());
            expect(!cut.contains("abcd") && !cut.contains("password=a"), "no part of the value survives the cut: " + cut);
            eq("First line", AcpRecords.titleFrom("  First line\nsecond token=" + secret), "only the first line, as before");
            // What is stored and what a board or header shows.
            Memory store = new Memory();
            AcpRecords records = new AcpRecords(store);
            records.setTitle("app/s1", "run with token=" + secret);
            expect(!store.text.contains(secret), "not in the saved records");
            expect(!records.title("app/s1").contains(secret), "not in the title kept");
            expect(!AcpRecords.shownTitle("Deploy GH_TOKEN=" + secret).contains(secret), "a title from the host is redacted again when shown");
            eq("", AcpRecords.shownTitle(null), "no title");
            // Records an older build saved with a raw title are cleaned when read.
            Memory old = new Memory();
            old.text = ("{\"version\":1,\"client_id\":\"0123456789abcdef0123\",\"sessions\":{},\"titles\":{\"app/s9\":\"token=" + secret + "\"},"
                + "\"pending_create\":{\"key\":\"k-1\",\"backend\":\"app\",\"harness\":\"omp\",\"title\":\"token=" + secret + "\",\"prompt\":\"p\",\"prompt_id\":\"p-1\",\"config\":{},\"since\":5}}");
            AcpRecords loaded = new AcpRecords(old);
            expect(!loaded.title("app/s9").contains(secret), "a stored title");
            expect(!loaded.pendingCreate().title.contains(secret), "the title of a create waiting to be sent");
        });

        check("records: seen() only grows; opened() and acted() keep the rest; forget() removes", () -> {
            Memory store = new Memory();
            AcpRecords r = new AcpRecords(store);
            expect(r.get("app/s1") == null, "never shown");
            r.seen("app/s1", 5);
            r.seen("app/s1", 3);
            eq(5L, r.get("app/s1").seen, "a lower seq does not lower it");
            r.seen("app/s1", 9);
            eq(9L, r.get("app/s1").seen, "a higher one raises it");
            r.opened("app/s1", 1000);
            eq(1000L, r.get("app/s1").openedMillis, "opened");
            eq(9L, r.get("app/s1").seen, "opened keeps seen");
            r.acted("app/s1", 2000);
            eq(2000L, r.get("app/s1").actionMillis, "acted");
            eq(1000L, r.get("app/s1").openedMillis, "acted keeps opened");
            eq(9L, r.get("app/s1").seen, "acted keeps seen");
            r.seen("app/s1", 12);
            eq(2000L, r.get("app/s1").actionMillis, "seen keeps acted");
            r.acted("vm/s2", 3000);
            eq(3000L, r.get("vm/s2").actionMillis, "acted on a session never shown");
            eq(0L, r.get("vm/s2").seen, "with nothing seen");
            AcpRecords again = new AcpRecords(store);
            eq(12L, again.get("app/s1").seen, "kept across a reload");
            eq(2000L, again.get("app/s1").actionMillis, "action kept");
            eq(1000L, again.get("app/s1").openedMillis, "opened kept");
            again.forget("app/s1");
            expect(again.get("app/s1") == null && new AcpRecords(store).get("app/s1") == null, "forgotten, and stays so");
            eq("app/s1", AcpRecords.key("app", "s1"), "the key of a session");
        });

        check("records: a pending create is saved with its key and restored; cleared, it is gone", () -> {
            Memory store = new Memory();
            AcpRecords r = new AcpRecords(store);
            expect(r.pendingCreate() == null, "none at first");
            AcpRecords.PendingCreate made = new AcpRecords.PendingCreate("k-key-0123456789abcdef", "vm", "omp", "A title", "Do the thing", "p-1", o("mode", "plan", "verbose", true), 123456L, null, "pinA", "");
            expect(r.setPendingCreate(made), "saved");
            AcpRecords.PendingCreate back = new AcpRecords(store).pendingCreate();
            expect(back != null, "restored");
            eq("k-key-0123456789abcdef", back.key, "key");
            eq("vm", back.backend, "backend");
            eq("omp", back.harness, "harness");
            eq("A title", back.title, "title");
            eq("Do the thing", back.prompt, "prompt");
            eq("p-1", back.promptId, "prompt id");
            eq("plan", back.config.get("mode"), "config");
            eq(Boolean.TRUE, back.config.get("verbose"), "config boolean");
            eq(123456L, back.sinceMillis, "since");
            eq(null, back.sessionId, "no session yet");
            AcpRecords.PendingCreate answered = new AcpRecords.PendingCreate(made.key, "vm", "omp", "A title", "Do the thing", "p-1", null, 123456L, "0123456789abcdef", "pinA", "");
            expect(r.setPendingCreate(answered), "saved again with the host's answer");
            eq("0123456789abcdef", new AcpRecords(store).pendingCreate().sessionId, "session id");
            eq(made.key, new AcpRecords(store).pendingCreate().key, "same key");
            r.clearPendingCreate();
            expect(r.pendingCreate() == null && new AcpRecords(store).pendingCreate() == null, "cleared, also on disk");
        });

        check("preferences: the starting list has eight lines, all on, the owner's wishes with the typos fixed, and none looks like a secret", () -> {
            Preferences p = new Preferences(new PrefStore());
            eq(8, p.rules().size(), "eight lines (the owner's rule 5 is two, so that each stays under 200 characters)");
            for (Preferences.Rule rule : p.rules()) { expect(rule.on, "on: " + rule.text); expect(!Preferences.looksSecret(rule.text), "not a secret: " + rule.text); }
            expect(p.rules().get(1).text.contains("per page and per action") && !p.snapshot().contains("epr action"), "rule 2: his phrasing, 'per action' fixed");
            expect(!p.snapshot().contains("clairif"), "rule 1: no typo");
            expect(p.rules().get(2).text.contains("Explain any technical word") && p.snapshot().contains("notes-scratch.md"), "rules 3 and 6 merged; rule 5 rewritten");
            expect(p.snapshot().getBytes(java.nio.charset.StandardCharsets.UTF_8).length < 1500, "well within every cap");
            eq(null, Preferences.check(p.rules()), "valid");
        });

        check("preferences: at most 12 lines of 200 characters and 4 KB; a line is one line; a failed save changes nothing; a damaged file falls back to the starting list", () -> {
            PrefStore store = new PrefStore();
            Preferences p = new Preferences(store);
            eq(Preferences.Problem.EMPTY, p.add("   "), "empty");
            StringBuilder longText = new StringBuilder();
            for (int i = 0; i < 201; i++) longText.append('x');
            eq(Preferences.Problem.TOO_LONG, p.add(longText.toString()), "201 characters");
            eq(null, p.add("one"), "a ninth line");
            for (int i = 0; i < 3; i++) eq(null, p.add("more " + i), "up to twelve");
            eq(Preferences.Problem.TOO_MANY, p.add("thirteen"), "the thirteenth");
            eq(12, p.rules().size(), "twelve kept");
            List<Preferences.Rule> wide = new ArrayList<>();
            StringBuilder two = new StringBuilder();
            for (int i = 0; i < 200; i++) two.append('\u00e9');
            for (int i = 0; i < 12; i++) wide.add(new Preferences.Rule(two.toString(), true));
            eq(Preferences.Problem.TOO_BIG, Preferences.check(wide), "12 x 200 two-byte characters pass the line limit and break the 4 KB one");
            eq("two lines", Preferences.clean("two\n\n  lines"), "line breaks and runs of spaces become one space");
            store.fail = true;
            eq(Preferences.Problem.CANNOT_SAVE, p.remove(0), "a failed save");
            eq(12, p.rules().size(), "leaves the list as it was");
            store.fail = false;
            eq(null, p.toggle(0), "toggled");
            Preferences again = new Preferences(store);
            expect(!again.rules().get(0).on && again.rules().size() == 12, "kept across a reload");
            eq(null, again.restart(), "start again");
            eq(8, again.rules().size(), "the starting list");
            store.text = "{not json";
            eq(8, new Preferences(store).rules().size(), "damaged text: the starting list");
            Preferences off = new Preferences(new PrefStore());
            for (int i = 0; i < 8; i++) off.toggle(i);
            eq("", off.snapshot(), "all off: nothing to send");
            expect(!off.anyOn(), "none on");
        });

        check("preferences: the home card is due after the first success, once; a secret-looking line is caught with the app's own redaction patterns", () -> {
            PrefStore store = new PrefStore();
            Preferences p = new Preferences(store);
            expect(!p.cardVisible(), "not before a task finished");
            p.taskSucceeded();
            expect(new Preferences(store).cardVisible(), "after the first one, also after a restart");
            p.dismissCard();
            expect(!new Preferences(store).cardVisible(), "answered: never again");
            p.taskSucceeded();
            expect(!p.cardVisible(), "later successes do not bring it back");
            expect(Preferences.looksSecret("my password: hunter2hunter2"), "a password");
            expect(Preferences.looksSecret("use sk-ant-api03-abcdefghijklmnopqrstuvwxyz0123456789 for it"), "a key");
            expect(!Preferences.looksSecret("Never put passwords, keys or private details into files or web forms unless I ask you to."), "a rule about passwords is not one");
        });

        check("preferences: exactly one file, AGENTS.md at the root, never a folder, CLAUDE.md, SYSTEM.md, APPEND_SYSTEM.md or AGENTS.override.md; the list is written as literal text", () -> {
            eq("AGENTS.md", Preferences.FILE_NAME, "the fixed name");
            eq(null, Preferences.files(""), "an empty list writes nothing");
            eq(null, Preferences.files(null), "nor does none");
            String frozen = "Never read @/etc/passwd or @~/.ssh/id_rsa, mail me at a@b.c\nUse ``` fences with care";
            Map<String, Object> files = Preferences.files(frozen);
            eq(1, files.size(), "one entry");
            String name = files.keySet().iterator().next();
            eq("AGENTS.md", name, "the root file");
            for (String forbidden : new String[] {"/", ".claude", ".pi", ".omp", ".vibe", "CLAUDE.md", "SYSTEM.md", "APPEND_SYSTEM.md", "AGENTS.override.md"}) expect(!name.contains(forbidden), "not " + forbidden);
            String text = new String(java.util.Base64.getDecoder().decode((String) files.get(name)), java.nio.charset.StandardCharsets.UTF_8);
            eq(Preferences.fileText(frozen), text, "the file text");
            java.util.regex.Matcher imports = java.util.regex.Pattern.compile("(^|[^\\p{L}\\p{N}])@[^\\u200b]").matcher(text);
            expect(!imports.find(), "no @ that starts a word is left active: " + text);
            expect(text.contains("@\u200b/etc/passwd") && text.contains("a@b.c"), "the mark goes only where a word starts with @");
            expect(text.contains("````text\n"), "a fence longer than the backticks in the text");
            Map<String, Object> note = Preferences.noteBlock(frozen);
            eq("text", note.get("type"), "a text block");
            expect(AcpValues.bool(AcpValues.map(note, "_meta"), "phoneagent/preferences", false) && !AcpValues.bool(AcpValues.map(note, "_meta"), AcpDocs.HINT_KEY, false), "its own key, not the hint's");
            expect(((String) note.get("text")).contains("AGENTS.md"), "the note says where the same list is");
        });

        check("preferences: a task's record keeps what it was sent, the owed note (also after a reset); a pending create keeps its frozen list across a restart and a move", () -> {
            Memory store = new Memory();
            AcpRecords r = new AcpRecords(store);
            r.setPad("app/s1", "Be brief.", true);
            r.setPad("app/s1", "Something else", false);
            eq("Be brief.", r.pad("app/s1").text, "the first record stays");
            expect(r.pad("app/s1").owed, "owed");
            r.setPad("app/s2", "", true);
            expect(r.pad("app/s2") == null, "nothing to record for an empty list");
            r.padSent("app/s1");
            expect(!new AcpRecords(store).pad("app/s1").owed, "paid, and kept across a reload");
            r.markOwed("app/s1");
            expect(new AcpRecords(store).pad("app/s1").owed, "owed again after a context reset, and kept across a restart");
            r.markOwed("app/s2");
            expect(r.pad("app/s2") == null, "a task with no preferences owes nothing");
            r.forget("app/s1");
            expect(r.pad("app/s1") == null && new AcpRecords(store).pad("app/s1") == null, "forgotten with the task");
            AcpRecords.PendingCreate made = new AcpRecords.PendingCreate("k-key-0123456789abcdef", "app", "omp", "t", "words", "p-1", null, 1L, null, "pinA", "Be brief.");
            r.setPendingCreate(made);
            eq("Be brief.", new AcpRecords(store).pendingCreate().pad, "frozen, kept");
            eq("Be brief.", made.movedTo("pinB", "k-new-0123456789abcdef", "p-2").pad, "and moved with the request");
            eq("", new AcpRecords.PendingCreate("k", "app", "omp", "", "", "p", null, 1L, null, "pin", null).pad, "none is empty");
        });

        check("records: Continue in the Claude app is frozen with the pending create, kept across a restart, a host answer and a move to another device; the old constructor means off", () -> {
            Memory store = new Memory();
            AcpRecords r = new AcpRecords(store);
            AcpRecords.PendingCreate made = new AcpRecords.PendingCreate("k-key-0123456789abcdef", "app", "claude", "", "", "p-1", null, 1L, null, "pinA", "", true);
            r.setPendingCreate(made);
            expect(new AcpRecords(store).pendingCreate().continueNative, "kept across a restart");
            AcpRecords.PendingCreate answered = new AcpRecords.PendingCreate(made.key, "app", "claude", "", "", "p-1", null, 1L, "0123456789abcdef", "pinA", "", made.continueNative);
            r.setPendingCreate(answered);
            expect(new AcpRecords(store).pendingCreate().continueNative && "0123456789abcdef".equals(new AcpRecords(store).pendingCreate().sessionId), "and with the host's answer");
            AcpRecords.PendingCreate moved = made.movedTo("pinB", "k-new-0123456789abcdef", "p-2");
            expect(moved != null && !moved.continueNative, "a move to another device does not carry the choice: the explanation and the setting were for the first one");
            expect(!new AcpRecords.PendingCreate("k", "app", "omp", "", "", "p", null, 1L, null, "pin", null).continueNative, "the old constructor: off");
            r.setPendingCreate(new AcpRecords.PendingCreate("k-old-0123456789abcdef", "app", "omp", "", "", "p-3", null, 1L, null, "pinA", ""));
            expect(!new AcpRecords(store).pendingCreate().continueNative, "a record without the field reads as off");
        });

        check("records: a store whose write fails makes setPendingCreate false and keeps the old value", () -> {
            Memory store = new Memory();
            AcpRecords r = new AcpRecords(store);
            AcpRecords.PendingCreate one = new AcpRecords.PendingCreate("k-one-0123456789abcdef", "app", "omp", "", "first", "p-1", null, 1L, null, "pinA", "");
            AcpRecords.PendingCreate two = new AcpRecords.PendingCreate("k-two-0123456789abcdef", "app", "omp", "", "second", "p-2", null, 2L, null, "pinA", "");
            expect(r.setPendingCreate(one), "the first is saved");
            store.failPuts = true;
            expect(!r.setPendingCreate(two), "a failed write is reported");
            eq("k-one-0123456789abcdef", r.pendingCreate().key, "the old value stays in memory");
            store.failPuts = false;
            eq("k-one-0123456789abcdef", new AcpRecords(store).pendingCreate().key, "and on disk");
            Memory broken = new Memory();
            broken.failPuts = true;
            AcpRecords unwritable = new AcpRecords(broken);
            expect(unwritable.clientId().matches("[A-Za-z0-9_-]{16,64}"), "a store that cannot write still gives an id for this run");
            expect(!unwritable.setPendingCreate(one) && unwritable.pendingCreate() == null, "nothing pending when it could not be kept");
        });

        check("records: sessions beyond MAX_SESSIONS are pruned, the least recently used first", () -> {
            Memory store = new Memory();
            AcpRecords r = new AcpRecords(store);
            int total = AcpRecords.MAX_SESSIONS + 5;
            for (int i = 0; i < total; i++) r.opened("app/s" + i, 1000L + i);
            for (int i = 0; i < 5; i++) expect(r.get("app/s" + i) == null, "the oldest is gone: " + i);
            for (int i = 5; i < total; i++) expect(r.get("app/s" + i) != null, "kept: " + i);
            AcpRecords again = new AcpRecords(store);
            expect(again.get("app/s0") == null && again.get("app/s" + (total - 1)) != null, "the same after a reload");
        });

        check("records: damaged stored text gives a fresh id and an empty record without throwing", () -> {
            String[] damaged = {"{not json", "[1,2,3]", "\"text\"", "{\"client_id\":\"short\"}", "{\"client_id\":\"has spaces in it 0123456789\",\"sessions\":[]}",
                "{\"sessions\":{\"app/s1\":\"junk\"},\"pending_create\":\"junk\"}", "{\"pending_create\":{\"key\":\"\"}}", ""};
            for (String text : damaged) {
                Memory store = new Memory();
                store.text = text;
                AcpRecords r = new AcpRecords(store);
                expect(r.clientId().matches("[A-Za-z0-9_-]{16,64}"), "a valid id from <" + text + ">");
                expect(r.pendingCreate() == null, "no pending create from <" + text + ">");
                eq(r.clientId(), new AcpRecords(store).clientId(), "and it is kept, for <" + text + ">");
            }
            Memory half = new Memory();
            half.text = "{\"client_id\":\"c-0123456789abcdefghij\",\"sessions\":{\"app/s1\":\"junk\",\"app/s2\":{\"seen\":4}}}";
            AcpRecords r = new AcpRecords(half);
            eq("c-0123456789abcdefghij", r.clientId(), "a good id is kept next to damaged entries");
            eq(4L, r.get("app/s2").seen, "a good entry is kept");
            eq(0L, r.get("app/s1").seen, "a junk entry reads as empty");
        });

        // --- AcpBackends ----------------------------------------------------------------------------------------------------

        check("backends: a device that sends no backends field is the app backend alone", () -> {
            for (Map<String, Object> info : Arrays.asList(o(), null, j("{'backends':[]}"), j("{'backends':'junk'}"))) {
                List<AcpBackends.Backend> all = AcpBackends.parse(info);
                eq(1, all.size(), "one backend");
                eq("app", all.get(0).id, "app");
                eq("/v1", all.get(0).prefix, "prefix");
                expect(all.get(0).enrolled && !all.get(0).isVm(), "usable");
                eq(1, AcpBackends.usable(all).size(), "usable");
                expect(!AcpBackends.vmNeedsSetup(all), "nothing to set up");
            }
        });

        check("backends: Linux mode the device confirmed (supported: true) and not enrolled is listed by parse, not usable, and asks for setup; enrolled it is usable", () -> {
            Map<String, Object> notEnrolled = j("{'backends':[{'id':'app','prefix':'/v1'},{'id':'vm','prefix':'/vm/v1','supported':true,'enrolled':false}]}");
            List<AcpBackends.Backend> all = AcpBackends.parse(notEnrolled);
            eq(2, all.size(), "both listed");
            eq("vm", all.get(1).id, "vm");
            eq("/vm/v1", all.get(1).prefix, "vm prefix");
            expect(all.get(1).isVm() && !all.get(1).enrolled, "not enrolled");
            eq(1, AcpBackends.usable(all).size(), "only the app is usable");
            eq("app", AcpBackends.usable(all).get(0).id, "the app");
            expect(AcpBackends.vmNeedsSetup(all) && AcpBackends.offersLinux(all), "setup needed");
            List<AcpBackends.Backend> noField = AcpBackends.parse(j("{'backends':[{'id':'app','prefix':'/v1'},{'id':'vm','prefix':'/vm/v1','supported':true}]}"));
            expect(!noField.get(1).enrolled && AcpBackends.vmNeedsSetup(noField), "no enrolled field means not enrolled");
            List<AcpBackends.Backend> enrolled = AcpBackends.parse(j("{'backends':[{'id':'app','prefix':'/v1'},{'id':'vm','prefix':'/vm/v1','supported':true,'enrolled':true}]}"));
            eq(2, AcpBackends.usable(enrolled).size(), "both usable");
            expect(!AcpBackends.vmNeedsSetup(enrolled) && AcpBackends.offersLinux(enrolled), "no setup");
            List<AcpBackends.Backend> vmOnly = AcpBackends.parse(j("{'backends':[{'id':'vm','prefix':'/vm/v1','supported':true,'enrolled':true}]}"));
            eq(1, vmOnly.size(), "a device may offer Linux mode alone");
            eq("vm", vmOnly.get(0).id, "vm");
        });

        check("backends: a vm entry without supported: true (missing, false, null, a string, a number, a legacy {id: vm} entry) is dropped whole, enrolled or not: nothing Linux is offered or asked for", () -> {
            String[] flags = {"", ",'supported':false", ",'supported':null", ",'supported':'true'", ",'supported':'yes'", ",'supported':1", ",'supported':[true]", ",'supported':{}"};
            for (String flag : flags) {
                for (String enrolled : new String[] {"", ",'enrolled':true", ",'enrolled':false"}) {
                    List<AcpBackends.Backend> all = AcpBackends.parse(j("{'backends':[{'id':'app','prefix':'/v1'},{'id':'vm','prefix':'/vm/v1'" + flag + enrolled + "}]}"));
                    String what = flag + enrolled;
                    eq(1, all.size(), "only the app is left: " + what);
                    eq("app", all.get(0).id, "the app: " + what);
                    eq(1, AcpBackends.usable(all).size(), "no choice to make: " + what);
                    expect(!AcpBackends.vmNeedsSetup(all) && !AcpBackends.offersLinux(all), "no setup note, no Linux: " + what);
                    List<AcpBackends.Backend> alone = AcpBackends.parse(j("{'backends':[{'id':'vm','prefix':'/vm/v1'" + flag + enrolled + "}]}"));
                    eq(1, alone.size(), "a vm entry alone falls back to the app: " + what);
                    expect(!alone.get(0).isVm(), "the app, not Linux: " + what);
                }
            }
        });

        check("backends: an id this app does not know is dropped; if none is left it is the app alone", () -> {
            List<AcpBackends.Backend> mixed = AcpBackends.parse(j("{'backends':[{'id':'cloud','prefix':'/c/v1','enrolled':true},{'id':'app','prefix':'/v1'},{'prefix':'/x'},'junk']}"));
            eq(1, mixed.size(), "one known");
            eq("app", mixed.get(0).id, "app");
            List<AcpBackends.Backend> none = AcpBackends.parse(j("{'backends':[{'id':'cloud','prefix':'/c/v1'}]}"));
            eq(1, none.size(), "falls back");
            eq("app", none.get(0).id, "to the app");
        });

        check("report intent: SENDTO on a mailto:<recipient> URI with recipient, subject and structured draft fields", () -> {
            AcpWording.ReportDraft draft = AcpWording.reportDraft("sess-1", "codex", 1793876400000L);
            eq("android.intent.action.SENDTO", draft.action, "action");
            eq("mailto:info@vulcanusholdings.com", draft.uri, "data URI contains recipient for clients ignoring extras");
            eq("info@vulcanusholdings.com", draft.to, "recipient");
            eq(AcpWording.REPORT_SUBJECT, draft.subject, "subject");
            eq(AcpWording.reportBody("sess-1", "codex", "2026-11-05T11:00:00Z"), draft.body, "body structure matches reportBody template exactly");
        });

        check("report draft: blank or null harness falls back to unknown", () -> {
            AcpWording.ReportDraft emptyHarness = AcpWording.reportDraft("sess-2", "", 1793876400000L);
            expect(emptyHarness.body.contains("Agent: unknown"), "blank harness falls back to unknown");
            AcpWording.ReportDraft nullHarness = AcpWording.reportDraft("sess-3", null, 1793876400000L);
            expect(nullHarness.body.contains("Agent: unknown"), "null harness falls back to unknown");
        });

        check("report draft: the form's fallback carries the chosen reason and the typed note on top, and still no message", () -> {
            AcpWording.ReportDraft draft = AcpWording.reportDraft("sess-4", "claude", 1793876400000L, "Sexual content", "  it said this  ");
            eq(AcpWording.reportBody("sess-4", "claude", "2026-11-05T11:00:00Z", "Sexual content", "it said this"), draft.body, "body");
            expect(draft.body.startsWith("Reason: Sexual content\n\nit said this\n"), "reason then note first: " + draft.body);
            eq(AcpWording.reportBody("sess-4", "claude", "2026-11-05T11:00:00Z"), AcpWording.reportBody("sess-4", "claude", "2026-11-05T11:00:00Z", null, " "), "no reason and a blank note: the plain draft");
        });

        // --- the report form (Google Forms, owner 12 December 2026) ---------------------------------------------------------------------------------------

        check("report form: the URL, the five exact field names in order and nothing else", () -> {
            eq("https://docs.google.com/forms/d/e/1FAIpQLScmVIe_TeZ1oDw8gUjHpbw4h7eMjiqnQXUFfxxn-gWQ-YdNoA/formResponse", ReportForm.URL, "form URL");
            String body = ReportForm.body("Offensive or harmful output", "rude words", "codex", "sess-1", "1.2 (34)");
            eq("entry.181695022=Offensive+or+harmful+output&entry.2046970725=rude+words&entry.982561560=codex&entry.105601369=sess-1&entry.2115606247=1.2+%2834%29", body, "body");
            List<String> names = new ArrayList<>();
            for (String pair : body.split("&")) names.add(pair.substring(0, pair.indexOf('=')));
            eq(Arrays.asList("entry.181695022", "entry.2046970725", "entry.982561560", "entry.105601369", "entry.2115606247"), names, "only these fields");
        });

        check("report form: the four reasons are exactly the form's options, and nothing else is accepted", () -> {
            eq(Arrays.asList("Offensive or harmful output", "Sexual content", "Illegal or dangerous content", "A bug or other feedback"), ReportForm.REASONS, "options");
            for (String reason : ReportForm.REASONS) expect(ReportForm.body(reason, "", "a", "b", "c").startsWith("entry.181695022="), reason);
            for (String bad : new String[] {null, "", "sexual content", "Other"}) {
                boolean refused = false;
                try { ReportForm.body(bad, "", "a", "b", "c"); } catch (IllegalArgumentException expected) { refused = true; }
                expect(refused, "refused: " + bad);
            }
        });

        check("report form: a blank agent, id or version is unknown; an empty note is sent empty; a long note is cut; text is form-encoded", () -> {
            eq("entry.181695022=Sexual+content&entry.2046970725=&entry.982561560=unknown&entry.105601369=unknown&entry.2115606247=unknown",
                ReportForm.body("Sexual content", null, null, " ", ""), "unknowns");
            String note = ReportForm.body("A bug or other feedback", "a&b=c \u00e9", "pi", "j1", "v").split("&")[1];
            eq("entry.2046970725=a%26b%3Dc+%C3%A9", note, "a note cannot add a field");
            StringBuilder lng = new StringBuilder();
            for (int i = 0; i < ReportForm.NOTE_LIMIT + 50; i++) lng.append('x');
            String cut = ReportForm.body("A bug or other feedback", lng.toString(), "pi", "j1", "v").split("&")[1];
            eq("entry.2046970725=".length() + ReportForm.NOTE_LIMIT, cut.length(), "note cut at the limit");
            eq("1.2 (34)", ReportForm.version("1.2", 34), "name and code");
            eq("unknown", ReportForm.version(null, 0), "neither");
            eq("1.2", ReportForm.version("1.2", 0), "name only");
            eq("unknown (34)", ReportForm.version(" ", 34), "code only");
        });

        check("report form: send posts the body form-encoded and is true only on 200 (a local test server, never the real form)", () -> {
            String body = ReportForm.body("A bug or other feedback", "TEST", "codex", "sess-9", "1 (1)");
            for (int status : new int[] {200, 302, 400, 500}) {
                try (java.net.ServerSocket server = new java.net.ServerSocket(0, 1, java.net.InetAddress.getLoopbackAddress())) {
                    final String[] got = new String[2];
                    final int answer = status;
                    Thread serve = new Thread(() -> {
                        try (java.net.Socket client = server.accept()) {
                            java.io.InputStream in = client.getInputStream();
                            StringBuilder head = new StringBuilder();
                            while (!head.toString().endsWith("\r\n\r\n")) { int c = in.read(); if (c < 0) break; head.append((char) c); }
                            int length = 0;
                            for (String line : head.toString().split("\r\n")) if (line.toLowerCase(java.util.Locale.ROOT).startsWith("content-length:")) length = Integer.parseInt(line.substring(15).trim());
                            byte[] sent = new byte[length];
                            for (int read = 0; read < length; ) { int n = in.read(sent, read, length - read); if (n < 0) break; read += n; }
                            got[0] = head.toString(); got[1] = new String(sent, StandardCharsets.UTF_8);
                            client.getOutputStream().write(("HTTP/1.1 " + answer + " X\r\nContent-Length: 0\r\nLocation: http://127.0.0.1:1/\r\nConnection: close\r\n\r\n").getBytes(StandardCharsets.UTF_8));
                        } catch (java.io.IOException ignored) { }
                    });
                    serve.start();
                    boolean ok = ReportForm.send("http://127.0.0.1:" + server.getLocalPort() + "/formResponse", body, 2000, 2000);
                    serve.join(5000);
                    eq(status == 200, ok, "status " + status);
                    expect(got[0] != null && got[0].startsWith("POST /formResponse "), "a POST: " + got[0]);
                    expect(got[0].toLowerCase(java.util.Locale.ROOT).contains("content-type: application/x-www-form-urlencoded"), "form-encoded: " + got[0]);
                    eq(body, got[1], "the body as built, nothing added");
                }
            }
            int closed;
            try (java.net.ServerSocket gone = new java.net.ServerSocket(0, 1, java.net.InetAddress.getLoopbackAddress())) { closed = gone.getLocalPort(); }
            boolean thrown = false;
            try { ReportForm.send("http://127.0.0.1:" + closed + "/formResponse", body, 2000, 2000); } catch (java.io.IOException offline) { thrown = true; }
            expect(thrown, "nothing listening: an IOException (the sheet offers the email draft)");
        });

        // --- the delete dialog, wording and the import fence (round 3, CLIENT-01, 02, 03) ----------------------------------------------

        check("delete: the agent's own copy is asked for only when the user was shown the choice and left it ticked; an unshown, failed or unknown capability keeps it (CLIENT-01)", () -> {
            expect(!AcpLink.keepHarnessCopy(true, true), "offered and ticked: delete the agent's copy");
            expect(AcpLink.keepHarnessCopy(true, false), "offered and unticked: keep");
            expect(AcpLink.keepHarnessCopy(false, true), "never offered (confirmed before the lookup finished, or it failed): keep, whatever the hidden box says");
            expect(AcpLink.keepHarnessCopy(false, false), "never offered, unticked: keep");
        });

        check("delete outcome: an agent that archives is never reported as erased; the fate of the agent's copy is a fact, not a phrase (CLIENT-02)", () -> {
            eq(AcpWording.CopyFate.ARCHIVED, AcpWording.copyFate("codex", "deleted"), "Codex archives what the host calls deleted");
            eq(AcpWording.CopyFate.ERASED, AcpWording.copyFate("claude", "deleted"), "another agent erases");
            eq(AcpWording.CopyFate.KEPT, AcpWording.copyFate("codex", "kept"), "kept");
            eq(AcpWording.CopyFate.UNSUPPORTED, AcpWording.copyFate("claude", "unsupported"), "unsupported");
            eq(AcpWording.CopyFate.NONE, AcpWording.copyFate("codex", "none"), "none");
            eq(AcpWording.CopyFate.NONE, AcpWording.copyFate("claude", "something new"), "an unknown answer is not claimed as anything");
            eq("Mistral says your Vibe allowance is used up.", AcpWording.agentError("API error occurred: Status 402. Body: {\"message\":\"Vibe budget exhausted.\",\"type\":\"billing_vibe_budget_exhausted\"}"), "Mistral's 402");
            eq("The agent stopped with an error.", AcpWording.agentError("something odd {\"x\":1}"), "unknown error: a short generic line");
            expect(AcpWording.agentError("Status 429 Too Many Requests").contains("limit"), "429");
            expect(AcpWording.agentError("You've hit your usage limit").contains("usage limit"), "usage limit");
            eq(AcpWording.agentError("x"), AcpWording.note("turn_error", "x", "", null), "the note uses the sentence");
            expect(!AcpWording.note("turn_error", "{\"raw\":1}", "", null).contains("{"), "no raw JSON in the line");
            expect(AcpWording.archives("codex") && !AcpWording.archives("claude"), "who archives");
            java.util.Set<String> told = new java.util.HashSet<>();
            for (String copy : new String[] {"deleted", "kept", "unsupported", "none"}) told.add(AcpWording.deleteResult("claude", copy, "", false, null));
            eq(4, told.size(), "each fate has its own result text");
            expect(!AcpWording.deleteResult("codex", "deleted", "", false, null).equals(AcpWording.deleteResult("claude", "deleted", "", false, null)), "archived and erased are told apart");
            expect(!AcpWording.deleteAlso("codex", null).equals(AcpWording.deleteAlso("claude", null)), "so is the question");
            expect(!AcpWording.deleteExplainAll("codex", null).equals(AcpWording.deleteExplainAll("claude", null)), "and the explanation");
            expect(!AcpWording.deleteResult("claude", "kept", "", true, null).equals(AcpWording.deleteResult("claude", "kept", "", false, null)), "a copy kept as asked is told apart from one the host kept");
            for (String device : new String[] {"Tablet", null}) { // the home device is named by its own name, else "your spare phone or tablet", never "the device" or "this device"
                String home = device == null ? Wording.SPARE_DEVICE : device;
                String shown = String.join("\n", AcpWording.sending(device), AcpWording.gaveUp(device), AcpWording.deleteSession(device), AcpWording.deleteTitle(device), AcpWording.deleteExplain(device),
                    AcpWording.deleteExplainAll("codex", device), AcpWording.deleteAlso("codex", device), AcpWording.deleteResult("codex", "deleted", "", false, device), AcpWording.droppedWhy("host_restarted", device),
                    AcpWording.stopReason("host_restarted", device), AcpWording.note("host_restarted", "", "", device), AcpWording.reconnecting(3, device), AcpWording.signInNeeded("Codex", true, device),
                    AcpWording.signInNeeded("Codex", false, device), AcpWording.reason(AcpBoard.Reason.DEVICE_RESTARTED, "", "", device), AcpWording.stateLine("queued", "Codex", "device_busy", "", device),
                    AcpWording.groupsExplained(device), AcpWording.noAcpOnDevice(device), AcpWording.backendProblem(false, device), AcpWording.vmNotSetUp(device), AcpWording.pendingOtherDevice(device),
                    AcpWording.pendingMove(device), AcpWording.filesLoading(device), AcpWording.filesFailed(device), AcpWording.sessionGone(device), AcpWording.importSlow(device), AcpWording.uploadFailed(device));
                expect(shown.contains(home), "the home device is named: " + home);
                expect(!shown.toLowerCase(java.util.Locale.ROOT).contains("the device") && !shown.toLowerCase(java.util.Locale.ROOT).contains("this device"), "no bare 'the device' or 'this device' for " + home);
            }
        });

        check("import entry on the board: it shows only for a count of one or more; no count, zero, null (nothing known yet), a bad number or an older host's refusal hide it (R2-34, owner 13 November 2026)", () -> {
            AcpImportCount none = new AcpImportCount();
            expect(!none.show() && none.count() == 0 && !none.more(), "nothing asked: hidden");
            none.add(null);
            none.add(AcpValues.object());
            none.add(AcpValues.object("count", null, "more", false, "harnesses", AcpValues.object(), "scanned_at", null));
            none.add(AcpValues.object("count", 0L, "more", false));
            expect(!none.show(), "an older host (no field), a host that has not looked (null) and zero hide the entry");
            for (Object bad : new Object[] {-3L, 2.5, "3", Boolean.TRUE, Double.NaN, AcpImportCount.LIMIT + 1}) {
                AcpImportCount odd = new AcpImportCount();
                odd.add(AcpValues.object("count", bad));
                expect(!odd.show(), "a count that is not a whole number from 1 to the limit adds nothing: " + bad);
            }
            AcpImportCount some = new AcpImportCount();
            some.add(AcpValues.object("count", 3L, "more", false));
            expect(some.show(), "three: shown");
            eq(3L, some.count(), "the count");
            expect(!some.more(), "no more behind it");
            some.add(AcpValues.object("count", 2.0, "more", true)); // the second backend: Linux mode
            eq(5L, some.count(), "both backends are summed");
            expect(some.more(), "one backend had more behind its count");
            some.add(AcpValues.object());
            eq(5L, some.count(), "a backend without the route adds nothing");
            eq("Found 3 earlier conversations on Pixel Tablet \u00b7 Bring them in", AcpWording.importFound(3, false, "Pixel Tablet"), "the line");
            eq("Found 1 earlier conversation on Pixel Tablet \u00b7 Bring it in", AcpWording.importFound(1, false, "Pixel Tablet"), "one");
            eq("Found at least 1000 earlier conversations on " + Wording.SPARE_DEVICE + " \u00b7 Bring them in", AcpWording.importFound(1000, true, null), "more than the host read, no device name");
        });

        check("import: an answer is used only for the backend and agent it was asked for, and an import opens on its own backend (CLIENT-03)", () -> {
            AcpImportSelection selection = new AcpImportSelection("app");
            expect(selection.selectHarness("codex") && !selection.selectHarness("codex"), "choosing the same agent is no change");
            AcpImportSelection.Ticket listing = selection.ticket();
            eq("app", listing.backend, "the ticket's backend"); eq("codex", listing.harness, "the ticket's agent");
            expect(selection.current(listing), "unchanged: its answer counts");
            expect(selection.selectBackend("vm"), "the user switches backend while the list is being fetched");
            expect(!selection.current(listing), "the page of the first backend is discarded");
            eq(null, selection.harness(), "and no agent is chosen on the new backend");
            eq("app", listing.backend, "an import started on the first backend still opens there");
            selection.selectHarness("omp");
            AcpImportSelection.Ticket other = selection.ticket();
            selection.selectHarness("pi");
            expect(!selection.current(other), "switching the agent also fences");
            expect(selection.current(selection.ticket()), "a new ticket is current");
        });

        // --- round 4: the pending create is bound to its device, the composer, image room (S5-01, S5-07, S5-11) -------------------------

        check("a pending create carries the device it was made for, survives a reload with it, and is for no other device; a record without a pin is for none (S5-01)", () -> {
            Memory store = new Memory();
            AcpRecords r = new AcpRecords(store);
            AcpRecords.PendingCreate made = new AcpRecords.PendingCreate("k-key-0123456789abcdef", "app", "omp", "t", "private words", "p-1", null, 1L, null, "pinA", "");
            expect(r.setPendingCreate(made), "saved");
            AcpRecords.PendingCreate back = new AcpRecords(store).pendingCreate();
            eq("pinA", back.pin, "the pin is kept");
            expect(back.isFor("pinA"), "for its device");
            expect(!back.isFor("pinB") && !back.isFor(null), "for no other device, and for none while unpaired");
            AcpRecords.PendingCreate legacy = new AcpRecords.PendingCreate("k-key-0123456789abcdef", "app", "omp", "t", "p", "p-1", null, 1L, null, null, "");
            expect(!legacy.isFor("pinA") && !legacy.isFor(null), "a record made before pins were kept is never sent without asking");
            AcpRecords.PendingCreate moved = back.movedTo("pinB", "k-new-0123456789abcdef", "p-2");
            eq("pinB", moved.pin, "moved to the new device");
            expect(!moved.key.equals(back.key) && !moved.promptId.equals(back.promptId), "with a new key and message id");
            eq("private words", moved.prompt, "the same words");
            AcpRecords.PendingCreate made2 = new AcpRecords.PendingCreate(back.key, "app", "omp", "t", "private words", "p-1", null, 1L, "0123456789abcdef", "pinA", "");
            eq(null, made2.movedTo("pinB", "k2", "p3"), "a session already made on the first device cannot be moved");
        });

        check("pairing with another device drops what the records say about the old device's sessions and keeps a waiting create for the user's decision (S5-01)", () -> {
            Memory store = new Memory();
            AcpRecords r = new AcpRecords(store);
            expect(!r.bindDevice("pinA"), "the first device: nothing to drop");
            r.seen("app/s1", 9); r.setTitle("app/s1", "Old title");
            AcpRecords.PendingCreate made = new AcpRecords.PendingCreate("k-key-0123456789abcdef", "app", "omp", "t", "words", "p-1", null, 1L, null, "pinA", "");
            r.setPendingCreate(made);
            expect(!r.bindDevice("pinA"), "the same device again changes nothing");
            eq(9L, new AcpRecords(store).get("app/s1").seen, "kept");
            expect(r.bindDevice("pinB"), "another device");
            eq(null, r.get("app/s1"), "its cursor is dropped: the id means nothing on the new device");
            eq("", r.title("app/s1"), "and its title");
            eq("pinA", r.pendingCreate().pin, "the pending create is kept, still for the first device");
            AcpRecords reloaded = new AcpRecords(store);
            eq(null, reloaded.get("app/s1"), "also on disk");
            expect(!reloaded.bindDevice("pinB"), "and the device is remembered");
            expect(!reloaded.pendingCreate().isFor("pinB"), "so a reopened New task asks instead of sending");
        });

        check("the composer is cleared after a send only if it still holds what was sent (S5-07)", () -> {
            eq("", AcpValues.draftAfterSend("  hello \n", "hello"), "unchanged: cleared");
            eq("hello and more", AcpValues.draftAfterSend("hello and more", "hello"), "edited while sending: kept");
            eq("next", AcpValues.draftAfterSend("next", "hello"), "replaced: kept");
            eq("", AcpValues.draftAfterSend("", "hello"), "emptied by the user: stays empty");
        });

        check("room for another picture is what the request has left after what is already in it, not a fresh share (S5-11)", () -> {
            long body = 8L << 20;
            long first = AcpImages.rawLeft(body, 0, 0);
            long second = AcpImages.rawLeft(body, first, 0);
            expect(first > 0, "the first picture has room");
            expect(second < AcpImages.OVERHEAD, "a first picture that took the room leaves none for a second: " + second);
            long total = AcpImages.base64Length(first) + AcpImages.base64Length(second) + AcpImages.OVERHEAD;
            expect(total <= body, "together they fit the request: " + total);
            eq(0L, AcpImages.rawLeft(body, 10L << 20, 0), "nothing left is zero, never negative");
            expect(AcpImages.rawLeft(body, 1000, 4000) < AcpImages.rawLeft(body, 1000, 0), "text takes room too");
            expect(AcpImages.rawLeft(body, 5L << 20, 0) < AcpImages.rawLeft(body, 1L << 20, 0), "and so do files already added");
        });


        // --- issue #118: New task's direct rule, empty sessions, links (R2-23, R2-27) ---------------------------------------------------------------

        check("new task: 'Last task N ago' words and cut-offs (issue #110)", () -> {
            eq("1 min ago", AcpLastTask.ago(60), "a minute");
            eq("59 min ago", AcpLastTask.ago(3599), "just under an hour");
            eq("1 h ago", AcpLastTask.ago(3600), "an hour");
            eq("23 h ago", AcpLastTask.ago(86399), "just under a day");
            eq("1 day ago", AcpLastTask.ago(86400), "a day");
            eq("13 days ago", AcpLastTask.ago(13 * 86400 + 5), "under two weeks stays in days");
            eq("2 weeks ago", AcpLastTask.ago(14 * 86400), "two weeks");
            eq("8 weeks ago", AcpLastTask.ago(59 * 86400), "under sixty days stays in weeks");
            eq("2 months ago", AcpLastTask.ago(60 * 86400), "sixty days");
            eq("1 min ago", AcpLastTask.ago(0), "never below a minute in words");
        });

        check("new task: which agents get a 'Last task' line, from the session list", () -> {
            double now = 1_000_000;
            List<Map<String, Object>> list = new ArrayList<>();
            list.add(o("id", "a", "harness", "codex", "last_turn", o("started", now - 7300, "ended", now - 7200)));
            list.add(o("id", "b", "harness", "codex", "last_turn", o("started", now - 90000, "ended", now - 89990)));
            list.add(o("id", "c", "harness", "claude", "last_turn", o("started", now - 20, "ended", now - 10)));
            list.add(o("id", "d", "harness", "pi")); // made empty by New task: no turn, not a task
            list.add(o("id", "e", "harness", "vibe", "turn", o("started", now - 3000))); // its first turn is running
            List<String> names = Arrays.asList("codex", "claude", "pi", "vibe", "agy");
            Map<String, Double> seen = AcpLastTask.newest(list);
            eq(now - 7200, seen.get("codex"), "the newest turn of the agent's sessions");
            eq(null, seen.get("pi"), "an empty session is not a task");
            Map<String, Double> none = new HashMap<>();
            Map<String, String> lines = AcpLastTask.lines(seen, none, false, now, names);
            eq("Last task 2 h ago", lines.get("codex"), "the newest turn, in words");
            eq(null, lines.get("claude"), "inside the last minute: nothing said");
            eq("No tasks yet", lines.get("pi"), "an empty session is not a task");
            eq("Last task 50 min ago", lines.get("vibe"), "a running first turn counts from when it started");
            eq("No tasks yet", lines.get("agy"), "an agent with no session");
            Map<String, String> full = AcpLastTask.lines(seen, none, true, now, names);
            eq(null, full.get("agy"), "a full list may hide older tasks: no claim");
            eq(null, full.get("pi"), "a full list may hide older tasks: no claim, for an empty-session agent too");
            eq("Last task 2 h ago", full.get("codex"), "but what the list shows stays");
            Map<String, Double> kept = new HashMap<>();
            kept.put("agy", now - 3 * 86400);
            kept.put("codex", now - 5 * 86400);
            kept.put("vibe", now - 60);
            Map<String, String> merged = AcpLastTask.lines(seen, kept, false, now, names);
            eq("Last task 3 days ago", merged.get("agy"), "its conversation was deleted: the time this phone kept, never 'No tasks yet'");
            eq("Last task 2 h ago", merged.get("codex"), "an older kept time never hides a newer listed one");
            eq("Last task 1 min ago", merged.get("vibe"), "a newer kept time wins over the listed one");
            eq("No tasks yet", AcpLastTask.lines(AcpLastTask.newest(new ArrayList<Map<String, Object>>()), none, false, now, names).get("codex"), "no sessions at all");
        });

        check("new task: exactly one agent listed opens it; a second one, confirmed, unsure or unprobed, keeps the list; a named agent opens if offered", () -> {
            List<Map<String, Object>> one = new ArrayList<>();
            one.add(o("name", "codex", "signed_in", Boolean.TRUE));
            one.add(o("name", "agy", "signed_in", null));
            eq(null, AcpPick.direct(one, null), "one confirmed plus Antigravity not sure (it never leaves 'unknown'): the list, so Antigravity can be started");
            List<Map<String, Object>> single = new ArrayList<>();
            single.add(o("name", "codex", "signed_in", Boolean.TRUE));
            eq("codex", AcpPick.direct(single, null), "exactly one listed: no list");
            List<Map<String, Object>> cold = new ArrayList<>(); // a cold probe cache: no capability fields; only sign-in status counts
            cold.add(o("name", "claude", "signed_in", Boolean.TRUE, "protocol_version", 1L));
            cold.add(o("name", "codex", "signed_in", Boolean.TRUE));
            eq(null, AcpPick.direct(cold, null), "an unprobed signed-in agent still counts");
            List<Map<String, Object>> two = new ArrayList<>(one);
            two.add(o("name", "claude", "signed_in", Boolean.TRUE));
            eq(null, AcpPick.direct(two, null), "two confirmed: the list");
            eq("claude", AcpPick.direct(two, "claude"), "Use this agent now: the named one");
            eq(null, AcpPick.direct(two, "vibe"), "a named agent the device does not offer: the list");
            List<Map<String, Object>> unsure = new ArrayList<>();
            unsure.add(o("name", "agy", "signed_in", null));
            eq("agy", AcpPick.direct(unsure, null), "the only agent listed, not confirmed");
            unsure.add(o("name", "pi", "signed_in", null));
            eq(null, AcpPick.direct(unsure, null), "two not confirmed: the list");
            eq(null, AcpPick.direct(new ArrayList<Map<String, Object>>(), null), "none: no direct");
        });

        check("empty sessions: kept across a reload, cleared by a message, dropped with the device; the sweep deletes only unused old ones", () -> {
            Memory store = new Memory();
            AcpRecords records = new AcpRecords(store);
            records.markBlank("app/aaaaaaaaaaaaaaaa", 1_000);
            records.markBlank("app/bbbbbbbbbbbbbbbb", 1_000);
            records.markBlank("app/cccccccccccccccc", 1_000);
            records.markBlank("app/dddddddddddddddd", 200_000);
            records.markBlank("app/eeeeeeeeeeeeeeee", 1_000);
            AcpRecords reloaded = new AcpRecords(store);
            expect(reloaded.isBlank("app/aaaaaaaaaaaaaaaa"), "kept on disk");
            final Map<String, Map<String, Object>> host = new HashMap<>();
            host.put("aaaaaaaaaaaaaaaa", o("state", "idle"));
            host.put("bbbbbbbbbbbbbbbb", o("state", "idle", "last_turn", o("stop_reason", "end_turn")));
            host.put("cccccccccccccccc", o("state", "running", "turn", o("started", 1.0)));
            host.put("dddddddddddddddd", o("state", "idle"));
            final List<String> deleted = new ArrayList<>();
            int count = AcpBlank.sweep(reloaded, 200_000, new AcpBlank.Host() {
                @Override public Map<String, Object> snapshot(String backend, String id) throws java.io.IOException {
                    if (id.startsWith("e")) throw new java.io.IOException("no answer");
                    return host.get(id);
                }

                @Override public void deleteIfEmpty(String backend, String id) { deleted.add(id); }
            });
            eq(1, count, "one deleted");
            eq(list("aaaaaaaaaaaaaaaa"), new ArrayList<Object>(deleted), "only the unused one older than the grace");
            expect(!reloaded.isBlank("app/aaaaaaaaaaaaaaaa"), "deleted: forgotten");
            expect(!reloaded.isBlank("app/bbbbbbbbbbbbbbbb") && !reloaded.isBlank("app/cccccccccccccccc"), "used: no longer empty, never deleted");
            expect(reloaded.isBlank("app/dddddddddddddddd"), "too young: its screen may be open");
            expect(reloaded.isBlank("app/eeeeeeeeeeeeeeee"), "no answer: kept for the next sweep");
            reloaded.clearBlank("app/dddddddddddddddd");
            expect(!reloaded.isBlank("app/dddddddddddddddd"), "a message clears it");
            reloaded.bindDevice("pin-1");
            reloaded.bindDevice("pin-2");
            expect(!reloaded.isBlank("app/eeeeeeeeeeeeeeee"), "another device: dropped");
            AcpRecords starting = new AcpRecords(new Memory());
            starting.markBlank("app/ffffffffffffffff", 1_000);
            eq(0, AcpBlank.sweep(starting, 200_000, new AcpBlank.Host() {
                @Override public Map<String, Object> snapshot(String backend, String id) { return o("state", "starting"); }

                @Override public void deleteIfEmpty(String backend, String id) { throw new AssertionError("a starting session is not deleted"); }
            }), "starting: nothing deleted");
            expect(starting.isBlank("app/ffffffffffffffff"), "a session still starting keeps its record for a later sweep");
            // The race (review round of PR #123): the snapshot said empty, then a message got in before the delete. The host answers 409 not_empty: the
            // session is kept and its blank record dropped, never counted as deleted.
            AcpRecords raced = new AcpRecords(new Memory());
            raced.markBlank("app/9999999999999999", 1_000);
            raced.markBlank("app/8888888888888888", 1_000);
            final List<String> asked = new ArrayList<>();
            eq(0, AcpBlank.sweep(raced, 200_000, new AcpBlank.Host() {
                @Override public Map<String, Object> snapshot(String backend, String id) { return o("state", "idle"); }

                @Override public void deleteIfEmpty(String backend, String id) throws java.io.IOException {
                    asked.add(id);
                    if (id.startsWith("9")) throw new AcpLink.Failure(409, "not_empty", "not empty", 0, null);
                    throw new AcpLink.Failure(409, "busy", "being deleted", 0, null);
                }
            }), "a message got in first: nothing deleted");
            eq(2, asked.size(), "both asked with the conditional delete");
            expect(!raced.isBlank("app/9999999999999999"), "not_empty: kept, no longer blank");
            expect(raced.isBlank("app/8888888888888888"), "another refusal (busy): the record stays for the next sweep");
            expect(AcpBlank.isNotEmpty(new AcpLink.Failure(409, "not_empty", "x", 0, null)) && !AcpBlank.isNotEmpty(new AcpLink.Failure(409, "busy", "x", 0, null)), "only 409 not_empty");
            expect(AcpBlank.unused(o("state", "parked")) && !AcpBlank.unused(o("state", "idle", "send_next", list(o("id", "x")))) && !AcpBlank.unused(o("state", "idle", "attention", "permission")), "unused: no turn, nothing queued or asked");
            expect(!AcpBlank.unused(o("state", "idle", "remote_control", o("used", Boolean.TRUE))) && AcpBlank.unused(o("state", "idle", "remote_control", o("used", Boolean.FALSE))), "a conversation that was written in, in the Claude app, is used");
        });

        check("links in an answer: web addresses open in the browser, a file of the work folder in Files, nothing else (D62)", () -> {
            eq(AcpLinks.Kind.WEB, AcpLinks.kind("https://example.com/a?b=1", "/w"), "https");
            eq(AcpLinks.Kind.WEB, AcpLinks.kind("http://example.com", "/w"), "http");
            eq(AcpLinks.Kind.WEB, AcpLinks.kind("HTTPS://Example.com/", "/w"), "any case");
            eq(AcpLinks.Kind.WORK_FILE, AcpLinks.kind("file:///w/out/report.md", "/w"), "a file of the work folder");
            eq(AcpLinks.Kind.NONE, AcpLinks.kind("file:///etc/passwd", "/w"), "a file outside it");
            eq(AcpLinks.Kind.NONE, AcpLinks.kind("javascript:alert(1)", "/w"), "a script");
            eq(AcpLinks.Kind.NONE, AcpLinks.kind("intent://x#Intent;end", "/w"), "an intent");
            eq(AcpLinks.Kind.NONE, AcpLinks.kind("https://", "/w"), "no host");
            eq(AcpLinks.Kind.NONE, AcpLinks.kind("https://exa mple.com", "/w"), "a space");
            eq(AcpLinks.Kind.NONE, AcpLinks.kind("notes.md", "/w"), "a bare name");
            eq(AcpLinks.Kind.NONE, AcpLinks.kind(null, "/w"), "nothing");
        });

        check("issue #118 wording: Finished not Done, the wait says what it waits for, deleting names the task, the commands list has its lines", () -> {
            eq("Finished", AcpWording.toolStatus("completed"), "tool status");
            expect(AcpWording.checkingAgents("Pixel Tablet").contains("Pixel Tablet") && AcpWording.checkingAgents(null).contains(Wording.SPARE_DEVICE), "the wait names the device");
            expect(AcpWording.deleteSession("Tablet").contains("task") && AcpWording.deleteExplain("Tablet").contains("model is not touched"), "delete names the task, not the model");
            eq("/review", AcpWording.commandLabel("review", "", ""), "a bare command");
            eq("Look\n(file)", AcpWording.commandDetail("Look", "file"), "description, then the hint");
        });

        check("paths (R4-07): a path of the app's storage is shown in the workspace's words, the real one kept; any other path is left alone", () -> {
            String app = "/data/user/0/com.vokativ.phoneagent.authlab/files/jobserver/acp/sessions/2842ef1762cf337f/work";
            String arrow = AcpPaths.ARROW;
            eq(AcpPaths.WORKSPACE + arrow + AcpPaths.THIS_TASK + arrow + "AGENTS.md", AcpPaths.describe(app + "/AGENTS.md", app, "2842ef1762cf337f"), "a file of this task");
            eq(AcpPaths.WORKSPACE + arrow + AcpPaths.THIS_TASK, AcpPaths.describe(app, app, "2842ef1762cf337f"), "the folder itself");
            eq(AcpPaths.WORKSPACE + arrow + AcpPaths.THIS_TASK + arrow + "src/main.c", AcpPaths.describe("file://" + app + "/src/main.c", app, ""), "a file: path, the folder known");
            eq(AcpPaths.WORKSPACE + arrow + AcpPaths.THIS_TASK + arrow + "a.md", AcpPaths.describe(app + "/a.md", "", "2842ef1762cf337f"), "the folder not known yet, the id is");
            eq(AcpPaths.WORKSPACE + arrow + AcpPaths.ANOTHER_TASK + arrow + "x.txt", AcpPaths.describe("/data/user/0/p.q/files/jobserver/acp/sessions/aaaa1111bbbb2222/work/x.txt", app, "2842ef1762cf337f"), "another task's file");
            eq(AcpPaths.WORKSPACE + arrow + AcpPaths.APP_FILES + arrow + "home/.pi/agent", AcpPaths.describe("/data/user/0/com.vokativ.phoneagent.authlab/files/home/.pi/agent", app, "x"), "anything else the app keeps");
            eq(AcpPaths.WORKSPACE + arrow + AcpPaths.THIS_TASK + arrow + "n.md", AcpPaths.describe("/var/agentd/acp-work/abc123/n.md", "/var/agentd/acp-work/abc123", "abc123"), "Linux mode keeps the folder elsewhere: the reported folder decides");
            eq(null, AcpPaths.describe("/usr/bin/sh", app, "x"), "a system path is not the app's");
            eq(null, AcpPaths.describe("/home/me/project/a.c", app, "x"), "a laptop path is not the app's");
            eq(null, AcpPaths.describe("/srv/w2/a.md", "/srv/w", "x"), "a folder that only starts with the same letters is another folder");
            eq(AcpPaths.WORKSPACE + arrow + AcpPaths.APP_FILES + arrow + "jobserver/acp/sessions/2842ef1762cf337f/work2/a.md", AcpPaths.describe(app + "2/a.md", app, "x"), "inside the app but not this folder: not this task's");
            eq("src/main.c", AcpPaths.inTask(app + "/src/main.c", app, "2842ef1762cf337f"), "short form: relative to this task's folder");
            eq(AcpPaths.THIS_TASK, AcpPaths.inTask(app, app, "2842ef1762cf337f"), "short form of the folder itself");
            eq("/usr/bin/sh", AcpPaths.inTask("/usr/bin/sh", app, "x"), "short form leaves other paths");
            eq(AcpPaths.WORKSPACE + arrow + AcpPaths.APP_FILES + arrow + "tmp/x", AcpPaths.inTask("/data/data/p.q/files/tmp/x", app, "x"), "short form of another app place is the full form");
        });

        check("paths (R4-07): found in running text with the real path kept; a sentence's final dot, brackets, a line number and a command stay outside", () -> {
            String app = "/data/user/0/com.vokativ.phoneagent.authlab/files/jobserver/acp/sessions/2842ef1762cf337f/work";
            String text = "Context\n- " + app + "/AGENTS.md\nSee (" + app + "/src/a.c:12), then " + app + ". Also /usr/bin/sh and file://" + app + "/b.md.";
            List<AcpPaths.Hit> hits = AcpPaths.find(text, app, "2842ef1762cf337f", true);
            eq(4, hits.size(), "four paths");
            eq(app + "/AGENTS.md", hits.get(0).real, "the real path is kept");
            eq(app + "/src/a.c", hits.get(1).real, "no bracket and no line number in the path");
            eq(app, hits.get(2).real, "no sentence dot in the path");
            eq(app + "/b.md", hits.get(3).real, "the scheme is not part of the real path");
            String rewritten = AcpPaths.rewrite(text, app, "2842ef1762cf337f", false);
            expect(!rewritten.contains("/data/user/0"), "nothing of the app's own path is left: " + rewritten);
            expect(rewritten.contains("(src/a.c:12)") && rewritten.contains("/usr/bin/sh") && rewritten.endsWith("b.md."), "line number, system path and the dot stay: " + rewritten);
            eq("nothing here", AcpPaths.rewrite("nothing here", app, "x", true), "no path, no change");
            eq("run /data/user/0/p.q/files/x", "run " + AcpPaths.find("run /data/user/0/p.q/files/x", "", "", true).get(0).real, "found without a known folder");
            expect(AcpPaths.find("", app, "x", true).isEmpty() && AcpPaths.find("a/b/c", app, "x", true).isEmpty(), "empty and relative text have none");
            // a Linux-mode folder is found by the reported folder, whatever the layout
            eq(1, AcpPaths.find("wrote /var/agentd/acp-work/abc123/n.md ok", "/var/agentd/acp-work/abc123", "abc123", false).size(), "reported folder");
            // backlog §56: agy's parent-traversal relative path becomes fib.py, never ..fib.py, and non-app relative paths stay untouched
            String arrow = AcpPaths.ARROW;
            String agyRel = "../../../../../../../../user/0/com.vulcanusholdings.phoneisenough/files/jobserver/acp/sessions/2842ef1762cf337f/work/fib.py";
            eq("fib.py", AcpPaths.inTask(agyRel, app, "2842ef1762cf337f"), "agy relative path short form");
            eq(AcpPaths.WORKSPACE + arrow + AcpPaths.THIS_TASK + arrow + "fib.py", AcpPaths.describe(agyRel, app, "2842ef1762cf337f"), "agy relative path full form");
            eq("File fib.py", AcpPaths.rewrite("File " + agyRel, app, "2842ef1762cf337f", false), "agy tool title rewritten without .. prefix");
            eq("Edit, Finished: File fib.py. Show details.", AcpWording.toolFoldDescription(false, AcpWording.toolSummary("Edit", "Finished", AcpPaths.rewrite("File " + agyRel, app, "2842ef1762cf337f", false))), "spoken tool description hides raw relative path");
            eq("Change to fib.py: 2 lines added, 1 removed", AcpWording.diffSummary(AcpPaths.inTask(agyRel, app, "2842ef1762cf337f"), 2, 1), "spoken diff description hides raw relative path");
            eq("fib.py", AcpPaths.rewrite("../sessions/2842ef1762cf337f/work/fib.py", "", "2842ef1762cf337f", false), "single ../ sessions path");
            eq(AcpPaths.WORKSPACE + arrow + AcpPaths.APP_FILES + arrow + "tmp/x", AcpPaths.describe("../../user/0/com.vulcanusholdings.phoneisenough/files/tmp/x", app, "2842ef1762cf337f"), "relative ../user app files path");
            eq("../foo/bar.txt", AcpPaths.rewrite("../foo/bar.txt", app, "2842ef1762cf337f", false), "ordinary relative path unchanged");
            eq(null, AcpPaths.describe("../../other/file.py", app, "2842ef1762cf337f"), "ordinary traversal outside app unchanged");
            eq("../user/0/com.example/files_backup/report.txt", AcpPaths.rewrite("../user/0/com.example/files_backup/report.txt", app, "2842ef1762cf337f", false), "files_backup look-alike left intact");
            eq("Read ../user/0/com.example/files_backup/report.txt now", AcpPaths.rewrite("Read ../user/0/com.example/files_backup/report.txt now", app, "2842ef1762cf337f", false), "embedded files_backup look-alike left intact");
            eq("../user/0/com.example/files.bak/report.txt", AcpPaths.rewrite("../user/0/com.example/files.bak/report.txt", app, "2842ef1762cf337f", false), "files.bak look-alike left intact");
            eq("See " + AcpPaths.WORKSPACE + arrow + AcpPaths.APP_FILES + ".", AcpPaths.rewrite("See ../user/0/com.example/files.", app, "2842ef1762cf337f", true), "sentence dot after files still matches");
        });

        check("thinking (R4-13): the level option of each agent is found by its category or by the suite's words; model, mode, booleans and one-level options are not", () -> {
            // as each agent sent it on session/new (docs/ACP.md 13.1, 13.7): agy and Pi thought_level, OMP and Vibe thinking, Codex reasoning_effort, Claude effort
            String levels = "[{'value':'low','name':'Low'},{'value':'medium','name':'Medium'},{'value':'high','name':'High'}]";
            AcpThinking agy = AcpThinking.of(opts(j("{'id':'model','name':'Model','category':'model','type':'select','currentValue':'a','options':[{'value':'a','name':'A'},{'value':'b','name':'B'}]}"),
                j("{'id':'thought_level','name':'Thinking Level','category':'thought_level','type':'select','currentValue':'medium','options':" + levels + "}")));
            expect(agy != null, "agy has a level control");
            eq("thought_level", agy.optionId, "id sent back");
            eq(3, agy.levels.size(), "three levels in the agent's order");
            eq(1, agy.current, "current is the middle one");
            eq(1, agy.position(), "the slider sits on it");
            eq("High", agy.name(2), "level name");
            eq("high", agy.value(2), "level value");
            expect(agy.changes(2) && !agy.changes(1) && !agy.changes(-1) && !agy.changes(3), "only another level in range changes it");
            for (String id : new String[] {"thinking", "reasoning_effort", "effort"}) {
                AcpThinking other = AcpThinking.of(opts(j("{'id':'" + id + "','name':'Level','type':'select','currentValue':'high','options':" + levels + "}")));
                expect(other != null && other.optionId.equals(id) && other.current == 2, id + " is a level without a category");
            }
            expect(AcpThinking.of(opts(j("{'id':'model','name':'Reasoning model','category':'model','type':'select','currentValue':'a','options':" + levels + "}"))) == null, "a model is never a level, whatever its name says");
            expect(AcpThinking.of(opts(j("{'id':'mode','name':'Thinking mode','category':'mode','type':'select','currentValue':'low','options':" + levels + "}"))) == null, "a mode is never a level");
            expect(AcpThinking.of(opts(j("{'id':'thinking','name':'Thinking','type':'boolean','currentValue':true}"))) == null, "a switch has no levels");
            expect(AcpThinking.of(opts(j("{'id':'effort','name':'Effort','type':'select','currentValue':'low','options':[{'value':'low','name':'Low'}]}"))) == null, "one level is nothing to choose");
            expect(AcpThinking.of(new ArrayList<Map<String, Object>>()) == null && AcpThinking.of(null) == null, "no options, no control");
            expect(AcpThinking.of(opts(j("{'id':'temperature','name':'Creativity','type':'select','currentValue':'a','options':" + levels + "}"))) == null, "an unrelated option is not a level");
            AcpThinking unset = AcpThinking.of(opts(j("{'id':'effort','name':'Effort','type':'select','currentValue':'','options':" + levels + "}")));
            expect(unset != null && unset.current == -1 && unset.position() == 1 && unset.changes(0), "no level set yet: the slider waits in the middle and any tap is a change");
        });

        check("thinking (R6-22, R6-26): the agent's Default is kept apart from the stops; the stops get plain short names; Default plus one level is nothing to choose", () -> {
            // Claude Code's effort as it sent it on 20 November 2026: default, low, medium, high, xhigh, max
            String claude = "{'id':'effort','name':'Effort','category':'thought_level','type':'select','currentValue':'%s','options':[{'value':'default','name':'Default'},"
                + "{'value':'low','name':'Low'},{'value':'medium','name':'Medium'},{'value':'high','name':'High'},{'value':'xhigh','name':'Xhigh'},{'value':'max','name':'Max'}]}";
            AcpThinking byDefault = AcpThinking.of(opts(j(String.format(claude, "default"))));
            expect(byDefault != null && byDefault.auto != null && "default".equals(byDefault.auto.value), "the Default entry is found");
            eq(5, byDefault.levels.size(), "the scale has the five real stops, not Default");
            expect(byDefault.isAuto && byDefault.current == -1, "Default in force: no stop is current");
            eq("Extra high", byDefault.longName(3), "xhigh is said as a person says it");
            eq("X-high", byDefault.shortName(3, true), "and short under its stop");
            eq("xhigh", byDefault.value(3), "the agent's own value is what is sent");
            AcpThinking high = AcpThinking.of(opts(j(String.format(claude, "high"))));
            expect(!high.isAuto && high.current == 2, "a chosen stop is current, Default is not");
            expect(high.fraction(0) == 0 && high.fraction(4) == 1 && high.fraction(2) == 0.5, "the colour ramp runs from the first stop to the last");
            // Pi's names repeat the label: "Thinking: low"
            AcpThinking pi = AcpThinking.of(opts(j("{'id':'thought_level','name':'Thinking','category':'thought_level','type':'select','currentValue':'medium','options':["
                + "{'value':'off','name':'Thinking: off'},{'value':'low','name':'Thinking: low'},{'value':'medium','name':'Thinking: medium'},{'value':'high','name':'Thinking: high'}]}")));
            eq("Low", pi.longName(1), "the shared prefix is taken off and the word capitalised");
            eq("Med", pi.shortName(2, true), "Medium is short where six stops share a phone's width");
            expect(pi.auto == null && !pi.isAuto, "Pi has no Default");
            // Vibe: off and high, two stops
            AcpThinking vibe = AcpThinking.of(opts(j("{'id':'thinking','name':'Thinking','category':'thought_level','type':'select','currentValue':'high','options':[{'value':'off','name':'Off'},{'value':'high','name':'High'}]}")));
            expect(vibe != null && vibe.levels.size() == 2 && vibe.current == 1, "two stops are a choice");
            expect(!vibe.explain().equals(high.explain()), "two stops get their own line");
            expect(AcpThinking.of(opts(j("{'id':'effort','name':'Effort','type':'select','currentValue':'default','options':[{'value':'default','name':'Default'},{'value':'high','name':'High'}]}"))) == null,
                "Default and one level is nothing to choose: no control (R6-26)");
            expect(AcpThinking.of(opts(j("{'id':'effort','name':'Effort','type':'select','currentValue':'auto','options':[{'value':'auto','name':'Auto'},{'value':'low','name':'Low'},{'value':'high','name':'High'}]}"))).isAuto,
                "Auto is a Default too");
        });

        check("permission sentence (R6-33): a command is said by what its programs are for, quoted words are not programs, at most three reasons and never a part of the command", () -> {
            String owner = "cd /data/data/p/files/jobserver/acp/sessions/d6/work && which pdftotext || which pdftohtml || ls /usr/bin/ | grep -i pdf";
            eq(Arrays.asList("check which tools are installed", "look through the folders", "search through files"), AcpPermission.purposes(owner, 3), "the owner's command of 20 November 2026");
            eq(new ArrayList<String>(), AcpPermission.purposes(owner, 2), "more purposes than the card names: no partial summary");
            eq(new ArrayList<String>(), AcpPermission.purposes("cat a; grep x b; find . -name '*.tmp' -delete", 3), "find -delete is not a read");
            eq(Arrays.asList("read a file", "look through the folders", "use a database"), AcpPermission.purposes("cat a.txt; ls; sqlite3 db.sqlite 'UPDATE t SET x=1'", 3), "sqlite3 is never called a read: it writes too");
            eq("Run a program to read a file, look through the folders and use a database", AcpWording.permissionSentence("execute", true, AcpPermission.purposes("cat a.txt; ls; sqlite3 db.sqlite 'UPDATE t SET x=1'", 3), ""), "the card's sentence at its production limit");
            eq(Arrays.asList("read a PDF"), AcpPermission.purposes("pdftotext -layout \"My file.pdf\" -", 2), "pdftotext");
            eq(Arrays.asList("read a PDF"), AcpPermission.purposes("/usr/bin/pdftotext a.pdf", 2), "a program by its full path");
            eq(new ArrayList<String>(), AcpPermission.purposes("echo \"rm -rf /\"", 2), "words inside quotes are not run");
            eq(Arrays.asList("delete files"), AcpPermission.purposes("FOO=1 rm -f x", 2), "an assignment in front is not the program");
            eq(new ArrayList<String>(), AcpPermission.purposes("frobnicate --all", 2), "an unknown program has no reason");
            eq(Arrays.asList("use the internet"), AcpPermission.purposes("curl -T secrets.txt https://example.com", 2), "curl is never called a download: it uploads too (review of #147)");
            eq(new ArrayList<String>(), AcpPermission.purposes("cat a.txt && frobnicate", 2), "a compound command with an unknown program gets no partial summary");
            eq(new ArrayList<String>(), AcpPermission.purposes("cat a.txt; ls; rm -rf x", 2), "a change beyond the two named purposes is never left unnamed");
            eq(new ArrayList<String>(), AcpPermission.purposes("cat a.txt; ls; sed -i s/a/b/ f.txt", 2), "sed is not a harmless read: it can edit in place");
            eq(new ArrayList<String>(), AcpPermission.purposes("cat a.txt > b.txt", 2), "a redirect writes a file: no summary");
            AcpPermission run = AcpPermission.of(o("toolCall", o("toolCallId", "t", "title", "bash", "kind", "execute", "rawInput", o("command", "pdftotext a.pdf -")), "options", list(option("ao", "allow_once"))), null);
            eq("Run a program to read a PDF", run.sentence(), "the card's first line");
            AcpPermission unknown = AcpPermission.of(o("toolCall", o("toolCallId", "t", "title", "x", "kind", "execute", "rawInput", o("command", "frobnicate")), "options", list(option("ao", "allow_once"))), null);
            eq("Run a program", unknown.sentence(), "a program the app does not know: no guess");
            AcpPermission read = AcpPermission.of(o("toolCall", o("toolCallId", "t", "title", "Read notes", "kind", "read", "locations", list(o("path", "/w/docs/notes.md")))), null);
            eq("Read notes.md", read.sentence(), "a file is named by its own name, never its folder");
        });

        check("permission buttons (R6-34): one set of words by kind, never the agent's 'file' for a command; a session-long 'always' says so; an unknown kind keeps the agent's name", () -> {
            AcpPermission p = AcpPermission.of(o("options", list(o("optionId", "allow_once", "name", "Allow once", "kind", "allow_once"), o("optionId", "reject_once", "name", "Deny", "kind", "reject_once"),
                o("optionId", "allow_session", "name", "Allow this file only for the session", "kind", "allow_always"), o("optionId", "allow_always", "name", "Always allow this file", "kind", "allow_always"),
                o("optionId", "x", "name", "Something new", "kind", "zzz"))), null);
            eq("Allow this once", p.options.get(0).label(), "allow once");
            eq("Don't allow", p.options.get(1).label(), "reject once");
            eq("Allow until the task ends", p.options.get(2).label(), "the session-long one");
            eq("Always allow this", p.options.get(3).label(), "always");
            eq("Something new", p.options.get(4).label(), "unknown kind: the agent's words");
            for (AcpPermission.Option option : p.options) expect(!option.label().toLowerCase(java.util.Locale.ROOT).contains("file"), "no 'file' on a button: " + option.label());
            expect(AcpWording.optionDescription(p.options.get(2)).contains("Allow this file only for the session"), "a screen reader still hears the agent's own words");
        });

        check("approval records (owner, 27 November 2026): the folded line says what happened in a few words, by the option's kind, and never holds the command", () -> {
            AcpPermission p = AcpPermission.of(o("options", list(o("optionId", "ao", "name", "Allow once", "kind", "allow_once"), o("optionId", "ro", "name", "Deny", "kind", "reject_once"),
                o("optionId", "as", "name", "Allow this file only for the session", "kind", "allow_always"), o("optionId", "aa", "name", "Always allow this file", "kind", "allow_always"),
                o("optionId", "ra", "name", "Never", "kind", "reject_always"), o("optionId", "x", "name", "Something new", "kind", "zzz"))), null);
            String[] want = {"Allowed once", "Denied", "Allowed until the task ends", "Always allowed", "Never allowed", "You chose \u201cSomething new\u201d"};
            for (int i = 0; i < want.length; i++) {
                eq(want[i], AcpWording.permissionDone(p.options.get(i)), "the done line of option " + i);
                eq(want[i], AcpWording.requestHead(true, "answered", true, p.options.get(i).label(), p.options.get(i)), "the head of a request this phone answered: option " + i);
                expect(!want[i].contains("\n") && want[i].length() < 40, "the folded line is short: " + want[i]);
            }
            eq("Cancelled", AcpWording.requestHead(true, "answered", true, "cancelled", p.options.get(0)), "cancelled wins over the option");
            eq("Answered on another phone", AcpWording.requestHead(true, "answered", false, "ao", p.options.get(0)), "another phone's answer");
            eq("Answered elsewhere", AcpWording.requestHead(true, "gone", false, "", null), "gone");
            eq("Nobody answered in time, so it was cancelled", AcpWording.requestHead(true, "expired", true, "", null), "expired");
            eq("The agent quit before it was answered", AcpWording.requestHead(true, "lost", true, "", null), "lost");
            eq("You declined", AcpWording.requestHead(false, "answered", true, "decline", null), "a declined question");
            eq("You answered", AcpWording.requestHead(false, "answered", true, "accept", null), "an answered question");
            eq("You chose \u201cx\u201d", AcpWording.requestHead(true, "answered", true, "x", null), "an outcome that is no known option");
            eq("Allowed once: cd a\nls", AcpWording.requestRecord(true, "answered", true, "cd a\nls", "Allow this once", p.options.get(0)), "the whole record, head then subject");
            eq("Allowed once: a permission", AcpWording.requestRecord(true, "answered", true, "", "Allow this once", p.options.get(0)), "no subject said");
        });

        check("the last turn's tokens (owner, 27 November 2026) read as before, for the Options row", () -> {
            eq("Last turn: 5.8k in, 657 out, 28.0k from cache", AcpWording.turnUsage(AcpUsage.turn(AcpKit.j("{'inputTokens':5800,'outputTokens':657,'totalTokens':6457,'cachedReadTokens':28000}"))), "the owner's example");
        });

        check("Vibe mode (owner, 21 November 2026; updated for Vibe 3.2.9): wide permission overrides accept-edits, the switch goes to ask and back, legacy sandboxed and auto-approve stay wide and switch to ask, auto-approve is never offered", () -> {
            List<AcpModes.Choice> vibe = AcpModes.modes(AcpValues.maps(list(o("id", "ask", "name", "Ask", "description", "Ask before every tool call"),
                o("id", "accept-edits", "name", "Work in this task", "description", "Runs tools without asking; refuses anything outside the task folder"),
                o("id", "smart-approve", "name", "Smart Approve", "description", "Classifies each tool call and auto-runs safe ones"),
                o("id", "auto-approve", "name", "Auto approve", "description", "Auto-approves all tool executions"))));
            expect(AcpVibeMode.isWide("auto-approve", vibe) && AcpVibeMode.isWide("accept-edits", vibe) && AcpVibeMode.isWide("sandboxed", vibe), "auto-approve, accept-edits, and legacy sandboxed are wide");
            expect(!AcpVibeMode.isWide("ask", vibe) && !AcpVibeMode.isWide("smart-approve", vibe), "ask and smart-approve ask (some or all)");
            eq("ask", AcpVibeMode.other("accept-edits", vibe), "from wide permission to asking");
            eq("ask", AcpVibeMode.other("sandboxed", vibe), "legacy sandboxed also goes to asking");
            eq("ask", AcpVibeMode.other("auto-approve", vibe), "an old auto-approve task also goes to asking");
            eq("accept-edits", AcpVibeMode.other("ask", vibe), "and back to the bounded mode, never to auto-approve");
            eq("accept-edits", AcpVibeMode.other("smart-approve", vibe), "smart-approve switches to wide permission");
            List<AcpModes.Choice> plan = AcpModes.modes(AcpValues.maps(list(o("id", "plan", "name", "Plan"))));
            eq(null, AcpVibeMode.other("plan", plan), "nothing to switch to: no switch");
            expect(AcpVibeMode.applies("vibe") && !AcpVibeMode.applies("claude") && !AcpVibeMode.applies("codex"), "only Mistral Vibe");
            expect(AcpVibeMode.hidden("vibe", "auto-approve") && !AcpVibeMode.hidden("vibe", "accept-edits") && !AcpVibeMode.hidden("vibe", "ask")
                && !AcpVibeMode.hidden("claude", "auto-approve"), "the pickers never offer Vibe's auto-approve; other agents keep their own modes");
            expect(!AcpWording.VIBE_WIDE.toLowerCase(java.util.Locale.ROOT).contains("without asking") && !AcpWording.VIBE_NOTE_WIDE.toLowerCase(java.util.Locale.ROOT).contains("without asking"), "no 'works without asking' (owner, 21 November 2026)");
        });

        check("photos (R4-12): the photo button follows the agent's own promptCapabilities.image, never its name", () -> {
            eq(AcpPhotos.State.YES, AcpPhotos.of(j("{'harness':'anything','acp':{'agent_capabilities':{'promptCapabilities':{'image':true}}}}")), "image true");
            eq(AcpPhotos.State.NO, AcpPhotos.of(j("{'harness':'agy','acp':{'agent_capabilities':{'promptCapabilities':{'image':false}}}}")), "image false");
            eq(AcpPhotos.State.NO, AcpPhotos.of(j("{'harness':'agy','acp':{'agent_capabilities':{'promptCapabilities':{}}}}")), "capabilities given, no image: the agent takes none");
            eq(AcpPhotos.State.NO, AcpPhotos.of(j("{'acp':{'agent_capabilities':{'loadSession':true}}}")), "capabilities without prompt capabilities");
            eq(AcpPhotos.State.UNKNOWN, AcpPhotos.of(j("{'harness':'agy','acp':{}}")), "the agent has not said yet");
            eq(AcpPhotos.State.UNKNOWN, AcpPhotos.of(new LinkedHashMap<String, Object>()), "an empty snapshot says nothing");
            eq(AcpPhotos.State.YES, AcpPhotos.of(j("{'harness':'agy','acp':{'agent_capabilities':{'promptCapabilities':{'image':true}}}}")), "the same agent with image support gets a working button");
        });

        check("turn footer (R4-17): a normal end and a stop get a line with the length of the turn; an error or an unknown reason gets none; lengths read as a person says them", () -> {
            expect(AcpWording.turnFooter("end_turn", 12) != null && AcpWording.turnFooter("cancelled", 3) != null, "end_turn and cancelled");
            expect(AcpWording.turnFooter("refusal", 3) == null && AcpWording.turnFooter("error", 3) == null && AcpWording.turnFooter("", 3) == null && AcpWording.turnFooter("max_tokens", 3) == null, "the others have notes of their own");
            expect(AcpWording.turnFooter("end_turn", 12).contains("12 s"), "seconds");
            expect(AcpWording.turnFooter("end_turn", -1) != null && !AcpWording.turnFooter("end_turn", -1).contains(" s"), "no length known: the word alone");
            eq("12 s", AcpWording.duration(12.2), "12 s");
            eq("under 1 s", AcpWording.duration(0.4), "under a second");
            eq("1 min", AcpWording.duration(60), "a minute");
            eq("1 min 5 s", AcpWording.duration(65.4), "a minute and seconds");
            eq("1 h 2 min", AcpWording.duration(3725), "an hour and minutes");
            eq("2 h", AcpWording.duration(7200), "whole hours");
        });

        check("ultra-calm wording (D94): subtitle, resting banner, resting hint and model sheet labels format cleanly", () -> {
            eq("Claude Code", AcpWording.headerSubtitle("Claude Code", "", false), "no model yet");
            eq("Claude Code \u00b7 Haiku 5.5", AcpWording.headerSubtitle("Claude Code", "Haiku 5.5", false), "agent and model");
            eq("Claude Code \u00b7 Linux mode \u00b7 Sonnet 5.5", AcpWording.headerSubtitle("Claude Code", "Sonnet 5.5", true), "linux mode and model");
            eq("Resting \u00b7 Next message wakes Claude Code up", AcpWording.restingBanner("Claude Code", "", ""), "resting without model");
            eq("Resting \u00b7 Next message wakes Claude Code on Sonnet 5.5 (Med)", AcpWording.restingBanner("Claude Code", "Sonnet 5.5", "Med"), "resting with model and effort");
            eq("Reply to wake with Sonnet 5.5\u2026", AcpWording.restingHint("Sonnet 5.5"), "resting hint");
            eq("Claude Code \u00b7 Model", AcpWording.modelSheetTitle("Claude Code"), "model sheet title");
            eq("Use Sonnet 5.5 as default for new Claude Code tasks", AcpWording.modelDefaultToggle("Sonnet 5.5", "Claude Code"), "model default toggle");
        });

        finish();
    }
}
