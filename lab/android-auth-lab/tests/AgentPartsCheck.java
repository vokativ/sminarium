package com.vokativ.phoneagent.authlab;

import java.io.File;
import java.nio.file.Files;
import java.util.Arrays;
import java.util.Collections;
import java.util.HashMap;
import java.util.List;
import java.util.Map;

/** src/AgentParts.java and src/PartsWording.java on the workstation, over temporary library folders. Prints PASS or FAIL per check (test_agent_parts.py). */
public final class AgentPartsCheck {
    static int failures;

    static void check(String name, boolean holds) {
        if (!holds) failures++;
        System.out.println((holds ? "PASS " : "FAIL ") + name);
    }

    static File folder(AgentParts.Part... parts) throws Exception {
        File dir = Files.createTempDirectory("agent-parts").toFile();
        for (AgentParts.Part part : parts) for (String name : part.files) Files.write(new File(dir, name).toPath(), new byte[] {1});
        return dir;
    }

    public static void main(String[] args) throws Exception {
        System.out.println("CORE " + AgentParts.CORE.split + " " + String.join(",", AgentParts.CORE.files));
        for (AgentParts.Part part : AgentParts.AGENTS) System.out.println("PART " + part.harness + " " + part.split + " " + String.join(",", part.files));
        AgentParts.Part codex = AgentParts.of("codex"), pi = AgentParts.of("pi");
        File none = folder(), core = folder(AgentParts.CORE), both = folder(AgentParts.CORE, codex), alone = folder(codex);
        check("nothing here: nothing is ready", !AgentParts.ready("codex", none) && !AgentParts.anyReady(none));
        check("the tools alone are no agent", !AgentParts.anyReady(core));
        check("an agent without the tools cannot run", !AgentParts.ready("codex", alone));
        check("tools and agent: that one is ready, another is not", AgentParts.ready("codex", both) && !AgentParts.ready("pi", both) && AgentParts.anyReady(both));
        check("an id that is no part is not held back", AgentParts.ready("test-shell", none));
        check("first request: the tools first, then the picked agents in one list",
            AgentParts.request(Arrays.asList("pi", "codex"), none).equals(Arrays.asList("host_core", "harness_codex", "harness_pi")));
        check("later request: only what is missing", AgentParts.request(Arrays.asList("pi", "codex"), both).equals(Collections.singletonList("harness_pi")));
        check("nothing picked asks for nothing", AgentParts.request(Collections.<String>emptyList(), none).isEmpty());
        check("a picked agent that is here still brings missing tools", AgentParts.request(Collections.singletonList("codex"), alone).equals(Collections.singletonList("host_core")));
        List<String> asked = Arrays.asList("host_core", "harness_codex");
        check("all here only when every file is", AgentParts.allHere(asked, both) && !AgentParts.allHere(asked, core) && !AgentParts.allHere(asked, alone));
        Files.write(new File(both, codex.files.get(0)).toPath(), new byte[0]);
        check("an empty file is not here", !AgentParts.here(codex, both));
        Map<String, Long> sizes = new HashMap<>();
        sizes.put("host_core", 256_000_000L);
        sizes.put("harness_codex", 133_400_000L);
        check("the sum of the request", AgentParts.bytes(asked, sizes) == 389_400_000L && PartsWording.button(389_400_000L).equals("Download 389 MB"));
        check("an unknown size gives no number", AgentParts.bytes(Arrays.asList("host_core", "harness_pi"), sizes) == -1 && PartsWording.button(-1).equals("Download") && PartsWording.total(-1).isEmpty());
        check("progress", PartsWording.progress(1, 133_400_000L).equals("1 of 133 MB") && PartsWording.progress(0, 0).equals(PartsWording.WAITING));
        for (int code : new int[] {-1, -2, -3, -5, -6, -7, -8, -10, -14, -15}) check("error " + code + " has its own words", !PartsWording.failed(code).contains("error " + code));
        check("an unknown error names its number", PartsWording.failed(-100).contains("-100"));
        check("pi's part is its archive", pi.files.equals(Collections.singletonList("libpba_pi_runtime_zip.so")));
        System.out.println(failures == 0 ? "ALL PASS" : failures + " FAILED");
        System.exit(failures == 0 ? 0 : 1);
    }
}
