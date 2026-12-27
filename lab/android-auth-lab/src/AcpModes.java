package com.vokativ.phoneagent.authlab;

import java.util.ArrayList;
import java.util.List;
import java.util.Locale;
import java.util.Map;

/**
 * Modes and config options of a session as the pickers need them (docs/ACP.md section 4: the snapshot's {@code modes} and {@code config_options}).
 * Each harness starts in its own default mode (S1); switching is always the user's explicit tap. A mode that lets the agent act without asking
 * is told apart here so the screen can say so in plain words first. The harness's mode ids are known only from the research report
 * ({@code bypassPermissions}, {@code agent-full-access}, {@code yolo}, {@code auto_edit}, ...), so the test looks at the id, the name and the
 * description for the words that mean "does not ask".
 */
final class AcpModes {
    enum Risk { NORMAL, LESS_ASKING, FULL_AUTO }

    static final class Choice {
        final String value, name, description, group;

        Choice(String value, String name, String description, String group) { this.value = value; this.name = name; this.description = description; this.group = group; }
    }

    private AcpModes() { }

    /** Whether a mode lets the agent act without asking: FULL_AUTO runs everything unasked, LESS_ASKING asks less (it still asks for some things). */
    static Risk risk(String id, String name, String description) {
        String text = (id + " " + name + " " + description).toLowerCase(Locale.ROOT).replace('_', ' ').replace('-', ' ');
        if (text.contains("bypass") || text.contains("yolo") || text.contains("full access") || text.contains("full auto") || text.contains("dangerous")
            || text.contains("skip permission") || text.contains("no permission") || text.contains("never ask") || text.contains("without asking") && !text.contains("except")) return Risk.FULL_AUTO;
        String lowId = id.toLowerCase(Locale.ROOT).replace('_', ' ').replace('-', ' ');
        if (lowId.equals("auto") || lowId.startsWith("auto ") || lowId.contains("accept") || lowId.contains("workspace write") || lowId.contains("auto edit")) return Risk.LESS_ASKING;
        return Risk.NORMAL;
    }

    /** The modes of the snapshot as choices. */
    static List<Choice> modes(List<Map<String, Object>> available) {
        List<Choice> out = new ArrayList<>();
        for (Map<String, Object> mode : available) {
            String id = AcpValues.str(mode, "id");
            if (id.isEmpty()) continue;
            out.add(new Choice(id, AcpValues.str(mode, "name").isEmpty() ? id : AcpValues.str(mode, "name"), AcpValues.str(mode, "description"), ""));
        }
        return out;
    }

    /** The options of a select config option, flattened (groups keep their name); empty for a boolean one. */
    static List<Choice> choices(Map<String, Object> option) {
        List<Choice> out = new ArrayList<>();
        for (Map<String, Object> entry : AcpValues.maps(option.get("options"))) {
            if (entry.containsKey("options")) { // a group of options
                String group = AcpValues.str(entry, "name");
                for (Map<String, Object> inner : AcpValues.maps(entry.get("options"))) add(out, inner, group);
            } else {
                add(out, entry, "");
            }
        }
        return out;
    }

    private static void add(List<Choice> out, Map<String, Object> entry, String group) {
        String value = AcpValues.str(entry, "value");
        if (value.isEmpty()) return;
        out.add(new Choice(value, AcpValues.str(entry, "name").isEmpty() ? value : AcpValues.str(entry, "name"), AcpValues.str(entry, "description"), group));
    }

    static boolean isBoolean(Map<String, Object> option) { return "boolean".equals(AcpValues.str(option, "type")); }

    /** The model picker first, then the others in the host's order. */
    static List<Map<String, Object>> ordered(List<Map<String, Object>> options) {
        List<Map<String, Object>> out = new ArrayList<>();
        for (Map<String, Object> option : options) if ("model".equals(AcpValues.str(option, "category"))) out.add(option);
        for (Map<String, Object> option : options) if (!"model".equals(AcpValues.str(option, "category"))) out.add(option);
        return out;
    }

    /** The name of the option's current value, for the chip. */
    static String currentName(Map<String, Object> option) {
        Object current = option.get("currentValue");
        if (current instanceof Boolean) return String.valueOf(current);
        String value = current instanceof String ? (String) current : "";
        for (Choice choice : choices(option)) if (choice.value.equals(value)) return choice.name;
        return value;
    }

    /** "Label: value", but a value that already starts with the label ("Thinking: medium" under "Thinking") is not prefixed twice. */
    static String joined(String label, String value) {
        String l = label.trim(), v = value.trim();
        if (!l.isEmpty() && v.regionMatches(true, 0, l, 0, l.length())) {
            String rest = v.substring(l.length());
            if (rest.isEmpty() || rest.charAt(0) == ':' || rest.charAt(0) == ' ') return v;
        }
        return l + ": " + v;
    }
}
