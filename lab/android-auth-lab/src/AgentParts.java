package com.vokativ.phoneagent.authlab;

import java.io.File;
import java.util.ArrayList;
import java.util.Arrays;
import java.util.Collection;
import java.util.Collections;
import java.util.List;
import java.util.Map;

/**
 * What the Google Play build downloads after install (docs/PLAY_MODULES.md): the tools every agent uses, and one part per agent. Only the Play build
 * (build.py --play) has parts; every other build carries all the agents, and {@link ModuleStore#PLAY} is false there, so nothing here is asked.
 * The files named are the ones the app starts or unpacks by name; they decide whether a part is here, never Play's own list of installed modules (Android
 * only runs programs from the library folder, so a module that is "installed" but not there cannot run yet). No Android classes: the workstation runs it
 * (tests/AgentPartsCheck.java). The split names must equal bundle.py PLAY_MODULES; tests/test_agent_parts.py compares them.
 */
final class AgentParts {
    static final class Part {
        /** The agent's id, or null for the tools every agent uses. */
        final String harness;
        final String split, subscription, agent;
        final List<String> files;

        Part(String harness, String split, String subscription, String agent, String... files) {
            this.harness = harness; this.split = split; this.subscription = subscription; this.agent = agent;
            this.files = Collections.unmodifiableList(Arrays.asList(files));
        }
    }

    /** The toolset, Node and the adapters. The two archives are assets in the other builds; HarnessEnv.archiveFile names them in the library folder. */
    static final Part CORE = new Part(null, "host_core", null, null,
        "libnode_exec.so", "libbash_exec.so", "libptyrun_exec.so", "libpba_tools_tree_zip.so", "libpba_acp_runtime_zip.so");

    /** In the order of the screen: the subscription the user pays for, and the agent it brings. Pi also signs in with ChatGPT, so it comes last. */
    static final List<Part> AGENTS = Collections.unmodifiableList(Arrays.asList(
        new Part("codex", "harness_codex", "ChatGPT", "Codex", "libcodex_exec.so"),
        new Part("claude", "harness_claude", "Claude", "Claude Code", "libclaude_exec.so"),
        new Part("agy", "harness_agy", "Google", "Antigravity", "libagy_exec.so"),
        new Part("vibe", "harness_vibe", "Mistral", "Mistral Vibe",
            "libvibe_compat.so", "libvibe_glibc_ld.so", "libvibe_python_exec.so", "libvibe_rs_exec.so", "libvibe_runtime.so"),
        new Part("pi", "harness_pi", "ChatGPT, a second agent", "Pi", "libpba_pi_runtime_zip.so")));

    private AgentParts() { }

    static Part of(String harness) {
        for (Part part : AGENTS) if (part.harness.equals(harness)) return part;
        return null;
    }

    static boolean here(Part part, File nativeDir) {
        for (String name : part.files) {
            File file = new File(nativeDir, name);
            if (!file.isFile() || file.length() == 0) return false;
        }
        return true;
    }

    /** Whether this agent can run: its own part and the tools are here. An id that is no part (a test agent) is not held back here. */
    static boolean ready(String harness, File nativeDir) {
        Part part = of(harness);
        return part == null || (here(CORE, nativeDir) && here(part, nativeDir));
    }

    /** True once the device can do something: the tools and at least one agent are here. */
    static boolean anyReady(File nativeDir) {
        for (Part part : AGENTS) if (ready(part.harness, nativeDir)) return true;
        return false;
    }

    /** The splits of one request for these agents: the tools first, then each agent, without what is already here. */
    static List<String> request(Collection<String> picked, File nativeDir) {
        List<String> splits = new ArrayList<>();
        boolean any = false;
        for (Part part : AGENTS) {
            if (!picked.contains(part.harness) || here(part, nativeDir)) continue;
            splits.add(part.split);
            any = true;
        }
        if ((any || !picked.isEmpty()) && !here(CORE, nativeDir)) splits.add(0, CORE.split);
        return splits;
    }

    /** True when every one of these splits has its files in the library folder. A split this build does not know is ignored. */
    static boolean allHere(Collection<String> splits, File nativeDir) {
        if (splits.contains(CORE.split) && !here(CORE, nativeDir)) return false;
        for (Part part : AGENTS) if (splits.contains(part.split) && !here(part, nativeDir)) return false;
        return true;
    }

    /** The download in bytes, or -1 when the build's table lacks one of the sizes (the screen then shows no number rather than a wrong one). */
    static long bytes(Collection<String> splits, Map<String, Long> sizes) {
        long sum = 0;
        for (String split : splits) {
            Long size = sizes.get(split);
            if (size == null || size <= 0) return -1;
            sum += size;
        }
        return sum;
    }

    /** Whole megabytes, never 0 for something. */
    static long megabytes(long bytes) { return bytes <= 0 ? 0 : Math.max(1, Math.round(bytes / 1_000_000.0)); }
}
