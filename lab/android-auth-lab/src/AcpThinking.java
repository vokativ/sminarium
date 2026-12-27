package com.vokativ.phoneagent.authlab;

import java.util.ArrayList;
import java.util.List;
import java.util.Locale;
import java.util.Map;
import java.util.regex.Pattern;

/**
 * (R6-22, owner 20 November 2026.) A level
 * the agent calls Default or Auto ({@link #auto}) is not a step on the scale: it means "the agent picks", so it is kept apart from {@link #levels}, the
 * stops of the scale, and {@link #isAuto} says which of the two is current. The stops carry short labels and a position on a colour ramp
 * ({@link #fraction}); {@link #explain} is the one plain line about what moving up costs.
 *
 * The thinking level of a session as the conversation screen's level control needs it (issue #125, R4-13: "there's like a scale you can push for the
 * thinking level in the ChatGPT desktop app ... just picking a thinking level would be great").
 *
 * <p>An agent exposes its level as a session config option (docs/ACP.md 13.1, the options each agent sent on {@code session/new}): Antigravity and Pi
 * {@code thought_level}, Oh My Pi and Mistral Vibe {@code thinking}, Codex {@code reasoning_effort}, Claude Code {@code effort}. The ACP category
 * {@code thought_level} says it outright; an agent that does not set the category is found by the same words the capability suite uses
 * ({@code acp_suite.py}: thought, effort, thinking, reasoning in the id or name), never a model or a mode. Pi also lists its levels as modes: the option
 * is the one used. An agent with no such option gets no control: {@link #of} is null.
 *
 * <p>Pure Java, no Android classes: checked on the workstation (AcpClientCoreCheck).
 */
final class AcpThinking {
    private static final Pattern WORDS = Pattern.compile("(?i)thought|effort|thinking|reasoning");
    /** The fewest and the most levels one slider carries: one level is nothing to choose, a long list is a picker's job (the Options menu). */
    static final int MIN_LEVELS = 2, MAX_LEVELS = 10;

    /**
     * The option's id (what {@code set_config_option} is sent), its label, the stops of the scale in the agent's order, the index of the current one (-1 if none is
     * set, or if the agent's own Default is current) and the Default/Auto entry the agent lists, or null.
     */
    final String optionId, label;
    final List<AcpModes.Choice> levels;
    final int current;
    final AcpModes.Choice auto;
    final boolean isAuto;
    /** What every stop's name starts with ("Thinking: " of Pi's "Thinking: low"), taken off the short labels. */
    private final String prefix;

    private AcpThinking(String optionId, String label, List<AcpModes.Choice> levels, int current, AcpModes.Choice auto, boolean isAuto, String prefix) {
        this.optionId = optionId; this.label = label; this.levels = levels; this.current = current; this.auto = auto; this.isAuto = isAuto; this.prefix = prefix;
    }

    /** True for the entry that means "the agent picks": value or name Default, Auto or Model default. */
    static boolean isAutoChoice(AcpModes.Choice choice) {
        String value = choice.value.toLowerCase(Locale.ROOT), name = choice.name.toLowerCase(Locale.ROOT).trim();
        return value.equals("default") || value.equals("auto") || name.equals("default") || name.equals("auto") || name.equals("model default");
    }

    /** The level control's data for the session's config options, or null when the agent exposes no (usable) thinking level. */
    static AcpThinking of(List<Map<String, Object>> options) {
        if (options == null) return null;
        for (Map<String, Object> option : options) {
            if (!isLevel(option)) continue;
            List<AcpModes.Choice> choices = AcpModes.choices(option), scale = new ArrayList<>();
            AcpModes.Choice auto = null;
            for (AcpModes.Choice choice : choices) if (auto == null && isAutoChoice(choice)) auto = choice; else scale.add(choice);
            if (scale.size() < MIN_LEVELS || scale.size() > MAX_LEVELS) continue;
            String id = AcpValues.str(option, "id");
            String name = AcpValues.str(option, "name");
            String value = option.get("currentValue") instanceof String ? (String) option.get("currentValue") : "";
            int at = -1;
            for (int i = 0; i < scale.size(); i++) if (scale.get(i).value.equals(value)) at = i;
            return new AcpThinking(id, name.isEmpty() ? id : name, scale, at, auto, auto != null && auto.value.equals(value), commonPrefix(scale));
        }
        return null;
    }

    /** True for the option that is the agent's thinking level: a select option, never a model or a mode. */
    static boolean isLevel(Map<String, Object> option) {
        if (option == null || AcpModes.isBoolean(option) || AcpValues.str(option, "id").isEmpty()) return false;
        String category = AcpValues.str(option, "category");
        if (category.equals("model") || category.equals("mode")) return false;
        if (category.equals("thought_level")) return true;
        String id = AcpValues.str(option, "id").toLowerCase(Locale.ROOT);
        return !id.equals("model") && !id.equals("mode") && WORDS.matcher(id + " " + AcpValues.str(option, "name")).find();
    }

    /** The agent's own prefix shared by every stop ("Thinking: "), or "". */
    private static String commonPrefix(List<AcpModes.Choice> scale) {
        String first = scale.get(0).name;
        int colon = first.indexOf(": ");
        if (colon < 0) return "";
        String candidate = first.substring(0, colon + 2);
        for (AcpModes.Choice choice : scale) if (!choice.name.startsWith(candidate)) return "";
        return candidate;
    }

    /** "Xhigh" is how the agents spell it; a person says "Extra high". Everything else is the agent's own name, without a prefix all the stops share. */
    private String plain(AcpModes.Choice choice) {
        String name = choice.name.startsWith(prefix) ? choice.name.substring(prefix.length()) : choice.name;
        String low = name.trim().toLowerCase(Locale.ROOT);
        if (low.equals("xhigh") || low.equals("x-high") || low.equals("extra")) return "Extra high";
        return name.isEmpty() ? choice.value : Character.toUpperCase(name.charAt(0)) + name.substring(1);
    }

    /** The full name of the stop at {@code index}, for the line that says the level ("Extra high"). */
    String longName(int index) { return plain(levels.get(Math.max(0, Math.min(levels.size() - 1, index)))); }

    /** The short label under a stop: "Extra high" is "X-high", "Medium" is "Med" when {@code tight} (six or more stops on a phone). */
    String shortName(int index, boolean tight) {
        String name = longName(index);
        if (name.equals("Extra high")) return "X-high";
        if (tight && name.equals("Medium")) return "Med";
        return name;
    }

    /** Where stop {@code index} sits on the ramp, 0 (the lightest) to 1 (the deepest). */
    double fraction(int index) { return levels.size() < 2 ? 1 : Math.max(0, Math.min(1, index / (double) (levels.size() - 1))); }

    /** The one plain line about the scale: what moving up costs (two stops: what "on" costs). */
    String explain() { return AcpWording.thinkingExplain(levels.size() == 2); }

    /** The name of the level at {@code index}, clamped into the list. */
    String name(int index) { return levels.get(Math.max(0, Math.min(levels.size() - 1, index))).name; }

    /** The id of the level at {@code index}: what is sent to the agent. */
    String value(int index) { return levels.get(Math.max(0, Math.min(levels.size() - 1, index))).value; }

    /** The slider's position for the current level: where it is, or the middle one while the agent has none set. */
    int position() { return current >= 0 ? current : levels.size() / 2; }

    /** True when moving the slider to {@code index} changes the level (no call is made for the level that is already set). */
    boolean changes(int index) { return index != current && index >= 0 && index < levels.size(); }
}
