package com.vokativ.phoneagent.authlab;

import java.io.File;
import java.io.IOException;
import java.nio.charset.StandardCharsets;
import java.nio.file.Files;
import java.util.ArrayList;
import java.util.Arrays;
import java.util.LinkedHashMap;
import java.util.List;
import java.util.Map;

/**
 * HarnessLaunch against the golden file captured from the ORIGINAL recipe in SessionRunner.run
 * (tests/capture_launch_golden.py, tests/fixtures/launch-golden.jsonl): for every harness, action, provider, model and run kind of
 * LaunchCases the argv, the environment, the working directory, the pty flag, the verifier tools' environment, the error
 * message and the order of every side effect (directories, links, writes, the DNS and asset reads) must be identical. Then the
 * ACP command of OMP.
 *
 *     java -cp CLASSES com.vokativ.phoneagent.authlab.HarnessLaunchCheck GOLDEN.jsonl
 *
 * Prints "PASS name<TAB>detail" or "FAIL name<TAB>detail" per group and "ALL PASS" last. Not shipped.
 */
public final class HarnessLaunchCheck {
    private static int failed;

    public static void main(String[] args) throws Exception {
        List<String> golden = Files.readAllLines(new File(args[0]).toPath(), StandardCharsets.UTF_8);
        List<LaunchCases.Case> cases = LaunchCases.cases();
        File root = Files.createTempDirectory("launch-check").toFile();
        Map<String, List<String>> bad = new LinkedHashMap<>();
        Map<String, Integer> counts = new LinkedHashMap<>();
        if (golden.size() != cases.size()) fail("golden size", golden.size() + " golden lines for " + cases.size() + " cases");
        for (int i = 0; i < cases.size() && i < golden.size(); i++) {
            LaunchCases.Case c = cases.get(i);
            String group = c.harness + " " + c.action;
            counts.merge(group, 1, Integer::sum);
            String got = withoutLaterVibeAdditions(c, run(root, c));
            if (!got.equals(golden.get(i))) {
                if (!bad.containsKey(group)) bad.put(group, new ArrayList<String>());
                bad.get(group).add(c.name() + "\n  want " + golden.get(i) + "\n  got  " + got);
            }
        }
        for (Map.Entry<String, Integer> entry : counts.entrySet()) {
            List<String> mismatches = bad.get(entry.getKey());
            if (mismatches == null) pass("launch " + entry.getKey(), entry.getValue() + " cases identical to the original");
            else fail("launch " + entry.getKey(), mismatches.size() + " of " + entry.getValue() + " differ; first: " + mismatches.get(0).replace("\n", " | "));
        }
        acp(root);
        loginLinkChannel(root);
        acpGolden(root, args.length > 1 ? new File(args[1]) : null, args.length > 2 && args[2].equals("--write"));
        runtime();
        agyModels(root);
        System.out.println(failed == 0 ? "ALL PASS" : failed + " FAILED");
        System.exit(failed == 0 ? 0 : 1);
    }

    /**
     * The golden's Vibe lines are the recipe of the feat/mistral-vibe branch (capture_launch_golden.py VIBE_ORIGINAL). One deliberate
     * addition since: BASH_ENV and the file it names (HarnessLaunch.vibeEnvironment), so Vibe's bash tool does not inherit PYTHONHOME and
     * PYTHONPATH. The line is compared without that env entry and without that write; the addition itself is checked in acp(): "acp vibe: the bash tool starts clean".
     */
    private static String withoutLaterVibeAdditions(LaunchCases.Case c, String line) {
        if ("omp".equals(c.harness)) {
            // One deliberate addition since the original recipe: PI_BROWSER_WEBKIT=0 (OMP 18.18+ must not download its WebKit engine); checked in acp().
            return line.replace("\"PI_BROWSER_WEBKIT\":\"0\",", "").replace(",\"PI_BROWSER_WEBKIT\":\"0\"", "").replace("\"PI_BROWSER_WEBKIT\":\"0\"", "");
        }
        if ("agy".equals(c.harness) && "login".equals(c.action)) {
            // One deliberate change since the original recipe: the sign-in is `agy acp --login` (agy 1.5.x paste-a-code sign-in), not the TUI. The line only
            // matches the golden when exactly that tail is there, so the comparison itself proves the new argv.
            return line.replace("\"/fake/native/libagy_exec.so\",\"acp\",\"--login\"]", "\"/fake/native/libagy_exec.so\"]");
        }
        if (!"vibe".equals(c.harness)) return line;
        return line.replace("\"BASH_ENV\":\"<FILES>/harness/vibe/home/.vibe/bash-env.sh\",", "")
            .replace("\"BASH_ENV\":\"<FILES>/harness/vibe/home/.vibe/bash-env.sh\"", "")
            .replace("\"write <FILES>/harness/vibe/home/.vibe/bash-env.sh 54 bytes\",", "")
            .replace(",\"write <FILES>/harness/vibe/home/.vibe/bash-env.sh 54 bytes\"", "");
    }

    /** The result line of one case through HarnessLaunch, in LaunchCases' format. */
    private static String run(File root, LaunchCases.Case c) throws Exception {
        LaunchCases.Fake fake = LaunchCases.fake(root, c);
        HarnessLaunch.Platform platform = platform(fake);
        List<String> argv = null;
        Map<String, String> env = null;
        File cwd = null;
        boolean pty = false;
        Map<String, String> toolsEnv = null;
        String error = null;
        try {
            HarnessLaunch launch = HarnessLaunch.prepare(platform, c.harness, LaunchCases.SESSION);
            toolsEnv = launch.toolEnv;
            File home = launch.home;
            cwd = launch.userHome;
            File work = null;
            if (c.action.equals("run") && !c.job) work = platform.directory(new File(home, "work-" + LaunchCases.SESSION)); // SessionRunner's task work directory
            if (c.action.equals("run")) cwd = work;
            HarnessLaunch.Spec spec = new HarnessLaunch.Spec();
            spec.action = c.action; spec.provider = c.provider; spec.model = c.model; spec.prompt = c.action.equals("run") ? c.prompt : null;
            spec.fullTools = c.fullTools; spec.job = c.job; spec.timeoutMillis = c.timeoutMillis;
            HarnessLaunch.Command command = launch.command(spec);
            argv = command.argv; env = command.env; pty = command.pty;
        } catch (Exception thrown) {
            error = LaunchCases.error(thrown);
            argv = null; env = null; cwd = null; pty = false; // the original's locals are gone when run() throws
        }
        return LaunchCases.result(c, fake, argv, env, cwd, pty, toolsEnv, error);
    }

    private static final String SESSION = "0123456789abcdef";

    private static HarnessLaunch.Command acpCommand(File root, String harness, boolean noDns, LaunchCases.Fake[] fakeOut) throws Exception {
        LaunchCases.Case c = new LaunchCases.Case(harness, "acp", null, null, "job", 600_000, noDns);
        LaunchCases.Fake fake = LaunchCases.fake(root, c);
        fakeOut[0] = fake;
        return HarnessLaunch.prepare(platform(fake), harness, SESSION).acpCommand();
    }

    private static void acp(File root) throws Exception {
        LaunchCases.Fake[] f = new LaunchCases.Fake[1];
        // omp: the job recipe's loader with "acp", default mode (no --yolo)
        HarnessLaunch.Command command = acpCommand(root, "omp", false, f);
        String files = f[0].filesDir().getPath();
        List<String> want = Arrays.asList("/fake/native/libptyrun_exec.so", "-setsid", "-keep", "--", "/fake/native/libmusl_loader_exec.so", "--library-path",
            files + "/musl-lib", "--preload", "/fake/native/libomp_compat.so", "/fake/native/libomp_exec.so", "acp");
        check("acp omp argv", command.argv.equals(want), String.valueOf(command.argv));
        check("acp omp env", SESSION.equals(command.env.get("PHONEAGENT_SESSION")) && "/fake/native/libexec_compat.so".equals(command.env.get("PHONEAGENT_LD_PRELOAD"))
            && !command.env.containsKey("LD_PRELOAD") && command.env.get("PI_NATIVES_DIR") != null && command.env.get("AUTHLAB_DNS") != null && !command.pty
            && "dumb".equals(command.env.get("TERM")) && "0".equals(command.env.get("PI_BROWSER_WEBKIT")), String.valueOf(command.env));
        // node adapters
        String node = "/fake/native/libnode_exec.so", runtime = files + "/acp-runtime/" + "1".repeat(64) + "/";
        command = acpCommand(root, "pi", false, f);
        check("acp pi argv", command.argv.equals(Arrays.asList("/fake/native/libptyrun_exec.so", "-setsid", "-keep", "--", node, "--use-bundled-ca", runtime + "node_modules/pi-acp/dist/index.js")), String.valueOf(command.argv));
        check("acp pi env", (files + "/acp-launch/" + SESSION + "/pi-launch").equals(command.env.get("PI_ACP_PI_COMMAND"))
            && "1".equals(command.env.get("PI_SKIP_VERSION_CHECK")) && "0".equals(command.env.get("PI_TELEMETRY")) && (files + "/harness/pi/home/.pi/agent").equals(command.env.get("PI_CODING_AGENT_DIR"))
            && "dumb".equals(command.env.get("TERM")) && "/fake/native/libexec_compat.so".equals(command.env.get("PHONEAGENT_LD_PRELOAD")), String.valueOf(command.env));
        check("acp pi script", script(f[0]).equals("#!/system/bin/sh\n# written by the phone agent for ACP session " + SESSION + "; rewritten at every start\n"
            + "exec '" + node + "' '--use-bundled-ca' '" + files + "/pi-runtime/" + "0".repeat(64) + "/node_modules/@earendil-works/pi-coding-agent/dist/bundle/cli.js' \"$@\"\n"), script(f[0]));
        command = acpCommand(root, "codex", false, f);
        check("acp codex argv", command.argv.equals(Arrays.asList("/fake/native/libptyrun_exec.so", "-setsid", "-keep", "--", node, "--use-bundled-ca", runtime + "node_modules/@agentclientprotocol/codex-acp/dist/index.js")), String.valueOf(command.argv));
        check("acp codex env", (files + "/acp-launch/" + SESSION + "/codex-launch").equals(command.env.get("CODEX_PATH")) && "1".equals(command.env.get("NO_BROWSER"))
            && "1".equals(command.env.get("NO_COLOR")) && (files + "/harness/codex/home/.codex").equals(command.env.get("CODEX_HOME"))
            && "/fake/native/libexec_compat.so".equals(command.env.get("PHONEAGENT_LD_PRELOAD")) && !command.env.containsKey("LD_PRELOAD") && !command.env.containsKey("AUTHLAB_SELF_EXE"),
            "Node itself must not get libexe_override: " + command.env);
        check("acp codex script", script(f[0]).equals("#!/system/bin/sh\n# written by the phone agent for ACP session " + SESSION + "; rewritten at every start\n"
            + "export LD_PRELOAD='/fake/native/libexe_override.so:/fake/native/libexec_compat.so'\n"
            + "export AUTHLAB_SELF_EXE='" + files + "/codexbin/codex'\n"
            + "export CODEX_HOME='" + files + "/harness/codex/home/.codex'\n"
            + "export NO_COLOR='1'\n"
            + "exec '" + files + "/codexbin/codex' \"$@\"\n"), script(f[0]));
        command = acpCommand(root, "claude", false, f);
        check("acp claude argv", command.argv.equals(Arrays.asList("/fake/native/libptyrun_exec.so", "-setsid", "-keep", "--", node, "--use-bundled-ca", runtime + "node_modules/@agentclientprotocol/claude-agent-acp/dist/index.js")), String.valueOf(command.argv));
        check("acp claude env", (files + "/acp-launch/" + SESSION + "/claude-launch").equals(command.env.get("CLAUDE_CODE_EXECUTABLE"))
            && (files + "/harness/claude/home/.claude").equals(command.env.get("CLAUDE_CONFIG_DIR")) && "1".equals(command.env.get("DISABLE_AUTOUPDATER")) && "1".equals(command.env.get("DISABLE_UPDATES"))
            && "0".equals(command.env.get("USE_BUILTIN_RIPGREP")) && LaunchCases.DNS.equals(command.env.get("AUTHLAB_DNS")), String.valueOf(command.env));
        check("acp claude script", script(f[0]).equals("#!/system/bin/sh\n# written by the phone agent for ACP session " + SESSION + "; rewritten at every start\n"
            + "export CLAUDE_CONFIG_DIR='" + files + "/harness/claude/home/.claude'\nexport DISABLE_AUTOUPDATER='1'\nexport DISABLE_UPDATES='1'\nexport USE_BUILTIN_RIPGREP='0'\n"
            + "export AUTHLAB_DNS='" + LaunchCases.DNS + "'\n"
            + "exec '/fake/native/libmusl_loader_exec.so' '--library-path' '" + files + "/musl-lib' '--preload' '/fake/native/libomp_compat.so' '/fake/native/libclaude_exec.so' \"$@\"\n"), script(f[0]));
        // Mistral Vibe: vibe-acp's own entry point (python -m vibe.acp.entrypoint) under the job recipe's glibc loader, home and environment
        command = acpCommand(root, "vibe", false, f);
        String vibeRuntime = files + "/vibe-runtime/" + "2".repeat(64);
        check("acp vibe argv", command.argv.equals(Arrays.asList("/fake/native/libptyrun_exec.so", "-setsid", "-keep", "--", "/fake/native/libvibe_glibc_ld.so", "--library-path",
            vibeRuntime + "/glibc/lib", "--preload", "/fake/native/libvibe_compat.so", "/fake/native/libvibe_python_exec.so", "-m", "vibe.acp.entrypoint")), String.valueOf(command.argv));
        check("acp vibe env", (files + "/harness/vibe/home/.vibe").equals(command.env.get("VIBE_HOME")) && (vibeRuntime + "/py").equals(command.env.get("PYTHONHOME"))
            && (vibeRuntime + "/site").equals(command.env.get("PYTHONPATH")) && "1".equals(command.env.get("PYTHONUTF8")) && "1".equals(command.env.get("PYTHONNOUSERSITE"))
            && LaunchCases.DNS.equals(command.env.get("AUTHLAB_DNS")) && (files + "/usr/bin/bash").equals(command.env.get("SHELL")) && "dumb".equals(command.env.get("TERM"))
            && SESSION.equals(command.env.get("PHONEAGENT_SESSION")) && !command.env.containsKey("VIBE_APP_SERVER_CMD") && !command.pty, String.valueOf(command.env));
        // The recommended model (mistral-5-0-nano) differs from Vibe 3.2.9's offline built-in default (mistral-large-4-0), so config.toml includes its [[models]] block.
        String vibeConfig = "enable_telemetry = false\nenable_update_checks = false\n\n[[models]]\nname = \"" + HarnessLaunch.VIBE_ACP_MODEL
            + "\"\nprovider = \"mistral\"\nalias = \"" + HarnessLaunch.VIBE_ACP_MODEL + "\"\n";
        check("acp vibe recommended model writes its [[models]] entry with no telemetry or update check", !HarnessLaunch.VIBE_ACP_MODEL.equals(HarnessLaunch.VIBE_BUILTIN_ALIAS)
            && vibeConfig.equals(text(f[0].written.get("<FILES>/harness/vibe/home/.vibe/config.toml")))
            && f[0].log.indexOf("prepareVibeRuntime") < f[0].log.indexOf("write <FILES>/harness/vibe/home/.vibe/config.toml " + vibeConfig.length() + " bytes"), String.valueOf(f[0].log));
        String vibeBashEnv = "unset PYTHONHOME PYTHONPATH PYTHONNOUSERSITE BASH_ENV\n";
        check("acp vibe: the bash tool starts clean of Vibe's own Python variables (BASH_ENV unsets them)", (files + "/harness/vibe/home/.vibe/bash-env.sh").equals(command.env.get("BASH_ENV"))
            && vibeBashEnv.equals(text(f[0].written.get("<FILES>/harness/vibe/home/.vibe/bash-env.sh"))), String.valueOf(command.env.get("BASH_ENV")) + " " + f[0].log);
        String vibeNoDns = null;
        try { acpCommand(root, "vibe", true, f); } catch (IOException expected) { vibeNoDns = expected.getMessage(); }
        check("acp vibe without DNS", "No DNS servers on the active network".equals(vibeNoDns), String.valueOf(vibeNoDns));
        // refusals in plain words
        for (String harness : new String[] {"test-acp"}) {
            String message = null;
            try { acpCommand(root, harness, false, f); } catch (IOException expected) { message = expected.getMessage(); }
            check("acp " + harness + " has no recipe", message != null && message.contains("not staged yet"), String.valueOf(message));
        }
        String noDns = null;
        try { acpCommand(root, "claude", true, f); } catch (IOException expected) { noDns = expected.getMessage(); }
        check("acp claude without DNS", "No DNS servers on the active network".equals(noDns), String.valueOf(noDns));
        command = acpCommand(root, "agy", false, f);
        check("acp agy argv", command.argv.equals(Arrays.asList("/fake/native/libptyrun_exec.so", "-setsid", "-keep", "--", "/fake/native/libagy_exec.so", "acp", "--disable-telemetry")), String.valueOf(command.argv));
        check("acp agy env and no allow-list", "true".equals(command.env.get("AGY_CLI_DISABLE_AUTO_UPDATE")) && "dumb".equals(command.env.get("TERM"))
            && !command.argv.contains("--dangerously-skip-permissions") && !f[0].log.toString().contains("settings.json") && !f[0].log.toString().contains("write "), String.valueOf(f[0].log));
    }

    private static String text(byte[] bytes) { return bytes == null ? null : new String(bytes, java.nio.charset.StandardCharsets.UTF_8); }

    /** Mistral Vibe's login names the channel file in its environment only when SessionRunner asks for it (Spec.loginLinkFile); the golden cases never do. */
    private static void loginLinkChannel(File root) throws Exception {
        String path = "/fake/files/login-link/20261102T000000Z-test";
        for (String action : new String[] {"login", "status", "logout", "run"}) for (String harness : new String[] {"vibe", "codex"}) {
            LaunchCases.Case c = new LaunchCases.Case(harness, action, null, "m-1", "job", 600_000, false);
            LaunchCases.Fake fake = LaunchCases.fake(root, c);
            HarnessLaunch.Spec spec = new HarnessLaunch.Spec();
            spec.action = action; spec.model = "m-1"; spec.prompt = action.equals("run") ? "p" : null; spec.fullTools = true; spec.job = true; spec.timeoutMillis = 600_000;
            spec.loginLinkFile = path;
            HarnessLaunch.Command command = HarnessLaunch.prepare(platform(fake), harness, SESSION).command(spec);
            boolean want = harness.equals("vibe") && action.equals("login");
            check("login link channel: " + harness + " " + action + (want ? " has" : " has no") + " " + LoginLinkChannel.ENV, want ? path.equals(command.env.get(LoginLinkChannel.ENV)) : !command.env.containsKey(LoginLinkChannel.ENV), String.valueOf(command.env));
            check("login link channel: the link is never in the argv of " + harness + " " + action, !command.argv.toString().contains("login-link") , String.valueOf(command.argv));
        }
    }

    /** The text of the one script a recipe wrote (the log holds it after "script <path> (mode 0700)"). */
    private static String script(LaunchCases.Fake fake) {
        for (String entry : fake.log) if (entry.startsWith("script ")) return entry.substring(entry.indexOf('\n') + 1).replace("<FILES>", fake.filesDir().getPath()); // the log shows the files directory as <FILES>
        return "(no script written)";
    }

    /** Every ACP recipe's argv, env, and side effects (scripts byte for byte) against fixtures/acp-golden.jsonl; --write rewrites it (review the diff). */
    private static void acpGolden(File root, File file, boolean write) throws Exception {
        StringBuilder lines = new StringBuilder();
        for (String harness : new String[] {"omp", "pi", "codex", "claude", "agy", "vibe"}) for (boolean noDns : new boolean[] {false, true}) {
            LaunchCases.Case c = new LaunchCases.Case(harness, "acp", null, null, "job", 600_000, noDns);
            LaunchCases.Fake fake = LaunchCases.fake(root, c);
            List<String> argv = null;
            Map<String, String> env = null;
            String error = null;
            HarnessLaunch launch = null;
            try {
                launch = HarnessLaunch.prepare(platform(fake), harness, SESSION);
                HarnessLaunch.Command command = launch.acpCommand();
                argv = command.argv; env = command.env;
            } catch (Exception thrown) {
                error = LaunchCases.error(thrown);
            }
            lines.append(LaunchCases.result(c, fake, argv, env, null, false, null, error)).append('\n');
        }
        if (file == null) { check("acp golden", false, "no golden file given"); return; }
        if (write) { Files.write(file.toPath(), lines.toString().getBytes(StandardCharsets.UTF_8)); pass("acp golden written", file.getPath()); return; }
        String want = new String(Files.readAllBytes(file.toPath()), StandardCharsets.UTF_8);
        check("acp golden: 12 cases identical", want.equals(lines.toString()), "differs from " + file + "; if the recipe changed on purpose, regenerate with --write and read the diff");
    }

    // --- AcpRuntime against fake zips -------------------------------------------------------------------------------------

    private static byte[] zip(String... namesAndTexts) throws IOException {
        java.io.ByteArrayOutputStream bytes = new java.io.ByteArrayOutputStream();
        try (java.util.zip.ZipOutputStream out = new java.util.zip.ZipOutputStream(bytes)) {
            for (int i = 0; i + 1 < namesAndTexts.length; i += 2) {
                out.putNextEntry(new java.util.zip.ZipEntry(namesAndTexts[i]));
                out.write(namesAndTexts[i + 1].getBytes(StandardCharsets.UTF_8));
                out.closeEntry();
            }
        }
        return bytes.toByteArray();
    }

    private static String sha(byte[] bytes) throws Exception {
        StringBuilder hex = new StringBuilder();
        for (byte b : java.security.MessageDigest.getInstance("SHA-256").digest(bytes)) hex.append(String.format("%02x", b & 0xff));
        return hex.toString();
    }

    private static AcpRuntime.Source source(final byte[] zip, final int[] opened) {
        return new AcpRuntime.Source() {
            @Override public java.io.InputStream open() { opened[0]++; return new java.io.ByteArrayInputStream(zip); }
        };
    }

    /** agy's job model: `agy models` output and the owner's ordered preference (JobSessions.AGY_MODEL_PREFERENCE) to the model the run gets, and the listing command. */
    private static void agyModels(File root) throws Exception {
        List<String> preference = Arrays.asList("gemini-3.8-flash", "gemini-4-hydrogen-medium");
        String pro = "gemini-4-neon-medium\tGemini 4 Neon (Medium)\ngemini-4-hydrogen-low\tGemini 4 Hydrogen (Low)\ngemini-4-hydrogen-medium\tGemini 4 Hydrogen (Medium)\nclaude-sonnet-5-5\tClaude Sonnet 5.5\n";
        check("agy models: no Flash on a Pro account, Hydrogen", "gemini-4-hydrogen-medium".equals(HarnessLaunch.chooseAgyModel(pro, preference)), String.valueOf(HarnessLaunch.chooseAgyModel(pro, preference)));
        check("agy models: counts the listed models", HarnessLaunch.agyModelSlugs(pro).size() == 4, String.valueOf(HarnessLaunch.agyModelSlugs(pro)));
        String both = "gemini-4-hydrogen-medium\tGemini 4 Hydrogen (Medium)\r\ngemini-3.8-flash\tGemini 3.8 Flash\r\n";
        check("agy models: Flash wins over Hydrogen whatever the list order", "gemini-3.8-flash".equals(HarnessLaunch.chooseAgyModel(both, preference)), String.valueOf(HarnessLaunch.chooseAgyModel(both, preference)));
        String suffixed = "gemini-3.8-flash-low\tGemini 3.8 Flash (Low)\ngemini-3.8-flash-medium\tGemini 3.8 Flash (Medium)\ngemini-4-hydrogen-medium\tH\n";
        check("agy models: Flash with an effort suffix, medium first", "gemini-3.8-flash-medium".equals(HarnessLaunch.chooseAgyModel(suffixed, preference)), String.valueOf(HarnessLaunch.chooseAgyModel(suffixed, preference)));
        check("agy models: Flash with only another effort", "gemini-3.8-flash-low".equals(HarnessLaunch.chooseAgyModel("gemini-3.8-flash-low\tF\n", preference)), "low only");
        check("agy models: Hydrogen is the exact slug, not another effort", HarnessLaunch.chooseAgyModel("gemini-4-hydrogen-low\tL\ngemini-4-hydrogen-high\tH\n", preference) == null, "low and high only");
        check("agy models: a similar slug is no match", HarnessLaunch.chooseAgyModel("gemini-3.8-flash-lite\tL\ngemini-3.8-flashy\tX\n", preference) == null, "flash-lite");
        check("agy models: a slug in a display name or without a tab is no model", HarnessLaunch.chooseAgyModel("Available models:\ngemini-3.8-flash\nName\tgemini-3.8-flash\n", preference) == null
            && HarnessLaunch.agyModelSlugs("Available models:\ngemini-3.8-flash\n").isEmpty(), "no tab");
        check("agy models: empty or missing output lists none", HarnessLaunch.chooseAgyModel("", preference) == null && HarnessLaunch.chooseAgyModel(null, preference) == null
            && HarnessLaunch.agyModelSlugs(null).isEmpty(), "empty");
        LaunchCases.Case c = new LaunchCases.Case("agy", "run", null, null, "job", 600_000, false);
        HarnessLaunch.Command command = HarnessLaunch.prepare(platform(LaunchCases.fake(root, c)), "agy", SESSION).modelsCommand();
        check("agy models command", command.argv.equals(Arrays.asList("/fake/native/libptyrun_exec.so", "-setsid", "--", "/fake/native/libagy_exec.so", "models")) && !command.pty
            && "true".equals(command.env.get("AGY_CLI_DISABLE_AUTO_UPDATE")) && SESSION.equals(command.env.get("PHONEAGENT_SESSION")), command.argv + " " + command.env);
    }

    private static void runtime() throws Exception {
        File dir = Files.createTempDirectory("acp-runtime-check").toFile();
        File root = new File(dir, "acp-runtime");
        byte[] good = zip("node_modules/pi-acp/dist/index.js", "console.log(1)", "node_modules/pi-acp/package.json", "{}", "node_modules/@agentclientprotocol/codex-acp/dist/index.js", "x");
        String digest = sha(good);
        int[] opened = {0};
        File target = AcpRuntime.prepare(root, digest, source(good, opened));
        check("runtime extracted", target.equals(new File(root, digest)) && new File(target, "node_modules/pi-acp/dist/index.js").isFile()
            && new File(target, ".complete").isFile() && new File(target, "node_modules/@agentclientprotocol/codex-acp/dist/index.js").isFile() && opened[0] == 1, String.valueOf(opened[0]));
        AcpRuntime.prepare(root, digest, source(good, opened));
        check("runtime reused without reading the asset again", opened[0] == 1, String.valueOf(opened[0]));
        // an interrupted extraction (no marker) is redone
        new File(target, ".complete").delete();
        new File(target, "node_modules/pi-acp/dist/index.js").delete();
        AcpRuntime.prepare(root, digest, source(good, opened));
        check("runtime redone after an interruption", opened[0] == 2 && new File(target, "node_modules/pi-acp/dist/index.js").isFile() && new File(target, ".complete").isFile(), String.valueOf(opened[0]));
        // a wrong digest is refused, nothing is published, the good runtime stays
        byte[] other = zip("node_modules/pi-acp/dist/index.js", "console.log(2)");
        String refused = null;
        try { AcpRuntime.prepare(root, "f".repeat(64), source(other, opened)); } catch (IOException expected) { refused = expected.getMessage(); }
        File[] left = root.listFiles();
        check("runtime with the wrong digest is refused and leaves nothing", refused != null && refused.contains("digest") && left != null && left.length == 1 && left[0].getName().equals(digest), refused + " " + Arrays.toString(left));
        // a new runtime replaces the old one and the leftovers
        new File(root, ".extract-1").mkdirs();
        String second = sha(other);
        AcpRuntime.prepare(root, second, source(other, opened));
        String[] names = root.list();
        check("runtime of a new build replaces the old directories", names != null && names.length == 1 && names[0].equals(second), Arrays.toString(names));
        // bad digests and an escaping entry
        for (String bad : new String[] {null, "", "ABC", "g".repeat(64), "a".repeat(63), "../" + "a".repeat(61)}) {
            String message = null;
            try { AcpRuntime.prepare(root, bad, source(good, opened)); } catch (IOException expected) { message = expected.getMessage(); }
            check("runtime refuses the digest " + bad, message != null && message.contains("digest"), String.valueOf(message));
        }
        byte[] evil = zip("../escape.txt", "no", "node_modules/x", "y");
        String escaped = null;
        try { AcpRuntime.prepare(new File(dir, "evil-root"), sha(evil), source(evil, opened)); } catch (IOException expected) { escaped = expected.getMessage(); }
        check("runtime refuses an entry that escapes", escaped != null && escaped.contains("Escaping") && !new File(dir, "evil-root/escape.txt").exists() && !new File(dir, "escape.txt").exists(), String.valueOf(escaped));
        // trailing bytes after the zip are part of the file the digest names
        byte[] padded = Arrays.copyOf(good, good.length + 100);
        String message = null;
        try { AcpRuntime.prepare(new File(dir, "pad-root"), digest, source(padded, opened)); } catch (IOException expected) { message = expected.getMessage(); }
        check("runtime digest covers every byte of the asset", message != null && message.contains("digest"), String.valueOf(message));
    }

    private static HarnessLaunch.Platform platform(final LaunchCases.Fake fake) {
        return new HarnessLaunch.Platform() {
            @Override public File filesDir() { return fake.filesDir(); }
            @Override public File nativeFile(String name) { return fake.nativeFile(name); }
            @Override public File directory(File dir) throws IOException { return fake.directory(dir); }
            @Override public void symlink(File target, File link) { fake.symlink(target, link); }
            @Override public void deleteTree(File file) { fake.deleteTree(file); }
            @Override public void write(File file, byte[] bytes) { fake.write(file, bytes); }
            @Override public void prepareLdPath(String harness) { fake.prepareLdPath(harness); }
            @Override public File preparePiRuntime() { return fake.preparePiRuntime(); }
            @Override public File prepareAcpRuntime() { return fake.prepareAcpRuntime(); }
            @Override public File prepareVibeRuntime() { return fake.prepareVibeRuntime(); }
            @Override public byte[] readAsset(String name) { return fake.readAsset(name); }
            @Override public void writeScript(File file, byte[] bytes) { fake.writeScript(file, bytes); }
            @Override public String ompVersion() { return fake.ompVersion(); }
            @Override public String dnsServers() { return fake.dns(); }
            @Override public File toolsBin() { return fake.toolsBin(); }
            @Override public Map<String, String> toolEnv(File home, File tmp) { return fake.toolEnv(home, tmp); }
        };
    }

    private static void check(String name, boolean ok, String detail) { if (ok) pass(name, ""); else fail(name, detail); }
    private static void pass(String name, String detail) { System.out.println("PASS " + name + "\t" + detail); }
    private static void fail(String name, String detail) { failed++; System.out.println("FAIL " + name + "\t" + detail); }
}
