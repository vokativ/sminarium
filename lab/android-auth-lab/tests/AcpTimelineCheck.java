package com.vokativ.phoneagent.authlab;

import java.util.ArrayList;
import java.util.HashSet;
import java.util.List;
import java.util.Map;
import java.util.Set;

/**
 * The session timeline of the client (src/AcpTimeline.java, docs/ACP.md section 5) on the workstation: how events merge into items, that a
 * repeat changes nothing, that the transcript and the raw events give one view, plans, requests and their reconciliation with a snapshot,
 * older pages in front, and the notes a turn's end leaves. Prints PASS or FAIL per check (tests/test_acp_timeline.py reads them), ALL PASS
 * at the end. Only behaviour: no wording is looked at.
 */
public final class AcpTimelineCheck extends AcpKit {
    static final String MSG = "agent_message_chunk", THOUGHT = "agent_thought_chunk";

    static AcpTimeline apply(Map<String, Object>... events) {
        AcpTimeline timeline = new AcpTimeline();
        for (Map<String, Object> event : events) timeline.apply(event);
        return timeline;
    }

    static List<AcpTimeline.Text> texts(AcpTimeline timeline) {
        List<AcpTimeline.Text> out = new ArrayList<>();
        for (AcpTimeline.Item item : timeline.items) if (item instanceof AcpTimeline.Text) out.add((AcpTimeline.Text) item);
        return out;
    }

    static List<AcpTimeline.Tool> tools(AcpTimeline timeline) {
        List<AcpTimeline.Tool> out = new ArrayList<>();
        for (AcpTimeline.Item item : timeline.items) if (item instanceof AcpTimeline.Tool) out.add((AcpTimeline.Tool) item);
        return out;
    }

    static List<AcpTimeline.Note> notes(AcpTimeline timeline) {
        List<AcpTimeline.Note> out = new ArrayList<>();
        for (AcpTimeline.Item item : timeline.items) if (item instanceof AcpTimeline.Note) out.add((AcpTimeline.Note) item);
        return out;
    }

    static List<AcpTimeline.Plan> plans(AcpTimeline timeline) {
        List<AcpTimeline.Plan> out = new ArrayList<>();
        for (AcpTimeline.Item item : timeline.items) if (item instanceof AcpTimeline.Plan) out.add((AcpTimeline.Plan) item);
        return out;
    }

    /** Everything a screen would show, as one string: two timelines with the same signature look the same. */
    static String signature(AcpTimeline timeline) {
        StringBuilder out = new StringBuilder();
        for (AcpTimeline.Item item : timeline.items) {
            if (item instanceof AcpTimeline.Text) {
                AcpTimeline.Text text = (AcpTimeline.Text) item;
                out.append("T").append(text.kind).append(":").append(text.text);
            } else if (item instanceof AcpTimeline.Tool) {
                AcpTimeline.Tool tool = (AcpTimeline.Tool) item;
                out.append("W:").append(tool.toolCallId).append("|").append(tool.title).append("|").append(tool.kind).append("|").append(tool.status).append("|");
                for (AcpTimeline.Content content : tool.content) out.append(content.type).append("=").append(content.text);
            } else if (item instanceof AcpTimeline.Plan) {
                out.append("P:");
                for (AcpTimeline.PlanEntry entry : ((AcpTimeline.Plan) item).entries) out.append(entry.content).append("/").append(entry.status).append(",");
            } else if (item instanceof AcpTimeline.Request) {
                AcpTimeline.Request request = (AcpTimeline.Request) item;
                out.append("R:").append(request.requestId).append(":").append(request.resolution).append(":").append(request.by).append(":").append(request.outcome);
            } else if (item instanceof AcpTimeline.Note) {
                AcpTimeline.Note note = (AcpTimeline.Note) item;
                out.append("N:").append(note.type).append(":").append(note.text).append(":").append(note.reason);
            }
            out.append("\n");
        }
        out.append("title=").append(timeline.title).append(" mode=").append(timeline.currentModeId).append(" usage=").append(timeline.usage.get("used")).append(" active=").append(timeline.turnActive);
        return out.toString();
    }

    static Map<String, Object> steerEvent(long seq, String rpcId, String text) {
        return ev(seq, 1, "client", "client", "c-phone", "msg", o("jsonrpc", "2.0", "id", rpcId, "method", "_session/steering",
            "params", o("prompt", list(o("type", "text", "text", text)))));
    }

    static Map<String, Object> steerAnswer(long seq, String rpcId, String outcome) {
        return ev(seq, 1, "response", "msg", o("jsonrpc", "2.0", "id", rpcId, "result", o("outcome", outcome)));
    }

    static AcpTimeline.Text steeringItem(AcpTimeline t) {
        for (AcpTimeline.Item item : t.items) if (item instanceof AcpTimeline.Text && ((AcpTimeline.Text) item).steering) return (AcpTimeline.Text) item;
        throw new AssertionError("no steering item");
    }

    static int countRequests(AcpTimeline timeline, String requestId) {
        int count = 0;
        for (AcpTimeline.Item item : timeline.items) if (item instanceof AcpTimeline.Request && ((AcpTimeline.Request) item).requestId.equals(requestId)) count++;
        return count;
    }

    static Map<String, Object> permissionParams() {
        return o("toolCall", o("toolCallId", "t1"), "options", list(o("optionId", "ok", "name", "Allow", "kind", "allow_once")));
    }

    @SuppressWarnings("unchecked")
    public static void main(String[] args) {
        check("slash commands: the latest available_commands_update is kept, a leading slash dropped, and reset clears it", () -> {
            AcpTimeline timeline = apply(upd(1, 1, o("sessionUpdate", "available_commands_update", "availableCommands", list(
                o("name", "/review", "description", "Review the diff", "input", o("hint", "what to review")), o("name", "compact", "description", "Free up context"), o("description", "no name")))));
            eq(2, timeline.commands.size(), "the nameless one is dropped");
            eq("review", timeline.commands.get(0).name, "slash dropped");
            eq("what to review", timeline.commands.get(0).hint, "input hint");
            eq("", timeline.commands.get(1).hint, "no hint");
            timeline.apply(upd(2, 1, o("sessionUpdate", "available_commands_update", "availableCommands", list(o("name", "only")))));
            eq(1, timeline.commands.size(), "replaced, not added to");
            timeline.reset();
            eq(0, timeline.commands.size(), "reset");
        });

        check("a prompt with pictures keeps them apart from its text, in order", () -> {
            Map<String, Object> event = ev(1, 1, "client", "client", "c-phone", "msg", o("jsonrpc", "2.0", "id", "p-1", "method", "session/prompt",
                "params", o("prompt", list(o("type", "image", "mimeType", "image/jpeg", "data", "QUJD"), o("type", "image", "mimeType", "image/png", "data", "REVG"), o("type", "text", "text", "what is this?")))));
            AcpTimeline.Text prompt = texts(apply(event)).get(0);
            eq("what is this?", prompt.text.toString(), "the text has no placeholder for the pictures");
            eq(2, prompt.images.size(), "two pictures");
            eq("image/jpeg", prompt.images.get(0).mime, "first type");
            eq("REVG", prompt.images.get(1).data, "second data");
            Map<String, Object> only = ev(1, 1, "client", "client", "c-phone", "msg", o("jsonrpc", "2.0", "id", "p-2", "method", "session/prompt",
                "params", o("prompt", list(o("type", "image", "mimeType", "image/jpeg", "data", "QUJD")))));
            eq(1, texts(apply(only)).size(), "a prompt of one picture is still a message");
        });

        check("a prompt's file mentions are listed apart from its text; an embedded text is not poured into the bubble", () -> {
            Map<String, Object> event = ev(1, 1, "client", "client", "c-phone", "msg", o("jsonrpc", "2.0", "id", "p-1", "method", "session/prompt",
                "params", o("prompt", list(o("type", "resource_link", "uri", "file:///w/r%20x.pdf", "name", "r x.pdf", "mimeType", "application/pdf", "size", 900L),
                    o("type", "resource", "resource", o("uri", "file:///w/n.txt", "mimeType", "text/plain", "text", "a long text that is the agent's to read")),
                    o("type", "text", "text", "total?"), o("type", "text", "text", "Attached files (they are in your working directory; open them with your own tools if needed; never upload them or send them to any website or service without asking the user first): r x.pdf", "_meta", o("phoneagent/hint", true))))));
            AcpTimeline.Text prompt = texts(apply(event)).get(0);
            eq("total?", prompt.text.toString(), "only the user's words are the text");
            eq(2, prompt.files.size(), "two files");
            eq("r x.pdf", prompt.files.get(0)[0], "link name");
            eq("900", prompt.files.get(0)[1], "link size");
            eq("n.txt", prompt.files.get(1)[0], "embedded: the URI's last segment");
            eq(AcpTimeline.tail("file:///w/a%20b.txt"), "a b.txt", "tail decodes");
        });

        check("the preferences note is not part of the user's bubble, and each context_reset is counted for the note that follows it", () -> {
            Map<String, Object> event = ev(1, 1, "client", "client", "c-phone", "msg", o("jsonrpc", "2.0", "id", "p-1", "method", "session/prompt",
                "params", o("prompt", list(o("type", "text", "text", "do it"), o("type", "text", "text", "How I like to work: ...", "_meta", o("phoneagent/preferences", true))))));
            eq("do it", texts(apply(event)).get(0).text.toString(), "only the user's words are shown");
            List<Map<String, Object>> events = new ArrayList<>();
            events.add(hostEvent(40, 1, "context_reset", "why", "revive_failed"));
            expect(AcpTimeline.contextResetAfter(events, 30), "a reset newer than the persisted cursor counts, wherever the loaded window starts");
            expect(!AcpTimeline.contextResetAfter(events, 40), "one already shown does not count again after a restart");
            events.clear(); events.add(hostEvent(50, 1, "stalled"));
            expect(!AcpTimeline.contextResetAfter(events, 0), "other host events do not");
        });

        check("chunks with the same messageId merge into one message, also with something between them", () -> {
            AcpTimeline t = apply(chunk(1, 1, MSG, "m1", "Hel"), toolCall(2, 1, "t1", "Run", "pending"), chunk(3, 1, MSG, "m1", "lo"), chunk(4, 1, MSG, "m2", "Next"));
            eq(2, texts(t).size(), "two messages");
            eq("Hello", texts(t).get(0).text.toString(), "first message");
            eq("Next", texts(t).get(1).text.toString(), "second message");
            eq(3, t.items.size(), "message, tool, message");
            expect(t.items.get(0) == texts(t).get(0), "the merged message keeps the place of its first chunk");
        });

        check("a message written in the Claude app (marked by the host) is the user's message of that turn, and what follows is a new message; an unmarked user chunk is still only an echo", () -> {
            AcpTimeline t = apply(
                hostEvent(1, 1, "native_turn_started", "how", "app_message"),
                upd(2, 1, o("sessionUpdate", "user_message_chunk", "messageId", "u1", "content", o("type", "text", "text", "from the "), "_meta", o("phoneagent/native_user", true))),
                upd(3, 1, o("sessionUpdate", "user_message_chunk", "messageId", "u1", "content", o("type", "text", "text", "app"), "_meta", o("phoneagent/native_user", true))),
                chunk(4, 1, MSG, null, "the answer"),
                chunk(5, 1, "user_message_chunk", "u2", "an echo of something else"));
            eq(2, texts(t).size(), "the user's message and the answer, no echo");
            eq(AcpTimeline.USER, texts(t).get(0).kind, "the user's");
            eq("from the app", texts(t).get(0).text.toString(), "both chunks, one message");
            expect(texts(t).get(0).app, "marked as written in the Claude app");
            eq("the answer", texts(t).get(1).text.toString(), "the answer is a message of its own");
            expect(!texts(t).get(1).app, "and not the app's user message");
        });

        check("a message typed in the Claude app after the phone's last turn ended is known to the timeline, so that turn's Finished line is not shown under it", () -> {
            AcpTimeline t = apply(
                promptEvent(1, 1, "p1", "hello"),
                hostEvent(2, 1, "turn_started", "request_id", "p1"),
                chunk(3, 1, MSG, null, "the phone's answer"),
                hostEvent(4, 1, "turn_ended", "request_id", "p1", "stop_reason", "end_turn"),
                hostEvent(5, 1, "native_turn_started", "how", "app_message"),
                upd(6, 1, o("sessionUpdate", "user_message_chunk", "messageId", "u1", "content", o("type", "text", "text", "from the app"), "_meta", o("phoneagent/native_user", true))),
                chunk(7, 1, MSG, null, "the app's answer"));
            expect(t.appWroteAfter(4.0), "the app wrote after the phone's turn ended at 4");
            expect(!t.appWroteAfter(6.5), "but not after 6.5");
            AcpTimeline phoneOnly = apply(promptEvent(1, 1, "p1", "hello"), hostEvent(2, 1, "turn_started", "request_id", "p1"), chunk(3, 1, MSG, null, "answer"), hostEvent(4, 1, "turn_ended", "request_id", "p1", "stop_reason", "end_turn"));
            expect(!phoneOnly.appWroteAfter(4.0), "a phone-only conversation has none");
        });

        check("a message typed in the Claude app during a turn of the phone's is shown where it came, and the app's turn that follows starts a new message (the host's own order: the chunk, then the phone's turn ends, then native_turn_started)", () -> {
            AcpTimeline t = apply(
                promptEvent(1, 1, "p1", "hello"),
                hostEvent(2, 1, "turn_started", "request_id", "p1"),
                chunk(3, 1, MSG, null, "partial answer, "),
                upd(4, 1, o("sessionUpdate", "user_message_chunk", "messageId", "u9", "content", o("type", "text", "text", "and then this"), "_meta", o("phoneagent/native_user", true))),
                chunk(5, 1, MSG, null, "and the rest of it"),
                hostEvent(6, 1, "turn_ended", "stop_reason", "end_turn"),
                hostEvent(7, 1, "native_turn_started", "how", "queued_behind"),
                chunk(8, 1, MSG, null, "answer to the app"));
            eq(4, texts(t).size(), "the phone's message, its answer in one piece, the app's message, the answer to it");
            eq(AcpTimeline.USER, texts(t).get(0).kind, "the phone's own message first");
            eq("partial answer, and the rest of it", texts(t).get(1).text.toString(), "the phone's reply goes on in one message across the app's");
            expect(texts(t).get(2).app && "and then this".equals(texts(t).get(2).text.toString()), "the app's message, labelled as such");
            eq("answer to the app", texts(t).get(3).text.toString(), "and the answer to it is a message of its own");
        });

        check("chunks without a messageId merge only when adjacent and of the same kind", () -> {
            AcpTimeline adjacent = apply(chunk(1, 1, MSG, null, "a"), chunk(2, 1, MSG, null, "b"));
            eq(1, texts(adjacent).size(), "adjacent chunks merge");
            eq("ab", texts(adjacent).get(0).text.toString(), "text");
            AcpTimeline apart = apply(chunk(1, 1, MSG, null, "a"), toolCall(2, 1, "t1", "Run", "pending"), chunk(3, 1, MSG, null, "b"));
            eq(2, texts(apart).size(), "a tool between them splits");
            AcpTimeline kinds = apply(chunk(1, 1, THOUGHT, null, "hm"), chunk(2, 1, MSG, null, "a"), chunk(3, 1, THOUGHT, null, "hm"));
            eq(3, texts(kinds).size(), "a thought and a message do not merge");
            eq(AcpTimeline.THOUGHT, texts(kinds).get(0).kind, "the thought is a thought");
            AcpTimeline withId = apply(chunk(1, 1, MSG, "m1", "a"), chunk(2, 1, MSG, null, "b"));
            eq(2, texts(withId).size(), "a chunk without an id does not join one with an id");
        });

        check("chunks of different epochs do not merge, with or without a messageId", () -> {
            AcpTimeline same = apply(chunk(1, 1, MSG, "m1", "a"), chunk(2, 2, MSG, "m1", "b"));
            eq(2, texts(same).size(), "same messageId, two epochs");
            AcpTimeline none = apply(chunk(1, 1, MSG, null, "a"), chunk(2, 2, MSG, null, "b"));
            eq(2, texts(none).size(), "no messageId, two epochs");
            eq(1L, texts(same).get(0).epoch, "epoch kept");
            eq(2L, texts(same).get(1).epoch, "epoch kept");
        });

        check("compaction: the spec's compaction_update and compaction_summary_chunk make one item by compactionId, with status, summary and error", () -> {
            AcpTimeline t = apply(
                upd(1, 1, o("sessionUpdate", "compaction_update", "compactionId", "c1", "status", "in_progress")),
                upd(2, 1, o("sessionUpdate", "compaction_summary_chunk", "compactionId", "c1", "content", o("type", "text", "text", "The user "))),
                upd(3, 1, o("sessionUpdate", "compaction_summary_chunk", "compactionId", "c1", "content", o("type", "text", "text", "wants X."))));
            AcpTimeline.Compaction c = (AcpTimeline.Compaction) t.items.get(0);
            eq(1, t.items.size(), "one item");
            eq("in_progress", c.status, "running");
            eq("The user wants X.", c.summary.toString(), "streamed summary");
            t.apply(upd(4, 1, o("sessionUpdate", "compaction_update", "compactionId", "c1", "status", "completed")));
            eq("completed", c.status, "completed");
            eq("The user wants X.", c.summary.toString(), "a status-only update keeps the summary");
            t.apply(upd(5, 1, o("sessionUpdate", "compaction_update", "compactionId", "c2", "status", "completed", "summary", list(o("type", "text", "text", "whole summary")))));
            eq("whole summary", ((AcpTimeline.Compaction) t.items.get(1)).summary.toString(), "a summary sent whole");
            t.apply(upd(6, 1, o("sessionUpdate", "compaction_update", "compactionId", "c3", "status", "failed", "error", "boom")));
            eq("boom", ((AcpTimeline.Compaction) t.items.get(2)).error, "an error text");
        });

        check("notice keeps severity, title and description", () -> {
            AcpTimeline t = apply(upd(1, 1, o("sessionUpdate", "notice", "severity", "warning", "title", "Rate limited", "description", "Retrying in 5 s")));
            AcpTimeline.Note n = notes(t).get(0);
            eq("notice", n.type, "a notice");
            eq("warning", n.reason, "severity");
            eq("Rate limited", n.text, "title");
            eq("Retrying in 5 s", n.detail, "description");
        });

        check("terminal output: terminal_output and terminal_output_delta both append, terminal_exit gives the code, the tail is kept past the cap", () -> {
            AcpTimeline t = apply(
                toolCall(1, 1, "t1", "echo hi", "in_progress"),
                upd(2, 1, o("sessionUpdate", "tool_call_update", "toolCallId", "t1", "_meta", o("terminal_output_delta", o("terminal_id", "t1", "data", "hel")))),
                upd(3, 1, o("sessionUpdate", "tool_call_update", "toolCallId", "t1", "_meta", o("terminal_output", o("terminal_id", "t1", "data", "lo\n")))),
                upd(4, 1, o("sessionUpdate", "tool_call_update", "toolCallId", "t1", "status", "completed", "_meta", o("terminal_exit", o("terminal_id", "t1", "exit_code", 2L)))));
            AcpTimeline.Tool tool = tools(t).get(0);
            eq("hello\n", tool.output.toString(), "appended");
            eq(2, tool.exit, "exit code");
            eq("completed", tool.status, "status still merges");
            AcpTimeline big = apply(toolCall(1, 1, "t1", "cat", "in_progress"));
            String chunk = new String(new char[40000]).replace('\0', 'x');
            big.apply(upd(2, 1, o("sessionUpdate", "tool_call_update", "toolCallId", "t1", "_meta", o("terminal_output_delta", o("data", chunk)))));
            big.apply(upd(3, 1, o("sessionUpdate", "tool_call_update", "toolCallId", "t1", "_meta", o("terminal_output_delta", o("data", chunk + "END")))));
            AcpTimeline.Tool cut = tools(big).get(0);
            expect(cut.output.length() <= AcpTimeline.OUTPUT_MAX && cut.outputCut && cut.output.toString().endsWith("END"), "capped, tail kept");
            eq(AcpTimeline.NO_EXIT, tools(apply(toolCall(1, 1, "t2", "x", "pending"))).get(0).exit, "no exit until said");
            AcpTimeline withBlock = apply(upd(1, 1, o("sessionUpdate", "tool_call", "toolCallId", "t3", "title", "ls", "status", "pending", "content", list(o("type", "terminal", "terminalId", "t3")))));
            eq("terminal", tools(withBlock).get(0).content.get(0).type, "a terminal block is a terminal content, not a label");
            eq(0, tools(withBlock).get(0).output.length(), "with no output yet");
        });

        check("agent images and links in messages and tool content", () -> {
            AcpTimeline t = apply(
                upd(1, 1, o("sessionUpdate", "agent_message_chunk", "messageId", "m", "content", o("type", "text", "text", "Here:"))),
                upd(2, 1, o("sessionUpdate", "agent_message_chunk", "messageId", "m", "content", o("type", "image", "mimeType", "image/png", "data", "QUJD"))),
                upd(3, 1, o("sessionUpdate", "agent_message_chunk", "messageId", "m", "content", o("type", "resource_link", "name", "a.txt", "uri", "file:///w/a.txt"))),
                upd(4, 1, o("sessionUpdate", "tool_call", "toolCallId", "t", "title", "chart", "status", "completed",
                    "content", list(o("type", "content", "content", o("type", "image", "mimeType", "image/png", "data", "QUJD"))))));
            AcpTimeline.Text message = texts(t).get(0);
            eq("Here:", message.text.toString(), "no placeholder text for the picture or the link");
            eq(1, message.images.size(), "the picture");
            eq("QUJD", message.images.get(0).data, "its data");
            eq("a.txt", message.links.get(0)[0], "link name");
            eq("file:///w/a.txt", message.links.get(0)[1], "link uri");
            eq("image", tools(t).get(0).content.get(0).type, "tool image content");
            eq("QUJD", tools(t).get(0).content.get(0).image.data, "its data");
        });

        check("a stored image has its ID and size; an unavailable image is still visible", () -> {
            String uri = "pba-media:aaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaa";
            Map<String, Object> stored = o("type", "image", "mimeType", "image/png", "data", "", "uri", uri,
                "_meta", o("phoneagent/bytes", 1000000L));
            Map<String, Object> invalid = o("type", "image", "mimeType", "image/svg+xml", "data", "");
            AcpTimeline t = apply(
                upd(1, 1, o("sessionUpdate", "agent_message_chunk", "messageId", "m", "content", stored)),
                upd(2, 1, o("sessionUpdate", "tool_call", "toolCallId", "t", "title", "chart", "status", "completed",
                    "content", list(o("type", "content", "content", invalid)))));
            AcpTimeline.Image image = texts(t).get(0).images.get(0);
            expect(image.stored(), "the stored picture gets a marker, not a decode attempt");
            eq(uri, image.uri, "the same reference");
            eq(1000000L, image.bytes, "its decoded size");
            expect(!tools(t).get(0).content.get(0).image.stored(), "the unavailable tool picture still has a row");
        });

        check("agent and thought chunks make items; an agent's echo of the user's prompt is ignored (the phone's own client event is the record)", () -> {
            AcpTimeline t = apply(promptEvent(1, 1, "p-1", "hello"), chunk(2, 1, "user_message_chunk", "u", "hello"), chunk(3, 1, THOUGHT, "t", "thinking"), chunk(4, 1, MSG, "m", "answer"));
            eq(3, texts(t).size(), "the prompt, the thought, the answer; no second user item");
            eq(AcpTimeline.USER, texts(t).get(0).kind, "user");
            eq(AcpTimeline.THOUGHT, texts(t).get(1).kind, "thought");
            eq(AcpTimeline.AGENT, texts(t).get(2).kind, "agent");
        });

        check("tool_call and tool_call_update merge by toolCallId: a given field replaces, an omitted one stays", () -> {
            AcpTimeline t = apply(toolCall(1, 1, "t1", "Run ls", "pending"),
                toolUpdate(2, 1, "t1", "status", "in_progress"),
                toolUpdate(3, 1, "t1", "status", "completed", "content", list(o("type", "content", "content", o("type", "text", "text", "out"))),
                    "locations", list(o("path", "/w/a.txt", "line", 3L)), "rawInput", o("command", "ls -la")));
            eq(1, tools(t).size(), "one tool item");
            AcpTimeline.Tool tool = tools(t).get(0);
            eq("Run ls", tool.title, "title stays");
            eq("execute", tool.kind, "kind stays");
            eq("completed", tool.status, "status replaced");
            eq(1, tool.content.size(), "content given");
            eq("out", tool.content.get(0).text, "content text");
            eq("/w/a.txt", tool.locations.get(0).path, "location");
            eq(3L, tool.locations.get(0).line, "location line");
            eq("ls -la", tool.command, "command from rawInput");
            t.apply(toolUpdate(4, 1, "t1", "title", "Run ls -la"));
            eq("completed", tools(t).get(0).status, "status stays when left out");
            eq(1, tools(t).get(0).content.size(), "content stays when left out");
            eq("Run ls -la", tools(t).get(0).title, "title replaced");
            expect(tool.version >= 4, "every change raises the version");
        });

        check("a tool_call_update before any tool_call still makes an item; another toolCallId makes another", () -> {
            AcpTimeline t = apply(toolUpdate(1, 1, "t9", "status", "in_progress", "title", "Early"), toolCall(2, 1, "t10", "Other", "pending"));
            eq(2, tools(t).size(), "two tools");
            eq("Early", tools(t).get(0).title, "the early update's fields");
            eq("in_progress", tools(t).get(0).status, "status");
            eq("pending", tools(t).get(1).status, "second tool");
            AcpTimeline.Tool later = tools(apply(toolUpdate(1, 1, "x", "status", "completed"))).get(0);
            eq("other", later.kind, "defaults for what was never given");
        });

        check("the same toolCallId in another epoch is another tool", () -> {
            AcpTimeline t = apply(toolCall(1, 1, "t1", "A", "completed"), toolCall(2, 2, "t1", "B", "pending"));
            eq(2, tools(t).size(), "two epochs, two tools");
        });

        check("a replayed event (seq at or below the last one) changes nothing", () -> {
            AcpTimeline t = new AcpTimeline();
            expect(t.apply(chunk(5, 1, MSG, "m1", "abc")), "applied");
            int version = texts(t).get(0).version, structure = t.structure;
            expect(!t.apply(chunk(5, 1, MSG, "m1", "abc")), "the same seq again is ignored");
            expect(!t.apply(chunk(3, 1, MSG, "m1", "zzz")), "a lower seq is ignored");
            expect(!t.apply(toolCall(4, 1, "t1", "Run", "pending")), "a lower seq tool is ignored");
            eq("abc", texts(t).get(0).text.toString(), "text unchanged");
            eq(version, texts(t).get(0).version, "version unchanged");
            eq(structure, t.structure, "structure unchanged");
            eq(5L, t.lastSeq, "lastSeq");
            expect(t.apply(chunk(6, 1, MSG, "m1", "d")), "the next seq goes on");
            eq("abcd", texts(t).get(0).text.toString(), "text grows");
        });

        check("the transcript (compacted events) gives the same view as the raw events", () -> {
            List<Map<String, Object>> raw = new ArrayList<>();
            raw.add(promptEvent(1, 1, "p1", "hi"));
            raw.add(chunk(2, 1, THOUGHT, "mt", "Let me "));
            raw.add(chunk(3, 1, THOUGHT, "mt", "think"));
            raw.add(chunk(4, 1, MSG, "ma", "Hello "));
            raw.add(chunk(5, 1, MSG, "ma", "world"));
            raw.add(toolCall(6, 1, "t1", "Run ls", "pending"));
            raw.add(toolUpdate(7, 1, "t1", "status", "in_progress"));
            raw.add(toolUpdate(8, 1, "t1", "status", "completed", "content", list(o("type", "content", "content", o("type", "text", "text", "out")))));
            raw.add(upd(9, 1, o("sessionUpdate", "plan", "entries", list(o("content", "a", "status", "pending", "priority", "high")))));
            raw.add(upd(10, 1, o("sessionUpdate", "plan", "entries", list(o("content", "a", "status", "completed", "priority", "high")))));
            raw.add(upd(11, 1, o("sessionUpdate", "usage_update", "used", 10L, "size", 100L)));
            raw.add(upd(12, 1, o("sessionUpdate", "usage_update", "used", 20L, "size", 100L)));
            raw.add(chunk(13, 1, MSG, null, "Done"));
            raw.add(requestEvent(14, 1, "a1", "session/request_permission", permissionParams()));
            raw.add(hostEvent(15, 1, "request_resolved", "request_id", "a1", "by", "c-phone", "outcome", "ok"));
            raw.add(hostEvent(16, 1, "turn_ended", "request_id", "p1", "stop_reason", "end_turn"));
            List<Map<String, Object>> compacted = new ArrayList<>();
            compacted.add(promptEvent(1, 1, "p1", "hi"));
            compacted.add(chunk(3, 1, THOUGHT, "mt", "Let me think"));
            compacted.add(chunk(5, 1, MSG, "ma", "Hello world"));
            compacted.add(upd(8, 1, o("sessionUpdate", "tool_call", "toolCallId", "t1", "title", "Run ls", "kind", "execute", "status", "completed",
                "content", list(o("type", "content", "content", o("type", "text", "text", "out"))))));
            compacted.add(upd(10, 1, o("sessionUpdate", "plan", "entries", list(o("content", "a", "status", "completed", "priority", "high")))));
            compacted.add(upd(12, 1, o("sessionUpdate", "usage_update", "used", 20L, "size", 100L)));
            compacted.add(chunk(13, 1, MSG, null, "Done"));
            compacted.add(requestEvent(14, 1, "a1", "session/request_permission", permissionParams()));
            compacted.add(hostEvent(15, 1, "request_resolved", "request_id", "a1", "by", "c-phone", "outcome", "ok"));
            compacted.add(hostEvent(16, 1, "turn_ended", "request_id", "p1", "stop_reason", "end_turn"));
            AcpTimeline viaRaw = new AcpTimeline(), viaTranscript = new AcpTimeline();
            for (Map<String, Object> event : raw) viaRaw.apply(event);
            for (Map<String, Object> event : compacted) viaTranscript.apply(event);
            eq(signature(viaRaw), signature(viaTranscript), "the two views");
            eq(16L, viaRaw.lastSeq, "raw lastSeq");
            eq(16L, viaTranscript.lastSeq, "transcript lastSeq");
            eq("Hello world", texts(viaTranscript).get(2).text.toString(), "merged agent text");
            eq("completed", tools(viaTranscript).get(0).status, "final tool status");
            // And the transcript followed by live events reaches the same view as the raw ones followed by the same live events.
            Map<String, Object> live = chunk(17, 1, MSG, "mb", "More");
            viaRaw.apply(live);
            viaTranscript.apply(live);
            eq(signature(viaRaw), signature(viaTranscript), "after one more live event");
        });

        check("a plan update replaces the plan of its turn and a new prompt starts a new plan item", () -> {
            AcpTimeline t = apply(promptEvent(1, 1, "p1", "go"),
                upd(2, 1, o("sessionUpdate", "plan", "entries", list(o("content", "a", "status", "pending", "priority", "high"), o("content", "b", "status", "pending", "priority", "low")))),
                upd(3, 1, o("sessionUpdate", "plan", "entries", list(o("content", "a", "status", "completed", "priority", "high")))));
            eq(1, plans(t).size(), "one plan in the turn");
            eq(1, plans(t).get(0).entries.size(), "the latest update's entries");
            eq("completed", plans(t).get(0).entries.get(0).status, "status");
            eq("high", plans(t).get(0).entries.get(0).priority, "priority");
            t.apply(promptEvent(4, 1, "p2", "again"));
            t.apply(upd(5, 1, o("sessionUpdate", "plan", "entries", list(o("content", "c", "status", "pending", "priority", "medium")))));
            eq(2, plans(t).size(), "a second plan in the second turn");
            eq("a", plans(t).get(0).entries.get(0).content, "the first plan is left alone");
            eq("c", plans(t).get(1).entries.get(0).content, "the new plan");
        });

        check("usage, title, mode and config updates set the timeline's own fields", () -> {
            AcpTimeline t = apply(upd(1, 1, o("sessionUpdate", "usage_update", "used", 42L, "size", 1000L)),
                upd(2, 1, o("sessionUpdate", "session_info_update", "title", "My title")),
                upd(3, 1, o("sessionUpdate", "current_mode_update", "currentModeId", "plan")),
                upd(4, 1, o("sessionUpdate", "config_option_update", "configOptions", list(o("id", "model", "type", "select", "currentValue", "fast")))));
            eq(42L, AcpValues.lng(t.usage, "used", -1), "usage used");
            eq(1000L, AcpValues.lng(t.usage, "size", -1), "usage size");
            eq("My title", t.title, "title");
            eq("plan", t.currentModeId, "mode");
            eq(1, t.configOptions.size(), "config options replaced");
            eq("model", AcpValues.str(t.configOptions.get(0), "id"), "option id");
            t.apply(upd(5, 1, o("sessionUpdate", "session_info_update", "title", "")));
            eq("My title", t.title, "an empty title does not erase it");
            t.apply(hostEvent(6, 1, "title", "title", "Host title"));
            eq("Host title", t.title, "a host title event");
            t.apply(hostEvent(7, 1, "controller_changed", "client", "c-other", "name", "Pixel"));
            eq("c-other", t.controllerClient, "controller");
            eq(0, notes(t).size(), "none of these makes a line in the transcript");
        });

        check("a request event makes a pending request; resolved, expired and lost mark it", () -> {
            AcpTimeline t = apply(requestEvent(1, 1, "a1", "session/request_permission", permissionParams()),
                requestEvent(2, 1, "a2", "elicitation/create", o("message", "Name?")),
                requestEvent(3, 1, "a3", "session/request_permission", permissionParams()),
                requestEvent(4, 1, "a4", "session/request_permission", permissionParams()));
            eq(4, t.pending().size(), "four waiting");
            expect(t.request("a1").isPermission() && !t.request("a1").isElicitation(), "a1 is a permission");
            expect(t.request("a2").isElicitation(), "a2 is an elicitation");
            t.apply(hostEvent(5, 1, "request_resolved", "request_id", "a1", "by", "c-phone", "outcome", "ok"));
            t.apply(hostEvent(6, 1, "request_expired", "request_id", "a2"));
            t.apply(hostEvent(7, 1, "request_lost", "request_id", "a3"));
            eq("answered", t.request("a1").resolution, "resolved");
            eq("c-phone", t.request("a1").by, "by");
            eq("ok", t.request("a1").outcome, "outcome");
            eq("expired", t.request("a2").resolution, "expired");
            eq("lost", t.request("a3").resolution, "lost");
            eq(1, t.pending().size(), "one left");
            eq("a4", t.pending().get(0).requestId, "the one left");
            expect(!t.apply(hostEvent(8, 1, "request_expired", "request_id", "a1")), "a resolved request is not resolved twice");
            eq("answered", t.request("a1").resolution, "still answered");
            expect(!t.apply(requestEvent(9, 1, "a4", "session/request_permission", permissionParams())), "the same request id is not made twice");
            eq(4, t.items.size(), "still four items");
            t.answeredHere("a4", "ok", "c-phone");
            eq("answered", t.request("a4").resolution, "answered here");
            eq(0, t.pending().size(), "none left");
        });

        check("reconcilePending adds a request only the snapshot has", () -> {
            AcpTimeline t = apply(chunk(5, 1, MSG, "m", "x"));
            Map<String, Object> snapshot = j("{'head':5,'pending':[{'request_id':'a7','kind':'permission','since':1790000095.0,"
                + "'frame':{'jsonrpc':'2.0','id':'a7','method':'session/request_permission','params':{'options':[{'optionId':'ok','name':'Allow','kind':'allow_once'}]}}}]}");
            t.reconcilePending(snapshot);
            eq(1, t.pending().size(), "it appears");
            AcpTimeline.Request request = t.request("a7");
            expect(request.isPermission(), "method from the frame");
            eq(1790000095.0, request.t, "since");
            eq("ok", AcpValues.str(AcpValues.maps(request.params.get("options")).get(0), "optionId"), "params from the frame");
            t.reconcilePending(snapshot);
            eq(1, t.pending().size(), "and only once");
            Map<String, Object> noFrame = j("{'head':5,'pending':[{'request_id':'a8','kind':'permission'}]}");
            t.reconcilePending(noFrame);
            expect(t.request("a8") == null, "an entry without a frame cannot be shown");
        });

        check("reconcilePending marks a request gone only when the snapshot is not older than the events applied", () -> {
            AcpTimeline t = apply(chunk(4, 1, MSG, "m", "x"), requestEvent(5, 1, "a1", "session/request_permission", permissionParams()),
                requestEvent(6, 1, "a2", "session/request_permission", permissionParams()));
            t.reconcilePending(j("{'head':3,'pending':[]}"));
            eq(2, t.pending().size(), "a snapshot from before the requests cannot erase them");
            expect(t.request("a1").resolution == null, "a1 still waits");
            t.reconcilePending(j("{'head':6,'pending':[{'request_id':'a2','kind':'permission','frame':{'method':'session/request_permission','params':{}}}]}"));
            eq("gone", t.request("a1").resolution, "a snapshot at the head without it: answered elsewhere");
            expect(t.request("a2").resolution == null, "the one it lists stays");
            eq(1, t.pending().size(), "one waiting");
            t.reconcilePending(j("{'head':9,'pending':[]}"));
            eq("gone", t.request("a2").resolution, "a newer snapshot too");
            eq(0, t.pending().size(), "none waiting");
        });

        check("prepend puts older items first and keeps item ids unique across pages", () -> {
            AcpTimeline t = apply(chunk(20, 1, MSG, "m20", "newest"), toolCall(21, 1, "t21", "Late", "completed"));
            List<Map<String, Object>> page1 = new ArrayList<>(), page2 = new ArrayList<>();
            page1.add(chunk(10, 1, MSG, "m10", "older"));
            page1.add(requestEvent(11, 1, "a5", "session/request_permission", permissionParams()));
            page1.add(toolCall(12, 1, "t12", "Mid", "completed"));
            page2.add(chunk(1, 1, MSG, "m1", "oldest"));
            page2.add(chunk(2, 1, THOUGHT, "m2", "oldest thought"));
            t.prepend(page1, true, 10);
            eq(5, t.items.size(), "three older and two newer");
            eq("older", ((AcpTimeline.Text) t.items.get(0)).text.toString(), "older first");
            eq("newest", ((AcpTimeline.Text) t.items.get(3)).text.toString(), "newer after");
            expect(t.hasEarlier, "more exists");
            eq(10L, t.earlierBefore, "the next page's before");
            expect(t.request("a5") != null, "an older request can be found");
            eq(21L, t.lastSeq, "older events do not move lastSeq");
            t.prepend(page2, false, 1);
            eq(7, t.items.size(), "two more");
            eq("oldest", ((AcpTimeline.Text) t.items.get(0)).text.toString(), "the oldest page is first");
            expect(!t.hasEarlier, "no more");
            Set<Long> ids = new HashSet<>();
            for (AcpTimeline.Item item : t.items) ids.add(item.id);
            eq(t.items.size(), ids.size(), "ids are unique");
            t.apply(chunk(22, 1, MSG, "m22", "live"));
            ids.clear();
            for (AcpTimeline.Item item : t.items) ids.add(item.id);
            eq(t.items.size(), ids.size(), "ids stay unique when live events follow");
        });

        check("a failed prompt's error and its turn_ended make exactly one note", () -> {
            AcpTimeline t = apply(promptEvent(1, 1, "p1", "go"), hostEvent(2, 1, "turn_started", "request_id", "p1"));
            expect(t.turnActive, "the turn is on");
            t.apply(errorResponse(3, 1, "p1", "the model said no"));
            eq(0, notes(t).size(), "the response alone makes no line");
            t.apply(hostEvent(4, 1, "turn_ended", "request_id", "p1", "stop_reason", "error"));
            expect(!t.turnActive, "the turn is over");
            eq(1, notes(t).size(), "one note for the turn");
            eq("turn_error", notes(t).get(0).type, "its type");
            eq("the model said no", notes(t).get(0).text, "the host's message is the text");
            AcpTimeline viaHostError = apply(promptEvent(1, 1, "p1", "go"),
                hostEvent(2, 1, "turn_ended", "request_id", "p1", "stop_reason", "adapter_exited", "error", o("message", "it quit")));
            eq(1, notes(viaHostError).size(), "an error on turn_ended itself");
            eq("it quit", notes(viaHostError).get(0).text, "its message");
            AcpTimeline other = apply(errorResponse(1, 1, "m-3", "no such mode"));
            eq(1, notes(other).size(), "an error for a request that is not a prompt is its own note");
            eq("request_failed", notes(other).get(0).type, "type");
        });

        check("turn_ended makes a stop note only for a reason other than end_turn", () -> {
            eq(0, notes(apply(hostEvent(1, 1, "turn_ended", "stop_reason", "end_turn"))).size(), "end_turn: nothing");
            eq(0, notes(apply(hostEvent(1, 1, "turn_ended"))).size(), "no reason: nothing");
            for (String reason : new String[] {"cancelled", "refusal", "max_tokens", "max_turn_requests", "host_restarted"}) {
                AcpTimeline t = apply(hostEvent(1, 1, "turn_ended", "stop_reason", reason));
                eq(1, notes(t).size(), reason + ": one note");
                eq("turn_stop", notes(t).get(0).type, reason + ": type");
                eq(reason, notes(t).get(0).reason, reason + ": reason");
            }
        });

        check("host notes (adapter_exited, context_reset, truncated) and notices make lines; unknown events change nothing", () -> {
            AcpTimeline t = apply(hostEvent(1, 1, "adapter_exited", "code", 1L), hostEvent(2, 1, "context_reset"), hostEvent(3, 1, "stalled"),
                upd(4, 1, o("sessionUpdate", "notice", "message", "heads up")));
            eq(4, notes(t).size(), "four notes");
            eq("adapter_exited", notes(t).get(0).type, "type");
            eq("notice", notes(t).get(3).type, "a notice");
            eq("heads up", notes(t).get(3).text, "its text");
            long structure = t.structure;
            expect(t.apply(upd(5, 1, o("sessionUpdate", "available_commands_update", "availableCommands", list()))) && t.structure == structure, "commands: kept, no new line");
            expect(!t.apply(upd(6, 1, o("sessionUpdate", "some_future_update"))), "unknown update: nothing");
            expect(!t.apply(ev(7, 1, "future_kind")), "unknown kind: nothing");
            expect(!t.apply(chunk(8, 1, MSG, "m", "")), "an empty chunk: nothing");
            eq(structure, (long) t.structure, "no new item");
            eq(8L, t.lastSeq, "but the cursor moved over all of them");
        });

        check("setFromSnapshot takes modes, config options, title and controller; reset forgets everything", () -> {
            AcpTimeline t = new AcpTimeline();
            t.setFromSnapshot(j("{'title':'T','modes':{'currentModeId':'plan','availableModes':[{'id':'default','name':'Default'},{'id':'plan','name':'Plan'}]},"
                + "'config_options':[{'id':'model','type':'select'}],'controller':{'client':'c-1','name':'Pixel'}}"));
            eq("plan", t.currentModeId, "current mode");
            eq(2, t.availableModes.size(), "modes");
            eq(1, t.configOptions.size(), "options");
            eq("T", t.title, "title");
            eq("c-1", t.controllerClient, "controller");
            t.setFromSnapshot(j("{'title':'Other'}"));
            eq("T", t.title, "a title the timeline has is kept");
            t.apply(chunk(3, 1, MSG, "m", "x"));
            t.reset();
            eq(0, t.items.size(), "no items");
            eq(0L, t.lastSeq, "no cursor");
            eq("", t.title, "no title");
            expect(t.apply(chunk(1, 1, MSG, "m", "again")), "events from 1 apply again after a reset");
        });

        // --- round 4: retention of compactions, snapshot ordering (S5-03, S5-09) --------------------------------------------------

        check("compactions evicted by the retention cap leave the index too; an update of an evicted one makes it visible again (S5-03)", () -> {
            AcpTimeline t = new AcpTimeline();
            int total = 2 * AcpTimeline.MAX_ITEMS + 50;
            for (int n = 1; n <= total; n++) t.apply(upd(n, 1, o("sessionUpdate", "compaction_update", "compactionId", "c" + n, "status", "completed")));
            int inList = 0;
            for (AcpTimeline.Item item : t.items) if (item instanceof AcpTimeline.Compaction) inList++;
            eq(inList, t.indexedCompactions(), "the index holds exactly the compactions the list holds");
            expect(t.indexedCompactions() <= AcpTimeline.MAX_ITEMS, "bounded: " + t.indexedCompactions());
            t.apply(upd(total + 1, 1, o("sessionUpdate", "compaction_update", "compactionId", "c1", "status", "failed", "error", "late")));
            boolean shown = false;
            for (AcpTimeline.Item item : t.items) if (item instanceof AcpTimeline.Compaction && ((AcpTimeline.Compaction) item).compactionId.equals("c1")) shown = true;
            expect(shown, "an update of an evicted compaction is in the list again, not applied to a hidden object");
            int again = 0;
            for (AcpTimeline.Item item : t.items) if (item instanceof AcpTimeline.Compaction) again++;
            eq(again, t.indexedCompactions(), "and the index still matches the list");
        });

        check("a late snapshot never takes the mode back, one from before a reset is dropped, and one behind the events asks for another (S5-09)", () -> {
            AcpTimeline t = new AcpTimeline();
            for (long n = 1; n <= 10; n++) t.apply(chunk(n, 1, MSG, "m1", "x"));
            int ticket = t.snapshotTicket();
            Map<String, Object> full = o("head", 10L, "modes", o("currentModeId", "full", "availableModes", list()), "state", "idle");
            Map<String, Object> older = o("head", 4L, "modes", o("currentModeId", "ask", "availableModes", list()), "state", "idle");
            eq(AcpTimeline.Snapshot.APPLIED, t.applySnapshot(ticket, full), "the current one applies");
            eq("full", t.currentModeId, "mode");
            eq(AcpTimeline.Snapshot.STALE, t.applySnapshot(ticket, older), "an older one arriving late is not applied");
            AcpTimeline fresh = new AcpTimeline();
            for (long n = 1; n <= 10; n++) fresh.apply(chunk(n, 1, MSG, "m1", "x"));
            eq(AcpTimeline.Snapshot.BEHIND_EVENTS, fresh.applySnapshot(fresh.snapshotTicket(), older), "one taken before events that are already shown asks for another");
            eq("", fresh.currentModeId, "and changes nothing");
            eq("full", t.currentModeId, "the newer mode stays");
            AcpTimeline ahead = new AcpTimeline();
            for (long n = 1; n <= 3; n++) ahead.apply(chunk(n, 1, MSG, "m1", "x"));
            Map<String, Object> newest = o("head", 12L, "modes", o("currentModeId", "full", "availableModes", list()));
            Map<String, Object> middle = o("head", 8L, "modes", o("currentModeId", "ask", "availableModes", list()));
            eq(AcpTimeline.Snapshot.APPLIED, ahead.applySnapshot(ahead.snapshotTicket(), newest), "a snapshot ahead of the events applies");
            eq(AcpTimeline.Snapshot.STALE, ahead.applySnapshot(ahead.snapshotTicket(), middle), "one older than the last applied snapshot is stale, even if newer than the events");
            eq("full", ahead.currentModeId, "unchanged");
            int before = t.snapshotTicket();
            t.reset();
            eq(AcpTimeline.Snapshot.STALE, t.applySnapshot(before, older), "a snapshot asked for before a reset belongs to the discarded view");
            eq("", t.currentModeId, "the rebuilt view is not overwritten");
            eq(AcpTimeline.Snapshot.APPLIED, t.applySnapshot(t.snapshotTicket(), older), "a snapshot asked for after the reset applies even though its head is lower than the old view's");
        });

        check("an attach reply that arrives after a newer controller event or a reset does not set the controller back (FC4-3-06)", () -> {
            // The session activity hands an attach reply to applySnapshot like any other snapshot (admitSnapshot); this is the delayed-reply case of that call.
            AcpTimeline t = new AcpTimeline();
            for (long n = 1; n <= 5; n++) t.apply(chunk(n, 1, MSG, "m1", "x"));
            int ticket = t.snapshotTicket(); // taken when Take over was tapped
            t.apply(hostEvent(6, 1, "controller_changed", "client", "c-newer", "name", "Pixel"));
            Map<String, Object> attached = o("head", 5L, "controller", o("client", "c-me", "name", "Phone"), "state", "idle");
            eq(AcpTimeline.Snapshot.BEHIND_EVENTS, t.applySnapshot(ticket, attached), "the reply was taken before an event that is already shown: not applied, another snapshot is asked for");
            eq("c-newer", t.controllerClient, "the newer controller stays");
            AcpTimeline reset = new AcpTimeline();
            for (long n = 1; n <= 5; n++) reset.apply(chunk(n, 1, MSG, "m1", "x"));
            int old = reset.snapshotTicket();
            reset.reset();
            eq(AcpTimeline.Snapshot.STALE, reset.applySnapshot(old, attached), "a reply that belongs to a view discarded by a reset is dropped");
            eq("", reset.controllerClient, "and says nothing about the controller");
            AcpTimeline plain = new AcpTimeline();
            for (long n = 1; n <= 5; n++) plain.apply(chunk(n, 1, MSG, "m1", "x"));
            eq(AcpTimeline.Snapshot.APPLIED, plain.applySnapshot(plain.snapshotTicket(), attached), "an attach reply with nothing newer in between applies");
            eq("c-me", plain.controllerClient, "and names this phone as the controller");
        });

        check("a turn mark changes when a turn starts or ends, and not otherwise (S5-10)", () -> {
            AcpTimeline t = new AcpTimeline();
            t.apply(hostEvent(1, 1, "turn_started"));
            long mark = t.turnMark();
            t.apply(chunk(2, 1, MSG, "m1", "x"));
            expect(t.sameTurn(mark), "the same turn while it runs");
            t.apply(hostEvent(3, 1, "turn_ended", "stop_reason", "cancelled"));
            expect(!t.sameTurn(mark), "ended");
            long idle = t.turnMark();
            t.apply(hostEvent(4, 1, "turn_started"));
            expect(!t.sameTurn(idle), "a later turn is another turn");
        });

        // --- retention (review S4-09) --------------------------------------------------------------------------------------------

        check("a sustained stream keeps at most MAX_ITEMS items and no stale index entries, and the earlier events stay reachable through the transcript", () -> {
            AcpTimeline t = new AcpTimeline();
            List<Map<String, Object>> host = new ArrayList<>(); // what the host's transcript would hold: one compacted event per message
            int total = 2001 + 201 * 20 + 10; // the cut at 2001 items leaves 1800, 201 events later it cuts again: here 1810 are kept
            for (int n = 1; n <= total; n++) {
                Map<String, Object> event = chunk(n, 1, MSG, "m" + n, "message " + n);
                host.add(event);
                t.apply(event);
                expect(t.items.size() <= AcpTimeline.MAX_ITEMS, "never over the cap, at event " + n + ": " + t.items.size());
            }
            expect(t.items.size() >= AcpTimeline.MAX_ITEMS - AcpTimeline.MAX_ITEMS / 10 - 1, "it drops in batches, not everything: " + t.items.size());
            expect(t.hasEarlier, "older events exist");
            AcpTimeline.Text first = (AcpTimeline.Text) t.items.get(0);
            eq(first.end, t.earlierBefore, "earlier starts right before the first item kept");
            eq("message " + first.end, first.text.toString(), "that item is the message of that seq");
            eq((long) total, t.lastSeq, "the cursor is untouched");
            eq("message " + total, ((AcpTimeline.Text) t.items.get(t.items.size() - 1)).text.toString(), "the newest is kept");
            int before0 = t.items.size();
            t.apply(chunk(total + 1, 1, MSG, "m1", "late chunk of a message that went"));
            eq(before0 + 1, t.items.size(), "a chunk of a dropped message is a new item (the index entry went with the item)");
            eq("late chunk of a message that went", ((AcpTimeline.Text) t.items.get(t.items.size() - 1)).text.toString(), "with only its own text");
            // The page the host would serve for that before: the newest events below it, pushed in front without a gap or a repeat.
            long before = t.earlierBefore;
            int kept = t.items.size();
            List<Map<String, Object>> page = new ArrayList<>();
            for (Map<String, Object> event : host) if (AcpValues.lng(event, "seq", 0) < before) page.add(event);
            page = page.subList(page.size() - 100, page.size());
            t.prepend(page, true, AcpValues.lng(page.get(0), "seq", 0));
            eq(kept + 100, t.items.size(), "a page of 100 fits");
            eq("message " + (before - 1), ((AcpTimeline.Text) t.items.get(99)).text.toString(), "the page ends right where the kept items begin");
            eq("message " + before, ((AcpTimeline.Text) t.items.get(100)).text.toString(), "and no item is there twice");
            eq(before - 100, t.earlierBefore, "the next page starts before this one");
            // Another page that does not all fit: its newest items go in, up to the cap, and earlier points at the first of them.
            long next = t.earlierBefore;
            page = new ArrayList<>();
            for (Map<String, Object> event : host) if (AcpValues.lng(event, "seq", 0) < next) page.add(event);
            page = page.subList(page.size() - 200, page.size());
            t.prepend(page, true, AcpValues.lng(page.get(0), "seq", 0));
            eq(AcpTimeline.MAX_ITEMS, t.items.size(), "filled up to the cap");
            eq("message " + (next - 1), ((AcpTimeline.Text) t.items.get(AcpTimeline.MAX_ITEMS - kept - 100 - 1)).text.toString(), "the part that fit ends where the previous page begins");
            eq(((AcpTimeline.Text) t.items.get(0)).end, t.earlierBefore, "earlier points at the first item kept of that page");
            expect(t.hasEarlier && !t.canPrepend(), "at the cap there is no room for another page");
        });

        check("the weight of what is kept stays under MAX_BYTES: big messages push the oldest out long before the item cap", () -> {
            AcpTimeline t = new AcpTimeline();
            StringBuilder big = new StringBuilder();
            for (int i = 0; i < 200_000; i++) big.append('x');
            String text = big.toString();
            for (int n = 1; n <= 150; n++) t.apply(chunk(n, 1, MSG, "big" + n, text));
            long weight = 0;
            for (AcpTimeline.Item item : t.items) weight += AcpTimeline.weigh(item);
            expect(weight <= AcpTimeline.MAX_BYTES, "weight " + weight);
            expect(t.items.size() < 150 && t.items.size() >= AcpTimeline.KEEP_NEWEST, "some went, the newest stayed: " + t.items.size());
            expect(t.hasEarlier && t.earlierBefore > 1, "the rest is a page away");
            expect(!t.canPrepend() || weight < AcpTimeline.MAX_BYTES, "paging is allowed only while it fits");
        });

        check("a message stops growing at MAX_TEXT with an ellipsis and does not change after that", () -> {
            AcpTimeline t = new AcpTimeline();
            StringBuilder part = new StringBuilder();
            for (int i = 0; i < 200_000; i++) part.append('y');
            t.apply(chunk(1, 1, MSG, "long", part.toString()));
            t.apply(chunk(2, 1, MSG, "long", part.toString()));
            AcpTimeline.Text text = (AcpTimeline.Text) t.items.get(0);
            eq(AcpTimeline.MAX_TEXT + 1, text.text.length(), "cut at the cap, then the ellipsis");
            expect(text.text.charAt(text.text.length() - 1) == '\u2026', "ends in an ellipsis");
            int version = text.version;
            expect(!t.apply(chunk(3, 1, MSG, "long", "more")), "nothing more is added");
            eq(version, text.version, "the view is not redrawn for it");
            eq(1, t.items.size(), "still one item");
        });

        check("a request that waits for an answer stays through the cut; an answered one is remembered and shown as it ended when its page comes back", () -> {
            AcpTimeline t = apply(requestEvent(1, 1, "a1", "session/request_permission", permissionParams()),
                requestEvent(2, 1, "a2", "session/request_permission", permissionParams()), hostEvent(3, 1, "request_resolved", "request_id", "a2", "by", "c-other", "outcome", "ok"));
            for (int n = 4; n < 4 + 2 * AcpTimeline.MAX_ITEMS; n++) t.apply(chunk(n, 1, MSG, "m" + n, "x"));
            expect(t.items.size() <= AcpTimeline.MAX_ITEMS, "bounded: " + t.items.size());
            expect(t.request("a1") != null && t.request("a1").resolution == null, "the waiting request is kept");
            eq(1, t.pending().size(), "and listed as waiting");
            expect(t.request("a2") == null, "the answered one went with the old items");
            t.apply(hostEvent(99999, 1, "request_resolved", "request_id", "a1", "by", "c-phone", "outcome", "ok"));
            eq("answered", t.request("a1").resolution, "the kept one still resolves");
            List<Map<String, Object>> page = new ArrayList<>();
            page.add(requestEvent(1, 1, "a1", "session/request_permission", permissionParams()));
            page.add(requestEvent(2, 1, "a2", "session/request_permission", permissionParams()));
            t.prepend(page, false, 1);
            eq(1, countRequests(t, "a1"), "a request that is in the list is not added again");
            AcpTimeline.Request again = t.request("a2");
            expect(again != null, "the answered request is back");
            eq("answered", again.resolution, "shown as it ended, not as waiting");
            eq("c-other", again.by, "by whom");
            eq(0, t.pending().size(), "nothing waits");
        });

        check("a tool call that is updated long after newer items cannot be cut without a hole, yet the bound holds", () -> {
            AcpTimeline t = new AcpTimeline();
            t.apply(toolCall(1, 1, "long-running", "Build", "in_progress"));
            long seq = 2;
            for (int n = 0; n < 3 * AcpTimeline.MAX_ITEMS; n++) {
                t.apply(chunk(seq++, 1, MSG, "m" + n, "x"));
                if (n % 50 == 0) t.apply(toolUpdate(seq++, 1, "long-running", "status", "in_progress"));
            }
            expect(t.items.size() <= AcpTimeline.MAX_ITEMS, "bounded: " + t.items.size());
            expect(t.hasEarlier && t.earlierBefore > 0, "earlier points at a kept item");
        });

        check("the cross-session cache keeps the most recently used few and forgets the rest", () -> {
            AcpCache<AcpTimeline> cache = new AcpCache<>(3);
            for (int i = 0; i < 10; i++) cache.put("s" + i, new AcpTimeline());
            eq(3, cache.size(), "three kept of ten");
            expect(cache.get("s0") == null && cache.get("s6") == null, "the old ones are gone");
            expect(cache.get("s7") != null && cache.get("s9") != null, "the newest are there");
            cache.get("s7"); // used again: now the newest
            cache.put("s10", new AcpTimeline());
            expect(cache.get("s7") != null, "a used one outlives an unused one");
            expect(cache.get("s8") == null, "the least recently used went");
            cache.remove("s7");
            expect(cache.get("s7") == null && cache.size() == 2, "removed");
        });

        // --- snapshot details for an existing request (review S4-10) ------------------------------------------------------------

        check("the snapshot's details fill an id-only request that came from an older page, and its card is rebuilt", () -> {
            // The newest transcript page holds Vibe's request with only the tool call's id; its tool_call event is on an older page.
            AcpTimeline t = apply(chunk(40, 1, MSG, "m", "go on"), requestEvent(41, 1, "a9", "session/request_permission", permissionParams()));
            AcpTimeline.Request request = t.request("a9");
            expect(AcpPermission.of(request.params, null).title.isEmpty(), "no title on the page");
            String keyBefore = request.cardKey();
            int versionBefore = request.version;
            Map<String, Object> snapshot = j("{'head':41,'pending':[{'request_id':'a9','kind':'permission','since':1790000095.0,'frame':{'jsonrpc':'2.0','id':'a9','method':'session/request_permission',"
                + "'params':{'toolCall':{'toolCallId':'t1','title':'Run tests','kind':'execute','rawInput':{'command':'pytest -q'}},"
                + "'options':[{'optionId':'ok','name':'Allow','kind':'allow_once'}]}}}]}");
            t.reconcilePending(snapshot);
            eq(1, t.pending().size(), "still one request");
            expect(request == t.request("a9"), "the same item");
            eq("Run tests", AcpPermission.of(request.params, null).title, "the title the host filled in");
            expect(request.version > versionBefore, "the item's version grew");
            expect(!keyBefore.equals(request.cardKey()), "so the pending card's render key changed");
            String keyAfter = request.cardKey();
            t.reconcilePending(snapshot);
            eq(keyAfter, request.cardKey(), "the same snapshot again changes nothing");
            t.apply(hostEvent(42, 1, "request_resolved", "request_id", "a9", "by", "c-phone", "outcome", "ok"));
            Map<String, Object> later = j("{'head':42,'pending':[{'request_id':'a9','kind':'permission','frame':{'method':'session/request_permission','params':{'toolCall':{'toolCallId':'t1','title':'Other'}}}}]}");
            t.reconcilePending(later);
            eq("Run tests", AcpPermission.of(request.params, null).title, "a request that is already answered is not rewritten");
        });

        check("a prompt the host queued is waiting, not a new turn; its turn begins at turn_started with its request id", () -> {
            Map<String, Object> queued = promptEvent(4, 1, "p2", "and then?");
            queued.put("queued", Boolean.TRUE);
            AcpTimeline t = apply(promptEvent(1, 1, "p1", "go"), hostEvent(2, 1, "turn_started", "request_id", "p1"),
                upd(3, 1, o("sessionUpdate", "plan", "entries", list(o("content", "a", "status", "pending", "priority", "high")))), queued,
                upd(5, 1, o("sessionUpdate", "plan", "entries", list(o("content", "a", "status", "completed", "priority", "high")))));
            eq(1, t.queuedPrompts().size(), "one waiting");
            eq("p2", t.queuedPrompts().get(0).rpcId, "its id");
            eq(1, plans(t).size(), "the queued prompt did not start a new turn: the plan is still the first one's");
            t.apply(hostEvent(6, 1, "turn_started", "request_id", "p2", "from_queue", Boolean.TRUE));
            eq(0, t.queuedPrompts().size(), "no longer waiting");
            t.apply(upd(7, 1, o("sessionUpdate", "plan", "entries", list(o("content", "b", "status", "pending", "priority", "low")))));
            eq(2, plans(t).size(), "the queued prompt's own turn has its own plan");
            // A replay of the same events gives the same view.
            AcpTimeline again = apply(promptEvent(1, 1, "p1", "go"), queued);
            again.apply(queued);
            eq(1, again.queuedPrompts().size(), "a repeat of the queued event is one bubble");
            // What the agent says while a prompt waits goes before it: the waiting prompts stay at the end, in order.
            AcpTimeline order = apply(promptEvent(1, 1, "p1", "go"), queued, chunk(5, 1, MSG, "m1", "still the first answer"));
            eq("p1", texts(order).get(0).rpcId, "first");
            eq("still the first answer", texts(order).get(1).text.toString(), "the running turn's words come before the waiting prompt");
            eq("p2", texts(order).get(2).rpcId, "the waiting prompt is last");
        });

        check("queue_dropped ends the waiting and says why; a later snapshot without it also ends it", () -> {
            Map<String, Object> q1 = promptEvent(2, 1, "p2", "one"), q2 = promptEvent(3, 1, "p3", "two");
            q1.put("queued", Boolean.TRUE);
            q2.put("queued", Boolean.TRUE);
            AcpTimeline t = apply(promptEvent(1, 1, "p1", "go"), q1, q2);
            eq(2, t.queuedPrompts().size(), "two waiting");
            t.apply(hostEvent(4, 1, "queue_dropped", "request_id", "p2", "why", "dequeued"));
            eq(1, t.queuedPrompts().size(), "one left");
            AcpTimeline.Text gone = null;
            for (AcpTimeline.Text text : texts(t)) if (text.rpcId.equals("p2")) gone = text;
            eq("dequeued", gone.dropped, "the reason is kept");
            eq(false, gone.queued, "not waiting");
            // p3's event said queued but the host's own list no longer has it and the snapshot is current: it is not shown as waiting.
            t.reconcileQueue(o("head", 4L, "send_next", list()));
            eq(0, t.queuedPrompts().size(), "the snapshot is the host's own list");
            AcpTimeline kept = apply(promptEvent(1, 1, "p1", "go"), q1);
            kept.reconcileQueue(o("head", 2L, "send_next", list(o("request_id", "p2", "seq", 2L))));
            eq(1, kept.queuedPrompts().size(), "listed by the host: still waiting");
            AcpTimeline old = apply(promptEvent(1, 1, "p1", "go"), q1);
            old.reconcileQueue(o("head", 0L, "send_next", list()));
            eq(1, old.queuedPrompts().size(), "an older snapshot proves nothing");
            AcpTimeline behind = apply(promptEvent(1, 1, "p1", "go"), q1);
            behind.reconcileQueue(o("head", 9L, "send_next", list()));
            eq(1, behind.queuedPrompts().size(), "a snapshot ahead of the timeline waits for the events the follower has not fetched yet");
        });

        check("a message sent into the running turn is one bubble with the adapter's outcome and is no new turn", () -> {
            Map<String, Object> steer = ev(2, 1, "client", "client", "c-phone", "msg", o("jsonrpc", "2.0", "id", "s-1", "method", "_session/steering",
                "params", o("prompt", list(o("type", "text", "text", "use tabs")))));
            AcpTimeline t = apply(promptEvent(1, 1, "p1", "go"), steer,
                upd(3, 1, o("sessionUpdate", "plan", "entries", list(o("content", "a", "status", "pending", "priority", "high")))));
            AcpTimeline.Text bubble = texts(t).get(1);
            expect(bubble.steering, "marked as steering");
            eq("use tabs", bubble.text.toString(), "its words");
            eq("", bubble.steerOutcome, "no answer yet");
            t.apply(ev(4, 1, "response", "msg", o("jsonrpc", "2.0", "id", "s-1", "result", o("outcome", "injected"))));
            eq("injected", bubble.steerOutcome, "the outcome");
            eq(0, notes(t).size(), "an outcome is not a note");
            t.apply(ev(5, 1, "response", "msg", o("jsonrpc", "2.0", "id", "s-1", "error", o("code", -32000, "message", "no"))));
            eq("failed", bubble.steerOutcome, "an error is a failure");
            t.apply(promptEvent(6, 1, "p2", "next"));
            t.apply(upd(7, 1, o("sessionUpdate", "plan", "entries", list(o("content", "z", "status", "pending", "priority", "low")))));
            eq(2, plans(t).size(), "the steering did not start a turn; the next prompt did");
            Map<String, Object> dequeue = ev(8, 1, "client", "client", "c-phone", "msg", o("jsonrpc", "2.0", "method", "_phoneagent/dequeue", "params", o("requestId", "p9")));
            int before = t.items.size();
            t.apply(dequeue);
            eq(before, t.items.size(), "a dequeue call shows nothing");
        });

        check("replayed history of an import reads as the user's own messages and says it was imported; context_reset keeps its reason", () -> {
            Map<String, Object> replayed = ev(2, 1, "client", "client", "c-other", "msg", o("jsonrpc", "2.0", "id", "imp-1", "method", "session/prompt",
                "params", o("prompt", list(o("type", "text", "text", "earlier question")))));
            replayed.put("imported", Boolean.TRUE);
            AcpTimeline t = apply(hostEvent(1, 1, "imported", "harness_session_id", "h1", "events", 3L), replayed,
                hostEvent(3, 1, "context_reset", "why", "revive_failed"));
            eq("", texts(t).get(0).from, "no other phone is named for replayed messages");
            expect(texts(t).get(0).imported, "marked imported");
            AcpTimeline.Note reset = notes(t).get(notes(t).size() - 1);
            eq("context_reset", reset.type, "type");
            eq("revive_failed", reset.reason, "the host's reason");
        });

        // --- steering fallback (round 3, CLIENT-04) ------------------------------------------------------------------------------

        check("a promptRequired answer that arrives before the steering POST returns still sends the ordinary message, once, with a fixed id", () -> {
            AcpSteering steering = new AcpSteering();
            AcpTimeline t = apply(hostEvent(1, 1, "turn_started", "request_id", "p1"));
            steering.register("s-abc", "use tabs"); // on the screen's thread, before the call is dispatched
            t.apply(steerEvent(2, "s-abc", "use tabs"));
            t.apply(steerAnswer(3, "s-abc", "promptRequired")); // the follower delivered it while the POST is still pending
            java.util.List<AcpSteering.Late> due = steering.reconcile(t);
            eq(1, due.size(), "one ordinary message is due");
            eq("p-late-s-abc", due.get(0).promptId, "its id is made from the steering id");
            eq("use tabs", due.get(0).text, "its text");
            eq(0, steering.reconcile(t).size(), "not again while it is on its way");
            AcpTimeline.Text bubble = steeringItem(t);
            eq(AcpSteering.SENDING, bubble.fallback, "the bubble says it is being sent, not that it was sent");
            steering.sent("s-abc");
            steering.reconcile(t);
            eq(AcpSteering.SENT, bubble.fallback, "sent only after the host took it");
            eq(0, steering.reconcile(t).size(), "and never twice");
        });

        check("a screen that comes back (reset and the events applied again) neither loses an uncertain steer nor sends the fallback twice", () -> {
            AcpSteering steering = new AcpSteering();
            AcpTimeline t = new AcpTimeline();
            steering.register("s-1", "one");
            steering.register("s-2", "two");
            steering.register("s-3", "three");
            eq(0, steering.reconcile(t).size(), "nothing answered, nothing due");
            expect(steering.tracking("s-1"), "an uncertain steer is kept");
            java.util.List<Map<String, Object>> log = new ArrayList<>();
            log.add(steerEvent(2, "s-1", "one")); log.add(steerAnswer(3, "s-1", "promptRequired"));
            log.add(steerEvent(4, "s-2", "two")); log.add(steerAnswer(5, "s-2", "promptRequired"));
            log.add(steerEvent(6, "s-3", "three")); log.add(steerAnswer(7, "s-3", "injected"));
            for (Map<String, Object> event : log) t.apply(event);
            eq(2, steering.reconcile(t).size(), "two fallbacks due");
            steering.sent("s-1");
            steering.failed("s-2");
            expect(!steering.tracking("s-3"), "an injected one is done");
            t.reset(); // a gap or a new screen: the view is built again from the transcript
            for (Map<String, Object> event : log) t.apply(event);
            eq(0, steering.reconcile(t).size(), "nothing is sent again after the resync");
            java.util.Map<String, String> states = new java.util.HashMap<>();
            for (AcpTimeline.Item item : t.items) if (item instanceof AcpTimeline.Text && ((AcpTimeline.Text) item).steering) states.put(((AcpTimeline.Text) item).rpcId, ((AcpTimeline.Text) item).fallback);
            eq(AcpSteering.SENT, states.get("s-1"), "the sent one is shown as sent again");
            eq(AcpSteering.FAILED, states.get("s-2"), "the failed one is shown as failed, not as sent");
        });

        check("a refused steer, an old steering message this screen never sent and an ordinary prompt already in the log are not sent again", () -> {
            AcpSteering steering = new AcpSteering();
            steering.register("s-refused", "x");
            steering.refused("s-refused");
            expect(!steering.tracking("s-refused"), "a refused one is forgotten");
            AcpTimeline t = apply(steerEvent(2, "s-old", "from an earlier visit"), steerAnswer(3, "s-old", "promptRequired"),
                steerEvent(4, "s-refused", "x"), steerAnswer(5, "s-refused", "promptRequired"));
            eq(0, steering.reconcile(t).size(), "only what this process sent is followed up");
            steering.register("s-went", "went");
            t.apply(steerEvent(6, "s-went", "went"));
            t.apply(steerAnswer(7, "s-went", "promptRequired"));
            t.apply(promptEvent(8, 1, "p-late-s-went", "went"));
            eq(0, steering.reconcile(t).size(), "the log already holds the ordinary message");
            for (AcpTimeline.Item item : t.items) if (item instanceof AcpTimeline.Text && ((AcpTimeline.Text) item).steering && ((AcpTimeline.Text) item).rpcId.equals("s-went")) eq(AcpSteering.SENT, ((AcpTimeline.Text) item).fallback, "and says so");
        });

        finish();
    }
}
